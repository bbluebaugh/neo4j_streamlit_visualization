"""The Cypher tab: an editor with a read-only gate in front of the driver.

Two independent safeguards, and both are required:

1. ``app.core.safety`` screens the text (comments stripped, statements split, write
   keywords and write procedures found, ``CALL { ... }`` subqueries understood) and the
   tab refuses to send a statement it classifies as a write.
2. The session opens with ``default_access_mode=READ``, so even a statement that slips
   past the screen is rejected by Neo4j itself.

The screen is a UX guard, not a security boundary - a database account that can write can
be reached through other clients.  The real boundary is the Neo4j role granted to the user
in the environment.  The banner at the top of this tab always states which mode is active.

Parameters are JSON, so the statement stays a parameterised string and never interpolates
user text into Cypher.
"""

from __future__ import annotations

import json
from typing import Any

from app.core import graph as graph_module
from app.core import safety, theme
from app.db import driver as driver_module
from app.db import queries as queries_module
from app.db import results as results_module
from app.ui import table_tab, widgets

__all__ = ["REFUSAL_KEY", "render", "run_statement"]

REFUSAL_KEY = "last_refusal"

_SNIPPETS = {
    "Sample nodes": "MATCH (n)\nRETURN n\nLIMIT $limit",
    "By label": "MATCH (n:Person)\nRETURN n\nLIMIT $limit",
    "Relationships": "MATCH (a)-[r]->(b)\nRETURN a, r, b\nLIMIT $limit",
    "Schema": "SHOW YIELD NAME AS name, TYPE AS type\nRETURN name, type",
    "Path": "MATCH path = (a)-[*1..2]-(b)\nRETURN path\nLIMIT $limit",
}


def parse_parameters(text: str) -> tuple[dict[str, Any] | None, str]:
    """Decode the parameters box as a JSON object. Returns ``(params, error)``."""
    text = (text or "").strip()
    if not text:
        return {}, ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"Parameters must be JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"
    if not isinstance(payload, dict):
        return None, 'Parameters must be a JSON object, for example {"limit": 25}.'
    return {str(key): value for key, value in payload.items()}, ""


def run_statement(st: Any, store: Any, statement: str, parameters: dict[str, Any]) -> Any:
    """Screen, run, and cache a statement. Returns the ``QueryResult`` or ``None``."""
    settings = store.settings
    verdict = safety.check_statement(statement, readonly=settings.readonly)
    if not verdict.allowed:
        message = safety.refusal_message(verdict)
        store.set_value(REFUSAL_KEY, message)
        store.add_error(f"Refused a {verdict.kind} statement")
        store.set_result(None)
        return None
    store.set_value(REFUSAL_KEY, "")
    registry = driver_module.default_registry()
    try:
        result = queries_module.run_read_query(
            registry.get(settings),
            settings,
            statement,
            parameters,
            timeout=settings.query_timeout_secs,
            row_cap=settings.max_query_rows,
        )
    except Exception as exc:  # noqa: BLE001 - the server's error is shown, not raised
        store.add_error(f"Query failed: {driver_module.scrub_secrets(str(exc))}")
        store.set_result(None)
        return None
    store.set_result(result)
    store.record_history(statement)
    store.clear_errors()
    node_rows, rel_rows = results_module.records_to_graph(result.rows)
    graph = graph_module.build_graph(
        node_rows,
        rel_rows,
        node_cap=settings.max_graph_nodes,
        edge_cap=settings.max_graph_edges,
    )
    if not graph.is_empty:
        store.set_graph(graph)
    return result


def _editor(st: Any, store: Any) -> tuple[str, str]:
    """The statement and parameter boxes plus the snippet and history pickers.

    The text areas carry no ``key``: their content is driven by ``value`` from session
    state, which is what lets an Insert button replace the text.  A keyed widget would
    keep its own copy and ignore the change.
    """
    statement = st.text_area(
        "Cypher",
        value=store.query_text,
        height=220,
        help="Parameterised Cypher. Use $name placeholders and set their values below.",
    )
    store.set_query_text(statement)

    parameters = st.text_area(
        "Parameters (JSON)",
        value=store.parameters,
        height=110,
        help="A JSON object; every key becomes $name in the statement.",
    )
    store.set_parameters(parameters)

    names = safety.parameter_names(statement)
    if names:
        st.caption("Statement parameters: " + ", ".join(f"${name}" for name in names))

    columns = st.columns(2)
    with columns[0]:
        snippet = st.selectbox("Insert a starting point", ["", *_SNIPPETS], key="nv_input_snippet")
        if st.button(
            "Insert snippet",
            key="nv_input_insert_snippet",
            disabled=not snippet,
            use_container_width=True,
        ):
            store.set_query_text(_SNIPPETS.get(snippet, store.query_text))
            st.rerun()
    with columns[1]:
        history = store.history
        choice = st.selectbox(
            "History",
            options=["", *history],
            index=0,
            key="nv_input_history",
            format_func=lambda text: "(choose a previous statement)"
            if text == ""
            else theme.truncate(text, 60),
        )
        if st.button(
            "Load from history",
            key="nv_input_load_history",
            disabled=not choice,
            use_container_width=True,
        ):
            store.set_query_text(choice)
            st.rerun()
    return statement, parameters


def _result(st: Any, store: Any, result: Any) -> None:
    """Metrics, notes, and the grid for the cached result."""
    widgets.metric_row(
        st,
        [
            ("Rows", len(result.rows)),
            ("Elapsed", result.elapsed_label),
            ("Notifications", len(result.notifications)),
        ],
    )
    if result.summary:
        st.caption(result.summary)
    if result.counters:
        st.caption(results_module.summarize_counters(result.counters))
    if result.truncated_note:
        st.markdown(
            f'<div class="nv-warn">{theme.escape(result.truncated_note)}</div>',
            unsafe_allow_html=True,
        )
    for note in result.notifications:
        st.markdown(f'<div class="nv-warn">{theme.escape(note)}</div>', unsafe_allow_html=True)
    if result.rows:
        widgets.section(st, "Rows")
        st.dataframe(table_tab.rows_as_dicts(result), use_container_width=True, hide_index=True)


def render(st: Any, store: Any) -> None:
    """Render the Cypher tab: mode banner, editor, run button, result."""
    settings = store.settings
    if settings.readonly:
        st.markdown(
            '<div class="nv-badge" style="background:#5ec48a">'
            '<span class="nv-dot" style="background:#14161a"></span>Read-only mode</div>',
            unsafe_allow_html=True,
        )
        st.caption("Write keywords and write procedures are screened out before sending.")
    else:
        st.markdown(
            '<div class="nv-badge" style="background:#e06c75">'
            '<span class="nv-dot" style="background:#14161a"></span>Writes allowed</div>',
            unsafe_allow_html=True,
        )
        st.caption(
            "``NEO4J_READONLY=false`` - this app can change the database, "
            "and the browser form can turn the gate back on."
        )

    statement, parameters_text = _editor(st, store)

    columns = st.columns(2)
    run = columns[0].button(
        "Run query", type="primary", key="nv_input_run", use_container_width=True
    )
    columns[1].button(
        "Clear result",
        key="nv_input_clear_result",
        use_container_width=True,
        on_click=store.set_result,
        args=(None,),
    )

    if run:
        parameters, error = parse_parameters(parameters_text)
        if error:
            st.error(error)
            return
        with st.spinner("Running query ..."):
            result = run_statement(st, store, statement, parameters or {})
        if result is not None:
            st.rerun()

    # Rendered after the run so a refusal appears on the same click that caused it.
    refusal = store.get(REFUSAL_KEY, "")
    if refusal:
        st.error(refusal)
        for suggestion in safety.read_only_suggestions():
            st.caption(suggestion)

    result = store.result
    if result is not None:
        _result(st, store, result)
    else:
        widgets.empty_state(
            st, "No result", "Run a statement above. Results feed the Table and Graph tabs."
        )

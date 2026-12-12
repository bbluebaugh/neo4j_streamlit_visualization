"""The Dashboards tab: save the view you are looking at, and open it again later.

A dashboard is the current query, its parameters, the chart configuration, the colours and a
name - stored as one ``:Dashboard`` node in the database you are connected to
(:mod:`app.db.dashboards`), not in a file.  So the tab has two halves, and they behave
differently on a read-only connection:

* **Reading is always available.**  Listing and loading are plain reads, so a read-only
  app (the shipped default) can open a colleague's dashboard.
* **Writing needs the switch.**  Saving and deleting require ``NEO4J_ALLOW_DASHBOARD_WRITES``
  *and* a non-read-only connection; the buttons are then shown disabled with the reason, so
  the setting that is missing is the thing you read, not a stack trace.

Loading writes to the session only - the query text, the parameters box, the chart
configuration, the tab to land on, and (when asked) the colours.  It never runs a query:
press Run on the Cypher tab, or open Charts, and the saved view draws.
"""

from __future__ import annotations

import json
from typing import Any

from app import state as state_module
from app.core import dashboards as docs
from app.core import theme as theme_module
from app.db import dashboards as store_module
from app.db import driver as driver_module
from app.ui import widgets
from app.ui.cypher_tab import parse_parameters

__all__ = ["render"]


def _writes_allowed(settings: Any) -> bool:
    """Whether this session may store dashboards (both switches, checked in the open position)."""
    return bool(settings.allow_dashboard_writes) and not bool(settings.readonly)


def _missing_switch(settings: Any) -> str:
    """One sentence naming the setting that is off, for the disabled buttons."""
    if not settings.allow_dashboard_writes:
        return "Saving is off: set NEO4J_ALLOW_DASHBOARD_WRITES=true to store dashboards here."
    return (
        "The connection is read-only: start the app with NEO4J_READONLY=false to store dashboards."
    )


def _driver(store: Any) -> Any:
    return driver_module.default_registry().get(store.settings)


def _fetch(store: Any) -> list[dict[str, Any]]:
    """Read the stored list once, and cache it; a failure is reported, not raised."""
    settings = store.settings
    try:
        rows = store_module.load_documents(_driver(store), settings)
    except store_module.DashboardStoreError as exc:  # pragma: no cover - listing never writes
        store.add_error(f"Dashboard list refused: {driver_module.scrub_secrets(str(exc))}")
        rows = []
    except Exception as exc:  # noqa: BLE001 - any driver failure becomes an error line
        store.add_error(f"Dashboard list failed: {driver_module.scrub_secrets(str(exc))}")
        rows = []
    store.set_dashboards(rows)
    return rows


def _rows(store: Any) -> list[dict[str, Any]]:
    """The cached list, fetched on first use (every tab renders on a rerun, so read once)."""
    rows = store.dashboards
    if rows is None:
        rows = _fetch(store)
    return rows


# ---------------------------------------------------------------------------------------
# save
# ---------------------------------------------------------------------------------------


def _current_document(store: Any, name: str, notes: str) -> dict[str, Any] | None:
    """Build the document for the current view, reporting the reason when it cannot be built."""
    parameters, problem = parse_parameters(store.parameters)
    if problem:
        store.set_dashboard_status(
            f"Parameters are not valid JSON - fix them first: {problem}", "warn"
        )
        return None
    try:
        return docs.document_from_state(
            name,
            store.query_text,
            parameters or {},
            store.chart_prefs,
            store.theme.to_json(),
            notes=notes,
            tab=store.tab,
        )
    except docs.DashboardError as exc:
        store.set_dashboard_status(str(exc), "warn")
        return None


def _save(store: Any, name: str, notes: str, can_write: bool) -> None:
    if not can_write:
        return
    document = _current_document(store, name, notes)
    if document is None:
        return
    try:
        stored = store_module.save_document(_driver(store), store.settings, document)
    except store_module.DashboardStoreError as exc:
        store.set_dashboard_status(str(exc), "warn")
        return
    except Exception as exc:  # noqa: BLE001 - a driver refusal is a line, not a crash
        store.add_error(f"Save failed: {driver_module.scrub_secrets(str(exc))}")
        return
    store.set_dashboard_name(str(stored.get(docs.KEY_NAME) or name))
    store.set_dashboard_pick(str(stored.get(docs.KEY_NAME) or name))
    store.set_dashboards(None)
    store.set_dashboard_status(
        f"Saved '{stored.get(docs.KEY_NAME)}' to {store.settings.database_label} "
        f"as a :{store_module.DASHBOARD_LABEL} node.",
        "ok",
    )


# ---------------------------------------------------------------------------------------
# load / delete
# ---------------------------------------------------------------------------------------


def _load(store: Any, row: dict[str, Any], with_colours: bool) -> None:
    """Apply a stored document to the session (nothing is run, nothing is written)."""
    document = row.get("document") if isinstance(row.get("document"), dict) else {}
    statement = str(document.get(docs.KEY_QUERY) or "").strip()
    if not statement:
        store.set_dashboard_status(f"'{row.get('name')}' has no query to load.", "warn")
        return

    store.set_query_text(statement)
    parameters = document.get(docs.KEY_PARAMETERS)
    store.set_parameters(_parameters_text(parameters))
    chart = document.get(docs.KEY_CHART)
    if isinstance(chart, dict) and chart:
        store.remember_chart(**chart)

    notes = [f"Loaded '{row.get('name')}'"]
    tab = str(document.get(docs.KEY_TAB) or docs.DEFAULT_TAB)
    store.set_tab(tab if tab in state_module.TABS else docs.DEFAULT_TAB)

    theme_data = document.get(docs.KEY_THEME)
    if with_colours and isinstance(theme_data, dict) and theme_data:
        theme, _issues = theme_module.theme_from_json(theme_data)
        store.set_theme(theme, unsaved=False)
        notes.append("colours restored")

    problems = list(row.get("problems") or [])
    if not with_colours and isinstance(theme_data, dict) and theme_data:
        notes.append("colours left as they are")
    if problems:
        notes.append(problems[0])
    store.set_dashboard_status(", ".join(notes) + f". Open the {store.tab} tab to see it.", "ok")


def _parameters_text(parameters: Any) -> str:
    """The parameters box for a stored mapping (the app's own default when there are none)."""
    if not isinstance(parameters, dict) or not parameters:
        return state_module.DEFAULT_PARAMETERS
    return json.dumps(parameters, indent=2, sort_keys=True, default=str)


def _delete(store: Any, row: dict[str, Any], can_write: bool) -> None:
    if not can_write:
        return
    name = str(row.get("name") or "")
    try:
        removed = store_module.remove_document(_driver(store), store.settings, name)
    except store_module.DashboardStoreError as exc:
        store.set_dashboard_status(str(exc), "warn")
        return
    except Exception as exc:  # noqa: BLE001
        store.add_error(f"Delete failed: {driver_module.scrub_secrets(str(exc))}")
        return
    store.set_dashboards(None)
    store.set_dashboard_pick("")
    verb = f"Deleted '{name}'" if removed else f"There was no dashboard named '{name}'"
    store.set_dashboard_status(f"{verb} from {store.settings.database_label}.", "ok")


# ---------------------------------------------------------------------------------------
# the tab
# ---------------------------------------------------------------------------------------


def render(st: Any, store: Any) -> None:
    """Render the Dashboards tab: save the current view, list the stored ones, open one."""
    settings = store.settings
    can_write = _writes_allowed(settings)
    rows = _rows(store)

    st.caption(
        f"A dashboard is the query, its parameters, the chart configuration and the colours, "
        f"stored as one :{store_module.DASHBOARD_LABEL} node in "
        f"{settings.database_label}. Saving needs NEO4J_ALLOW_DASHBOARD_WRITES=true."
    )

    status = store.pop_dashboard_status()
    if status:
        line = str(status.get("text") or "")
        if str(status.get("kind") or "ok") == "warn":
            widgets.warning(st, line)
        else:
            widgets.info(st, line)

    widgets.section(
        st,
        "Save the current view",
        "The Cypher tab's query and parameters, plus the chart pickers.",
    )
    preview = docs.describe_document({docs.KEY_QUERY: store.query_text})
    if preview:
        st.caption(f"Saving: `{preview}`")
    name = st.text_input(
        "Name",
        value=store.dashboard_name,
        key="nv_input_dash_name",
        placeholder="Ratings by genre",
        help=f"Up to {docs.MAX_NAME_CHARS} characters. The same name replaces the stored dashboard.",
    )
    notes = st.text_input(
        "Note (optional)",
        value=store.dashboard_notes,
        key="nv_input_dash_notes",
        placeholder="quarterly review",
    )
    save = st.button(
        "Save dashboard",
        key="nv_input_dash_save",
        disabled=not can_write,
        help=None if can_write else _missing_switch(settings),
    )
    if not can_write:
        widgets.warning(st, _missing_switch(settings))
    if save:
        store.set_dashboard_notes(notes)
        _save(store, str(name or ""), str(notes or ""), can_write)

    widgets.section(
        st, f"Stored dashboards ({len(rows)})", "Newest first. Loading only fills the app in."
    )
    refresh = st.button("Refresh list", key="nv_input_dash_refresh")
    if refresh:
        store.set_dashboards(None)
        rows = _rows(store)

    if not rows:
        widgets.empty_state(
            st,
            "No dashboards stored here yet",
            "Name the view above and press Save dashboard."
            if can_write
            else "Name the view above - saving is switched off, see the note.",
        )
        return

    names = [str(row.get("name") or "") for row in rows]
    picked = store.dashboard_pick if store.dashboard_pick in names else names[0]
    choice = st.radio(
        "Dashboard",
        options=names,
        index=names.index(picked),
        key="nv_input_dash_pick",
        help="Stored in the database, so anyone connected to it sees the same list.",
    )
    store.set_dashboard_pick(str(choice))
    row = next((item for item in rows if str(item.get("name")) == str(choice)), rows[0])

    summary = str(row.get("summary") or "")
    stamp = str(row.get("updated_at") or "")
    st.caption(f"{summary}  ·  {stamp}" if stamp else summary)
    if row.get("preview"):
        st.caption(f"Query: `{row['preview']}`")
    # A dashboard's colours and parameters are facts, not faults, so they get a caption.
    problems, facts = docs.notes_for(row.get("document") or {})
    for fact in facts[:3]:
        st.caption(fact)
    for problem in problems[:3]:
        st.markdown(
            f'<div class="nv-warn">{theme_module.escape(str(problem))}</div>',
            unsafe_allow_html=True,
        )

    with_colours = st.checkbox(
        "Restore colours with the dashboard",
        value=True,
        key="nv_input_dash_colours",
        help="The saved palette and label colours become the active theme when you load.",
    )
    columns = st.columns(2)
    with columns[0]:
        load = st.button("Load dashboard", key="nv_input_dash_load")
    with columns[1]:
        delete = st.button(
            "Delete dashboard",
            key="nv_input_dash_delete",
            disabled=not can_write,
            help=None if can_write else _missing_switch(settings),
        )
    if load:
        _load(store, row, bool(with_colours))
    if delete:
        _delete(store, row, can_write)

    # ``json_viewer`` opens its own expander, so it must not be nested in another one.
    widgets.json_viewer(st, row.get("document") or {}, "What is stored")

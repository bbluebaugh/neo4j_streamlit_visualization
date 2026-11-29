"""The Insights tab: what the loaded slice of the graph says about itself.

Two kinds of numbers, kept apart on purpose:

* **Structure of the canvas** - computed in Python from the cached ``GraphData``
  (:mod:`app.core.graph`): degree ranking, isolated nodes, self-loops, mutual pairs, label
  and type spreads.  These describe the slice that is on screen, not the whole database,
  and the caption says so.
* **Server-side aggregates** - a handful of read-only statements from
  ``app.db.queries.insights_statements()`` (label counts, top relationship types, property
  coverage) that run against the database, capped by ``NEO4J_MAX_QUERY_ROWS``.

Charts are Streamlit's own (pandas), so nothing here needs the browser to reach the
internet.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pandas as pd

from app.core import theme
from app.db import driver as driver_module
from app.db import queries as queries_module
from app.ui import table_tab, widgets

__all__ = ["render", "structural_insights"]


def structural_insights(graph: Any) -> dict[str, Any]:
    """Pure-structure summary of a canvas: counts, spread, and the odd shapes."""
    nodes = graph.node_count
    edges = graph.edge_count
    degrees = {node.id: graph.degree(node.id) for node in graph.nodes}
    ranked = sorted(graph.nodes, key=lambda node: (-degrees[node.id], node.title))
    isolated = graph.isolated_nodes()
    self_loops = [edge for edge in graph.edges if edge.start == edge.end]
    directed = {(edge.start, edge.end, edge.type) for edge in graph.edges}
    mutual = sorted(
        {
            (edge.start, edge.end, edge.type)
            for edge in graph.edges
            if (edge.end, edge.start, edge.type) in directed and edge.start < edge.end
        },
        key=lambda item: item[0],
    )
    pairs = Counter((edge.start, edge.end) for edge in graph.edges)
    density = 0.0 if nodes < 2 else edges / (nodes * (nodes - 1) / 2)
    return {
        "nodes": nodes,
        "edges": edges,
        "average_degree": (2 * edges / nodes) if nodes else 0.0,
        "max_degree": max(degrees.values()) if degrees else 0,
        "hub": ranked[0] if ranked else None,
        "ranked": ranked,
        "isolated": isolated,
        "self_loops": self_loops,
        "mutual": mutual,
        "duplicate_pairs": sorted(
            ((start, end, count) for (start, end), count in pairs.items() if count > 1),
            key=lambda item: -item[2],
        ),
        "density": density,
        "labels": graph.label_counts(),
        "types": graph.type_counts(),
    }


def _charts(st: Any, facts: dict[str, Any]) -> None:
    """Label and type spreads as bar charts (empty spreads render nothing)."""
    columns = st.columns(2)
    for column, key, title in (
        (columns[0], "labels", "Nodes per label"),
        (columns[1], "types", "Relationships per type"),
    ):
        counts = facts[key]
        if not counts:
            continue
        frame = pd.DataFrame(
            sorted(counts.items(), key=lambda item: -item[1]), columns=[title, "count"]
        )
        with column:
            widgets.section(column, title)
            column.bar_chart(frame, x=title, y="count", height=240)


def _server_insights(st: Any, store: Any) -> None:
    """Run one aggregate statement from the builder and show its rows."""
    statements = queries_module.insights_statements()
    if not statements:
        return
    name = st.selectbox("Server aggregate", options=list(statements), key="nv_input_insight")
    statement = statements[name]
    widgets.code(st, statement)
    run = st.button("Run aggregate", key="nv_input_run_insight")
    result = store.get("insight_result")
    if run:
        settings = store.settings
        registry = driver_module.default_registry()
        with st.spinner("Running aggregate ..."):
            try:
                result = queries_module.run_read_query(
                    registry.get(settings),
                    settings,
                    statement,
                    timeout=settings.query_timeout_secs,
                    row_cap=settings.max_query_rows,
                )
                store.set_value("insight_result", result)
                store.clear_errors()
            except Exception as exc:  # noqa: BLE001 - shown, not raised
                store.add_error(f"Aggregate failed: {driver_module.scrub_secrets(str(exc))}")
                result = None
                store.set_value("insight_result", None)
    if result is None:
        widgets.empty_state(st, "No aggregate yet", "Press **Run aggregate** to ask the database.")
        return
    widgets.metric_row(st, [("Rows", len(result.rows)), ("Elapsed", result.elapsed_label)])
    if result.truncated_note:
        st.markdown(
            f'<div class="nv-warn">{theme.escape(result.truncated_note)}</div>',
            unsafe_allow_html=True,
        )
    if result.rows:
        st.dataframe(table_tab.rows_as_dicts(result), use_container_width=True, hide_index=True)
        widgets.download_button(
            st,
            "Export aggregate CSV",
            widgets.csv_text(table_tab.rows_as_dicts(result)),
            f"{name.lower().replace(' ', '-')}.csv",
            "text/csv",
        )


def render(st: Any, store: Any) -> None:
    """Render the Insights tab: canvas structure plus server aggregates."""
    graph = store.graph
    if graph is None or graph.is_empty:
        widgets.empty_state(
            st,
            "No graph to analyse",
            "Load a graph on the Graph tab, or run a query that returns nodes.",
        )
    else:
        facts = structural_insights(graph)
        widgets.metric_row(
            st,
            [
                ("Nodes", facts["nodes"]),
                ("Relationships", facts["edges"]),
                ("Avg degree", f"{facts['average_degree']:.2f}"),
                ("Max degree", facts["max_degree"]),
                ("Isolated", len(facts["isolated"])),
                ("Density", f"{facts['density']:.3f}"),
            ],
        )
        st.caption("These numbers describe the slice on the canvas, not the whole database.")

        widgets.section(st, "Most connected nodes")
        ranked = [
            {
                "title": theme.truncate(node.title, 60),
                "labels": ":".join(node.labels),
                "degree": graph.degree(node.id),
                "id": node.id,
            }
            for node in facts["ranked"][:10]
        ]
        st.dataframe(ranked, use_container_width=True, hide_index=True)

        odd = []
        if facts["isolated"]:
            odd.append(
                f"{len(facts['isolated'])} isolated node(s) - no relationships in this slice."
            )
        if facts["self_loops"]:
            odd.append(f"{len(facts['self_loops'])} self-loop(s).")
        if facts["mutual"]:
            odd.append(f"{len(facts['mutual'])} mutual pair(s) - the same type in both directions.")
        if facts["duplicate_pairs"]:
            odd.append(
                f"{len(facts['duplicate_pairs'])} node pair(s) joined by more than one relationship."
            )
        if odd:
            widgets.section(st, "Shapes worth a look")
            for line in odd:
                st.markdown(
                    f'<div class="nv-hint">{theme.escape(line)}</div>', unsafe_allow_html=True
                )
            with st.expander("Details"):
                if facts["self_loops"]:
                    st.write("Self loops:")
                    st.dataframe(
                        [
                            {
                                "id": edge.id,
                                "type": edge.type,
                                "node": theme.truncate(
                                    (
                                        graph.get_node(edge.start).title
                                        if graph.get_node(edge.start)
                                        else edge.start
                                    ),
                                    40,
                                ),
                            }
                            for edge in facts["self_loops"][:50]
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )
                if facts["duplicate_pairs"]:
                    st.write("Repeated pairs:")
                    st.dataframe(
                        [
                            {"start": start, "end": end, "relationships": count}
                            for start, end, count in facts["duplicate_pairs"][:50]
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )

        _charts(st, facts)

    widgets.section(st, "Server aggregates")
    _server_insights(st, store)

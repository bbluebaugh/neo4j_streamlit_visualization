"""The Graph tab: the vis-network canvas plus the panels around it.

The canvas is a self-contained HTML page built by :mod:`app.core.render` and embedded with
``streamlit.components.v1.html``.  Streamlit cannot host a live JavaScript graph itself, so
the split is deliberate: Python flattens the data and the options, the page owns the
drawing, and the only signal coming back is the node the picker below the canvas selects.

Selection is therefore *app-side*: pick a node in the list (or read the id off a tooltip),
and its properties, its neighbours, and an "expand from here" action appear.  That keeps
the iframe stateless and the tab reproducible from session state alone.
"""

from __future__ import annotations

import json
from typing import Any

from app.core import render as canvas_builder
from app.core import theme
from app.db import driver as driver_module
from app.db import queries as queries_module
from app.ui import explorer, widgets

__all__ = ["render"]


def _selected_picker(st: Any, store: Any, graph: Any) -> None:
    """A node picker that drives ``KEY_SELECTED`` - the canvas's only input."""
    if graph.is_empty:
        return
    options = [node.id for node in graph.nodes]
    titles = {node.id: f"{node.title}  ·  {node.id}" for node in graph.nodes}
    current = store.selected if store.selected in options else None
    choice = st.selectbox(
        "Selected node",
        options=[None, *options],
        index=(options.index(current) + 1) if current else 0,
        format_func=lambda node_id: "(none)" if node_id is None else titles.get(node_id, node_id),
        key="nv_input_selected",
        help="Choose a node by name to inspect it and expand from it.",
    )
    store.set_selected(choice)


def _selected_panel(st: Any, store: Any, graph: Any) -> None:
    """Properties of the selected node, plus actions that use it as a seed."""
    node = graph.get_node(store.selected) if store.selected else None
    if node is None:
        widgets.empty_state(
            st, "No node selected", "Pick a node above, or click one on the canvas for its tooltip."
        )
        return
    st.markdown(theme.badge_for(node.labels), unsafe_allow_html=True)
    st.markdown(f"**{theme.escape(node.title)}**")
    st.caption(f"element id `{node.id}` · degree {graph.degree(node.id)}")
    st.markdown(canvas_builder.render_property_table(node), unsafe_allow_html=True)

    columns = st.columns(2)
    if columns[0].button("Expand from here", key="nv_input_expand", use_container_width=True):
        settings = store.settings
        registry = driver_module.default_registry()
        try:
            statements = queries_module.subgraph_around(
                [node.id],
                depth=max(1, store.depth),
                node_cap=settings.max_graph_nodes,
                edge_cap=settings.max_graph_edges,
                types=store.types or None,
            )
            grown = queries_module.run_graph_query(
                registry.get(settings),
                settings,
                statements,
                node_cap=settings.max_graph_nodes,
                edge_cap=settings.max_graph_edges,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced in the UI
            store.add_error(f"Expand failed: {driver_module.scrub_secrets(str(exc))}")
            st.rerun()
            return
        merged = graph.merge(grown) if hasattr(graph, "merge") else grown
        store.set_graph(merged)
        st.rerun()
    if columns[1].button("Focus neighbours", key="nv_input_focus", use_container_width=True):
        sub = graph.subgraph([node.id], depth=1)
        store.set_graph(sub)
        st.rerun()


def _export(st: Any, graph: Any) -> None:
    """Node/edge CSV for spreadsheets and a JSON dump for replay elsewhere."""
    if graph.is_empty:
        return
    node_rows, edge_rows = graph.to_csv_rows()
    columns = st.columns(4)
    widgets.download_button(
        columns[0], "nodes.csv", widgets.csv_text(node_rows), "nodes.csv", "text/csv"
    )
    widgets.download_button(
        columns[1], "edges.csv", widgets.csv_text(edge_rows), "edges.csv", "text/csv"
    )
    widgets.download_button(columns[2], "graph.csv", graph.to_csv_text(), "graph.csv", "text/csv")
    widgets.download_button(
        columns[3],
        "graph.json",
        json.dumps(graph.to_json(), indent=2, default=str),
        "graph.json",
        "application/json",
    )


def render(st: Any, store: Any) -> None:
    """Render the Graph tab: explorer controls, canvas, legend, selection, export."""
    controls = explorer.render_explorer(st, store)
    settings = store.settings
    graph = store.graph

    if graph is None or graph.is_empty:
        widgets.empty_state(
            st,
            "No graph on the canvas",
            "Pick a label and press **Load graph**, or run a query in the Cypher tab.",
        )
        return

    nodes, edges = graph.node_count, graph.edge_count
    widgets.metric_row(
        st,
        [
            ("Nodes", nodes),
            ("Relationships", edges),
            ("Labels", len(graph.label_counts())),
            ("Types", len(graph.type_counts())),
            ("Truncated", "yes" if graph.is_truncated else "no"),
        ],
    )

    source = canvas_builder.vis_source_from(settings.vis_js_path, settings.vis_js_url)
    spec = canvas_builder.build_canvas(
        graph,
        vis_source=source,
        selected_id=store.selected,
        node_cap=settings.canvas_node_cap,
        extra_notes=tuple(note for note in (f"Source: {controls['source']}",) if note),
    )
    widgets.canvas(st, spec.html, spec.height)
    st.caption(spec.caption)
    for note in spec.notes:
        st.markdown(f'<div class="nv-warn">{theme.escape(note)}</div>', unsafe_allow_html=True)

    st.markdown(canvas_builder.render_legend(graph), unsafe_allow_html=True)
    _selected_picker(st, store, graph)
    _selected_panel(st, store, graph)
    _export(st, graph)

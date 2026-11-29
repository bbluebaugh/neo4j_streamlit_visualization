"""The graph explorer: controls that decide *which* slice of the graph to draw.

Three sources, in the order the picker shows them:

* **Sample by label** - a page of nodes of one label, plus the relationships between them.
* **Neighbourhood** - hops outward from a chosen node (the node picker comes from the
  current graph, so "expand from here" is one click).
* **Query result** - the graph the Cypher tab last returned, kept in session state.

Every load runs through ``app.db.queries``, which clamps depth and caps, so the numbers
typed here can never ask Neo4j for more than ``NEO4J_MAX_GRAPH_NODES`` /
``NEO4J_MAX_GRAPH_EDGES`` allow.  Results land in ``store.set_graph`` - the tabs read the
same cache, which is why switching to Table shows the very nodes on the canvas.
"""

from __future__ import annotations

from typing import Any

from app.db import driver as driver_module
from app.db import queries as queries_module
from app.ui import widgets

__all__ = ["SOURCES", "load_graph", "render_explorer"]

SOURCES = ("Sample by label", "Neighbourhood", "Last query result")


def _labels(store: Any) -> list[str]:
    snapshot = store.schema
    return list(snapshot.label_names) if snapshot is not None else []


def _types(store: Any) -> list[str]:
    snapshot = store.schema
    return list(snapshot.type_names) if snapshot is not None else []


def _nodes(store: Any) -> list[tuple[str, str]]:
    """``(id, title)`` pairs for every node in the cached graph, for the seed picker."""
    graph = store.graph
    if graph is None or graph.is_empty:
        return []
    return [(node.id, node.title) for node in graph.nodes]


def load_graph(
    st: Any, store: Any, source: str, label: str | None, types: list[str], depth: int, limit: int
) -> Any:
    """Fetch a graph into the cache. Returns ``GraphData`` or ``None`` on failure."""
    settings = store.settings
    registry = driver_module.default_registry()
    driver = registry.get(settings)
    node_cap = min(limit, settings.max_graph_nodes)
    try:
        if source == "Neighbourhood":
            seed = store.selected
            if not seed:
                store.add_error("Pick a node to expand from first.")
                return None
            statements = queries_module.subgraph_around(
                [seed],
                depth=depth,
                node_cap=node_cap,
                edge_cap=settings.max_graph_edges,
                types=types or None,
            )
        else:
            statements = [
                queries_module.node_sample_cypher(label, limit=node_cap),
                queries_module.relationship_sample_cypher(None, limit=settings.max_graph_edges),
            ]
        graph = queries_module.run_graph_query(
            driver,
            settings,
            statements,
            node_cap=node_cap,
            edge_cap=settings.max_graph_edges,
        )
    except Exception as exc:  # noqa: BLE001 - reported in the UI, never re-raised
        store.add_error(f"Graph load failed: {driver_module.scrub_secrets(str(exc))}")
        return None
    store.set_graph(graph)
    if graph.is_empty:
        store.add_error("The query returned no nodes - try a broader label or a lower depth.")
    return graph


def render_explorer(st: Any, store: Any) -> dict[str, Any]:
    """Render the explorer controls, run loads, and report the current selection.

    Returns the chosen parameters so a tab can render its own view of them (the graph tab
    draws the canvas, the table tab lists the same nodes).
    """
    settings = store.settings
    labels = _labels(store)
    types = _types(store)

    source_index = 0
    source = st.selectbox(
        "Source",
        options=list(SOURCES),
        index=source_index,
        key="nv_input_source",
        help="Where the canvas gets its nodes.",
    )

    if source == "Sample by label":
        options = ["(any label)", *labels]
        current = store.label or "(any label)"
        label_choice = st.selectbox(
            "Label",
            options=options,
            index=options.index(current) if current in options else 0,
            key="nv_input_label",
            help="Nodes of this label. The schema list refreshes from the sidebar.",
        )
        store.set_label(None if label_choice == "(any label)" else label_choice)
    elif source == "Neighbourhood":
        nodes = _nodes(store)
        if not nodes:
            widgets.empty_state(
                st,
                "No graph loaded yet",
                "Load a sample graph first, then pick a node to expand around.",
            )
        ids = [node_id for node_id, _ in nodes]
        titles = dict(nodes)
        selected = store.selected if store.selected in ids else (ids[0] if ids else None)
        choice = st.selectbox(
            "Expand from",
            options=ids or [""],
            index=ids.index(selected) if selected in ids else 0,
            format_func=lambda node_id: titles.get(node_id, node_id),
            key="nv_input_seed",
            help="The node the hops start from.",
        )
        store.set_selected(choice or None)
    else:
        result = store.result
        widgets.empty_state(
            st,
            "Showing the last query result"
            if result is not None and not result.is_empty
            else "No query result yet",
            "Run a query in the Cypher tab; its nodes and relationships land here.",
        )

    chosen_types = st.multiselect(
        "Relationship types",
        options=types,
        default=store.types,
        key="nv_input_types",
        help="Empty means every type. Applied when the graph loads.",
    )
    store.set_types(list(chosen_types))

    depth = st.slider(
        "Depth",
        min_value=1,
        max_value=max(1, settings.max_depth),
        value=min(max(1, store.depth), max(1, settings.max_depth)),
        key="nv_input_depth",
        help="Hops from the starting nodes. Capped by NEO4J_MAX_DEPTH.",
    )
    store.set_depth(depth)

    limit = st.number_input(
        "Max nodes",
        min_value=1,
        max_value=max(1, settings.max_graph_nodes),
        value=min(max(1, settings.max_graph_nodes), max(1, settings.max_graph_nodes)),
        step=10,
        key="nv_input_limit",
        help=f"Hard ceiling: NEO4J_MAX_GRAPH_NODES = {settings.max_graph_nodes}.",
    )

    columns = st.columns(2)
    load = columns[0].button(
        "Load graph", type="primary", key="nv_input_load", use_container_width=True
    )
    clear = columns[1].button("Clear canvas", key="nv_input_clear_graph", use_container_width=True)

    if clear:
        store.set_graph(None)
        store.set_selected(None)
    if load and source != "Last query result":
        with st.spinner("Loading graph ..."):
            load_graph(
                st,
                store,
                source,
                store.label,
                store.types,
                depth,
                int(limit),
            )
        st.rerun()

    return {
        "source": source,
        "label": store.label,
        "types": store.types,
        "depth": depth,
        "limit": int(limit),
    }

"""Cypher builders and the two runners every tab uses.

Two rules keep this module honest:

* **Generated Cypher is single-statement, capped with ``LIMIT``, and never interpolates
  a raw string into an identifier position** - identifiers go through
  :func:`quote_identifier` (back-ticks with inner back-ticks doubled), and string values
  go through :func:`quote_string`, so a label named ``x`; DROP`` stays a label.
* **Reads go through READ_ACCESS.**  The Cypher screen in :mod:`app.core.safety` is what
  the app shows; ``default_access_mode=READ`` is what the server enforces.  The two
  together are the read-only guarantee; neither alone is.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from typing import Any

import neo4j

from app.config import Settings
from app.core.graph import GraphData, build_graph
from app.db.results import (
    QueryResult,
    counters_from_summary,
    notifications_from_summary,
    records_to_graph,
    to_result,
)

__all__ = [
    "DEFAULT_PARAMETERS",
    "insights_statements",
    "label_counts_cypher",
    "label_matcher",
    "neighbourhood_cypher",
    "node_sample_cypher",
    "property_values_cypher",
    "quote_identifier",
    "quote_string",
    "relationship_matcher",
    "relationship_sample_cypher",
    "run_graph_query",
    "run_read_query",
    "subgraph_around",
    "top_relationships_cypher",
]

#: Parameters the generated statements expect.  Extra keys are harmless; the builders
#: bind every parameter they reference, so a session never sees an undeclared ``$name``.
DEFAULT_PARAMETERS: dict[str, Any] = {"limit": 25, "skip": 0, "ids": [], "nodeCap": 300}

MAX_BUILT_DEPTH = 5


def quote_identifier(name: Any) -> str:
    """Back-tick a label / type / property name, doubling any back-tick inside it."""
    text = str(name if name is not None else "")
    return "`" + text.replace("`", "``") + "`"


def quote_string(value: Any) -> str:
    """A Cypher string literal for a value embedded in a generated statement."""
    text = str(value if value is not None else "")
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _string_list(values: Iterable[Any]) -> list[str]:
    return [str(value) for value in values if value is not None and str(value)]


def label_matcher(labels: Any) -> str:
    """``:``-prefixed label expression (``OR`` semantics) for a node pattern.

    ``label_matcher(["Person", "Org"])`` → ``":`Person`|`Org`"``; an empty selection
    yields ``""`` so the pattern stays ``(n)``.
    """
    names = _string_list(labels if isinstance(labels, (list, tuple, set, frozenset)) else [labels])
    if not names:
        return ""
    return ":" + "|".join(quote_identifier(name) for name in names)


def relationship_matcher(types: Any) -> str:
    """``r:``-prefixed type expression for a relationship pattern (``""`` for all types)."""
    names = _string_list(types if isinstance(types, (list, tuple, set, frozenset)) else [types])
    if not names:
        return "r"
    return "r:" + "|".join(quote_identifier(name) for name in names)


def _bounded(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(minimum, min(maximum, number))


# ---------------------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------------------


def node_sample_cypher(
    label: str | None = None, limit: int | None = None, skip: int | None = None
) -> str:
    """A page of nodes of one label (all labels when ``label`` is empty).

    Ordered by ``elementId`` so paging is stable, and returning the whole node so the
    canvas gets labels and properties in one round trip.
    """
    cap = _bounded(limit, 25, minimum=1, maximum=1000)
    offset = _bounded(skip, 0, minimum=0, maximum=1_000_000_000)
    pattern = f"(n{label_matcher(label)})" if label else "(n)"
    return f"MATCH {pattern} RETURN n AS node ORDER BY elementId(n) SKIP {offset} LIMIT {cap}"


def relationship_sample_cypher(type: str | None = None, limit: int | None = None) -> str:
    """A page of relationships **with their endpoints**, so the graph is always complete."""
    cap = _bounded(limit, 25, minimum=1, maximum=1000)
    matcher = relationship_matcher(type)
    return (
        f"MATCH (a)-[{matcher}]->(b) "
        "RETURN a AS start_node, r AS relationship, b AS end_node, "
        f"elementId(r) AS id LIMIT {cap}"
    )


def neighbourhood_cypher(
    ids: Sequence[str],
    depth: int = 1,
    types: Sequence[str] | None = None,
    node_cap: int | None = None,
) -> str:
    """Neighbourhood of ``ids`` as a parameterised statement (binds ``$ids``).

    Variable-length depth and the node cap are interpolated - both are clamped ints,
    never user text - while the ids stay a parameter, so a hostile node id cannot become
    code.  Callers pass ``{"ids": [...]}``; see :data:`DEFAULT_PARAMETERS`.
    """
    level = _bounded(depth, 1, minimum=1, maximum=MAX_BUILT_DEPTH)
    cap = _bounded(node_cap, 300, minimum=1, maximum=100_000)
    matcher = relationship_matcher(types)
    return (
        "MATCH (seed) WHERE elementId(seed) IN $ids\n"
        f"MATCH path = (seed)-[{matcher}*1..{level}]-(other)\n"
        "WITH seed AS seed, other AS other, relationships(path) AS rels\n"
        "UNWIND rels AS rel\n"
        "WITH DISTINCT seed, other, rel, startNode(rel) AS a, endNode(rel) AS b\n"
        "RETURN seed AS seed, other AS other, rel AS relationship, a AS start_node, b AS end_node, "
        "elementId(rel) AS id\n"
        f"LIMIT {cap}"
    )


def subgraph_around(
    node_ids: Sequence[str],
    depth: int = 1,
    *,
    node_cap: int,
    edge_cap: int,
    types: Sequence[str] | None = None,
) -> list[str]:
    """Self-contained statements that fetch the seeds and their neighbourhood.

    ``run_graph_query`` takes statements, not parameters, so the ids are embedded as
    escaped string literals (:func:`quote_string`) - a node id such as ``1:ab'); MATCH``
    stays a literal.  Two statements: the seed nodes themselves (so an isolated selection
    still renders), then the expansion.
    """
    ids = [quote_string(value) for value in _string_list(node_ids)]
    if not ids:
        return []
    level = _bounded(depth, 1, minimum=1, maximum=MAX_BUILT_DEPTH)
    nodes = _bounded(node_cap, 300, minimum=1, maximum=100_000)
    edges = _bounded(edge_cap, 800, minimum=1, maximum=100_000)
    matcher = relationship_matcher(types)
    id_list = ", ".join(ids)
    seeds = f"MATCH (n) WHERE elementId(n) IN [{id_list}] RETURN n AS node LIMIT {nodes}"
    expansion = (
        f"MATCH (seed) WHERE elementId(seed) IN [{id_list}]\n"
        f"MATCH path = (seed)-[{matcher}*1..{level}]-(other)\n"
        "UNWIND relationships(path) AS rel\n"
        "WITH DISTINCT seed AS seed, other AS other, rel AS relationship, startNode(rel) AS start_node, "
        "endNode(rel) AS end_node, elementId(rel) AS id\n"
        f"RETURN seed, other, relationship, start_node, end_node, id LIMIT {edges}"
    )
    return [seeds, expansion]


def property_values_cypher(label: str, property: str, limit: int | None = None) -> str:
    """Most frequent values of ``label.property`` (for the Schema tab's value peek)."""
    cap = _bounded(limit, 25, minimum=1, maximum=500)
    return (
        f"MATCH (n:{quote_identifier(label)}) WHERE n.{quote_identifier(property)} IS NOT NULL "
        f"RETURN n.{quote_identifier(property)} AS value, count(*) AS count "
        f"ORDER BY count DESC LIMIT {cap}"
    )


def label_counts_cypher(label: str) -> str:
    """Population and degree shape of one label (degree 0 = isolated nodes)."""
    return (
        f"MATCH (n:{quote_identifier(label)})\n"
        "OPTIONAL MATCH (n)-[r]-()\n"
        "WITH n, count(r) AS degree\n"
        "RETURN count(n) AS nodes, coalesce(avg(degree), 0) AS average_degree, "
        "coalesce(max(degree), 0) AS max_degree, "
        "sum(CASE WHEN degree = 0 THEN 1 ELSE 0 END) AS isolated"
    )


def top_relationships_cypher(limit: int | None = None) -> str:
    """Relationship types by volume."""
    cap = _bounded(limit, 25, minimum=1, maximum=500)
    return (
        "MATCH ()-[r]->() RETURN type(r) AS type, count(r) AS count ORDER BY count DESC, type LIMIT "
        + str(cap)
    )


def insights_statements() -> dict[str, str]:
    """``title -> statement`` for the Insights tab.  All read-only, all capped."""
    return {
        "Labels": (
            "MATCH (n) UNWIND labels(n) AS label RETURN label AS name, count(*) AS count "
            "ORDER BY count DESC, name"
        ),
        "Relationship types": top_relationships_cypher(25),
        "Most connected nodes": (
            "MATCH (n) OPTIONAL MATCH (n)-[r]-() WITH n, count(r) AS degree ORDER BY degree DESC, "
            "elementId(n) LIMIT 15 RETURN elementId(n) AS id, labels(n) AS labels, n.name AS name, degree"
        ),
        "Isolated nodes": (
            "MATCH (n) WHERE NOT (n)--() RETURN elementId(n) AS id, labels(n) AS labels, n.name AS name "
            "ORDER BY id LIMIT 50"
        ),
        "Self loops": (
            "MATCH (a)-[r]->(a) RETURN type(r) AS type, count(r) AS count ORDER BY count DESC, type LIMIT 25"
        ),
        "Mutual pairs": (
            "MATCH (a)-[r]->(b) WHERE a < b MATCH (b)-[r2]->(a) RETURN elementId(a) AS a, "
            "elementId(b) AS b, type(r) AS forward, type(r2) AS reverse LIMIT 25"
        ),
        "Repeated names": (
            "MATCH (n) WHERE n.name IS NOT NULL WITH n.name AS name, count(*) AS count, labels(n) AS labels "
            "WITH name, labels, count WHERE count > 1 RETURN name, labels, count ORDER BY count DESC, name LIMIT 25"
        ),
        "Property coverage": (
            "MATCH (n) UNWIND keys(n) AS key WITH key, count(*) AS with_key MATCH (m) WITH key, with_key, "
            "count(m) AS total RETURN key, with_key, total, toFloat(with_key) / total AS coverage "
            "ORDER BY coverage DESC, key LIMIT 25"
        ),
    }


# ---------------------------------------------------------------------------------------
# runners
# ---------------------------------------------------------------------------------------


def _session_kwargs(settings: Settings, *, readonly: bool | None = None) -> dict[str, Any]:
    kwargs = settings.session_kwargs()
    read_only = settings.readonly if readonly is None else bool(readonly)
    kwargs["default_access_mode"] = neo4j.READ_ACCESS if read_only else neo4j.WRITE_ACCESS
    return kwargs


def run_read_query(
    driver: Any,
    settings: Settings,
    statement: str,
    parameters: dict[str, Any] | None = None,
    *,
    timeout: float | None = None,
    row_cap: int | None = None,
) -> QueryResult:
    """Run one statement in a READ_ACCESS session with a query timeout.

    The session is opened and closed here; only a :class:`~app.db.results.QueryResult`
    crosses back, so the caller can cache it, render it, and never holds a live cursor.
    Exceptions propagate - the UI classifies them with
    :func:`app.db.driver.classify_exception`.
    """
    limit = settings.query_timeout_secs if timeout is None else float(timeout)
    cap = settings.max_query_rows if row_cap is None else int(row_cap)
    started = time.perf_counter()
    with driver.session(**_session_kwargs(settings)) as session:
        result = session.run(statement, parameters or DEFAULT_PARAMETERS, timeout=limit)
        records = list(result)
        summary = result.consume()
        keys = list(result.keys())
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return to_result(
        records,
        keys,
        elapsed_ms=elapsed_ms,
        counters=counters_from_summary(summary),
        summary=str(getattr(summary, "summary", "") or ""),
        row_cap=cap,
        notifications=notifications_from_summary(summary),
    )


def run_graph_query(
    driver: Any,
    settings: Settings,
    statements: Sequence[str],
    *,
    node_cap: int | None = None,
    edge_cap: int | None = None,
) -> GraphData:
    """Run the statements, pool every node/relationship they return, build one graph.

    Caps are applied by :func:`app.core.graph.build_graph` after pooling, which is where
    the truncation notes come from.
    """
    nodes: list[dict[str, Any]] = []
    relationships: list[dict[str, Any]] = []
    for statement in statements:
        if not str(statement).strip():
            continue
        result = run_read_query(driver, settings, statement)
        rows, rel_rows = records_to_graph(result.rows)
        nodes.extend(rows)
        relationships.extend(rel_rows)
    return build_graph(
        nodes,
        relationships,
        node_cap=settings.max_graph_nodes if node_cap is None else int(node_cap),
        edge_cap=settings.max_graph_edges if edge_cap is None else int(edge_cap),
    )

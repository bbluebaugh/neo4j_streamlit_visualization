"""The in-memory graph model shared by every tab: nodes, edges, indexes, exports.

``GraphData`` is deliberately driver-agnostic: :mod:`app.db.results` converts Neo4j
records into plain dicts, :func:`build_graph` turns those into this model, and the UI
plus :mod:`app.core.render` consume nothing else.  That keeps the whole layer testable
offline, and keeps a canvas from ever holding driver objects (which must not be pickled
into Streamlit session state).

Indexes are **per instance**.  A class-level index is shared by every GraphData in the
process, so two graphs built in the same run merge into each other - a bug the test
suite checks for.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "MAX_PROPERTY_CHARS",
    "Edge",
    "GraphData",
    "Node",
    "build_graph",
    "coerce_property",
]

#: Property values are shown in tooltips, tables and CSV exports, where megabyte-long
#: text destroys readability (and the browser).
MAX_PROPERTY_CHARS = 220

#: Display keys tried, in order, when naming a node.
_TITLE_KEYS: tuple[str, ...] = (
    "name",
    "title",
    "label",
    "displayName",
    "display_name",
    "full_name",
    "fullName",
    "id",
    "key",
    "code",
    "slug",
    "handle",
    "username",
    "email",
    "path",
    "url",
    "city",
    "country",
    "term",
    "symbol",
)


def _truncate(value: str, limit: int = MAX_PROPERTY_CHARS) -> str:
    """Middle-truncate: the beginning and the end of a long value carry the meaning."""
    if limit <= 0 or len(value) <= limit:
        return value
    head = (limit + 1) // 2
    tail = limit - head
    if tail <= 0:
        return f"{value[:head]}…"
    return f"{value[:head]} … {value[-tail:]}"


def coerce_property(value: Any) -> str:
    """Render any Neo4j value as compact, bounded display text (never raises)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _truncate(value)
    if isinstance(value, (int, float)):
        return _truncate(repr(value))
    if isinstance(value, Mapping):
        parts = [f"{key}={coerce_property(item)}" for key, item in list(value.items())[:8]]
        if len(value) > len(parts):
            parts.append(f"+{len(value) - len(parts)} more")
        return _truncate(", ".join(parts))
    if isinstance(value, Sequence):
        items = list(value)
        shown = [coerce_property(item) for item in items[:20]]
        if len(items) > len(shown):
            shown.append(f"+{len(items) - len(shown)} more")
        return _truncate("[" + ", ".join(shown) + "]")
    return _truncate(str(value))


def _as_labels(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, Iterable):
        return [str(item) for item in value if str(item)]
    return [str(value)]


def _as_properties(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _edge_endpoints(value: Any, *keys: str) -> str:
    """Pull the first present key out of a record (start/end id, several spellings)."""
    if isinstance(value, Mapping):
        for key in keys:
            if key in value and value[key] is not None:
                return str(value[key])
    return ""


@dataclass
class Node:
    """A graph node: stable string id, labels, native properties."""

    id: str
    labels: list[str] = field(default_factory=list)
    properties: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        """Primary label (what the colour and legend key on)."""
        return self.labels[0] if self.labels else "(unlabelled)"

    @property
    def title(self) -> str:
        """Human name: the first meaningful property, else the primary label, else #id."""
        lowered = {key.lower(): key for key in self.properties}
        for candidate in _TITLE_KEYS:
            key = lowered.get(candidate.lower())
            if key is None:
                continue
            text = coerce_property(self.properties[key]).strip()
            if text:
                return _truncate(text, 80)
        if self.labels:
            return f"{self.labels[0]} #{self.id}"
        return f"#{self.id}"

    @property
    def tooltip(self) -> str:
        """One-line property summary for the canvas tooltip."""
        head = self.title
        labels = " · ".join(self.labels) if self.labels else "unlabelled"
        pairs = [
            f"{key}: {coerce_property(value)}" for key, value in list(self.properties.items())[:6]
        ]
        if len(self.properties) > len(pairs):
            pairs.append(f"+{len(self.properties) - len(pairs)} more properties")
        return "\n".join([head, labels, *pairs])

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "labels": list(self.labels), "properties": dict(self.properties)}


@dataclass
class Edge:
    """A relationship between two node ids in this graph."""

    id: str
    start: str
    end: str
    type: str = "REL"
    properties: dict[str, Any] = field(default_factory=dict)

    @property
    def tooltip(self) -> str:
        pairs = [
            f"{key}: {coerce_property(value)}" for key, value in list(self.properties.items())[:5]
        ]
        if len(self.properties) > len(pairs):
            pairs.append(f"+{len(self.properties) - len(pairs)} more properties")
        arrow = f"{self.start} -[{self.type}]-> {self.end}"
        return "\n".join([self.type, arrow, *pairs])

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start": self.start,
            "end": self.end,
            "type": self.type,
            "properties": dict(self.properties),
        }


def _structural_key(edge: Edge) -> tuple[str, str, str]:
    """Dedupe key when ids repeat across statements (anonymised/seed data, unions)."""
    return (edge.start, edge.type, edge.end)


@dataclass
class GraphData:
    """A graph plus the indexes the tabs need: degree, adjacency, counts."""

    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    truncated: bool = False
    notes: list[str] = field(default_factory=list)

    # ---- indexes (per instance; see module docstring) -------------------------------

    def __post_init__(self) -> None:
        self._node_index: dict[str, Node] = {}
        self._edge_index: dict[str, Edge] = {}
        self._edge_keys: set[tuple[str, str, str]] = set()
        self._neighbours: dict[str, set[str]] = {}
        self._degree: dict[str, int] = {}
        self._rebuild_indexes()

    def _rebuild_indexes(self) -> None:
        self._node_index = {node.id: node for node in self.nodes}
        self._edge_index = {edge.id: edge for edge in self.edges}
        self._edge_keys = {_structural_key(edge) for edge in self.edges}
        self._neighbours = {node.id: set() for node in self.nodes}
        self._degree = {node.id: 0 for node in self.nodes}
        for edge in self.edges:
            self._link(edge)

    def _link(self, edge: Edge) -> None:
        for source, target in ((edge.start, edge.end), (edge.end, edge.start)):
            self._neighbours.setdefault(source, set()).add(target)
            self._degree[source] = self._degree.get(source, 0) + 1

    def _ensure_indexes(self) -> None:
        """Rebuild if the lists were replaced wholesale (e.g. after ``dataclasses.replace``)."""
        if len(self._node_index) != len(self.nodes) or len(self._edge_index) != len(self.edges):
            self._rebuild_indexes()

    # ---- construction --------------------------------------------------------------

    def add_node(self, node: Node) -> bool:
        """Add a node; ``False`` when the id is already present (idempotent)."""
        self._ensure_indexes()
        if not node.id or node.id in self._node_index:
            return False
        self.nodes.append(node)
        self._node_index[node.id] = node
        self._neighbours.setdefault(node.id, set())
        self._degree.setdefault(node.id, 0)
        return True

    def add_edge(self, edge: Edge) -> bool:
        """Add an edge; skipped when the id or the (start, type, end) triple exists."""
        self._ensure_indexes()
        if not edge.start or not edge.end:
            return False
        key = _structural_key(edge)
        if (edge.id and edge.id in self._edge_index) or key in self._edge_keys:
            return False
        self.edges.append(edge)
        if edge.id:
            self._edge_index[edge.id] = edge
        self._edge_keys.add(key)
        self._link(edge)
        return True

    def note(self, text: str) -> None:
        """Record a human-readable cap/limit note (shown on the canvas caption)."""
        if text and text not in self.notes:
            self.notes.append(text)

    def merge(self, other: GraphData) -> GraphData:
        """Absorb ``other`` into this graph and return self."""
        for node in other.nodes:
            self.add_node(node)
        for edge in other.edges:
            if edge.start in self._node_index and edge.end in self._node_index:
                self.add_edge(edge)
        for text in other.notes:
            self.note(text)
        self.truncated = self.truncated or other.truncated
        return self

    # ---- reads ---------------------------------------------------------------------

    @property
    def node_ids(self) -> set[str]:
        return set(self._node_index)

    def get_node(self, node_id: str) -> Node | None:
        self._ensure_indexes()
        return self._node_index.get(str(node_id))

    @property
    def node_count(self) -> int:
        return len(self.nodes)

    @property
    def edge_count(self) -> int:
        return len(self.edges)

    @property
    def is_empty(self) -> bool:
        return not self.nodes

    @property
    def is_truncated(self) -> bool:
        return self.truncated

    def __len__(self) -> int:
        return len(self.nodes)

    def degree(self, node_id: str) -> int:
        return int(self._degree.get(str(node_id), 0))

    def neighbours(self, node_id: str) -> list[str]:
        return sorted(self._neighbours.get(str(node_id), set()))

    def edges_of(self, node_id: str) -> list[Edge]:
        node_id = str(node_id)
        return [edge for edge in self.edges if node_id in (edge.start, edge.end)]

    def isolated_nodes(self) -> list[Node]:
        return [node for node in self.nodes if self.degree(node.id) == 0]

    def label_counts(self) -> dict[str, int]:
        counter: Counter[str] = Counter(node.label for node in self.nodes)
        return dict(sorted(counter.items(), key=lambda item: (-item[1], item[0])))

    def type_counts(self) -> dict[str, int]:
        counter: Counter[str] = Counter(edge.type for edge in self.edges)
        return dict(sorted(counter.items(), key=lambda item: (-item[1], item[0])))

    # ---- subgraphs and filters ------------------------------------------------------

    def filter_nodes(
        self,
        labels: Iterable[str] | None = None,
        types: Iterable[str] | None = None,
        min_degree: int = 0,
    ) -> GraphData:
        """A copy restricted to ``labels``, edges of ``types``, nodes of ≥ ``min_degree``."""
        wanted_labels = {str(label) for label in labels} if labels else None
        wanted_types = {str(item) for item in types} if types else None
        kept = [
            node
            for node in self.nodes
            if (wanted_labels is None or bool(set(node.labels) & wanted_labels))
            and self.degree(node.id) >= max(0, int(min_degree))
        ]
        result = GraphData(truncated=self.truncated, notes=list(self.notes))
        for node in kept:
            result.add_node(node)
        for edge in self.edges:
            if wanted_types is not None and edge.type not in wanted_types:
                continue
            if edge.start in result._node_index and edge.end in result._node_index:
                result.add_edge(edge)
        return result

    def subgraph(self, node_ids: Iterable[str], depth: int = 1) -> GraphData:
        """Neighbourhood of the seeds out to ``depth`` hops (idempotent, no caps)."""
        seeds = [str(node_id) for node_id in node_ids if str(node_id) in self._node_index]
        frontier = set(seeds)
        included: set[str] = set(seeds)
        for _ in range(max(0, int(depth))):
            if not frontier:
                break
            nxt: set[str] = set()
            for node_id in frontier:
                nxt.update(self._neighbours.get(node_id, set()))
            nxt -= included
            included |= nxt
            frontier = nxt
        result = GraphData(notes=list(self.notes))
        for node in self.nodes:
            if node.id in included:
                result.add_node(node)
        for edge in self.edges:
            if edge.start in included and edge.end in included:
                result.add_edge(edge)
        return result

    # ---- exports --------------------------------------------------------------------

    def to_nodes_json(self) -> list[dict[str, Any]]:
        """vis-network ready node dicts (ids stay strings: JS loses int64 precision)."""
        return [
            {
                "id": node.id,
                "label": node.title,
                "group": node.label,
                "labels": list(node.labels),
                "title": node.tooltip,
                "properties": {
                    key: coerce_property(value) for key, value in node.properties.items()
                },
            }
            for node in self.nodes
        ]

    def to_edges_json(self) -> list[dict[str, Any]]:
        return [
            {
                "id": edge.id,
                "from": edge.start,
                "to": edge.end,
                "label": edge.type,
                "title": edge.tooltip,
                "arrows": "to",
                "properties": {
                    key: coerce_property(value) for key, value in edge.properties.items()
                },
            }
            for edge in self.edges
        ]

    def to_json(self) -> dict[str, Any]:
        """The JSON download: the graph, its counts and the notes explaining caps."""
        return {
            "generated_by": "neo4j-graph-visualizer",
            "truncated": self.truncated,
            "notes": list(self.notes),
            "counts": {
                "nodes": self.node_count,
                "edges": self.edge_count,
                "labels": len(self.label_counts()),
                "types": len(self.type_counts()),
            },
            "labels": self.label_counts(),
            "types": self.type_counts(),
            "nodes": [node.as_dict() for node in self.nodes],
            "edges": [edge.as_dict() for edge in self.edges],
        }

    def to_csv_rows(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """``(node_rows, edge_rows)`` with the property columns of the whole graph unioned."""
        node_keys = sorted({key for node in self.nodes for key in node.properties})
        edge_keys = sorted({key for edge in self.edges for key in edge.properties})
        node_rows = [
            {
                "id": node.id,
                "labels": "|".join(node.labels),
                "title": node.title,
                **{key: coerce_property(node.properties.get(key)) for key in node_keys},
            }
            for node in self.nodes
        ]
        edge_rows = [
            {
                "id": edge.id,
                "start": edge.start,
                "end": edge.end,
                "type": edge.type,
                **{key: coerce_property(edge.properties.get(key)) for key in edge_keys},
            }
            for edge in self.edges
        ]
        return node_rows, edge_rows

    def to_csv_text(self) -> str:
        """A single CSV download: ``# section`` headers separate nodes from edges."""
        import csv
        import io

        node_rows, edge_rows = self.to_csv_rows()
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        for header, rows in (("nodes", node_rows), ("edges", edge_rows)):
            writer.writerow([f"# {header}"])
            columns = sorted({key for row in rows for key in row})
            writer.writerow(columns)
            for row in rows:
                writer.writerow([row.get(column, "") for column in columns])
            writer.writerow([])
        return buffer.getvalue()


def build_graph(
    node_rows: Iterable[Mapping[str, Any]],
    rel_rows: Iterable[Mapping[str, Any]],
    *,
    node_cap: int | None = None,
    edge_cap: int | None = None,
) -> GraphData:
    """Build a :class:`GraphData` from plain record dicts, enforcing the display caps.

    ``node_rows`` items: ``{id, labels, properties}``; ``rel_rows`` items:
    ``{id, start, end, type, properties}`` - the shape :func:`app.db.results.records_to_graph`
    produces.  Caps are enforced here (not in the UI) so a query that returns 50k
    relationships cannot reach the browser.
    """
    graph = GraphData()
    node_limit = int(node_cap) if node_cap else 0
    edge_limit = int(edge_cap) if edge_cap else 0
    dropped_nodes = 0
    dropped_edges = 0
    dangling = 0

    for row in node_rows or ():
        node = Node(
            id=str(row.get("id", "")),
            labels=_as_labels(row.get("labels")),
            properties=_as_properties(row.get("properties")),
        )
        if not node.id:
            dropped_nodes += 1
            continue
        if node_limit and graph.node_count >= node_limit and node.id not in graph.node_ids:
            dropped_nodes += 1
            continue
        graph.add_node(node)

    for row in rel_rows or ():
        edge = Edge(
            id=str(row.get("id", "")),
            start=str(row.get("start", row.get("start_node", row.get("from", "")))),
            end=str(row.get("end", row.get("end_node", row.get("to", "")))),
            type=str(row.get("type", row.get("rel_type", "REL"))),
            properties=_as_properties(row.get("properties")),
        )
        if edge.start not in graph.node_ids or edge.end not in graph.node_ids:
            dangling += 1
            continue
        if edge_limit and graph.edge_count >= edge_limit:
            dropped_edges += 1
            continue
        graph.add_edge(edge)

    if node_limit and dropped_nodes:
        graph.truncated = True
        graph.note(f"Node cap {node_limit} reached: {dropped_nodes} node(s) not shown.")
    if edge_limit and dropped_edges:
        graph.truncated = True
        graph.note(f"Edge cap {edge_limit} reached: {dropped_edges} relationship(s) not shown.")
    if dangling:
        graph.note(f"{dangling} relationship(s) skipped: their endpoints are outside this result.")
    if graph.is_empty and not graph.notes:
        graph.note("The query returned no nodes.")
    return graph

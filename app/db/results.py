"""Coerce Neo4j records into plain data - the boundary the rest of the app consumes.

The driver hands back ``neo4j.graph.Node`` / ``Relationship`` / ``Path`` objects that
hold live session state, and ``Path`` nodes/relationships are views that die with the
session.  :func:`coerce_value` converts everything to the dataclasses below (and native
containers), so a query result can be stored in session state, rendered, exported to CSV
and compared in tests without a driver, a session, or a socket.

Ids become **strings**: Neo4j ids are int64, JavaScript numbers lose precision past
2^53, and ``element_id`` is the stable identifier in 5.x.
"""

from __future__ import annotations

import datetime as _dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from neo4j.graph import Node as Neo4jNode
from neo4j.graph import Path as Neo4jPath
from neo4j.graph import Relationship as Neo4jRelationship

__all__ = [
    "NodeRecord",
    "PathRecord",
    "QueryResult",
    "RelationshipRecord",
    "coerce_value",
    "counters_from_summary",
    "records_to_graph",
    "summarize_counters",
    "to_result",
]

#: Bytes are shown as a size, never decoded: a property can legitimately hold a blob.
_MAX_INLINE_BYTES = 16


@dataclass(frozen=True)
class NodeRecord:
    """A node, flattened: string id, label list, plain property dict."""

    id: str
    labels: list[str] = field(default_factory=list)
    properties: dict[str, Any] = field(default_factory=dict)

    def as_row(self) -> dict[str, Any]:
        return {"id": self.id, "labels": list(self.labels), "properties": dict(self.properties)}


@dataclass(frozen=True)
class RelationshipRecord:
    """A relationship, flattened, with endpoint ids as strings."""

    id: str
    start: str
    end: str
    type: str = "REL"
    properties: dict[str, Any] = field(default_factory=dict)

    def as_row(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start": self.start,
            "end": self.end,
            "type": self.type,
            "properties": dict(self.properties),
        }


@dataclass(frozen=True)
class PathRecord:
    """A path: its nodes and relationships, flattened."""

    nodes: list[NodeRecord] = field(default_factory=list)
    relationships: list[RelationshipRecord] = field(default_factory=list)


@dataclass
class QueryResult:
    """A finished query: columns, rows of plain values, timing, counters, notifications."""

    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    elapsed_ms: float = 0.0
    counters: dict[str, int] = field(default_factory=dict)
    summary: str = ""
    truncated: bool = False
    record_count: int = 0
    notifications: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.rows

    @property
    def column_count(self) -> int:
        return len(self.columns)

    @property
    def elapsed_label(self) -> str:
        return f"{self.elapsed_ms:.0f} ms" if self.elapsed_ms >= 1 else "<1 ms"

    @property
    def truncated_note(self) -> str:
        if not self.truncated:
            return ""
        return f"Row cap reached: showing {len(self.rows)} of {self.record_count} records."

    def cell(self, row: int, column: int) -> Any:
        """Safe cell access (widgets iterate freely; a missing cell renders empty)."""
        try:
            return self.rows[row][column]
        except (IndexError, KeyError):
            return ""

    def to_dicts(self) -> list[dict[str, Any]]:
        """Rows as ``{column: value}`` mappings (for CSV export)."""
        return [dict(zip(self.columns, row, strict=False)) for row in self.rows]


# ---------------------------------------------------------------------------------------
# coercion
# ---------------------------------------------------------------------------------------


def _element_id(obj: Any) -> str:
    for attribute in ("element_id", "id"):
        try:
            value = getattr(obj, attribute, None)
        except Exception:  # noqa: BLE001 - a view whose session died raises
            value = None
        if value is not None:
            return str(value)
    return f"anon-{id(obj):x}"


def _looks_like_node(value: Any) -> bool:
    return isinstance(value, Neo4jNode) or (
        hasattr(value, "labels") and hasattr(value, "items") and not hasattr(value, "start_node")
    )


def _looks_like_relationship(value: Any) -> bool:
    return isinstance(value, Neo4jRelationship) or (
        hasattr(value, "type") and hasattr(value, "start_node") and hasattr(value, "end_node")
    )


def _looks_like_path(value: Any) -> bool:
    return isinstance(value, Neo4jPath) or (
        hasattr(value, "nodes") and hasattr(value, "relationships") and not hasattr(value, "labels")
    )


def _properties_of(obj: Any) -> dict[str, Any]:
    try:
        items = list(obj.items())
    except Exception:  # noqa: BLE001 - dead session views raise; degrade to no properties
        return {}
    return {str(key): coerce_value(value) for key, value in items}


def _labels_of(obj: Any) -> list[str]:
    try:
        return [str(label) for label in obj.labels]
    except Exception:  # noqa: BLE001
        return []


def coerce_value(value: Any) -> Any:
    """Recursively turn driver types into plain Python (never raises)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray)):
        if len(value) <= _MAX_INLINE_BYTES:
            return f"<{len(value)} bytes: {value.hex()}>"
        return f"<{len(value)} bytes>"
    if _looks_like_relationship(value):
        return RelationshipRecord(
            id=_element_id(value),
            start=_element_id(getattr(value, "start_node", None)),
            end=_element_id(getattr(value, "end_node", None)),
            type=str(getattr(value, "type", "REL") or "REL"),
            properties=_properties_of(value),
        )
    if _looks_like_node(value):
        return NodeRecord(
            id=_element_id(value), labels=_labels_of(value), properties=_properties_of(value)
        )
    if _looks_like_path(value):
        nodes = [coerce_value(node) for node in _safe_iter(getattr(value, "nodes", ()))]
        relationships = [
            coerce_value(rel) for rel in _safe_iter(getattr(value, "relationships", ()))
        ]
        return PathRecord(
            nodes=[node for node in nodes if isinstance(node, NodeRecord)],
            relationships=[rel for rel in relationships if isinstance(rel, RelationshipRecord)],
        )
    if isinstance(value, Mapping):
        return {str(key): coerce_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [coerce_value(item) for item in _safe_iter(value)]
    if isinstance(value, (_dt.date, _dt.time, _dt.timedelta)):
        return str(value)
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes, bytearray)):
        try:
            return [coerce_value(item) for item in _safe_iter(value)]
        except Exception:  # noqa: BLE001
            return str(value)
    return str(value)


def _safe_iter(container: Any) -> Iterable[Any]:
    try:
        return list(container)
    except Exception:  # noqa: BLE001 - a view whose session closed yields nothing
        return []


# ---------------------------------------------------------------------------------------
# result assembly
# ---------------------------------------------------------------------------------------


def _record_keys(record: Any, keys: Sequence[str] | None) -> list[str]:
    if keys:
        return list(keys)
    keys_method = getattr(record, "keys", None)
    if callable(keys_method):
        return [str(key) for key in keys_method()]
    return [str(index) for index in range(len(record))]


def _record_value(record: Any, key: str) -> Any:
    try:
        return record[key]
    except (KeyError, TypeError, IndexError):
        try:
            return record.value(key)
        except Exception:  # noqa: BLE001
            return None


def to_result(
    records: Iterable[Any],
    keys: Sequence[str] | None = None,
    *,
    elapsed_ms: float = 0.0,
    counters: Mapping[str, int] | None = None,
    summary: str = "",
    row_cap: int | None = None,
    notifications: Sequence[str] | None = None,
) -> QueryResult:
    """Flatten driver records into a :class:`QueryResult` (rows capped, values coerced)."""
    materialised = list(records or ())
    columns = list(keys or [])
    if not columns and materialised:
        columns = _record_keys(materialised[0], None)
    rows: list[list[Any]] = []
    cap = int(row_cap) if row_cap else 0
    for index, record in enumerate(materialised):
        if cap and index >= cap:
            break
        rows.append([coerce_value(_record_value(record, key)) for key in columns])
    return QueryResult(
        columns=columns,
        rows=rows,
        elapsed_ms=float(elapsed_ms),
        counters=dict(counters or {}),
        summary=str(summary or ""),
        truncated=bool(cap) and len(materialised) > cap,
        record_count=len(materialised),
        notifications=[str(note) for note in (notifications or ())],
    )


def counters_from_summary(summary: Any) -> dict[str, int]:
    """Plain ``{name: int}`` counters from a ``ResultSummary`` (missing keys omitted)."""
    counters = getattr(summary, "counters", None)
    if counters is None:
        return {}
    names = (
        "nodes_created",
        "nodes_deleted",
        "relationships_created",
        "relationships_deleted",
        "properties_set",
        "labels_added",
        "labels_removed",
        "indexes_created",
        "indexes_removed",
        "constraints_created",
        "constraints_removed",
        "system_updates",
        "contains_updates",
    )
    result: dict[str, int] = {}
    for name in names:
        value = getattr(counters, name, None)
        if value is None:
            continue
        result[name.replace("_", "-")] = int(value)
    return result


def summarize_counters(counters: Mapping[str, int]) -> str:
    """Human digest of write counters (empty string when nothing changed)."""
    if not counters:
        return "no changes"
    labels = {
        "nodes-created": "nodes created",
        "nodes-deleted": "nodes deleted",
        "relationships-created": "relationships created",
        "relationships-deleted": "relationships deleted",
        "properties-set": "properties set",
        "labels-added": "labels added",
        "labels-removed": "labels removed",
        "indexes-created": "indexes created",
        "indexes-removed": "indexes removed",
        "constraints-created": "constraints created",
        "constraints-removed": "constraints removed",
        "system-updates": "system updates",
    }
    parts = [
        f"{count} {labels.get(name, name.replace('-', ' '))}"
        for name, count in counters.items()
        if count
    ]
    return ", ".join(parts) if parts else "no changes"


def _notifications_of(summary: Any) -> list[str]:
    notes = getattr(summary, "notifications", None) or ()
    lines: list[str] = []
    for note in notes:
        severity = str(getattr(note, "severity", "WARNING"))
        code = str(getattr(note, "code", ""))
        description = str(getattr(note, "description", note))
        position = getattr(note, "position", None)
        line = getattr(position, "line", None) if position is not None else None
        suffix = f" (line {line})" if line else ""
        lines.append(f"{severity} {code}: {description}{suffix}".strip())
    return lines


def notifications_from_summary(summary: Any) -> list[str]:
    """Readable notification lines from a ``ResultSummary`` (empty when none)."""
    return _notifications_of(summary)


def records_to_graph(records: Iterable[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect graph rows from any nesting of coerced values (path/query/insight results).

    Returns ``(node_rows, rel_rows)`` in the shape :func:`app.core.graph.build_graph`
    expects.  Nodes and relationships are deduplicated by id, so a path query that visits
    the same node ten times contributes one node.
    """
    nodes: dict[str, NodeRecord] = {}
    relationships: dict[str, RelationshipRecord] = {}

    def visit(value: Any) -> None:
        if isinstance(value, NodeRecord):
            existing = nodes.get(value.id)
            # A relationship seen before its node registers a bare endpoint stub; the real
            # node record must replace it, or its labels and properties would be lost.
            if existing is None or not (existing.labels or existing.properties):
                nodes[value.id] = value
        elif isinstance(value, RelationshipRecord):
            relationships.setdefault(value.id, value)
            nodes.setdefault(value.start, NodeRecord(id=value.start))
            nodes.setdefault(value.end, NodeRecord(id=value.end))
        elif isinstance(value, PathRecord):
            for node in value.nodes:
                visit(node)
            for relationship in value.relationships:
                visit(relationship)
        elif isinstance(value, Mapping):
            for item in value.values():
                visit(item)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                visit(item)

    for record in records or ():
        if isinstance(record, Mapping):
            for item in record.values():
                visit(item)
        elif isinstance(record, (list, tuple)):
            for item in record:
                visit(item)
        else:
            visit(record)

    node_rows = [
        node.as_row() for node in nodes.values() if node.labels or node.properties
    ]  # endpoint stubs with no labels add nothing to the canvas
    known = {row["id"] for row in node_rows}
    node_rows = [row for row in node_rows if row["id"] in known]
    rel_rows = [
        relationship.as_row()
        for relationship in relationships.values()
        if relationship.start in known and relationship.end in known
    ]
    return node_rows, rel_rows

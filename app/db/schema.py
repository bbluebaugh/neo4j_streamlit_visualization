"""Schema discovery, capability-gated so one unsupported command never empties the tab.

Neo4j 4.3, 4.5, 5.x, 5.20+ and Aura do not agree on the schema vocabulary.  Every probe
below therefore lists statements from *newest* to *oldest*, takes the first that runs,
and records a one-line reason in ``SchemaSnapshot.failures`` when all of them fail.  The
Schema tab renders the successes and the failures side by side; a partial snapshot is the
normal state of a heterogeneous fleet, not an error.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.db.driver import describe_error

__all__ = [
    "ConstraintInfo",
    "DatabaseInfo",
    "IndexInfo",
    "LabelInfo",
    "PropertyInfo",
    "RelationshipTypeInfo",
    "SchemaSnapshot",
    "read_schema",
]

#: Upper bound on per-(label, property) metadata calls used to fill in property types.
_TYPE_PROBE_BUDGET = 40
_TYPE_PROBE_LABELS = 8


@dataclass
class LabelInfo:
    label: str
    count: int = 0


@dataclass
class RelationshipTypeInfo:
    type: str
    count: int = 0


@dataclass
class PropertyInfo:
    name: str
    count: int = 0
    types: tuple[str, ...] = ()


@dataclass
class IndexInfo:
    name: str
    labels: tuple[str, ...] = ()
    properties: tuple[str, ...] = ()
    type: str = ""
    unique: bool = False
    state: str = ""


@dataclass
class ConstraintInfo:
    name: str
    labels: tuple[str, ...] = ()
    properties: tuple[str, ...] = ()
    type: str = ""
    schema: str = ""


@dataclass
class DatabaseInfo:
    name: str
    addresses: tuple[str, ...] = ()
    default: bool = False
    current: bool = False
    home: bool = False


@dataclass
class SchemaSnapshot:
    """Everything the Schema tab shows.  Each section may be empty; ``failures`` says why."""

    labels: list[LabelInfo] = field(default_factory=list)
    relationship_types: list[RelationshipTypeInfo] = field(default_factory=list)
    properties: list[PropertyInfo] = field(default_factory=list)
    indexes: list[IndexInfo] = field(default_factory=list)
    constraints: list[ConstraintInfo] = field(default_factory=list)
    databases: list[DatabaseInfo] = field(default_factory=list)
    node_count: int | None = None
    relationship_count: int | None = None
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not (
            self.labels
            or self.relationship_types
            or self.properties
            or self.indexes
            or self.constraints
            or self.databases
        )

    @property
    def label_names(self) -> list[str]:
        return [item.label for item in self.labels]

    @property
    def type_names(self) -> list[str]:
        return [item.type for item in self.relationship_types]

    @property
    def property_names(self) -> list[str]:
        return [item.name for item in self.properties]

    @property
    def counts_note(self) -> str:
        if self.node_count is None and self.relationship_count is None:
            return ""
        return f"{self.node_count} nodes · {self.relationship_count} relationships"

    def label_count_for(self, label: str) -> int | None:
        for item in self.labels:
            if item.label == label:
                return item.count
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "labels": [item.label for item in self.labels],
            "relationship_types": [item.type for item in self.relationship_types],
            "properties": [item.name for item in self.properties],
            "indexes": len(self.indexes),
            "constraints": len(self.constraints),
            "databases": [item.name for item in self.databases],
            "node_count": self.node_count,
            "relationship_count": self.relationship_count,
            "failures": dict(self.failures),
        }


# ---------------------------------------------------------------------------------------
# statement helpers
# ---------------------------------------------------------------------------------------


class _ProbeFailure(RuntimeError):
    """Raised when every candidate statement of a probe failed."""


def _rows(
    session: Any, statement: str, parameters: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    result = session.run(statement, parameters or {})
    return [dict(record) for record in result]


def _first_ok(
    session: Any, statements: Iterable[str], *, parameters: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Run statements in order; return the rows of the first one that succeeds."""
    errors: list[str] = []
    for statement in statements:
        try:
            return _rows(session, statement, parameters)
        except Exception as exc:  # noqa: BLE001 - capability probing is the whole point
            errors.append(describe_error(exc))
    raise _ProbeFailure(errors[-1] if errors else "no statement attempted")


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(str(item) for item in value)
    if isinstance(value, str):
        return (value,) if value else ()
    return (str(value),)


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "unique", "u"}
    return bool(value)


# ---------------------------------------------------------------------------------------
# probes
# ---------------------------------------------------------------------------------------


def _probe_labels(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        (
            "CALL db.labels() YIELD label RETURN label AS name",
            "SHOW LABELS YIELD label RETURN label AS name",
            "MATCH (n) UNWIND labels(n) AS label RETURN DISTINCT label AS name",
        ),
    )
    snapshot.labels = [
        LabelInfo(label=str(row.get("name") or "")) for row in rows if row.get("name")
    ]


def _probe_label_counts(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        (
            "MATCH (n) UNWIND labels(n) AS label RETURN label AS name, count(*) AS count ORDER BY count DESC",
        ),
    )
    counts = {str(row.get("name") or ""): _as_int(row.get("count")) for row in rows}
    known = {item.label for item in snapshot.labels}
    for item in snapshot.labels:
        item.count = counts.get(item.label, 0)
    missing = [
        LabelInfo(label=name, count=count)
        for name, count in counts.items()
        if name and name not in known
    ]
    snapshot.labels = snapshot.labels + missing


def _probe_relationship_types(session: Any, snapshot: SchemaSnapshot) -> None:
    names = _first_ok(
        session,
        (
            "CALL db.relationshipTypes() YIELD relationshipType RETURN relationshipType AS name",
            "SHOW RELATIONSHIP TYPES YIELD type RETURN type AS name",
            "MATCH ()-[r]->() RETURN DISTINCT type(r) AS name",
        ),
    )
    snapshot.relationship_types = [
        RelationshipTypeInfo(type=str(row.get("name") or "")) for row in names if row.get("name")
    ]


def _probe_relationship_counts(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        ("MATCH ()-[r]->() RETURN type(r) AS name, count(r) AS count ORDER BY count DESC",),
    )
    counts = {str(row.get("name") or ""): _as_int(row.get("count")) for row in rows}
    known = {item.type for item in snapshot.relationship_types}
    for item in snapshot.relationship_types:
        item.count = counts.get(item.type, 0)
    snapshot.relationship_types = snapshot.relationship_types + [
        RelationshipTypeInfo(type=name, count=count)
        for name, count in counts.items()
        if name and name not in known
    ]


def _probe_properties(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        (
            "MATCH (n) UNWIND keys(n) AS name RETURN name AS name, count(*) AS count "
            "ORDER BY count DESC",
            "CALL db.propertyKeys() YIELD propertyKey RETURN propertyKey AS name, 0 AS count",
        ),
    )
    snapshot.properties = [
        PropertyInfo(name=str(row.get("name") or ""), count=_as_int(row.get("count")))
        for row in rows
        if row.get("name")
    ]


def _probe_property_types(session: Any, snapshot: SchemaSnapshot) -> None:
    """Fill ``PropertyInfo.types`` from ``db.schema.propertyType`` within a small budget."""
    if not snapshot.labels or not snapshot.properties:
        raise _ProbeFailure("no labels or properties to type")
    budget = _TYPE_PROBE_BUDGET
    seen: dict[str, set[str]] = {item.name: set(item.types) for item in snapshot.properties}
    for label in [item.label for item in snapshot.labels[:_TYPE_PROBE_LABELS]]:
        for item in snapshot.properties[:20]:
            if budget <= 0:
                break
            budget -= 1
            statement = (
                f"CALL db.schema.propertyType('{label}', '{item.name}') "
                "YIELD propertyType, optionalTypes RETURN propertyType, optionalTypes"
            )
            try:
                rows = _rows(session, statement)
            except Exception:  # noqa: BLE001 - per-pair metadata is best effort
                continue
            for row in rows:
                for value in (row.get("propertyType"), *(row.get("optionalTypes") or ())):
                    text = str(value or "").strip()
                    if text:
                        seen.setdefault(item.name, set()).add(text)
    for item in snapshot.properties:
        item.types = tuple(sorted(seen.get(item.name, ())))
    if budget == _TYPE_PROBE_BUDGET:
        raise _ProbeFailure("db.schema.propertyType is unavailable on this server")


def _probe_indexes(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        (
            "SHOW INDEXES YIELD name, labels, properties, type, unique, state, owningConstraint "
            "RETURN name, labels, properties, type, unique, state, owningConstraint",
            "CALL db.indexes() YIELD name, labels, properties, type, state, uniqueness "
            "RETURN name, labels, properties, type, state, uniqueness",
        ),
    )
    snapshot.indexes = [
        IndexInfo(
            name=str(row.get("name") or ""),
            labels=_as_tuple(row.get("labels")),
            properties=_as_tuple(row.get("properties")),
            type=str(row.get("type") or ""),
            unique=_as_bool(row.get("unique", row.get("uniqueness"))),
            state=str(row.get("state") or ""),
        )
        for row in rows
    ]


def _probe_constraints(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        (
            "SHOW CONSTRAINTS YIELD name, labels, properties, type, schema RETURN name, labels, "
            "properties, type, schema",
            "CALL db.constraints() YIELD name, description, schema RETURN name, description, schema",
        ),
    )
    snapshot.constraints = [
        ConstraintInfo(
            name=str(row.get("name") or ""),
            labels=_as_tuple(row.get("labels")),
            properties=_as_tuple(row.get("properties")),
            type=str(row.get("type") or row.get("description") or ""),
            schema=str(row.get("schema") or ""),
        )
        for row in rows
    ]


def _probe_databases(session: Any, snapshot: SchemaSnapshot) -> None:
    rows = _first_ok(
        session,
        (
            "SHOW DATABASES YIELD name, addresses, default, current, home RETURN name, addresses, "
            "default, current, home",
            "SHOW DATABASES YIELD name, default, current, home RETURN name, default, current, home",
            "CALL dbms.databases.info() YIELD database, addresses, default, current, home "
            "RETURN database AS name, addresses, default, current, home",
        ),
    )
    snapshot.databases = [
        DatabaseInfo(
            name=str(row.get("name") or ""),
            addresses=_as_tuple(row.get("addresses")),
            default=_as_bool(row.get("default")),
            current=_as_bool(row.get("current")),
            home=_as_bool(row.get("home")),
        )
        for row in rows
        if row.get("name")
    ]


def _probe_counts(session: Any, snapshot: SchemaSnapshot) -> None:
    """Node/relationship totals: store metadata first, exact counts as the fallback.

    ``db.stats()`` changed shape between 4.x (``num_nodes``) and 5.x (``labelCounts``),
    so both spellings are tried before falling back to ``count(n)``, which is exact but
    scans.
    """
    attempts = (
        (
            "CALL db.stats() YIELD labelCounts, relationshipTypeCounts "
            "RETURN labelCounts, relationshipTypeCounts",
            ("labelCounts", "relationshipTypeCounts"),
        ),
        (
            "CALL db.stats() YIELD num_nodes, num_relationships RETURN num_nodes, num_relationships",
            ("num_nodes", "num_relationships"),
        ),
    )
    for statement, keys in attempts:
        try:
            rows = _rows(session, statement)
        except Exception:  # noqa: BLE001 - try the next spelling
            continue
        row = rows[0] if rows else {}
        snapshot.node_count = _total(row.get(keys[0]))
        snapshot.relationship_count = _total(row.get(keys[1]))
        if snapshot.node_count is not None or snapshot.relationship_count is not None:
            return
    rows = _first_ok(session, ("MATCH (n) RETURN count(n) AS count",))
    snapshot.node_count = _as_int(rows[0].get("count")) if rows else 0
    rows = _first_ok(session, ("MATCH ()-[r]->() RETURN count(r) AS count",))
    snapshot.relationship_count = _as_int(rows[0].get("count")) if rows else 0


def _total(value: Any) -> int | None:
    """A total from store metadata: a scalar, or a map of counts to sum."""
    if isinstance(value, Mapping):
        return sum(_as_int(item) for item in value.values())
    if value is None:
        return None
    return _as_int(value)


_PROBES: tuple[tuple[str, Any], ...] = (
    ("labels", _probe_labels),
    ("label_counts", _probe_label_counts),
    ("relationship_types", _probe_relationship_types),
    ("relationship_counts", _probe_relationship_counts),
    ("properties", _probe_properties),
    ("property_types", _probe_property_types),
    ("indexes", _probe_indexes),
    ("constraints", _probe_constraints),
    ("databases", _probe_databases),
    ("counts", _probe_counts),
)


def read_schema(driver: Any, settings: Settings) -> SchemaSnapshot:
    """Read a schema snapshot from ``driver`` using ``settings`` (never raises).

    A probe that fails - unsupported command, forbidden on Aura, a permission the user
    lacks - records its reason and the rest of the snapshot keeps filling in.
    """
    snapshot = SchemaSnapshot()
    kwargs = settings.session_kwargs()
    kwargs["default_access_mode"] = "READ"
    try:
        with driver.session(**kwargs) as session:
            for name, probe in _PROBES:
                try:
                    probe(session, snapshot)
                except Exception as exc:  # noqa: BLE001 - partial snapshot is the contract
                    snapshot.failures[name] = describe_error(exc)
    except Exception as exc:  # noqa: BLE001 - no session at all
        snapshot.failures["session"] = describe_error(exc)
    snapshot.labels.sort(key=lambda item: (-item.count, item.label))
    snapshot.relationship_types.sort(key=lambda item: (-item.count, item.type))
    snapshot.properties.sort(key=lambda item: (-item.count, item.name))
    return snapshot

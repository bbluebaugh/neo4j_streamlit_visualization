"""Chart data shaping: rows in, plottable rows out - no plotting library in here.

The app already has the data: the Cypher tab's ``QueryResult`` and the Graph tab's
``GraphData``.  This module turns either into *tidy long-form rows* plus a small
:class:`ChartSpec` describing how to draw them, and leaves the drawing to
:mod:`app.ui.charts_tab` (Altair) and the colours to :mod:`app.core.theme`.

Keeping the shaping pure Python buys three things: it runs in the offline test suite,
it is deterministic (the same rows always produce the same chart), and the caps live
here, where they can be tested - the same rule as the canvas: **never drop data
silently**, every omission is a note the tab prints.

Row keys starting with ``_`` are the app's own (``_label``, ``_type``, ``_degree``,
…), so a user property called ``label`` never collides with one.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from app.core import theme

__all__ = [
    "AGGREGATES",
    "KINDS",
    "MAX_CHART_ROWS",
    "MAX_GROUPS",
    "ChartSpec",
    "Field",
    "bar_chart",
    "edge_rows_from_graph",
    "fields_of",
    "heat_matrix",
    "histogram",
    "kind_label",
    "node_rows_from_graph",
    "numeric_fields",
    "numeric_summary",
    "rows_from_graph",
    "rows_from_result",
    "scatter_chart",
    "text_fields",
    "top_categories",
    "trend_chart",
]

#: Chart kinds the Charts tab offers, in the order the picker shows them.
KINDS: tuple[str, ...] = ("bar", "scatter", "heat", "line", "hist")

#: Aggregations for a bar chart's value (``count`` needs no value field).
AGGREGATES: tuple[str, ...] = ("count", "sum", "avg", "min", "max", "median")

_KIND_LABELS = {
    "bar": "Bar",
    "scatter": "Scatter",
    "heat": "Heat map",
    "line": "Trend",
    "hist": "Distribution",
}

#: Hard ceiling on rows a single chart reads; the row caps in ``Settings`` are smaller.
MAX_CHART_ROWS = 5000

#: Ceiling on groups/bins, which is what actually makes a chart readable.
MAX_GROUPS = 200

MAX_FIELD_NAME = 80
MAX_CELL_CHARS = 120
X_KEY = "category"
Y_KEY = "value"
SERIES_KEY = "series"


def kind_label(kind: str) -> str:
    """Display name for a chart kind."""
    return _KIND_LABELS.get(str(kind), str(kind))


# ---------------------------------------------------------------------------------------
# values
# ---------------------------------------------------------------------------------------


#: ``"42"``, ``"-3.5"``, ``"1.9e3"``: a number written as text, which is how a CSV import
#: lands in Neo4j and how the driver spells a ``Decimal``.
_NUMBER_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")

#: ``"1970-01-01"`` plus the ISO spellings the driver returns for ``Date``/``DateTime``.
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _is_real(value: Any) -> bool:
    """True for a Python number: ``bool`` is an ``int`` in Python and is not a measurement."""
    return (
        isinstance(value, (int, float, Decimal))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _as_number(value: Any) -> float | None:
    """The number a value measures, or ``None`` when it measures none.

    Cypher returns ``int``/``float``, but a CSV import writes numbers as **strings**, some
    aggregations come back as ``Decimal``, and a ``Date``/``DateTime`` property arrives as a
    driver object (an ISO string once it has passed through :func:`_scalar`).  All of these
    measure things: a bar of ``sum(m.year)`` over ``"1990"`` is a real chart, and a date is
    measured by its year.  Reading a value as a number never rewrites it - grouping, axis
    labels and tooltips keep the original text.
    """
    if value is None or isinstance(value, bool):
        return None
    if _is_real(value):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if _NUMBER_RE.match(text):
            try:
                number = float(text)
            except (OverflowError, ValueError):
                return None
            return number if math.isfinite(number) else None
        if _DATE_RE.match(text):
            try:
                return float(date.fromisoformat(text[:10]).year)
            except ValueError:
                return None
        return None
    return _date_year(value)


def _date_year(value: Any) -> float | None:
    """The year a date object measures (a driver ``Date``/``DateTime`` carries ``.year``)."""
    year = getattr(value, "year", None)
    if isinstance(year, int) and not isinstance(year, bool):
        return float(year)
    return None


def _is_number(value: Any) -> bool:
    """True for anything that measures a number - see :func:`_as_number`."""
    return _as_number(value) is not None


def _is_date_value(value: Any) -> bool:
    """True for a date/datetime - an ISO string, a Python date, or a driver ``Date``."""
    if isinstance(value, str):
        return bool(_DATE_RE.match(value.strip()))
    return _date_year(value) is not None


def _number(value: Any) -> float:
    number = _as_number(value)
    if number is None:
        return 0.0
    if number == int(number) and abs(number) < 1e15:
        return int(number)
    return round(number, 6)


def _text(value: Any, limit: int = MAX_CELL_CHARS) -> str:
    return theme.truncate(value, limit)


def _scalar(value: Any) -> Any:
    """A JSON-safe scalar for a chart cell, or ``None`` when the value is not plottable."""
    if value is None or isinstance(value, bool):
        return value
    if _is_real(value):
        return _number(value)
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, Mapping):
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        return None
    return _text(value)


def _is_node_row(value: Mapping[str, Any]) -> bool:
    return "labels" in value and "id" in value


def _is_edge_row(value: Mapping[str, Any]) -> bool:
    return "type" in value and ("start" in value or "from" in value)


# ---------------------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Field:
    """One column of a row set, with the kind a chart can plot it as."""

    name: str
    label: str
    kind: str  # "number" | "text" | "boolean"
    filled: int = 0
    distinct: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "filled": self.filled,
            "distinct": self.distinct,
        }


@dataclasses.dataclass(frozen=True)
class ChartSpec:
    """A chart ready to draw: tidy rows, the encoding to use, and the fine print."""

    kind: str = "bar"
    title: str = ""
    rows: tuple[Mapping[str, Any], ...] = ()
    x: str = X_KEY
    y: str = Y_KEY
    color: str = ""
    notes: tuple[str, ...] = ()
    series: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.rows

    @property
    def kind_label(self) -> str:
        return kind_label(self.kind)

    def row_dicts(self) -> list[dict[str, Any]]:
        """Plain dicts (what a DataFrame, a CSV writer and Altair all want)."""
        return [dict(row) for row in self.rows]

    def columns(self) -> tuple[str, ...]:
        """Column order, encoding keys first, then the rest in first-seen order."""
        seen: list[str] = []
        for key in (self.x, self.y, self.color):
            if key and key not in seen:
                seen.append(key)
        for row in self.rows:
            for key in row:
                if key not in seen:
                    seen.append(str(key))
        return tuple(seen)

    def to_csv_rows(self) -> list[dict[str, Any]]:
        rows = self.row_dicts()
        order = self.columns()
        return [{key: row.get(key) for key in order} for row in rows]

    def note_text(self) -> str:
        return " · ".join(self.notes)


def _spec(
    kind: str,
    title: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    x: str = X_KEY,
    y: str = Y_KEY,
    color: str = "",
    notes: Iterable[str] = (),
    series: Iterable[str] = (),
) -> ChartSpec:
    return ChartSpec(
        kind=kind,
        title=title,
        rows=tuple(rows),
        x=x,
        y=y,
        color=color,
        notes=tuple(str(note) for note in notes),
        series=tuple(str(item) for item in series),
    )


# ---------------------------------------------------------------------------------------
# rows in
# ---------------------------------------------------------------------------------------


def rows_from_result(result: Any, cap: int | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Flatten a :class:`app.db.results.QueryResult` (or its dicts) into chart rows.

    ``RETURN n`` gives a column whose value is a whole node: that is not plottable, so
    each node/relationship column is exploded into ``_label`` / ``_type`` plus
    ``column.property`` keys for its scalar properties.  Lists, paths and maps stay out
    (with one note saying so) - a chart of them would be a lie.
    """
    rows, notes = _rows_from_dicts(_dicts_of(result), cap)
    return rows, notes


def _dicts_of(result: Any) -> list[dict[str, Any]]:
    if result is None:
        return []
    if isinstance(result, Mapping):  # already dicts
        return [dict(result)]
    if isinstance(result, Sequence) and not isinstance(result, str):
        items = list(result)
        if items and all(isinstance(item, Mapping) for item in items):
            return [dict(item) for item in items]
        return []
    to_dicts = getattr(result, "to_dicts", None)
    if callable(to_dicts):
        rows = to_dicts()
        return [dict(row) for row in rows if isinstance(row, Mapping)]
    return []


def _rows_from_dicts(
    dicts: Sequence[Mapping[str, Any]], cap: int | None
) -> tuple[list[dict[str, Any]], list[str]]:
    notes: list[str] = []
    total = len(dicts)
    limit = int(cap) if cap and int(cap) > 0 else MAX_CHART_ROWS
    limit = max(1, min(limit, MAX_CHART_ROWS))
    if total > limit:
        notes.append(f"Chart cap {limit}: using the first {limit} of {total} rows.")
    rows: list[dict[str, Any]] = []
    skipped = 0
    for source in dicts[:limit]:
        row: dict[str, Any] = {}
        for key, value in source.items():
            name = str(key)[:MAX_FIELD_NAME]
            scalar = _scalar(value)
            if scalar is not None:
                row[name] = scalar
                continue
            if value is None:
                row[name] = None
                continue
            if isinstance(value, Mapping):
                exploded = _explode(name, value)
                if exploded:
                    row.update(exploded)
                else:
                    skipped += 1
                continue
            skipped += 1
        if row:
            rows.append(row)
    if skipped:
        notes.append(f"{skipped} value(s) were lists, paths or nested maps and cannot be charted.")
    return rows, notes


def _explode(prefix: str, value: Mapping[str, Any]) -> dict[str, Any]:
    """Explode one node/relationship column into scalar keys."""
    out: dict[str, Any] = {}
    if _is_node_row(value):
        labels = value.get("labels")
        primary = ""
        if isinstance(labels, (list, tuple)) and labels:
            primary = str(labels[0])
        out[f"{prefix}._label"] = primary or "(unlabelled)"
        out[f"{prefix}._id"] = _text(value.get("id", ""))
        properties = value.get("properties")
        if isinstance(properties, Mapping):
            for prop, prop_value in properties.items():
                scalar = _scalar(prop_value)
                if scalar is not None:
                    out[f"{prefix}.{_prop_name(prop)}"] = scalar
        return out
    if _is_edge_row(value):
        out[f"{prefix}._type"] = str(value.get("type") or "REL")
        out[f"{prefix}._from"] = _text(value.get("start", value.get("from", "")))
        out[f"{prefix}._to"] = _text(value.get("end", value.get("to", "")))
        properties = value.get("properties")
        if isinstance(properties, Mapping):
            for prop, prop_value in properties.items():
                scalar = _scalar(prop_value)
                if scalar is not None:
                    out[f"{prefix}.{_prop_name(prop)}"] = scalar
        return out
    return {}


def _prop_name(prop: Any) -> str:
    name = str(prop)[:MAX_FIELD_NAME]
    return name if name else "property"


def node_rows_from_graph(graph: Any, cap: int | None = None) -> list[dict[str, Any]]:
    """One row per node: ``_label``, ``_title``, ``_degree`` and its scalar properties."""
    if graph is None:
        return []
    nodes = list(getattr(graph, "nodes", []) or [])[:MAX_CHART_ROWS]
    limit = int(cap) if cap and int(cap) > 0 else MAX_CHART_ROWS
    limit = max(1, min(limit, MAX_CHART_ROWS))
    rows: list[dict[str, Any]] = []
    degree = getattr(graph, "degree", None)
    for node in nodes[:limit]:
        labels = list(getattr(node, "labels", []) or [])
        row: dict[str, Any] = {
            "_id": _text(getattr(node, "id", "")),
            "_label": str(labels[0]) if labels else "(unlabelled)",
            "_labels": _text(" · ".join(labels), 80) if labels else "(unlabelled)",
            "_title": _text(getattr(node, "title", "")),
            "_degree": int(degree(node.id)) if callable(degree) else 0,
        }
        properties = getattr(node, "properties", None)
        if isinstance(properties, Mapping):
            for prop, value in properties.items():
                scalar = _scalar(value)
                if scalar is not None:
                    row[_prop_name(prop)] = scalar
        rows.append(row)
    return rows


def edge_rows_from_graph(graph: Any, cap: int | None = None) -> list[dict[str, Any]]:
    """One row per relationship: ``_type``, the endpoint labels, and its scalar properties."""
    if graph is None:
        return []
    edges = list(getattr(graph, "edges", []) or [])
    limit = int(cap) if cap and int(cap) > 0 else MAX_CHART_ROWS
    limit = max(1, min(limit, MAX_CHART_ROWS))
    rows: list[dict[str, Any]] = []
    for edge in edges[:limit]:
        row: dict[str, Any] = {
            "_type": str(getattr(edge, "type", "") or "REL"),
            "_from": _text(getattr(edge, "start", "")),
            "_to": _text(getattr(edge, "end", "")),
        }
        properties = getattr(edge, "properties", None)
        if isinstance(properties, Mapping):
            for prop, value in properties.items():
                scalar = _scalar(value)
                if scalar is not None:
                    row[_prop_name(prop)] = scalar
        rows.append(row)
    return rows


def rows_from_graph(
    graph: Any,
    *,
    include: str = "nodes",
    cap: int | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Chart rows for the canvas: one row per **node** or one row per **relationship**.

    Nodes and relationships are deliberately separate row sets: a node row joined to a
    relationship row would multiply every node by its degree, and a bar chart of that
    would silently count the same node twice.  The tab asks which one to chart.
    """
    notes: list[str] = []
    mode = str(include or "nodes").lower()
    if mode not in ("nodes", "edges"):
        mode = "nodes"
    if mode == "nodes":
        rows = node_rows_from_graph(graph, cap)
        total = getattr(graph, "node_count", len(rows))
    else:
        rows = edge_rows_from_graph(graph, cap)
        total = getattr(graph, "edge_count", len(rows))
    if isinstance(total, int) and total > len(rows):
        notes.append(f"Chart cap {len(rows)}: showing {len(rows)} of {total} records.")
    return rows, notes


# ---------------------------------------------------------------------------------------
# fields
# ---------------------------------------------------------------------------------------


def fields_of(rows: Sequence[Mapping[str, Any]]) -> list[Field]:
    """Column kinds for a row set: number, text, or boolean, with fill and distinct counts."""
    names: list[str] = []
    for row in rows:
        for key in row:
            if key not in names:
                names.append(str(key))
    fields: list[Field] = []
    for name in names[:500]:
        values = [row.get(name) for row in rows]
        filled = [value for value in values if value is not None]
        numbers = sum(1 for value in filled if _is_number(value))
        booleans = sum(1 for value in filled if isinstance(value, bool))
        distinct = len({str(value) for value in filled})
        if not filled:
            kind = "text"
        elif booleans == len(filled):
            kind = "boolean"
        elif numbers >= max(1, int(len(filled) * 0.6)):
            kind = "number"
        else:
            kind = "text"
        fields.append(
            Field(
                name=name, label=_label_for(name), kind=kind, filled=len(filled), distinct=distinct
            )
        )
    return fields


def _label_for(name: str) -> str:
    """A readable picker label for a field name."""
    if name.startswith("_"):
        return _PSEUDO_LABELS.get(name, name.lstrip("_"))
    prefix, _, tail = name.partition(".")
    if tail.startswith("_") and tail in _PSEUDO_LABELS:
        return f"{prefix} · {_PSEUDO_LABELS[tail]}"
    return name


_PSEUDO_LABELS = {
    "_label": "label",
    "_labels": "all labels",
    "_type": "relationship type",
    "_degree": "degree",
    "_title": "title",
    "_id": "element id",
    "_from": "start node",
    "_to": "end node",
}


def numeric_fields(rows: Sequence[Mapping[str, Any]]) -> list[Field]:
    return [field for field in fields_of(rows) if field.kind == "number"]


def text_fields(rows: Sequence[Mapping[str, Any]]) -> list[Field]:
    return [field for field in fields_of(rows) if field.kind in ("text", "boolean")]


def _field_name(fields: Iterable[Field], wanted: str) -> str:
    """Resolve a picker value to a field name (tolerant of a label being passed)."""
    names = [field.name for field in fields]
    if wanted in names:
        return wanted
    for field in fields:
        if field.label == wanted:
            return field.name
    return wanted if wanted in names else (names[0] if names else "")


# ---------------------------------------------------------------------------------------
# aggregations
# ---------------------------------------------------------------------------------------


def _aggregate(values: Sequence[Any], how: str) -> float | None:
    numbers = [number for number in (_as_number(value) for value in values) if number is not None]
    if how == "count":
        return float(len(values))
    if not numbers:
        return None
    if how == "sum":
        return _number(sum(numbers))
    if how == "avg":
        return _number(sum(numbers) / len(numbers))
    if how == "min":
        return _number(min(numbers))
    if how == "max":
        return _number(max(numbers))
    if how == "median":
        ordered = sorted(numbers)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return _number(ordered[middle])
        return _number((ordered[middle - 1] + ordered[middle]) / 2)
    return _number(sum(numbers))


def top_categories(
    rows: Sequence[Mapping[str, Any]], field: str, limit: int = 10
) -> list[tuple[str, int]]:
    """``[(value, count)]`` for the most common values of a field (ties by value)."""
    counter: Counter[str] = Counter()
    for row in rows:
        value = row.get(field)
        counter["(blank)" if value is None else str(value)] += 1
    ranked = sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    cap = max(1, min(int(limit), MAX_GROUPS))
    return ranked[:cap]


def bar_chart(
    rows: Sequence[Mapping[str, Any]],
    field: str,
    *,
    aggregate: str = "count",
    value_field: str = "",
    limit: int = 20,
    title: str = "",
) -> ChartSpec:
    """Counts (or an aggregate of ``value_field``) per distinct value of ``field``."""
    notes: list[str] = []
    how = str(aggregate or "count").lower()
    if how not in AGGREGATES:
        how = "count"
    groups: dict[str, list[Any]] = {}
    for row in rows:
        value = row.get(field)
        key = "(blank)" if value is None else str(value)
        groups.setdefault(key, []).append(row.get(value_field) if value_field else 1)
    if not groups:
        return _spec("bar", title or f"{field} · count", [], notes=[_no_data(field)])
    pairs: list[tuple[str, float]] = []
    missing = 0
    for key, values in groups.items():
        result = _aggregate(values, how)
        if result is None:
            missing += 1
            continue
        pairs.append((key, float(result)))
    if missing:
        notes.append(
            f"{missing} group(s) had no numbers for {value_field or field} and are not shown."
        )
    if not pairs:
        notes.insert(0, _measure_note(rows, value_field or field))
    if how != "count":
        unit = _unit_note(rows, value_field)
        if unit:
            notes.insert(0, unit)
    pairs.sort(key=lambda item: (-item[1], str(item[0])))
    cap = max(1, min(int(limit), MAX_GROUPS))
    if len(pairs) > cap:
        notes.append(f"Top {cap} of {len(pairs)} groups (raise the limit or filter the query).")
    shown = pairs[:cap]
    out = [{X_KEY: key, Y_KEY: value, SERIES_KEY: field} for key, value in shown]
    notes.append(f"{len(pairs)} group(s), {how}.")
    return _spec(
        "bar",
        title or f"{field} · {how}",
        out,
        color=SERIES_KEY,
        notes=notes,
        series=(field,),
    )


def histogram(
    rows: Sequence[Mapping[str, Any]],
    field: str,
    *,
    bins: int = 10,
    title: str = "",
) -> ChartSpec:
    """Counts of a numeric field in equal-width bins."""
    numbers = [
        number for number in (_as_number(row.get(field)) for row in rows) if number is not None
    ]
    if not numbers:
        return _spec(
            "hist", title or f"{field} · distribution", [], notes=[_measure_note(rows, field)]
        )
    count = max(1, min(int(bins), MAX_GROUPS))
    low, high = min(numbers), max(numbers)
    edges, labels = _bin_edges(low, high, count)
    counts = [0] * len(labels)
    for value in numbers:
        index = _bin_index(value, edges)
        counts[index] += 1
    out = [
        {X_KEY: label, Y_KEY: float(count), SERIES_KEY: field}
        for label, count in zip(labels, counts, strict=True)
    ]
    notes = [f"{len(numbers)} values from {_fmt(low)} to {_fmt(high)}, {len(labels)} bins."]
    unit = _unit_note(rows, field)
    if unit:
        notes.insert(0, unit)
    if len(numbers) < len(rows):
        notes.append(f"{len(rows) - len(numbers)} row(s) had no number in {field}.")
    return _spec(
        "hist",
        title or f"{field} · distribution",
        out,
        color=SERIES_KEY,
        notes=notes,
        series=(field,),
    )


def _fmt(value: float) -> str:
    """Compact number for a bin label: years and integers stay uncluttered (no 1,970)."""
    number = float(value)
    if number == int(number) and abs(number) < 1e15:
        return str(int(number))
    magnitude = abs(number)
    if magnitude >= 1000:
        return f"{number:.0f}"
    if magnitude >= 10:
        return f"{number:.1f}".rstrip("0").rstrip(".")
    return f"{number:.3f}".rstrip("0").rstrip(".")


def _bin_edges(low: float, high: float, bins: int) -> tuple[list[float], list[str]]:
    if high == low:
        return [low, high + 1], [_fmt(low)]
    width = (high - low) / bins
    edges = [low + width * step for step in range(bins + 1)]
    edges[-1] = high
    labels = [f"{_fmt(edges[index])} to {_fmt(edges[index + 1])}" for index in range(bins)]
    return edges, labels


def _bin_index(value: float, edges: Sequence[float]) -> int:
    bins = len(edges) - 1
    if bins <= 1:
        return 0
    low, high = edges[0], edges[-1]
    if value <= low:
        return 0
    if value >= high:
        return bins - 1
    width = (high - low) / bins
    return max(0, min(bins - 1, int((value - low) / width)))


def scatter_chart(
    rows: Sequence[Mapping[str, Any]],
    x_field: str,
    y_field: str,
    *,
    color_field: str = "",
    limit: int = 1000,
    title: str = "",
) -> ChartSpec:
    """Numeric x against numeric y, coloured by a categorical field."""
    notes: list[str] = []
    cap = max(1, min(int(limit), MAX_CHART_ROWS))
    out: list[dict[str, Any]] = []
    skipped = 0
    for row in rows:
        x_value, y_value = row.get(x_field), row.get(y_field)
        if not _is_number(x_value) or not _is_number(y_value):
            skipped += 1
            continue
        point: dict[str, Any] = {"x": _number(x_value), "y": _number(y_value)}
        if color_field:
            value = row.get(color_field)
            point[SERIES_KEY] = "(blank)" if value is None else str(value)
        out.append(point)
        if len(out) >= cap:
            break
    if skipped:
        notes.append(
            f"{skipped} row(s) missing a number in {x_field} or {y_field} are not plotted."
        )
    if not out and rows:
        for axis in (x_field, y_field):
            if not any(_is_number(row.get(axis)) for row in rows):
                notes.insert(0, _measure_note(rows, axis))
    if len(rows) > len(out) + skipped:
        notes.append(f"Point cap {cap}: showing {len(out)} of {len(rows)} rows.")
    series: tuple[str, ...] = ()
    if color_field:
        values = [row.get(SERIES_KEY) for row in out]
        series = tuple(sorted({str(value) for value in values}))
        if len(series) > MAX_GROUPS:
            notes.append(f"{len(series)} colour groups is too many; the scale cycles the palette.")
    return _spec(
        "scatter",
        title or f"{y_field} by {x_field}",
        out,
        x="x",
        y="y",
        color=SERIES_KEY if color_field else "",
        notes=notes,
        series=series,
    )


def trend_chart(
    rows: Sequence[Mapping[str, Any]],
    x_field: str,
    *,
    value_field: str = "",
    aggregate: str = "count",
    bins: int = 20,
    series_field: str = "",
    limit: int = MAX_GROUPS,
    title: str = "",
) -> ChartSpec:
    """One line per series value, y aggregated over x (numeric x is binned)."""
    notes: list[str] = []
    how = str(aggregate or "count").lower()
    if how not in AGGREGATES:
        how = "count"
    numbers = [
        number for number in (_as_number(row.get(x_field)) for row in rows) if number is not None
    ]
    numeric_x = len(numbers) >= max(1, int(len(rows) * 0.6))
    groups: dict[tuple[str, str], list[Any]] = {}
    if numeric_x:
        low, high = min(numbers), max(numbers)
        count = max(1, min(int(bins), MAX_GROUPS))
        edges, labels = _bin_edges(low, high, count)
        for row in rows:
            number = _as_number(row.get(x_field))
            if number is None:
                continue
            bucket = labels[_bin_index(number, edges)]
            series = str(row.get(series_field)) if series_field else x_field
            groups.setdefault((series, bucket), []).append(
                row.get(value_field) if value_field else 1
            )
        ordered_buckets = labels
    else:
        for row in rows:
            value = row.get(x_field)
            bucket = "(blank)" if value is None else str(value)
            series = str(row.get(series_field)) if series_field else x_field
            groups.setdefault((series, bucket), []).append(
                row.get(value_field) if value_field else 1
            )
        ordered_buckets = sorted({bucket for _series, bucket in groups})
    out: list[dict[str, Any]] = []
    for (series, bucket), values in groups.items():
        result = _aggregate(values, how)
        if result is None:
            continue
        out.append({X_KEY: bucket, Y_KEY: float(result), SERIES_KEY: series})
    if not out and groups and how != "count":
        notes.insert(0, _measure_note(rows, value_field or x_field))
    out.sort(key=lambda row: (ordered_buckets.index(row[X_KEY]), row[SERIES_KEY]))
    cap = max(1, min(int(limit), MAX_GROUPS))
    if len(ordered_buckets) > cap:
        notes.append(f"Showing the first {cap} of {len(ordered_buckets)} x values.")
        keep = set(ordered_buckets[:cap])
        out = [row for row in out if row[X_KEY] in keep]
    series_names = tuple(sorted({str(row[SERIES_KEY]) for row in out}))
    notes.append(f"{len(ordered_buckets)} x values, {len(series_names)} series, {how}.")
    return _spec(
        "line",
        title or (f"{how} by {x_field}" + (f" by {series_field}" if series_field else "")),
        out,
        color=SERIES_KEY,
        notes=notes,
        series=series_names,
    )


def heat_matrix(
    rows: Sequence[Mapping[str, Any]],
    row_field: str,
    col_field: str,
    *,
    top_rows: int = 10,
    top_cols: int = 12,
    bins: int = 0,
    title: str = "",
) -> ChartSpec:
    """Counts of (row value, column value): a matrix heat map.

    A numeric column axis is bucketed (``bins`` bands, decade-sized when the range
    looks like years); a categorical axis takes the top values plus ``(other)``, so
    every cell is a real count and nothing is dropped without being counted.
    """
    notes: list[str] = []
    if not rows:
        return _spec(
            "heat", title or f"{row_field} by {col_field}", [], notes=[_no_data(row_field)]
        )

    row_rank = top_categories(rows, row_field, top_rows)
    row_labels = [value for value, _count in row_rank]
    row_total = len(top_categories(rows, row_field, MAX_GROUPS))

    numeric_axis = [
        number for number in (_as_number(row.get(col_field)) for row in rows) if number is not None
    ]
    if len(numeric_axis) >= max(1, int(len(rows) * 0.6)):
        count = max(2, min(int(bins or 10), MAX_GROUPS))
        low, high = min(numeric_axis), max(numeric_axis)
        edges, labels = _bin_edges(low, high, count)
        col_labels = labels

        def column_of(row: Mapping[str, Any]) -> str | None:
            number = _as_number(row.get(col_field))
            if number is None:
                return None
            return labels[_bin_index(number, edges)]

        unit = _unit_note(rows, col_field)
        if unit:
            notes.append(unit)
        notes.append(f"{col_field} bucketed into {len(labels)} bands from {low:g} to {high:g}.")
    else:
        col_rank = top_categories(rows, col_field, top_cols)
        col_labels = [value for value, _count in col_rank]
        col_total = len(top_categories(rows, col_field, MAX_GROUPS))
        kept_cols = frozenset(col_labels)

        def column_of(row: Mapping[str, Any]) -> str:
            value = row.get(col_field)
            text = "(blank)" if value is None else str(value)
            return text if text in kept_cols else "(other)"

        if col_total > len(col_labels):
            col_labels.append("(other)")
            notes.append(f"Column axis: top {len(col_rank)} of {col_total} values, plus (other).")

    def row_of(row: Mapping[str, Any]) -> str:
        value = row.get(row_field)
        text = "(blank)" if value is None else str(value)
        return text if text in row_labels else "(other)"

    if row_total > len(row_labels):
        row_labels.append("(other)")
        notes.append(f"Row axis: top {len(row_rank)} of {row_total} values, plus (other).")

    matrix: dict[tuple[str, str], int] = {}
    for row in rows:
        column = column_of(row)
        if column is None:
            continue
        matrix[(row_of(row), column)] = matrix.get((row_of(row), column), 0) + 1
    out = [
        {X_KEY: column, Y_KEY: float(count), "row": row_label, "col": column}
        for (row_label, column), count in matrix.items()
    ]
    out.sort(key=lambda item: (str(item["row"]), str(item["col"])))
    total = sum(matrix.values())
    notes.append(f"{len(row_labels)} rows by {len(col_labels)} cols, {total} record(s) counted.")
    return _spec(
        "heat",
        title or f"{row_field} by {col_field}",
        out,
        x=X_KEY,
        y=Y_KEY,
        notes=notes,
        series=tuple(row_labels),
    )


def numeric_summary(rows: Sequence[Mapping[str, Any]], field: str) -> dict[str, Any]:
    """count / min / max / mean for one field (the caption under a picker)."""
    numbers = [
        number for number in (_as_number(row.get(field)) for row in rows) if number is not None
    ]
    if not numbers:
        return {"field": field, "count": 0, "min": None, "max": None, "mean": None}
    return {
        "field": field,
        "count": len(numbers),
        "min": _number(min(numbers)),
        "max": _number(max(numbers)),
        "mean": _number(sum(numbers) / len(numbers)),
    }


def _no_data(field: str) -> str:
    return f"No rows to chart for {field!r} - run a query or load a graph first."


def _unit_note(rows: Sequence[Mapping[str, Any]], field: str) -> str:
    """Say when a column is measured as something other than its own text (dates → years)."""
    if not field:
        return ""
    for row in rows:
        value = row.get(field)
        if value is not None:
            if _is_date_value(value):
                return f"{field} holds dates; they are measured by year."
            return ""
    return ""


def _measure_note(rows: Sequence[Mapping[str, Any]], field: str) -> str:
    """Why a measure measured nothing, in terms of what that column actually holds."""
    samples = [row.get(field) for row in rows if row.get(field) is not None]
    if not samples:
        return f"{field} has no numbers: it is blank in every row."
    chartable = [entry.name for entry in fields_of(rows) if entry.kind == "number"]
    listed = ", ".join(chartable[:8]) if chartable else "none in this result"
    return (
        f"{field} has no numbers: it holds text (e.g. {_text(samples[0], 24)!r}). "
        "Aggregate 'count of rows' needs no measure; a measure has to measure numbers, "
        f"and the fields that do here are: {listed}."
    )

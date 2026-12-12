"""The Charts tab: Altair/Vega-Lite views over the current query result or the canvas.

The split mirrors the Graph tab's.  :mod:`app.core.charts` (pure Python) turns whatever is
cached in session state into tidy rows - ``category`` / ``value`` / ``series`` - and decides
what to aggregate, cap, and warn about.  This module only *draws*: it builds a
:class:`pandas.DataFrame`, wires an Altair encoding, and hands Streamlit the chart.  Altair
and pandas are imported here and nowhere else, so the core stays import-light and the
offline test suite never needs a plotting stack.

Colours come from the active theme (:mod:`app.core.theme`), the same one the canvas, the
legend and the badges use, so a palette saved in ``theme.json`` recolours the charts too.
Vega-Lite renders in the browser from a spec Streamlit embeds: no CDN, no outbound network,
so the same chart works in a container with no egress.
"""

from __future__ import annotations

from typing import Any

import altair as alt
import pandas as pd

from app.core import charts
from app.core import theme as theme_lib
from app.ui import widgets

__all__ = ["render"]

#: Where the rows come from: the two caches the app owns.
SOURCE_RESULT = "Query result"
SOURCE_NODES = "Graph nodes"
SOURCE_EDGES = "Graph relationships"
SOURCES = (SOURCE_RESULT, SOURCE_NODES, SOURCE_EDGES)

#: Controls that may legitimately be empty ("no colour", "one series").
_OPTIONAL_CONTROLS = frozenset({"color_field", "series_field", "value_field"})

_AGGREGATE_LABELS = {
    "count": "count of rows",
    "sum": "sum",
    "avg": "average",
    "min": "minimum",
    "max": "maximum",
    "median": "median",
}

_GRID = "#2a2f38"
_MIN_HEIGHT = 180
_MAX_HEIGHT = 900


# ---------------------------------------------------------------------------------------
# controls
# ---------------------------------------------------------------------------------------


def _ink(theme: Any) -> str:
    """Text colour that reads on the theme's background."""
    return str(theme.text_color(theme.background))


def _axis(theme: Any) -> alt.Axis:
    """Axis colours from the theme so the chart sits on the app's dark background."""
    ink = _ink(theme)
    return alt.Axis(
        labelColor=ink,
        titleColor=ink,
        tickColor=ink,
        domainColor=_GRID,
        gridColor=_GRID,
        labelFontSize=11,
        titleFontSize=12,
        titleLimit=220,
    )


def _legend(theme: Any) -> alt.Legend:
    """One horizontal legend under the plot."""
    ink = _ink(theme)
    return alt.Legend(
        orient="bottom",
        direction="horizontal",
        labelColor=ink,
        titleColor=ink,
        symbolStrokeColor=ink,
        labelLimit=160,
        titleLimit=160,
        columnPadding=12,
    )


def _pick(
    st: Any,
    store: Any,
    label: str,
    options: tuple[str, ...] | list[str],
    pref: str,
    *,
    fmt: Any = None,
    help_text: str = "",
) -> str:
    """A selectbox whose remembered choice is validated against today's options.

    Field lists change with the data, so a stored choice can be gone by the next run;
    clearing the widget key first is what stops Streamlit refusing a value it no longer
    offers.  The choice is written back through ``store.remember_chart`` so the next rerun
    (and the next session in the same browser) opens on the same chart.
    """
    choices = list(options)
    if not choices:
        return ""
    key = store.key(f"chart_{pref}")
    saved = store.chart_prefs.get(pref)
    if saved is not None and saved not in choices:
        st.session_state.pop(key, None)
        saved = None
    index = choices.index(saved) if saved in choices else 0
    choice = st.selectbox(
        label,
        choices,
        index=index,
        key=key,
        format_func=fmt if callable(fmt) else str,
        help=help_text or None,
    )
    store.remember_chart(**{pref: choice})
    return str(choice)


def _slider(
    st: Any,
    store: Any,
    label: str,
    pref: str,
    low: int,
    high: int,
    default: int,
    step: int,
    help_text: str,
) -> int:
    """An integer control that keeps its value in the chart preferences."""
    current = store.chart_prefs.get(pref)
    value = default
    if isinstance(current, int) and low <= current <= high:
        value = current
    picked = st.slider(
        label,
        min_value=low,
        max_value=high,
        step=step,
        value=value,
        key=store.key(f"chart_{pref}"),
        help=help_text,
    )
    store.remember_chart(**{pref: int(picked)})
    return int(picked)


def _format_named(labels: dict[str, Any]) -> Any:
    """A ``format_func`` that shows a field's friendly label."""

    def show(name: str) -> str:
        field = labels.get(name)
        return str(field.label) if field is not None else (str(name) or "(none)")

    return show


def _source_rows(st: Any, store: Any) -> tuple[list[dict[str, Any]], list[str], str]:
    """The rows to chart, plus notes, plus the source's name."""
    source = _pick(st, store, "Data", list(SOURCES), "source")
    cap = charts.MAX_CHART_ROWS
    if source == SOURCE_RESULT:
        result = store.result
        if result is None:
            return [], [], source
        rows, notes = charts.rows_from_result(result, cap)
        return rows, notes, source
    graph = store.graph
    if graph is None or graph.is_empty:
        return [], [], source
    include = "edges" if source == SOURCE_EDGES else "nodes"
    rows, notes = charts.rows_from_graph(graph, include=include, cap=cap)
    return rows, notes, source


def _controls(st: Any, store: Any, fields: list[Any], kind: str) -> dict[str, Any]:
    """The pickers each chart kind needs, laid out in one row of columns."""
    named = [str(field.name) for field in fields]
    labels = {str(field.name): field for field in fields}
    numbers = [str(field.name) for field in fields if field.kind == "number"]
    show = _format_named(labels)
    columns = st.columns(4)
    controls: dict[str, Any] = {}

    with columns[0]:
        if kind == "scatter":
            controls["x_field"] = _pick(
                st, store, "X (numeric)", numbers or named, "x_field", fmt=show
            )
        elif kind == "heat":
            controls["row_field"] = _pick(st, store, "Rows", named, "row_field", fmt=show)
        elif kind == "hist":
            # a distribution only makes sense over numbers, so offer those first
            controls["field"] = _pick(st, store, "Field", numbers or named, "field", fmt=show)
        else:
            controls["field"] = _pick(st, store, "Field", named, "field", fmt=show)

    with columns[1]:
        if kind == "scatter":
            controls["y_field"] = _pick(
                st, store, "Y (numeric)", numbers or named, "y_field", fmt=show
            )
        elif kind == "heat":
            controls["col_field"] = _pick(st, store, "Columns", named, "col_field", fmt=show)
        elif kind == "hist":
            pass  # a distribution has no aggregate: it counts every band
        else:
            # a measure has to measure numbers: with no numeric column, counting is the
            # only thing this result supports, so the picker offers only that.
            choices = tuple(charts.AGGREGATES) if numbers else ("count",)
            aggregate = _pick(
                st,
                store,
                "Aggregate",
                choices,
                "aggregate",
                fmt=lambda name: _AGGREGATE_LABELS.get(name, name),
            )
            controls["aggregate"] = aggregate
            if aggregate != "count":
                controls["value_field"] = _pick(
                    st,
                    store,
                    "Measure",
                    numbers,
                    "value_field",
                    fmt=show,
                    help_text=(
                        'Numbers, numbers written as text (``"1990"``), and dates '
                        "(measured by year)."
                    ),
                )
            elif not numbers:
                st.caption(
                    "This result has no column that measures numbers, so the bar counts rows. "
                    'Numbers written as text (``"1990"``) and ISO dates are charted too; '
                    "return one - ``RETURN m.genre AS genre, m.year AS year``."
                )

    with columns[2]:
        if kind == "scatter":
            controls["color_field"] = _pick(
                st,
                store,
                "Colour by",
                ["", *named],
                "color_field",
                fmt=lambda name: "(no colour)" if not name else show(name),
                help_text="Colours points by a label, a type, a bucket - anything categorical.",
            )
        elif kind == "line":
            controls["series_field"] = _pick(
                st,
                store,
                "Series",
                ["", *named],
                "series_field",
                fmt=lambda name: "(one series)" if not name else show(name),
                help_text="One line per value of this field.",
            )
        elif kind == "heat":
            controls["bins"] = _slider(
                st,
                store,
                "Numeric bands",
                "bins",
                2,
                40,
                10,
                1,
                "Used when the column field is numeric; ignored for categories.",
            )
        elif kind == "hist":
            controls["bins"] = _slider(
                st,
                store,
                "Bins",
                "bins",
                2,
                60,
                12,
                1,
                "How many bands the numbers are grouped into.",
            )

    with columns[3]:
        if kind in {"bar", "heat"}:
            controls["limit"] = _slider(
                st,
                store,
                "Show top",
                "limit",
                3,
                60,
                20,
                1,
                "Bars (or heat-map rows) kept, largest first; the rest are counted, not charted.",
            )
        elif kind == "scatter":
            controls["limit"] = _slider(
                st,
                store,
                "Max points",
                "limit",
                50,
                5000,
                1000,
                50,
                "More than this stalls the browser, not the server.",
            )
    return controls


def _missing_controls(controls: dict[str, Any]) -> list[str]:
    """Required pickers that came back empty (optional ones are allowed to be)."""
    return [
        name
        for name, value in controls.items()
        if name.endswith("field") and name not in _OPTIONAL_CONTROLS and not value
    ]


# ---------------------------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------------------------


def _series_scale(theme: Any, spec: Any, data: Any) -> alt.Scale:
    """Palette for a colour-by field, cycled over the groups present."""
    groups = sorted({str(value) for value in data[spec.color].dropna().unique()})
    colors = list(theme.series_colors(max(2, len(groups))))
    return alt.Scale(domain=groups, range=colors)


def _color(theme: Any, spec: Any, data: Any, with_legend: bool) -> Any:
    """The colour channel: the theme palette by series, or one accent colour."""
    if spec.color and spec.color in data.columns:
        legend = _legend(theme) if with_legend else None
        return alt.Color(f"{spec.color}:N", scale=_series_scale(theme, spec, data), legend=legend)
    return alt.ColorValue(str(theme.series_colors(1)[0]))


def _tooltip(spec: Any) -> list[Any]:
    """Every column the chart carries, numbers formatted compactly."""
    tips: list[Any] = []
    for key in spec.columns():
        if not key:
            continue
        if key == spec.y:
            tips.append(alt.Text(f"{key}:Q", format=".6~g"))
        else:
            tips.append(alt.Text(f"{key}:N"))
    return tips


def _bar(data: Any, spec: Any, theme: Any, horizontal: bool) -> Any:
    axis = _axis(theme)
    color = _color(theme, spec, data, False)
    if horizontal:
        x = alt.X(f"{spec.y}:Q", axis=axis, title="value")
        y = alt.Y(f"{spec.x}:N", sort=None, axis=axis, title=spec.x.title())
        height = max(_MIN_HEIGHT, 26 * max(1, len(data)))
    else:
        x = alt.X(f"{spec.x}:N", sort="-y", axis=axis, title=spec.x.title())
        y = alt.Y(f"{spec.y}:Q", axis=axis, title="value")
        height = 320
    return (
        alt.Chart(data)
        .mark_bar(cornerRadiusEnd=3)
        .encode(x=x, y=y, color=color, tooltip=_tooltip(spec))
        .properties(title=spec.title, height=min(_MAX_HEIGHT, height))
        .interactive()
    )


def _histogram(data: Any, spec: Any, theme: Any) -> Any:
    axis = _axis(theme)
    return (
        alt.Chart(data)
        .mark_bar(color=str(theme.series_colors(1)[0]), cornerRadiusEnd=3)
        .encode(
            x=alt.X(f"{spec.x}:N", sort=None, axis=axis, title="band"),
            y=alt.Y(f"{spec.y}:Q", axis=axis, title="count"),
            tooltip=[alt.Text(f"{spec.x}:N"), alt.Text(f"{spec.y}:Q", format=".6~g")],
        )
        .properties(title=spec.title, height=300)
    )


def _scatter(data: Any, spec: Any, theme: Any) -> Any:
    axis = _axis(theme)
    groups = 0
    if spec.color and spec.color in data.columns:
        groups = int(data[spec.color].nunique())
    chart = (
        alt.Chart(data)
        .mark_circle(size=70, opacity=0.72)
        .encode(
            x=alt.X(f"{spec.x}:Q", axis=axis, title=spec.x.title()),
            y=alt.Y(f"{spec.y}:Q", axis=axis, title=spec.y.title()),
            color=_color(theme, spec, data, groups > 1),
            tooltip=_tooltip(spec),
        )
        .properties(title=spec.title, height=430 if groups > 1 else 380)
        .interactive()
        .configure_view(strokeWidth=0)
    )
    return chart


def _line(data: Any, spec: Any, theme: Any) -> Any:
    axis = _axis(theme)
    groups = 0
    if spec.color and spec.color in data.columns:
        groups = int(data[spec.color].nunique())
    return (
        alt.Chart(data)
        .mark_line(strokeWidth=2, point=True, size=40)
        .encode(
            x=alt.X(f"{spec.x}:N", sort=None, axis=axis, title=spec.x.title()),
            y=alt.Y(f"{spec.y}:Q", axis=axis, title="value"),
            color=_color(theme, spec, data, groups > 1),
            tooltip=_tooltip(spec),
        )
        .properties(title=spec.title, height=360)
        .interactive()
    )


def _heat(data: Any, spec: Any, theme: Any) -> Any:
    axis = _axis(theme)
    ink = _ink(theme)
    low, high = [str(color) for color in theme.heat_range()]
    rows = list(dict.fromkeys(str(row["row"]) for row in spec.rows))
    cols = list(dict.fromkeys(str(row["col"]) for row in spec.rows))
    base = alt.Chart(data).encode(
        x=alt.X("col:N", sort=cols, axis=axis, title="column"),
        y=alt.Y("row:N", sort=rows, axis=axis, title="row"),
    )
    cells = base.mark_rect(strokeWidth=1, stroke=str(theme.background)).encode(
        color=alt.Color(
            "value:Q",
            title="count",
            scale=alt.Scale(type="linear", interpolate="rgb", range=[low, high]),
            legend=alt.Legend(
                orient="bottom", direction="horizontal", labelColor=ink, titleColor=ink
            ),
        ),
        tooltip=[
            alt.Text("row:N", title="row"),
            alt.Text("col:N", title="column"),
            alt.Text("value:Q", format=".6~g", title="count"),
        ],
    )
    labels = base.mark_text(color=ink, fontSize=10).encode(text=alt.Text("value:Q", format=".6~g"))
    height = max(_MIN_HEIGHT, min(_MAX_HEIGHT, 34 * max(1, len(rows))))
    return (cells + labels).properties(title=spec.title, height=height)


def _draw(data: Any, spec: Any, theme: Any, horizontal: bool) -> Any:
    """Pick the drawing for a spec's kind."""
    if spec.kind == "scatter":
        return _scatter(data, spec, theme)
    if spec.kind == "line":
        return _line(data, spec, theme)
    if spec.kind == "heat":
        return _heat(data, spec, theme)
    if spec.kind == "hist":
        return _histogram(data, spec, theme)
    return _bar(data, spec, theme, horizontal)


def _horizontal(kind: str, data: Any, spec: Any) -> bool:
    """Long category names read better as horizontal bars; the data decides."""
    if kind != "bar" or not spec.x or spec.x not in data.columns:
        return False
    longest = max((len(str(value)) for value in data[spec.x].head(40)), default=0)
    return longest > 14


# ---------------------------------------------------------------------------------------
# building the spec
# ---------------------------------------------------------------------------------------


def _build_spec(rows: list[dict[str, Any]], kind: str, controls: dict[str, Any]) -> Any:
    """Call the right core builder with the controls the user picked."""
    limit = int(controls.get("limit") or 20)
    bins = int(controls.get("bins") or 12)
    aggregate = str(controls.get("aggregate") or "count")
    value_field = str(controls.get("value_field") or "")
    if kind == "scatter":
        return charts.scatter_chart(
            rows,
            str(controls.get("x_field") or ""),
            str(controls.get("y_field") or ""),
            color_field=str(controls.get("color_field") or ""),
            limit=max(50, limit),
        )
    if kind == "line":
        return charts.trend_chart(
            rows,
            str(controls.get("field") or ""),
            value_field=value_field,
            aggregate=aggregate,
            bins=bins,
            series_field=str(controls.get("series_field") or ""),
        )
    if kind == "heat":
        return charts.heat_matrix(
            rows,
            str(controls.get("row_field") or ""),
            str(controls.get("col_field") or ""),
            top_rows=max(3, min(limit, 40)),
            bins=bins,
        )
    if kind == "hist":
        return charts.histogram(rows, str(controls.get("field") or ""), bins=max(2, bins))
    return charts.bar_chart(
        rows,
        str(controls.get("field") or ""),
        aggregate=aggregate,
        value_field=value_field,
        limit=max(3, limit),
    )


# ---------------------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------------------


def _notes(st: Any, notes: list[str]) -> None:
    """Core notes are warnings: caps, dropped columns, buckets."""
    for note in notes:
        st.markdown(f'<div class="nv-warn">{theme_lib.escape(note)}</div>', unsafe_allow_html=True)


def render(st: Any, store: Any) -> None:
    """Render the Charts tab: source, kind, pickers, chart, notes, export."""
    rows, notes, source = _source_rows(st, store)
    if not rows:
        hints = {
            SOURCE_RESULT: "Run a statement in the Cypher tab; its rows become chartable fields.",
            SOURCE_NODES: "Load a graph on the Graph tab, then chart node properties here.",
            SOURCE_EDGES: "Load a graph on the Graph tab, then chart relationship types here.",
        }
        widgets.empty_state(st, "Nothing to chart yet", hints.get(source, "Run a query first."))
        _notes(st, notes)
        return

    fields = charts.fields_of(rows)
    if not fields:
        widgets.empty_state(
            st,
            "No chartable fields",
            "Every value was a list, a path, or a nested map. Return scalars "
            "(``RETURN n.name, n.year``) to chart them.",
        )
        return

    columns = st.columns(3)
    with columns[0]:
        kind_label = _pick(
            st,
            store,
            "Chart",
            [str(charts.kind_label(kind)) for kind in charts.KINDS],
            "kind",
            help_text="Bar and distribution need one field; scatter needs two numbers.",
        )
    kind = next(
        (name for name in charts.KINDS if charts.kind_label(name) == kind_label),
        charts.KINDS[0],
    )
    with columns[1]:
        st.metric("Rows", len(rows))
    with columns[2]:
        st.metric("Fields", len(fields))

    controls = _controls(st, store, fields, kind)
    missing = _missing_controls(controls)
    if missing:
        widgets.empty_state(
            st, "Pick the fields to chart", "This chart needs every field it uses selected."
        )
        return

    spec = _build_spec(rows, kind, controls)
    if spec.is_empty:
        widgets.empty_state(
            st, f"Nothing to plot for {spec.title}", "Pick a field with values to aggregate."
        )
        _notes(st, list(spec.notes))
        return

    data = pd.DataFrame(list(spec.rows))
    chart = _draw(data, spec, store.theme, _horizontal(kind, data, spec))
    st.altair_chart(chart, use_container_width=True)

    for note in spec.notes:
        st.caption(note)
    st.caption(f"{len(data)} row(s) charted · source: {source} · theme: {store.theme.name}")

    preview, export = st.columns(2)
    with preview:
        with st.expander(f"Chart data ({len(data)} rows)"):
            st.dataframe(data, use_container_width=True, hide_index=True)
    with export:
        widgets.download_button(
            st,
            "Chart data CSV",
            widgets.csv_text(spec.to_csv_rows()),
            "chart-data.csv",
            "text/csv",
        )

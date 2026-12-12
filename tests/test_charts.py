"""Chart shaping: turning query rows and graph canvases into tidy rows a chart can draw.

These tests are pure Python - no Streamlit, no altair, no pandas. The rule they protect is
that ``core.charts`` owns *what to plot* (rows, aggregations, caps, and the notes that tell
the user what was left out) while ``app/ui/charts_tab.py`` owns *how to draw it*.

The rows are always long-form: ``{"category": ..., "value": ..., "series": ...}``, plus
``row``/``col`` for the matrix, and ``x``/``y`` for the scatter.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.core import charts
from app.core.graph import Edge, GraphData, Node

MOVIE_ROWS: list[dict[str, Any]] = [
    {"label": "Movie", "title": f"Film {index}", "year": 1970 + index, "rating": (index % 5) + 1}
    for index in range(20)
]


class FakeResult:
    """Anything with ``to_dicts()`` is accepted, which is how ``QueryResult`` arrives."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def to_dicts(self) -> list[dict[str, Any]]:
        return list(self._rows)


def sample_graph() -> GraphData:
    graph = GraphData()
    graph.add_node(Node(id="m1", labels=["Movie"], properties={"title": "A", "year": 1972}))
    graph.add_node(Node(id="m2", labels=["Movie", "Film"], properties={"title": "B", "year": 1999}))
    graph.add_node(Node(id="p1", labels=["Person"], properties={"born": 1940, "bornIn": "USA"}))
    graph.add_node(Node(id="p2", labels=["Person"], properties={}))
    graph.add_edge(Edge(id="e1", start="p1", end="m1", type="DIRECTED", properties={"note": "x"}))
    graph.add_edge(Edge(id="e2", start="p2", end="m2", type="ACTED_IN", properties={}))
    graph.add_edge(Edge(id="e3", start="p1", end="m2", type="DIRECTED", properties={}))
    return graph


# ---------------------------------------------------------------------------------------
# the small print everybody relies on
# ---------------------------------------------------------------------------------------


def test_the_five_kinds_and_their_labels_and_aggregates() -> None:
    assert charts.KINDS == ("bar", "scatter", "heat", "line", "hist")
    assert charts.kind_label("bar") == "Bar"
    assert charts.kind_label("heat") == "Heat map"
    assert charts.kind_label("hist") == "Distribution"
    assert charts.kind_label("line") == "Trend"
    assert charts.kind_label("nope") == "nope"
    assert charts.AGGREGATES == ("count", "sum", "avg", "min", "max", "median")
    for kind in charts.KINDS:
        assert charts.kind_label(kind) != kind


def test_a_spec_reports_what_it_holds() -> None:
    spec = charts.bar_chart(MOVIE_ROWS, "label")
    assert spec.kind == "bar"
    assert spec.is_empty is False
    assert spec.kind_label == "Bar"
    assert spec.x == charts.X_KEY and spec.y == charts.Y_KEY
    assert spec.rows and all(isinstance(row, dict) for row in spec.rows)
    assert spec.row_dicts()[0][charts.X_KEY] == "Movie"
    assert spec.columns()[:3] == (charts.X_KEY, charts.Y_KEY, charts.SERIES_KEY)
    assert list(spec.to_csv_rows()[0]) == list(spec.columns())
    assert "count" in spec.note_text()

    empty = charts.ChartSpec()
    assert empty.is_empty is True
    assert empty.row_dicts() == []
    assert empty.to_csv_rows() == []
    assert empty.note_text() == ""


# ---------------------------------------------------------------------------------------
# rows in: query results
# ---------------------------------------------------------------------------------------


def test_flat_columns_pass_straight_through() -> None:
    rows, notes = charts.rows_from_result(FakeResult(MOVIE_ROWS))
    assert len(rows) == 20
    assert rows[0] == {"label": "Movie", "title": "Film 0", "year": 1970, "rating": 1}
    assert notes == []


def test_none_and_odd_shapes_become_no_rows_without_raising() -> None:
    assert charts.rows_from_result(None) == ([], [])
    assert charts.rows_from_result([]) == ([], [])
    assert charts.rows_from_result(["not", "dicts"]) == ([], [])
    assert charts.rows_from_result(object()) == ([], [])
    rows, _notes = charts.rows_from_result({"title": "Single", "year": 1999})
    assert rows == [{"title": "Single", "year": 1999}]


def test_a_node_column_is_exploded_into_plottable_keys() -> None:
    rows, _notes = charts.rows_from_result(
        FakeResult(
            [
                {
                    "n": {
                        "id": "4:abc:1",
                        "labels": ["Movie"],
                        "properties": {"title": "A", "year": 1972, "tags": ["a", "b"]},
                    }
                }
            ]
        )
    )
    assert rows[0]["n._label"] == "Movie"
    assert rows[0]["n._id"] == "4:abc:1"
    assert rows[0]["n.title"] == "A"
    assert rows[0]["n.year"] == 1972
    assert "n.tags" not in rows[0]


def test_a_relationship_column_keeps_its_type_and_endpoints() -> None:
    rows, _notes = charts.rows_from_result(
        FakeResult(
            [{"r": {"type": "RATED", "start": "1", "end": "2", "properties": {"rating": 5}}}]
        )
    )
    assert rows[0]["r._type"] == "RATED"
    assert rows[0]["r._from"] == "1"
    assert rows[0]["r._to"] == "2"
    assert rows[0]["r.rating"] == 5


def test_a_node_without_labels_is_named_not_dropped() -> None:
    rows, _notes = charts.rows_from_result(
        FakeResult([{"n": {"id": "1", "labels": [], "properties": {}}}])
    )
    assert rows[0]["n._label"] == "(unlabelled)"


def test_a_whole_row_of_unplottable_values_disappears() -> None:
    rows, notes = charts.rows_from_result(FakeResult([{"path": [1, 2, 3]}, {"title": "keep"}]))
    assert len(rows) == 1
    assert rows[0]["title"] == "keep"
    assert "cannot be charted" in " ".join(notes)


def test_long_text_is_shortened_and_the_row_cap_is_reported() -> None:
    rows, _notes = charts.rows_from_result(FakeResult([{"t": "y" * 400}]))
    kept = rows[0]["t"]
    assert len(kept) == charts.MAX_CELL_CHARS + 3
    assert " … " in kept
    assert kept.startswith("yyyy") and kept.endswith("yyyy")

    many = [{"n": index} for index in range(charts.MAX_CHART_ROWS + 25)]
    rows, notes = charts.rows_from_result(FakeResult(many))
    assert len(rows) == charts.MAX_CHART_ROWS
    assert f"Chart cap {charts.MAX_CHART_ROWS}" in " ".join(notes)

    rows, notes = charts.rows_from_result(FakeResult(MOVIE_ROWS), cap=5)
    assert len(rows) == 5
    assert "using the first 5 of 20 rows" in " ".join(notes)

    rows, _notes = charts.rows_from_result(FakeResult(many), cap=charts.MAX_CHART_ROWS * 5)
    assert len(rows) == charts.MAX_CHART_ROWS


def test_a_none_value_stays_a_none_value() -> None:
    rows, _notes = charts.rows_from_result(FakeResult([{"title": None, "year": 1999}]))
    assert rows[0]["title"] is None


# ---------------------------------------------------------------------------------------
# rows in: the graph canvas
# ---------------------------------------------------------------------------------------


def test_graph_node_rows_carry_the_pseudo_fields_and_the_degree() -> None:
    rows = charts.node_rows_from_graph(sample_graph())
    assert len(rows) == 4
    movie = rows[0]
    assert movie["_label"] == "Movie"
    assert movie["_title"] == "A"
    assert movie["_degree"] == 1
    assert movie["year"] == 1972
    assert rows[1]["_labels"] == "Movie · Film"
    assert rows[2]["bornIn"] == "USA"
    assert charts.node_rows_from_graph(None) == []


def test_graph_relationship_rows_are_their_own_row_set() -> None:
    rows = charts.edge_rows_from_graph(sample_graph())
    assert len(rows) == 3
    assert rows[0]["_type"] == "DIRECTED"
    assert rows[0]["_from"] == "p1"
    assert rows[0]["_to"] == "m1"
    assert rows[0]["note"] == "x"
    assert "_label" not in rows[0]


def test_rows_from_graph_asks_which_side_and_reports_the_cap() -> None:
    graph = sample_graph()
    nodes, notes = charts.rows_from_graph(graph, include="nodes")
    assert len(nodes) == 4
    assert notes == []

    edges, _notes = charts.rows_from_graph(graph, include="edges")
    assert len(edges) == 3

    rows, notes = charts.rows_from_graph(graph, include="nodes", cap=2)
    assert len(rows) == 2
    assert "showing 2 of 4 records" in " ".join(notes)


# ---------------------------------------------------------------------------------------
# fields
# ---------------------------------------------------------------------------------------


def test_fields_are_classified_with_fill_and_distinct_counts() -> None:
    fields = {field.name: field for field in charts.fields_of(MOVIE_ROWS)}
    assert fields["year"].kind == "number"
    assert fields["title"].kind == "text"
    assert fields["title"].distinct == 20
    assert fields["year"].filled == 20

    mixed = [{"flag": True}, {"flag": False}]
    assert charts.fields_of(mixed)[0].kind == "boolean"

    sparse = [{"a": 1}, {"a": None}, {"a": None}, {"a": None}]
    assert charts.fields_of(sparse)[0].filled == 1

    assert charts.fields_of([]) == []


def test_pseudo_fields_get_readable_labels() -> None:
    rows = [{"n._label": "Movie", "n.year": 1972, "_degree": 3, "plain": 1}]
    labels = {field.name: field.label for field in charts.fields_of(rows)}
    assert labels["n._label"] == "n · label"
    assert labels["n.year"] == "n.year"
    assert labels["_degree"] == "degree"
    assert labels["plain"] == "plain"


def test_numeric_and_text_filters_take_rows_not_fields() -> None:
    numbers = [field.name for field in charts.numeric_fields(MOVIE_ROWS)]
    texts = [field.name for field in charts.text_fields(MOVIE_ROWS)]
    assert numbers == ["year", "rating"]
    assert texts == ["label", "title"]


# ---------------------------------------------------------------------------------------
# bar
# ---------------------------------------------------------------------------------------


def test_bar_counts_groups_from_largest_first() -> None:
    rows = [{"label": "Movie"}] * 5 + [{"label": "Person"}] * 7 + [{"label": None}]
    spec = charts.bar_chart(rows, "label")
    assert [row[charts.X_KEY] for row in spec.rows] == ["Person", "Movie", "(blank)"]
    assert [row[charts.Y_KEY] for row in spec.rows] == [7.0, 5.0, 1.0]
    assert spec.color == charts.SERIES_KEY
    assert spec.series == ("label",)
    assert spec.title == "label · count"


def test_bar_aggregates_a_value_field() -> None:
    rows = [
        {"genre": "Drama", "rating": 1},
        {"genre": "Drama", "rating": 3},
        {"genre": "Comedy", "rating": 5},
    ]

    def values(**kwargs: Any) -> dict[str, float]:
        return {
            row[charts.X_KEY]: row[charts.Y_KEY]
            for row in charts.bar_chart(rows, "genre", **kwargs).rows
        }

    assert values(aggregate="sum", value_field="rating") == {"Comedy": 5.0, "Drama": 4.0}
    assert values(aggregate="avg", value_field="rating") == {"Comedy": 5.0, "Drama": 2.0}
    assert values(aggregate="min", value_field="rating") == {"Comedy": 5.0, "Drama": 1.0}
    assert values(aggregate="max", value_field="rating") == {"Comedy": 5.0, "Drama": 3.0}
    assert values(aggregate="median", value_field="rating") == {"Comedy": 5.0, "Drama": 2.0}


def test_bar_falls_back_to_count_for_an_unknown_aggregate() -> None:
    spec = charts.bar_chart(MOVIE_ROWS, "label", aggregate="percentile")
    assert spec.title.endswith("count")
    assert spec.rows[0][charts.Y_KEY] == 20.0


def test_bar_notes_groups_without_numbers_and_the_group_cap() -> None:
    rows = [{"g": "A", "v": None}, {"g": "B", "v": 2}]
    spec = charts.bar_chart(rows, "g", aggregate="sum", value_field="v")
    assert "1 group(s) had no numbers" in " ".join(spec.notes)
    assert [row[charts.X_KEY] for row in spec.rows] == ["B"]

    many = [{"g": f"G{index}"} for index in range(60)]
    spec = charts.bar_chart(many, "g", limit=10)
    assert len(spec.rows) == 10
    assert "Top 10 of 60 groups" in " ".join(spec.notes)


def test_bar_on_nothing_to_chart_says_so() -> None:
    spec = charts.bar_chart([], "label")
    assert spec.is_empty is True
    assert "No rows to chart" in spec.note_text()
    assert charts.bar_chart([{"other": 1}], "missing").is_empty is False


# ---------------------------------------------------------------------------------------
# measures that arrive as text, decimals and dates
# ---------------------------------------------------------------------------------------


def test_a_bar_can_sum_numbers_written_as_text() -> None:
    """A CSV import writes ``"1990"``; a bar over it is a chart, not an empty panel."""
    rows = [
        {"genre": "Drama", "year": "1990"},
        {"genre": "Drama", "year": "1992"},
        {"genre": "Comedy", "year": "2001"},
    ]
    spec = charts.bar_chart(rows, "genre", aggregate="sum", value_field="year")
    assert spec.is_empty is False
    assert {row[charts.X_KEY]: row[charts.Y_KEY] for row in spec.rows} == {
        "Drama": 3982,
        "Comedy": 2001,
    }


def test_a_bar_can_average_a_decimal() -> None:
    rows = [{"g": "A", "v": Decimal("3.5")}, {"g": "A", "v": Decimal("4.5")}]
    spec = charts.bar_chart(rows, "g", aggregate="avg", value_field="v")
    assert spec.rows[0][charts.Y_KEY] == 4.0


def test_a_bar_measures_dates_by_year() -> None:
    rows = [{"g": "A", "born": "1970-01-01"}, {"g": "A", "born": "1971-12-31"}]
    spec = charts.bar_chart(rows, "g", aggregate="avg", value_field="born")
    assert spec.rows[0][charts.Y_KEY] == 1970.5
    assert "born holds dates; they are measured by year." in spec.notes


def test_a_bar_reads_a_date_object_as_its_year() -> None:
    rows = [{"g": "A", "born": date(1972, 6, 1)}, {"g": "B", "born": date(1980, 1, 1)}]
    spec = charts.bar_chart(rows, "g", aggregate="min", value_field="born")
    assert {row[charts.X_KEY]: row[charts.Y_KEY] for row in spec.rows} == {"A": 1972, "B": 1980}


def test_a_bar_that_measures_nothing_says_which_field_does() -> None:
    rows = [{"g": "A", "note": "abc", "year": 1990}, {"g": "B", "note": "def", "year": 1991}]
    spec = charts.bar_chart(rows, "g", aggregate="sum", value_field="note")
    assert spec.is_empty is True
    note = spec.notes[0]
    assert note.startswith("note has no numbers")
    assert "'abc'" in note
    assert "year" in note


def test_reading_a_number_never_rewrites_a_label() -> None:
    """Coercion measures a value; the axis keeps the text the database sent."""
    rows = [{"code": "007"}, {"code": "007"}, {"code": "008"}]
    assert [row[charts.X_KEY] for row in charts.bar_chart(rows, "code").rows] == ["007", "008"]


def test_booleans_are_still_not_measurements() -> None:
    rows = [{"g": "A", "flag": True}, {"g": "A", "flag": False}]
    assert charts.bar_chart(rows, "g", aggregate="sum", value_field="flag").is_empty is True


def test_fields_of_calls_text_numbers_and_dates_number_columns() -> None:
    rows = [
        {"text": "1990", "when": "1970-01-01", "word": "abc", "flag": True, "blank": None},
        {"text": "1991", "when": "1971-01-01", "word": "def", "flag": False, "blank": None},
    ]
    kinds = {field.name: field.kind for field in charts.fields_of(rows)}
    assert kinds == {
        "text": "number",
        "when": "number",
        "word": "text",
        "flag": "boolean",
        "blank": "text",
    }
    assert [field.name for field in charts.numeric_fields(rows)] == ["text", "when"]


def test_a_histogram_bins_numbers_written_as_text() -> None:
    spec = charts.histogram([{"year": "1970"}, {"year": "1980"}, {"year": "1990"}], "year", bins=2)
    assert len(spec.rows) == 2
    assert sum(row[charts.Y_KEY] for row in spec.rows) == 3


def test_a_scatter_plots_numbers_written_as_text() -> None:
    spec = charts.scatter_chart([{"x": "1", "y": "2.5"}, {"x": "2", "y": "3.5"}], "x", "y")
    assert len(spec.rows) == 2
    assert (spec.rows[0]["x"], spec.rows[0]["y"]) == (1, 2.5)


# ---------------------------------------------------------------------------------------
# distribution
# ---------------------------------------------------------------------------------------


def test_a_histogram_bins_a_numeric_field() -> None:
    spec = charts.histogram(MOVIE_ROWS, "year", bins=4)
    assert len(spec.rows) == 4
    assert sum(row[charts.Y_KEY] for row in spec.rows) == 20.0
    assert spec.kind == "hist"
    assert "20 values from 1970 to 1989, 4 bins." in spec.notes


def test_bin_labels_never_get_a_thousands_separator() -> None:
    rows = [{"year": 1970 + index} for index in range(45)]
    spec = charts.histogram(rows, "year", bins=10)
    labels = [row[charts.X_KEY] for row in spec.rows]
    assert labels[0] == "1970 to 1974"
    assert not any("," in label for label in labels)


def test_a_histogram_counts_rows_it_cannot_plot() -> None:
    rows = [{"year": 1980}, {"year": 1990}, {"year": None}, {"year": "n/a"}]
    spec = charts.histogram(rows, "year", bins=2)
    assert "2 row(s) had no number in year." in spec.notes
    assert sum(row[charts.Y_KEY] for row in spec.rows) == 2.0


def test_a_field_without_numbers_is_reported_not_plotted() -> None:
    spec = charts.histogram([{"t": "abc"}, {"t": "def"}], "t")
    assert spec.is_empty is True
    assert len(spec.notes) == 1
    note = spec.notes[0]
    assert note.startswith("t has no numbers")
    assert "'abc'" in note
    assert "none in this result" in note


def test_a_single_value_field_becomes_one_bin() -> None:
    spec = charts.histogram([{"v": 1972}, {"v": 1972}], "v")
    assert len(spec.rows) == 1
    assert spec.rows[0][charts.X_KEY] == "1972"
    assert spec.rows[0][charts.Y_KEY] == 2.0


def test_a_fractional_range_gets_a_readable_label() -> None:
    rows = [{"v": value} for value in (0.0, 0.5, 1.0, 1.5, 2.0)]
    spec = charts.histogram(rows, "v", bins=2)
    assert [row[charts.X_KEY] for row in spec.rows] == ["0 to 1", "1 to 2"]


# ---------------------------------------------------------------------------------------
# scatter
# ---------------------------------------------------------------------------------------


def test_scatter_plots_number_pairs_and_keeps_the_colour_column() -> None:
    rows = [
        {"year": 1980, "rating": 4, "label": "Movie"},
        {"year": 1990, "rating": 2, "label": "Person"},
        {"year": None, "rating": 2, "label": "Movie"},
        {"year": 1999, "rating": None, "label": "Movie"},
    ]
    spec = charts.scatter_chart(rows, "year", "rating", color_field="label")
    assert len(spec.rows) == 2
    assert {row["x"] for row in spec.rows} == {1980, 1990}
    assert spec.x == "x" and spec.y == "y"
    assert spec.color == charts.SERIES_KEY
    assert spec.series == ("Movie", "Person")
    assert "2 row(s) missing a number in year or rating" in " ".join(spec.notes)


def test_scatter_without_a_colour_field_has_no_series_encoding() -> None:
    spec = charts.scatter_chart(MOVIE_ROWS, "year", "rating")
    assert spec.color == ""
    assert spec.series == ()
    assert charts.SERIES_KEY not in spec.rows[0]
    assert spec.title == "rating by year"


def test_scatter_caps_points_and_says_what_it_kept() -> None:
    spec = charts.scatter_chart(MOVIE_ROWS, "year", "rating", limit=5)
    assert len(spec.rows) == 5
    assert "Point cap 5: showing 5 of 20 rows." in spec.notes


def test_scatter_of_a_blank_field_is_an_empty_spec() -> None:
    spec = charts.scatter_chart([{"a": None}], "a", "a")
    assert spec.is_empty is True
    assert "not plotted" in spec.note_text()


# ---------------------------------------------------------------------------------------
# trend
# ---------------------------------------------------------------------------------------


def test_trend_over_categories_sorts_the_x_axis() -> None:
    rows = [{"month": "March"}, {"month": "April"}, {"month": "April"}]
    spec = charts.trend_chart(rows, "month")
    assert [row[charts.X_KEY] for row in spec.rows] == ["April", "March"]
    assert [row[charts.Y_KEY] for row in spec.rows] == [2.0, 1.0]
    assert spec.kind == "line"
    assert spec.series == ("month",)
    assert spec.title == "count by month"


def test_trend_over_numbers_bins_the_x_axis() -> None:
    spec = charts.trend_chart(MOVIE_ROWS, "year", bins=4)
    assert len(spec.rows) == 4
    assert sum(row[charts.Y_KEY] for row in spec.rows) == 20.0
    assert "4 x values, 1 series, count." in spec.notes


def test_trend_splits_into_one_line_per_series_value() -> None:
    rows = [
        {"year": 1980, "label": "Movie", "rating": 4},
        {"year": 1980, "label": "Person", "rating": 2},
        {"year": 2000, "label": "Movie", "rating": 5},
    ]
    spec = charts.trend_chart(
        rows, "year", value_field="rating", aggregate="avg", bins=2, series_field="label"
    )
    assert {row[charts.SERIES_KEY] for row in spec.rows} == {"Movie", "Person"}
    assert spec.title == "avg by year by label"
    assert all(row[charts.Y_KEY] > 0 for row in spec.rows)


def test_trend_limits_the_number_of_x_values() -> None:
    rows = [{"day": f"D{index}"} for index in range(40)]
    spec = charts.trend_chart(rows, "day", limit=5)
    assert len(spec.rows) == 5
    assert "Showing the first 5 of 40 x values." in " ".join(spec.notes)


# ---------------------------------------------------------------------------------------
# heat map
# ---------------------------------------------------------------------------------------


def test_a_heat_matrix_counts_row_by_column_pairs() -> None:
    rows = [
        {"label": "Movie", "genre": "Drama"},
        {"label": "Movie", "genre": "Drama"},
        {"label": "Person", "genre": "Comedy"},
    ]
    spec = charts.heat_matrix(rows, "label", "genre")
    assert spec.kind == "heat"
    assert spec.x == charts.X_KEY
    drama = [row for row in spec.rows if row["col"] == "Drama"]
    assert len(drama) == 1
    assert drama[0]["row"] == "Movie"
    assert drama[0][charts.Y_KEY] == 2.0
    assert all("row" in row and "col" in row for row in spec.rows)
    assert "3 record(s) counted." in spec.note_text()
    assert spec.notes[0] == "2 rows by 2 cols, 3 record(s) counted."


def test_a_long_categorical_axis_is_binned_into_other() -> None:
    rows = [{"label": f"L{index}", "genre": f"G{index}"} for index in range(20)]
    spec = charts.heat_matrix(rows, "label", "genre", top_rows=5, top_cols=4)
    assert "(other)" in spec.series
    assert "(other)" in {row["col"] for row in spec.rows}
    notes = " ".join(spec.notes)
    assert "Row axis: top 5 of 20 values, plus (other)." in notes
    assert "Column axis: top 4 of 20 values, plus (other)." in notes
    assert sum(row[charts.Y_KEY] for row in spec.rows) == 20.0


def test_a_numeric_column_axis_is_bucketed_into_bands() -> None:
    rows = [{"label": "Movie", "year": 1970 + index} for index in range(20)]
    spec = charts.heat_matrix(rows, "label", "year", bins=5)
    assert "year bucketed into 5 bands" in " ".join(spec.notes)
    assert sum(row[charts.Y_KEY] for row in spec.rows) == 20.0
    assert len({row["col"] for row in spec.rows}) <= 5


def test_a_heat_map_of_nothing_is_reported() -> None:
    spec = charts.heat_matrix([], "label", "genre")
    assert spec.is_empty is True
    assert "No rows to chart" in spec.note_text()


# ---------------------------------------------------------------------------------------
# summaries
# ---------------------------------------------------------------------------------------


def test_numeric_summary_describes_one_field() -> None:
    summary = charts.numeric_summary(MOVIE_ROWS, "year")
    assert summary == {"field": "year", "count": 20, "min": 1970, "max": 1989, "mean": 1979.5}
    assert charts.numeric_summary([{"a": "x"}], "a") == {
        "field": "a",
        "count": 0,
        "min": None,
        "max": None,
        "mean": None,
    }
    assert charts.numeric_summary([], "a")["count"] == 0


def test_top_categories_ranks_by_count_then_name() -> None:
    rows = [{"g": "B"}, {"g": "A"}, {"g": "A"}, {"g": None}]
    assert charts.top_categories(rows, "g") == [("A", 2), ("(blank)", 1), ("B", 1)]
    assert len(charts.top_categories([{"g": f"X{i}"} for i in range(50)], "g", limit=200)) == 50
    assert len(charts.top_categories([{"g": f"X{i}"} for i in range(500)], "g", limit=999)) == (
        charts.MAX_GROUPS
    )


# ---------------------------------------------------------------------------------------
# caps are the point, not an accident
# ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, 0, -5, charts.MAX_GROUPS + 100])
def test_every_group_axis_respects_its_limits(limit: int) -> None:
    rows = [{"g": f"G{index}", "year": 1970 + index} for index in range(400)]
    spec = charts.bar_chart(rows, "g", limit=limit)
    assert 1 <= len(spec.rows) <= charts.MAX_GROUPS

    trend = charts.trend_chart(rows, "g", limit=limit)
    assert 1 <= len(trend.rows) <= charts.MAX_GROUPS

    heat = charts.heat_matrix(rows, "g", "g", top_rows=limit, top_cols=limit)
    # an axis that is cut short gains one "(other)" bucket, so every record is still counted
    assert 1 <= len({row["row"] for row in heat.rows}) <= charts.MAX_GROUPS + 1
    assert 1 <= len({row["col"] for row in heat.rows}) <= charts.MAX_GROUPS + 1
    assert sum(row[charts.Y_KEY] for row in heat.rows) == 400.0


def test_the_row_cap_applies_to_graph_rows_too() -> None:
    graph = GraphData()
    for index in range(charts.MAX_CHART_ROWS + 10):
        graph.add_node(Node(id=f"n{index}", labels=["Movie"], properties={}))
    assert len(charts.node_rows_from_graph(graph)) == charts.MAX_CHART_ROWS
    rows, _notes = charts.rows_from_graph(graph, include="nodes", cap=10)
    assert len(rows) == 10

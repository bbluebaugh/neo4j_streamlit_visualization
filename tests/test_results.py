"""Coercion: driver records become plain, displayable, JSON-safe data.

The driver's own ``Node``/``Relationship``/``Path`` objects are tied to a session and
carry private machinery; everything the UI touches is a ``NodeRecord`` /
``RelationshipRecord`` / plain value, so the table, the graph and the export paths never
see a driver object.
"""

from __future__ import annotations

import fakes

from app.db import results as R


def alice() -> fakes.FakeNode:
    return fakes.node("1", ("Person",), name="Alice", age=30)


def bob() -> fakes.FakeNode:
    return fakes.node("2", ("Person",), name="Bob")


def test_a_node_becomes_a_plain_record() -> None:
    value = R.coerce_value(alice())
    assert isinstance(value, R.NodeRecord)
    assert value.id == "1"
    assert value.labels == ["Person"]
    assert value.properties == {"name": "Alice", "age": 30}
    assert value.as_row()["labels"] == ["Person"]


def test_a_relationship_remembers_its_endpoints() -> None:
    value = R.coerce_value(fakes.rel("10", "KNOWS", start="1", end="2", since=2019))
    assert isinstance(value, R.RelationshipRecord)
    assert (value.id, value.start, value.end, value.type) == ("10", "1", "2", "KNOWS")
    assert value.properties == {"since": 2019}


def test_a_path_is_split_into_nodes_and_relationships() -> None:
    value = R.coerce_value(fakes.path(alice(), fakes.rel("10", start="1", end="2"), bob()))
    assert isinstance(value, R.PathRecord)
    assert [node.id for node in value.nodes] == ["1", "2"]
    assert [edge.id for edge in value.relationships] == ["10"]


def test_scalars_pass_through_and_containers_are_walked() -> None:
    """Spatial/temporal types stay untouched: only graph entities are flattened."""
    assert R.coerce_value(3) == 3
    assert R.coerce_value(None) is None
    assert R.coerce_value(True) is True
    assert R.coerce_value([alice(), bob()]) == [R.coerce_value(alice()), R.coerce_value(bob())]
    assert R.coerce_value({"n": alice()}) == {"n": R.coerce_value(alice())}


def test_to_result_is_a_table_of_coerced_values() -> None:
    result = R.to_result([{"n": alice(), "count": 2}], ["n", "count"], elapsed_ms=12.5)
    assert result.columns == ["n", "count"]
    assert isinstance(result.rows[0][0], R.NodeRecord)
    assert result.rows[0][1] == 2
    assert result.record_count == 1
    assert result.column_count == 2
    assert not result.is_empty
    assert "ms" in result.elapsed_label


def test_an_empty_result_is_still_a_result() -> None:
    result = R.to_result([], ["a"])
    assert result.is_empty
    assert result.rows == []
    assert result.truncated is False
    assert result.truncated_note == ""


def test_the_row_cap_truncates_and_says_so() -> None:
    result = R.to_result([{"a": index} for index in range(5)], ["a"], row_cap=2)
    assert len(result.rows) == 2
    assert result.truncated is True
    assert result.record_count >= 5
    assert "5" in result.truncated_note


def test_cell_and_to_dicts_feed_the_table_tab() -> None:
    result = R.to_result([{"a": 1, "n": alice()}], ["a", "n"])
    assert result.cell(0, 0) == 1
    assert isinstance(result.cell(0, 1), R.NodeRecord)
    assert result.to_dicts()[0]["a"] == 1
    assert result.to_dicts()[0]["n"].id == "1"


def test_counters_become_a_one_line_summary() -> None:
    summary = fakes.FakeSummary({"nodes_created": 3, "properties_set": 5})
    counters = R.counters_from_summary(summary)
    assert counters == {"nodes-created": 3, "properties-set": 5}
    text = R.summarize_counters(counters)
    assert "3 nodes created" in text
    assert R.summarize_counters({}) == "no changes"


def test_counters_that_are_all_zero_report_no_changes() -> None:
    counters = R.counters_from_summary(fakes.FakeSummary({"nodes_created": 0, "nodes_deleted": 0}))
    assert R.summarize_counters(counters) == "no changes"
    assert R.counters_from_summary(fakes.FakeSummary()) == {}


def test_notifications_become_one_line_warnings() -> None:
    summary = fakes.FakeSummary(
        notifications=[fakes.FakeNotification(description="The label is not in the schema.")]
    )
    notes = R.notifications_from_summary(summary)
    assert notes == [
        "WARNING Neo.ClientNotification.Statement.UnknownLabelWarning: "
        "The label is not in the schema. (line 1)"
    ]
    assert R.notifications_from_summary(fakes.FakeSummary()) == []


def test_records_to_graph_collects_nodes_and_relationships() -> None:
    """``run_read_query`` hands the graph builder coerced rows, never driver objects."""
    result = R.to_result(
        [
            {
                "start_node": alice(),
                "relationship": fakes.rel("10", start="1", end="2"),
                "end_node": bob(),
            }
        ],
        ["start_node", "relationship", "end_node"],
    )
    node_rows, rel_rows = R.records_to_graph(result.rows)
    assert {row["id"] for row in node_rows} == {"1", "2"}
    assert rel_rows[0]["id"] == "10"
    assert (rel_rows[0]["start"], rel_rows[0]["end"]) == ("1", "2")


def test_records_to_graph_deduplicates_by_element_id() -> None:
    rows = R.to_result([{"a": alice()}, {"b": alice()}], ["a"]).rows
    node_rows, _ = R.records_to_graph(rows)
    assert len(node_rows) == 1


def test_a_relationship_without_its_endpoints_contributes_nothing() -> None:
    """A bare ``RETURN r`` cannot be drawn: label-less endpoint stubs are dropped."""
    rows = R.to_result([{"r": fakes.rel("10", start="1", end="2")}], ["r"]).rows
    node_rows, rel_rows = R.records_to_graph(rows)
    assert node_rows == []
    assert rel_rows == []


def test_a_relationship_is_kept_once_its_endpoints_are_known() -> None:
    rows = R.to_result(
        [{"r": fakes.rel("10", start="1", end="2")}, {"a": alice()}, {"b": bob()}], ["r", "a", "b"]
    ).rows
    node_rows, rel_rows = R.records_to_graph(rows)
    assert {row["id"] for row in node_rows} == {"1", "2"}
    assert [row["id"] for row in rel_rows] == ["10"]


def test_paths_expand_into_their_members() -> None:
    rows = R.to_result(
        [{"p": fakes.path(alice(), fakes.rel("10", start="1", end="2"), bob())}], ["p"]
    ).rows
    node_rows, rel_rows = R.records_to_graph(rows)
    assert len(node_rows) == 2
    assert len(rel_rows) == 1


def test_scalars_in_a_result_add_nothing_to_the_graph() -> None:
    rows = R.to_result([{"n": 1, "s": "text", "nil": None}], ["n", "s", "nil"]).rows
    node_rows, rel_rows = R.records_to_graph(rows)
    assert node_rows == [] and rel_rows == []

"""Cypher builders and the read path.

Two rules bind this module.  Every generated statement is a single, read-only statement
(the safety screen in ``core.safety`` judges the builders' own output), and every
identifier is back-ticked, so a label named ``Person`` - or ``a``b`` - cannot rewrite the
query.  ``run_read_query`` is the only way the app talks to the server: READ access,
timeout, parameter defaults and the row cap are applied there, once.
"""

from __future__ import annotations

import fakes
import pytest

from app.core import safety
from app.core.graph import GraphData
from app.db import queries as Q

READ_ONLY_KINDS = {"read", "procedure", "schema"}


def driver_with(table: dict[str, fakes.Statement], sessions: int = 6) -> fakes.FakeDriver:
    """A driver handing out ``sessions`` sessions, all answering from the same table."""
    return fakes.FakeDriver([fakes.FakeSession(dict(table)) for _ in range(sessions)])


def sample_table() -> dict[str, fakes.Statement]:
    alice = fakes.node("1", ("Person",), name="Alice")
    bob = fakes.node("2", ("Person",), name="Bob")
    knows = fakes.rel("10", "KNOWS", start="1", end="2")
    return {
        "MATCH (n:`Person`)": [
            fakes.FakeRecord({"node": alice}),
            fakes.FakeRecord({"node": bob}),
        ],
        "elementId": [
            fakes.FakeRecord(
                {
                    "seed": alice,
                    "other": bob,
                    "relationship": knows,
                    "start_node": alice,
                    "end_node": bob,
                    "id": "10",
                }
            )
        ],
    }


# ---- quoting ------------------------------------------------------------------------


def test_identifiers_and_strings_are_quoted() -> None:
    assert Q.quote_identifier("Person") == "`Person`"
    assert Q.quote_identifier("a`b") == "`a``b`"
    assert Q.quote_string("O'Brien") == "'O\\'Brien'"
    assert Q.quote_string("a\\b") == "'a\\\\b'"


def test_matchers_render_patterns_not_lists() -> None:
    assert Q.label_matcher(["Person", "City"]) == ":`Person`|`City`"
    assert Q.label_matcher("Person") == ":`Person`"
    assert Q.label_matcher([]) == ""
    assert Q.label_matcher(None) == ""
    assert Q.relationship_matcher(["KNOWS"]) == "r:`KNOWS`"
    assert Q.relationship_matcher([]) == "r"


# ---- builders -----------------------------------------------------------------------


def test_node_sample_pages_and_clamps() -> None:
    sample = Q.node_sample_cypher("Person", limit=10, skip=20)
    assert "MATCH (n:`Person`)" in sample
    assert "SKIP 20 LIMIT 10" in sample
    assert ";" not in Q.node_sample_cypher()
    assert "a``b" in Q.node_sample_cypher("a`b")
    assert "LIMIT 1000" in Q.node_sample_cypher(limit=99999)
    assert "LIMIT 1" in Q.node_sample_cypher(limit=0)


def test_relationship_sample_returns_the_endpoints() -> None:
    """Drawing an edge needs its endpoints, so the sample returns all three parts."""
    sample = Q.relationship_sample_cypher("KNOWS", limit=5)
    assert "RETURN a AS start_node, r AS relationship, b AS end_node" in sample
    assert "[r:`KNOWS`]" in sample


def test_neighbourhood_expands_by_depth() -> None:
    statement = Q.neighbourhood_cypher(["1", "2"], depth=2, types=["KNOWS"], node_cap=40)
    assert "$ids" in statement
    assert "LIMIT 40" in statement
    assert "*1..2]" in statement
    assert "*1..5]" in Q.neighbourhood_cypher(["1"], depth=99)
    assert "[r:`KNOWS`*1..1]" in Q.neighbourhood_cypher(["1"], types=["KNOWS"])
    assert "[r*1..1]" in Q.neighbourhood_cypher(["1"])


def test_subgraph_around_is_two_capped_statements() -> None:
    statements = Q.subgraph_around(["1", "O'Brien"], depth=2, node_cap=50, edge_cap=90)
    assert len(statements) == 2
    assert "'O\\'Brien'" in statements[0]
    assert "LIMIT 50" in statements[0]
    assert "LIMIT 90" in statements[1]
    assert Q.subgraph_around([], node_cap=10, edge_cap=10) == []


def test_schema_flavoured_builders() -> None:
    assert "n.`name` IS NOT NULL" in Q.property_values_cypher("Person", "name")
    assert "LIMIT 25" in Q.property_values_cypher("Person", "name")
    assert "OPTIONAL MATCH (n)-[r]-()" in Q.label_counts_cypher("Person")
    assert "type(r) AS type" in Q.top_relationships_cypher(5)
    assert "LIMIT 5" in Q.top_relationships_cypher(5)
    assert Q.MAX_BUILT_DEPTH == 5


def test_the_insight_statements_are_read_only_and_single() -> None:
    insights = Q.insights_statements()
    assert len(insights) >= 6
    assert all(isinstance(statement, str) for statement in insights.values())
    for title, statement in insights.items():
        assert safety.classify_statement(statement) in READ_ONLY_KINDS, title
        assert len(safety.split_statements(statement)) == 1, title


def test_built_statements_pass_their_own_safety_screen() -> None:
    built = [
        Q.node_sample_cypher("Person"),
        Q.relationship_sample_cypher("KNOWS"),
        Q.neighbourhood_cypher(["1"], depth=3, types=["KNOWS", "LIVES_IN"]),
        *Q.subgraph_around(["1"], depth=2, node_cap=10, edge_cap=10),
        Q.property_values_cypher("Person", "name"),
        Q.label_counts_cypher("Person"),
        Q.top_relationships_cypher(5),
    ]
    for statement in built:
        assert safety.classify_statement(statement) in READ_ONLY_KINDS, statement
        assert len(safety.split_statements(statement)) == 1, statement


def test_default_parameters_are_json_ready() -> None:
    assert isinstance(Q.DEFAULT_PARAMETERS, dict)
    assert "limit" in Q.DEFAULT_PARAMETERS


# ---- the read path ------------------------------------------------------------------


def test_run_read_query_returns_a_plain_table(make_settings) -> None:
    settings = make_settings()
    session = fakes.FakeSession(sample_table())
    driver = fakes.FakeDriver([session])
    result = Q.run_read_query(driver, settings, "MATCH (n:`Person`) RETURN n AS node LIMIT 10")
    assert len(result.rows) == 2
    assert result.rows[0][0].id == "1"
    assert result.columns == ["node"]
    assert result.elapsed_ms > 0
    assert result.record_count == 2


def test_the_session_is_closed_and_the_driver_is_left_to_the_registry(make_settings) -> None:
    """Holding a live cursor across Streamlit reruns is the bug this layer exists to kill."""
    session = fakes.FakeSession(sample_table())
    driver = fakes.FakeDriver([session])
    Q.run_read_query(driver, make_settings(), "MATCH (n:`Person`) RETURN n AS node")
    assert session.closed
    assert driver.sessions_opened == 1
    assert not driver.closed


def test_run_read_query_uses_read_access_and_the_configured_timeout(make_settings) -> None:
    settings = make_settings()
    session = fakes.FakeSession(sample_table())
    driver = fakes.FakeDriver([session])
    Q.run_read_query(driver, settings, "MATCH (n:`Person`) RETURN n AS node")
    assert session.session_kwargs["default_access_mode"] == "READ"
    assert session.runs[-1][1]["timeout"] == settings.query_timeout_secs
    assert session.runs[-1][1]["limit"] == Q.DEFAULT_PARAMETERS["limit"]


def test_a_write_session_appears_only_when_read_only_is_off(make_settings) -> None:
    session = fakes.FakeSession(sample_table())
    driver = fakes.FakeDriver([session])
    Q.run_read_query(driver, make_settings(readonly=False), "MATCH (n:`Person`) RETURN n AS node")
    assert session.session_kwargs["default_access_mode"] == "WRITE"


def test_explicit_parameters_and_timeout_override_the_defaults(make_settings) -> None:
    session = fakes.FakeSession(sample_table())
    driver = fakes.FakeDriver([session])
    Q.run_read_query(
        driver,
        make_settings(),
        "MATCH (n:`Person`) RETURN n AS node",
        {"x": 1},
        timeout=3.5,
        row_cap=1,
    )
    assert session.runs[-1][1]["x"] == 1
    assert session.runs[-1][1]["timeout"] == 3.5
    assert session.runs[-1][1].get("limit") is None


def test_the_row_cap_is_applied_to_the_result(make_settings) -> None:
    result = Q.run_read_query(
        driver_with(sample_table()),
        make_settings(),
        "MATCH (n:`Person`) RETURN n AS node",
        row_cap=1,
    )
    assert len(result.rows) == 1
    assert result.truncated is True


def test_a_query_error_propagates_for_the_ui_to_classify(make_settings) -> None:
    """The Cypher tab renders a classified error; swallowing it here would hide it."""
    driver = driver_with({})
    with pytest.raises(fakes.Neo4jError):
        Q.run_read_query(driver, make_settings(), "MATCH (n:Missing) RETURN n")


def test_run_graph_query_merges_its_statements_into_one_graph(make_settings) -> None:
    built = Q.run_graph_query(
        driver_with(sample_table()),
        make_settings(),
        Q.subgraph_around(["1"], node_cap=300, edge_cap=800),
    )
    assert isinstance(built, GraphData)
    assert {node.id for node in built.nodes} == {"1", "2"}
    assert built.edge_count == 1
    assert built.is_truncated is False


def test_run_graph_query_without_statements_is_empty(make_settings) -> None:
    assert Q.run_graph_query(driver_with(sample_table()), make_settings(), []).is_empty

"""The Cypher safety screen: it runs before the driver, so the rules are string-aware."""

from __future__ import annotations

import pytest

from app.core.safety import (
    SafetyVerdict,
    check_statement,
    classify_statement,
    is_read_only,
    parameter_names,
    procedure_names,
    read_only_suggestions,
    refusal_message,
    split_statements,
    strip_comments,
    write_keywords,
)

READ_CASES = [
    "MATCH (n) RETURN n",
    "MATCH (n) WHERE n.x = 1 RETURN n",
    "MATCH (n) // CREATE (m)\nRETURN n",
    'MATCH (n) WHERE n.s = "CREATE x" RETURN n',
    "MATCH (n) RETURN n;",
    "CALL db.labels()",
    "CALL gds.graph.list()",
    "SHOW CONSTRAINTS",
    "PROFILE MATCH (n) RETURN n",
]

WRITE_CASES = [
    "CREATE (n:P)",
    "MERGE (n:P {x: 1}) RETURN n",
    "MATCH (n) SET n.x = 1",
    "MATCH (n) REMOVE n.x",
    "MATCH (n) DELETE n",
    "MATCH (n) DETACH DELETE n",
    "GRANT SHOW PLANS",
    "FOREACH (x IN [1] | SET x.y = 1)",
    "LOAD CSV WITH HEADERS FROM 'file:///x.csv' AS row CREATE (:N)",
    "CALL { MATCH (n) CREATE (m) } RETURN m",
    "CALL { CREATE (n) } IN TRANSACTIONS OF 10 ROWS",
]


@pytest.mark.parametrize("cypher", READ_CASES)
def test_read_statements_are_classified_as_read_only(cypher: str) -> None:
    verdict = check_statement(cypher)
    assert verdict.allowed is True
    assert is_read_only(cypher) is True
    assert verdict.reason == "Read-only statement."


@pytest.mark.parametrize("cypher", WRITE_CASES)
def test_write_statements_are_refused_before_they_reach_the_server(cypher: str) -> None:
    verdict = check_statement(cypher)
    assert verdict.allowed is False
    assert is_read_only(cypher) is False
    assert verdict.kind == "write"


def test_a_write_is_named_by_its_keyword() -> None:
    assert check_statement("MATCH (n) SET n.x = 1").keyword == "SET"
    assert check_statement("MATCH (n) DETACH DELETE n").keyword == "DETACH"
    assert "SET is a write keyword" in check_statement("MATCH (n) SET n.x = 1").reason


def test_comments_and_string_literals_never_count_as_writes() -> None:
    assert classify_statement("MATCH (n) // CREATE (m)\nRETURN n") == "read"
    assert classify_statement('MATCH (n) WHERE n.s = "CREATE x" RETURN n') == "read"


@pytest.mark.parametrize(
    ("cypher", "kind"),
    [
        ("MATCH (n) RETURN n", "read"),
        ("SHOW CONSTRAINTS", "schema"),
        ("PROFILE MATCH (n) RETURN n", "schema"),
        ("CREATE (n)", "write"),
        ("", "empty"),
        ("   ", "empty"),
        ("// only a comment", "empty"),
        ("RETURN 1 AS a; CREATE (n)", "multi"),
    ],
)
def test_classification_vocabulary(cypher: str, kind: str) -> None:
    assert classify_statement(cypher) == kind


def test_procedures_outside_the_read_allow_list_are_refused() -> None:
    verdict = check_statement("CALL dbms.showCurrentUser()")
    assert verdict.allowed is False
    assert verdict.kind == "procedure"
    assert "allow-list" in verdict.reason


def test_known_write_procedures_are_refused_as_writes() -> None:
    verdict = check_statement("CALL apoc.merge.node(['P'],{n:1})")
    assert verdict.allowed is False
    assert verdict.kind == "write"
    assert "write procedure" in verdict.reason


def test_multi_statement_input_is_refused_as_a_class_of_its_own() -> None:
    """The driver rejects multi-statement strings; saying so beats a cryptic server error."""
    verdict = check_statement("RETURN 1 AS a; CREATE (n)")
    assert verdict.allowed is False
    assert verdict.kind == "multi"
    assert "one statement" in verdict.reason


@pytest.mark.parametrize("cypher", ["", "   ", "// nothing here"])
def test_empty_input_is_refused_as_empty(cypher: str) -> None:
    verdict = check_statement(cypher)
    assert verdict.allowed is False
    assert verdict.kind == "empty"


def test_readonly_false_lets_writes_through() -> None:
    """Escape hatch for a scratch database; the operator opted in via the environment."""
    assert check_statement("CREATE (n)").allowed is False
    assert check_statement("CREATE (n)", readonly=False).allowed is True


def test_verdict_carries_the_statement_it_judged() -> None:
    verdict = check_statement("MATCH (n)\nRETURN n")
    assert isinstance(verdict, SafetyVerdict)
    assert "MATCH (n)" in verdict.statement
    assert verdict.suggestions == ()


def test_refusal_message_explains_and_advises() -> None:
    verdict = check_statement("CREATE (n)")
    message = refusal_message(verdict)
    assert message.startswith("**Refused before sending:**")
    assert "CREATE" in message
    assert "CREATE (n)" in message
    assert "What to do instead:" in message
    for line in read_only_suggestions():
        assert line in message


def test_suggestions_name_the_opt_out_switch() -> None:
    suggestions = read_only_suggestions()
    assert isinstance(suggestions, tuple)
    assert suggestions
    assert any("NEO4J_READONLY=false" in line for line in suggestions)


def test_parameter_names_are_listed_in_first_use_order() -> None:
    assert parameter_names("MATCH (n {x: $limit, y: $skip}) RETURN $limit, $other") == [
        "limit",
        "skip",
        "other",
    ]
    assert parameter_names("MATCH (n) RETURN n") == []


def test_write_keywords_are_found_in_code_not_in_strings() -> None:
    assert write_keywords("MATCH (n) SET n.x = 1") == ["SET"]
    assert write_keywords("MATCH (n) RETURN n") == []
    assert classify_statement("RETURN 'SET' AS s") == "read"


def test_procedure_names_are_dotted_and_lower_cased() -> None:
    assert procedure_names("CALL db.labels() YIELD label RETURN label") == ["db.labels"]


def test_strip_comments_blanks_comments_and_literals_and_keeps_the_shape() -> None:
    """Masking keeps every character position, so keyword offsets stay meaningful: comments
    and string literals are replaced with spaces, quotes and newlines survive."""
    text = "MATCH (n) // CREATE (m)\nRETURN 'a // b' AS s"
    stripped = strip_comments(text)
    assert "CREATE" not in stripped
    assert "a // b" not in stripped
    assert len(stripped) == len(text)
    assert stripped.count("\n") == 1
    assert "'" in stripped
    assert stripped.startswith("MATCH (n)")


def test_split_statements_ignores_semicolons_inside_strings() -> None:
    assert split_statements("MATCH (n) RETURN n; RETURN 'a;b' AS s;;") == [
        "MATCH (n) RETURN n",
        "RETURN 'a;b' AS s",
    ]
    assert split_statements("") == []

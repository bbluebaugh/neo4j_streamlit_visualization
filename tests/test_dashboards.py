"""The shape of a saved dashboard: names, caps, JSON round trip, and the no-secrets rule.

These tests never touch Neo4j or Streamlit - :mod:`app.core.dashboards` is plain data, and
the storage layer (:mod:`app.db.dashboards`) is tested separately.
"""

from __future__ import annotations

import pytest

from app.core import dashboards as db


def document(**changes: object) -> dict[str, object]:
    """A valid document with *changes* applied on top."""
    base = {
        db.KEY_VERSION: db.VERSION,
        db.KEY_NAME: "Ratings by genre",
        db.KEY_QUERY: "MATCH (m:Movie) RETURN m.title AS title",
        db.KEY_PARAMETERS: {"limit": 25},
        db.KEY_CHART: {"kind": "bar", "aggregate": "avg", "value_field": "rating"},
        db.KEY_THEME: {"preset": "warm"},
        db.KEY_NOTES: "top 20",
        db.KEY_TAB: "Charts",
    }
    base.update(changes)
    return base


# ---------------------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------------------


def test_a_name_is_one_line_of_text() -> None:
    assert db.normalise_name("  Sales   Report \t2024 ") == "Sales Report 2024"
    assert db.normalise_name("line\x00break\x07here").split() == ["line", "break", "here"]
    assert db.normalise_name(None) == ""


def test_names_that_cannot_be_saved_are_refused() -> None:
    assert db.is_dashboard_name("Ratings") is True
    assert db.is_dashboard_name("   ") is False
    assert db.is_dashboard_name("x" * (db.MAX_NAME_CHARS + 1)) is False

    with pytest.raises(db.DashboardError, match="needs a name"):
        db.document_from_state("  ", "MATCH (n) RETURN n")
    with pytest.raises(db.DashboardError, match="limited to"):
        db.document_from_state("x" * 400, "MATCH (n) RETURN n")


def test_a_name_keys_case_insensitively() -> None:
    assert db.lookup_key("  Sales Report ") == "sales report"
    assert db.document_from_state_matches(document(), "RATINGS BY GENRE") is True
    assert db.document_from_state_matches(document(), "something else") is False
    assert db.document_from_state_matches(document(), "   ") is False


# ---------------------------------------------------------------------------------------
# building
# ---------------------------------------------------------------------------------------


def test_a_document_holds_the_view_and_nothing_else() -> None:
    made = db.document_from_state(
        "Ratings by genre",
        "MATCH (m:Movie)\nRETURN m.imdbRating",
        {"limit": 25},
        {"kind": "bar", "aggregate": "avg", "value_field": "rating"},
        {"preset": "warm"},
        notes="top 20",
    )
    assert made[db.KEY_VERSION] == db.VERSION
    assert made[db.KEY_NAME] == "Ratings by genre"
    assert made[db.KEY_PARAMETERS] == {"limit": 25}
    assert made[db.KEY_CHART]["aggregate"] == "avg"
    assert made[db.KEY_THEME] == {"preset": "warm"}
    assert made[db.KEY_TAB] == "Charts"
    assert set(made) == set(db.defaults())


def test_an_empty_view_is_refused_with_a_hint() -> None:
    with pytest.raises(db.DashboardError, match="no query"):
        db.document_from_state("Empty", "   \n  ")


def test_everything_is_capped() -> None:
    made = db.document_from_state(
        "Big",
        "MATCH (n) RETURN n" * 4000,
        {f"p{index}": index for index in range(db.MAX_PARAMETER_KEYS + 30)},
        {"field": "text" * db.MAX_TEXT_VALUE_CHARS},
    )
    assert len(made[db.KEY_QUERY]) <= db.MAX_QUERY_CHARS
    assert len(made[db.KEY_PARAMETERS]) == db.MAX_PARAMETER_KEYS
    assert len(made[db.KEY_CHART]["field"]) <= db.MAX_TEXT_VALUE_CHARS


def test_an_oversized_document_is_refused() -> None:
    huge = {f"colour{index}": "#00b2a9" for index in range(20_000)}
    with pytest.raises(db.DashboardError, match="larger than"):
        db.document_from_state("Huge", "MATCH (n) RETURN n", {}, {"overrides": huge}, huge)


def test_a_document_never_holds_a_credential() -> None:
    for _label, chart, parameters in (
        ("chart password", {"password": "hunter2"}, {}),
        ("settings key", {}, {"NEO4J_PASSWORD": "hunter2"}),
        ("api key", {"settings": {"api_key": "abc"}}, {}),
    ):
        with pytest.raises(db.DashboardError, match="credentials"):
            db.document_from_state("Leaky", "MATCH (n) RETURN n", parameters, chart)

    with pytest.raises(db.DashboardError, match="credentials"):
        db.document_from_state(
            "Leaky", "MATCH (n) RETURN n", {}, {}, notes="see neo4j+s://user:pw@host.db"
        )


def test_a_plain_view_passes_the_credential_check() -> None:
    made = db.document_from_state(
        "Fine",
        "MATCH (m:Movie) WHERE m.title CONTAINS $text RETURN m",
        {"text": "Babel", "limit": 10},
        {"kind": "scatter", "x_field": "year", "y_field": "rating"},
        {"preset": "cool", "background": "#14161a"},
    )
    assert made[db.KEY_PARAMETERS] == {"text": "Babel", "limit": 10}


# ---------------------------------------------------------------------------------------
# json safety
# ---------------------------------------------------------------------------------------


def test_a_round_trip_is_exact() -> None:
    made = document()
    text = db.encode(made)
    assert text == db.encode(db.decode(text))
    assert db.decode(text) == made


def test_junk_decodes_to_an_empty_document() -> None:
    assert db.decode(None) == db.defaults()
    assert db.decode("not json") == db.defaults()
    assert db.decode('["a", "b"]') == db.defaults()
    assert db.decode('{"' + "x" * db.MAX_DOCUMENT_CHARS + '": 1}') == db.defaults()
    assert db.decode("123") == db.defaults()


def test_a_document_from_a_newer_version_is_readable_and_says_so() -> None:
    raw = document(**{db.KEY_VERSION: db.VERSION + 3, "future_field": {"a": 1}})
    clean, problems = db.validate_document(raw)
    assert clean[db.KEY_QUERY] == raw[db.KEY_QUERY]
    assert "future_field" not in clean
    assert any("newer version" in note for note in problems)


def test_a_document_with_no_query_is_reported_not_raised() -> None:
    clean, problems = db.validate_document({db.KEY_NAME: "Broken", db.KEY_QUERY: "  "})
    assert clean[db.KEY_NAME] == "Broken"
    assert any("no query" in note for note in problems)


def test_a_foreign_document_degrades_to_its_useful_part() -> None:
    clean = db.normalise_document(
        {
            "name": "  Foreign  doc ",
            "query": "MATCH (n) RETURN n",
            "parameters": ["not", "a", "map"],
            "chart": None,
            "theme": "warm",
            "tab": "Nope",
            "notes": 42,
        }
    )
    assert clean[db.KEY_NAME] == "Foreign doc"
    assert clean[db.KEY_PARAMETERS] == {}
    assert clean[db.KEY_CHART] == {}
    assert clean[db.KEY_THEME] == {}
    assert clean[db.KEY_TAB] == db.DEFAULT_TAB
    assert clean[db.KEY_NOTES] == "42"


def test_secrets_are_dropped_from_a_foreign_document() -> None:
    raw = document()
    raw[db.KEY_CHART] = {"kind": "bar", "password": "hunter2", "settings": {"token": "abc"}}
    clean, problems = db.validate_document(raw)
    assert "password" not in clean[db.KEY_CHART]
    assert "token" not in clean[db.KEY_CHART]["settings"]
    assert any("credential-looking" in note for note in problems)


def test_odd_values_become_text_and_deep_ones_are_dropped() -> None:
    class Labelled:
        def __str__(self) -> str:
            return "1990-05-04"

    nested: dict[str, object] = {"a": 1}
    for _ in range(db.MAX_CHART_DEPTH + 4):
        nested = {"deeper": nested}

    clean = db.normalise_document(
        {
            "name": "Odd",
            "query": "MATCH (n) RETURN n",
            "chart": {
                "field": Labelled(),
                "nan": float("nan"),
                "deep": nested,
                "many": list(range(900)),
            },
        }
    )
    assert clean[db.KEY_CHART]["field"] == "1990-05-04"
    assert clean[db.KEY_CHART]["nan"] is None
    assert clean[db.KEY_CHART]["many"][:2] == [0, 1]
    assert len(clean[db.KEY_CHART]["many"]) == 500
    text = db.encode(clean)
    assert "deep" in text  # encodes without raising, which is the point


# ---------------------------------------------------------------------------------------
# for the picker
# ---------------------------------------------------------------------------------------


def test_the_summary_reads_like_a_chart_title() -> None:
    assert db.summarise(document()) == "bar · avg of rating · 1 parameter(s)"
    assert db.summarise({db.KEY_TAB: "Table"}) == "Table"
    assert db.summarise({db.KEY_CHART: {"kind": "heat", "row_field": "genre"}}) == "heat"


def test_the_preview_is_the_first_line_of_the_query() -> None:
    assert db.describe_document(document()) == "MATCH (m:Movie) RETURN m.title AS title"
    long_query = "MATCH (n:" + "x" * 200 + ") RETURN n"
    preview = db.describe_document({db.KEY_QUERY: long_query})
    assert preview.endswith("...")
    assert len(preview) <= 90
    assert db.describe_document({db.KEY_QUERY: "\n\n  "}) == ""


def test_notes_tell_you_what_a_saved_view_carries() -> None:
    notes = db.problems_for(document())
    assert any("colours" in note for note in notes)
    assert any("parameter" in note for note in notes)
    assert db.problems_for(db.defaults()) == ["This dashboard has no query."]


def test_facts_about_a_view_are_not_reported_as_faults() -> None:
    problems, facts = db.notes_for(document())
    assert problems == []
    assert facts == [
        "It carries its own colours.",
        "1 parameter value(s) are stored with it.",
    ]

    damaged = db.normalise_document({db.KEY_NAME: "Bare", db.KEY_VERSION: 99})
    problems, facts = db.notes_for(damaged)
    assert problems == [
        "Saved by a newer version of the app (format 99); some fields may be ignored.",
        "This dashboard has no query.",
    ]
    assert facts == []
    assert db.problems_for(damaged) == problems

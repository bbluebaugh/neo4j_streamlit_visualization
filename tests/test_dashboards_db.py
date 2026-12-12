"""Tests for :mod:`app.db.dashboards`: the statements, the access modes, the two write switches.

The store's job is narrow - encode a document, run a statement, decode a row - so these
tests watch exactly that: which Cypher goes out with which parameters, which access mode
the session opens in, and that a save is refused in plain Python (no session opened) when
one of the two switches is off.
"""

from __future__ import annotations

import json

import fakes
import neo4j
import pytest
from neo4j.exceptions import Forbidden

from app.core import dashboards as docs
from app.db import dashboards as store


def document(**changes: object) -> dict[str, object]:
    """A small valid document; *changes* replaces top-level keys."""
    base: dict[str, object] = {
        docs.KEY_VERSION: docs.VERSION,
        docs.KEY_NAME: "Sales",
        docs.KEY_QUERY: "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount",
        docs.KEY_PARAMETERS: {"year": 2024},
        docs.KEY_CHART: {"kind": "bar", "aggregate": "avg", "value_field": "amount"},
        docs.KEY_THEME: {},
        docs.KEY_NOTES: "",
        docs.KEY_TAB: "Charts",
    }
    base.update(changes)
    return base


def row(**changes: object) -> dict[str, object]:
    """A ``:Dashboard`` listing row holding *document* as JSON text."""
    text = changes.pop("document", None)
    base: dict[str, object] = {
        "name": "Sales",
        "key": "sales",
        "document": docs.encode(document()),
        "kind": "bar",
        "tab": "Charts",
        "query": "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount",
        "notes": "",
        "created_at": "2026-01-01T00:00:00.000000000+00:00",
        "updated_at": "2026-01-02T00:00:00.000000000+00:00",
    }
    if text is not None:
        base["document"] = text
    base.update(changes)
    return base


def writable(make_settings, **changes: object):
    """Settings with both write switches in the open position."""
    values: dict[str, object] = {"allow_dashboard_writes": True, "readonly": False}
    values.update(changes)
    return make_settings(**values)


def session_for(
    table: dict[str, fakes.Statement], counters: dict[str, int] | None = None
) -> fakes.FakeSession:
    """A session driven by *table*, handing back *counters* with its summary."""
    return fakes.FakeSession(table, summary=fakes.FakeSummary(counters or {}))


def driver_for(
    table: dict[str, fakes.Statement], counters: dict[str, int] | None = None
) -> fakes.FakeDriver:
    """A driver handing out exactly one session built from *table*."""
    return fakes.FakeDriver([session_for(table, counters)])


# ---------------------------------------------------------------------------------------
# the write switches
# ---------------------------------------------------------------------------------------


def test_saving_is_refused_until_the_writes_switch_is_on(make_settings) -> None:
    with pytest.raises(store.DashboardStoreError, match="NEO4J_ALLOW_DASHBOARD_WRITES"):
        store.require_writes(make_settings())


def test_saving_is_refused_on_a_read_only_connection(make_settings) -> None:
    settings = make_settings(allow_dashboard_writes=True, readonly=True)
    with pytest.raises(store.DashboardStoreError, match="NEO4J_READONLY=false"):
        store.require_writes(settings)


def test_the_refusal_happens_before_a_session_is_opened(make_settings) -> None:
    driver = fakes.FakeDriver([])
    with pytest.raises(store.DashboardStoreError):
        store.save_document(driver, make_settings(), document())
    with pytest.raises(store.DashboardStoreError):
        store.ensure_store(driver, make_settings(allow_dashboard_writes=True))
    with pytest.raises(store.DashboardStoreError):
        store.remove_document(driver, make_settings(), "Sales")
    assert driver.sessions_opened == 0


def test_both_switches_open_let_a_write_through(make_settings) -> None:
    settings = writable(make_settings)
    store.require_writes(settings)
    driver = driver_for({store.SAVE_STATEMENT[:20]: []})
    assert store.save_document(driver, settings, document())[docs.KEY_NAME] == "Sales"


# ---------------------------------------------------------------------------------------
# saving
# ---------------------------------------------------------------------------------------


def test_a_save_merges_on_the_key_and_sends_the_document_as_json(make_settings) -> None:
    settings = writable(make_settings)
    session = fakes.FakeSession(
        {store.SAVE_STATEMENT[:20]: []}, summary=fakes.FakeSummary({"nodes_created": 1})
    )
    store.save_document(fakes.FakeDriver([session]), settings, document())

    statement, params = session.runs[0]
    assert "MERGE (d:Dashboard {key: $key})" in statement
    assert "ON CREATE SET d.created_at = datetime()" in statement
    assert "d.updated_at = datetime()" in statement
    assert params["key"] == "sales"
    assert params["name"] == "Sales"
    assert params["kind"] == "bar"
    assert params["tab"] == "Charts"
    assert params["query"].startswith("MATCH (s:Sale)")
    assert json.loads(params["document"])[docs.KEY_CHART]["aggregate"] == "avg"


def test_a_write_session_is_opened_in_write_access(make_settings) -> None:
    settings = writable(make_settings)
    session = fakes.FakeSession({store.SAVE_STATEMENT[:20]: []})
    store.save_document(fakes.FakeDriver([session]), settings, document())
    assert session.session_kwargs["default_access_mode"] == neo4j.WRITE_ACCESS
    assert session.closed is True


def test_saving_two_spellings_of_a_name_targets_one_key(make_settings) -> None:
    settings = writable(make_settings)
    session = fakes.FakeSession({store.SAVE_STATEMENT[:20]: []})
    driver = fakes.FakeDriver([session, session])
    store.save_document(driver, settings, document(**{docs.KEY_NAME: "Sales"}))
    store.save_document(driver, settings, document(**{docs.KEY_NAME: "  sales  "}))
    assert [run[1]["key"] for run in session.runs] == ["sales", "sales"]


def test_a_name_that_cannot_be_stored_is_refused(make_settings) -> None:
    settings = writable(make_settings)
    driver = fakes.FakeDriver([])
    with pytest.raises(store.DashboardStoreError, match="name"):
        store.save_document(driver, settings, {docs.KEY_QUERY: "MATCH (n) RETURN n"})
    assert driver.sessions_opened == 0


def test_a_refusal_from_the_database_is_left_for_the_ui_to_classify(make_settings) -> None:
    settings = writable(make_settings)
    driver = driver_for(
        {store.SAVE_STATEMENT[:20]: fakes.forbidden("No write permission for database 'neo4j'")}
    )
    with pytest.raises(Forbidden) as caught:
        store.save_document(driver, settings, document())
    assert caught.value.code.endswith("Forbidden")


# ---------------------------------------------------------------------------------------
# listing and loading
# ---------------------------------------------------------------------------------------


def test_listing_returns_decoded_rows_and_parses_each_document_once(make_settings) -> None:
    driver = driver_for({store.LIST_STATEMENT[:24]: [row()]})
    rows = store.load_documents(driver, make_settings())

    assert len(rows) == 1
    assert rows[0]["name"] == "Sales"
    assert rows[0]["key"] == "sales"
    assert rows[0]["document"][docs.KEY_QUERY].startswith("MATCH (s:Sale)")
    assert rows[0]["summary"] == "bar · avg of amount · 1 parameter(s)"
    assert rows[0]["preview"] == "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount"
    assert rows[0]["updated_at"].startswith("2026-01-02")
    assert rows[0]["problems"] == ["1 parameter value(s) are stored with it."]


def test_listing_caps_the_rows_and_orders_them_newest_first(make_settings) -> None:
    session = fakes.FakeSession({store.LIST_STATEMENT[:24]: []})
    store.load_documents(fakes.FakeDriver([session]), make_settings(), limit=5)
    statement, params = session.runs[0]
    assert "LIMIT $limit" in statement
    assert "ORDER BY coalesce(d.updated_at, d.created_at) DESC" in statement
    assert params["limit"] == 5


def test_the_listing_limit_is_bounded_by_the_core_cap(make_settings) -> None:
    session = fakes.FakeSession({store.LIST_STATEMENT[:24]: []})
    driver = fakes.FakeDriver([session, session])
    store.load_documents(driver, make_settings(), limit=10**6)
    store.load_documents(driver, make_settings(), limit=0)
    assert [run[1]["limit"] for run in session.runs] == [docs.MAX_SAVED, 1]


def test_reads_open_a_read_access_session(make_settings) -> None:
    session = fakes.FakeSession({store.LIST_STATEMENT[:24]: []})
    store.load_documents(fakes.FakeDriver([session]), make_settings())
    assert session.session_kwargs["default_access_mode"] == neo4j.READ_ACCESS


def test_one_dashboard_is_loaded_by_its_key(make_settings) -> None:
    session = session_for({store.LOAD_STATEMENT[:24]: [row()]})
    loaded = store.load_document(fakes.FakeDriver([session]), make_settings(), "Sales")
    assert loaded is not None and loaded["name"] == "Sales"
    statement, params = session.runs[0]
    assert "WHERE d.key = $key" in statement
    assert params["key"] == "sales"


def test_a_missing_dashboard_is_none_and_an_empty_name_asks_for_nothing(make_settings) -> None:
    driver = fakes.FakeDriver([fakes.FakeSession({store.LOAD_STATEMENT[:24]: []})])
    assert store.load_document(driver, make_settings(), "Absent") is None
    idle = fakes.FakeDriver([])
    assert store.load_document(idle, make_settings(), "   ") is None
    assert idle.sessions_opened == 0


def test_a_junk_document_degrades_to_an_empty_document_with_a_note(make_settings) -> None:
    driver = driver_for({store.LIST_STATEMENT[:24]: [row(document="not json at all")]})
    rows = store.load_documents(driver, make_settings())
    assert rows[0]["document"] == {**docs.defaults(), docs.KEY_NAME: "Sales"}
    assert rows[0]["name"] == "Sales"
    assert rows[0]["problems"] == ["This dashboard has no query."]
    assert rows[0]["preview"] == "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount"


def test_counting_dashboards_is_tolerant_of_junk(make_settings) -> None:
    for value, expected in (("7", 7), (3, 3), ("plenty", 0), (None, 0)):
        driver = driver_for({store.COUNT_STATEMENT: [{"count": value}]})
        assert store.count_dashboards(driver, make_settings()) == expected
    empty = driver_for({store.COUNT_STATEMENT: []})
    assert store.count_dashboards(empty, make_settings()) == 0


# ---------------------------------------------------------------------------------------
# deleting and preparing
# ---------------------------------------------------------------------------------------


def test_deleting_reports_whether_a_node_actually_went_away(make_settings) -> None:
    settings = writable(make_settings)
    gone = fakes.FakeSession(
        {store.DELETE_STATEMENT: []}, summary=fakes.FakeSummary({"nodes_deleted": 1})
    )
    assert store.remove_document(fakes.FakeDriver([gone]), settings, "Sales") is True
    assert gone.session_kwargs["default_access_mode"] == neo4j.WRITE_ACCESS

    nothing = fakes.FakeSession({store.DELETE_STATEMENT: []}, summary=fakes.FakeSummary())
    assert store.remove_document(fakes.FakeDriver([nothing]), settings, "Sales") is False

    idle = fakes.FakeDriver([])
    assert store.remove_document(idle, settings, "  ") is False
    assert idle.sessions_opened == 0


def test_preparing_the_store_creates_the_constraint_once(make_settings) -> None:
    settings = writable(make_settings)
    session = fakes.FakeSession({store.CONSTRAINT_STATEMENT[:28]: []})
    note = store.ensure_store(fakes.FakeDriver([session]), settings)

    assert "CREATE CONSTRAINT nv_dashboard_key_unique IF NOT EXISTS" in session.last_statement()
    assert "FOR (d:Dashboard) REQUIRE d.key IS UNIQUE" in session.last_statement()
    assert "Dashboard" in note and settings.database_label in note


def test_the_statement_helpers_expose_the_reads(make_settings) -> None:
    assert store.statement_for_list() == store.LIST_STATEMENT
    assert store.statement_for_key() == store.LOAD_STATEMENT
    assert store.DASHBOARD_LABEL in store.LIST_STATEMENT
    assert store.LIST_LIMIT == docs.MAX_SAVED

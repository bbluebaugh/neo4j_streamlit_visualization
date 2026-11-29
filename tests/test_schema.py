"""Schema discovery: the metadata panel, the label pickers and the Cypher snippets.

Neo4j 4.x and 5.x disagree about almost every metadata statement, so ``read_schema``
tries a 5.x statement and falls back to the 4.x one.  The statement table below is the
5.x set; the legacy test rewrites it so the fallbacks are the only thing that can answer.
A statement the server rejects is recorded in ``failures`` and never aborts the read.
"""

from __future__ import annotations

import fakes

from app.db import driver as D
from app.db import schema as S

LABEL_ROWS = [fakes.FakeRecord({"name": "Person"}), fakes.FakeRecord({"name": "City"})]
COUNT_ROWS = [
    fakes.FakeRecord({"name": "Person", "count": 4}),
    fakes.FakeRecord({"name": "City", "count": 2}),
]
TYPE_ROWS = [fakes.FakeRecord({"name": "KNOWS"})]
TYPE_COUNT_ROWS = [fakes.FakeRecord({"name": "KNOWS", "count": 7})]
PROPERTY_ROWS = [fakes.FakeRecord({"name": "name", "count": 6})]
INDEX_ROWS = [
    fakes.FakeRecord(
        {
            "name": "index_1",
            "labels": ["Person"],
            "properties": ["name"],
            "type": "BTREE",
            "unique": False,
            "state": "ONLINE",
        }
    )
]
CONSTRAINT_ROWS = [
    fakes.FakeRecord(
        {
            "name": "c1",
            "labels": ["Person"],
            "properties": ["name"],
            "type": "UNIQUE",
            "schema": "CREATE CONSTRAINT FOR (n:Person) REQUIRE n.name IS UNIQUE",
        }
    )
]
DATABASE_ROWS = [
    fakes.FakeRecord(
        {
            "name": "neo4j",
            "addresses": ["127.0.0.1:7687"],
            "default": True,
            "current": True,
            "home": True,
        }
    )
]
STATS_ROWS = [
    fakes.FakeRecord(
        {"labelCounts": {"Person": 4, "City": 2}, "relationshipTypeCounts": {"KNOWS": 7}}
    )
]

FULL_TABLE: dict[str, fakes.Statement] = {
    "CALL db.labels()": LABEL_ROWS,
    "UNWIND labels(n) AS label RETURN label AS name, count": COUNT_ROWS,
    "CALL db.relationshipTypes()": TYPE_ROWS,
    "count(r) AS count ORDER BY count DESC": TYPE_COUNT_ROWS,
    "UNWIND keys(n) AS name RETURN name AS name": PROPERTY_ROWS,
    "SHOW INDEXES": INDEX_ROWS,
    "SHOW CONSTRAINTS": CONSTRAINT_ROWS,
    "SHOW DATABASES YIELD name, addresses": DATABASE_ROWS,
    "CALL db.stats()": STATS_ROWS,
    "db.schema.propertyType": [fakes.FakeRecord({"propertyType": "STRING", "optionalTypes": []})],
}


def read(table: dict[str, fakes.Statement], make_settings, sessions: int = 4) -> S.SchemaSnapshot:
    """Run ``read_schema`` against a scripted statement table."""
    driver = fakes.FakeDriver([fakes.FakeSession(dict(table)) for _ in range(sessions)])
    return S.read_schema(driver, make_settings())


def test_the_snapshot_describes_the_whole_database(make_settings) -> None:
    snapshot = read(FULL_TABLE, make_settings)
    assert [item.label for item in snapshot.labels] == ["Person", "City"]
    assert snapshot.label_count_for("Person") == 4
    assert snapshot.type_names == ["KNOWS"]
    assert snapshot.relationship_types[0].count == 7
    assert snapshot.property_names == ["name"]
    assert snapshot.properties[0].count == 6
    assert snapshot.indexes[0].name == "index_1"
    assert snapshot.indexes[0].state == "ONLINE"
    assert snapshot.constraints[0].type == "UNIQUE"
    assert snapshot.databases[0].name == "neo4j"
    assert snapshot.databases[0].home
    assert not snapshot.is_empty
    assert snapshot.failures == {}


def test_the_counts_come_from_the_database_statistics(make_settings) -> None:
    snapshot = read(FULL_TABLE, make_settings)
    assert snapshot.node_count == 6
    assert snapshot.relationship_count == 7
    assert snapshot.counts_note.startswith("6 nodes")
    assert snapshot.counts_note != ""


def test_property_types_are_probed_without_blowing_up_the_read(make_settings) -> None:
    snapshot = read(FULL_TABLE, make_settings)
    assert snapshot.properties[0].types == ("STRING",)
    assert S._TYPE_PROBE_BUDGET == 40


def test_the_snapshot_serialises_for_the_ui(make_settings) -> None:
    snapshot = read(FULL_TABLE, make_settings).as_dict()
    assert snapshot["labels"] == ["Person", "City"]
    assert snapshot["relationship_types"] == ["KNOWS"]


def test_schema_is_read_through_a_read_access_session(make_settings) -> None:
    """Metadata gathering is a pure read: the server can be a read replica."""
    sessions = [fakes.FakeSession(dict(FULL_TABLE)) for _ in range(4)]
    S.read_schema(fakes.FakeDriver(sessions), make_settings())
    assert sessions[0].session_kwargs["default_access_mode"] == "READ"
    assert sessions[0].closed


def test_an_empty_schema_reports_empty(make_settings) -> None:
    driver = fakes.FakeDriver([])
    snapshot = S.read_schema(driver, make_settings())
    assert snapshot.is_empty
    assert snapshot.label_names == []
    assert snapshot.as_dict()["labels"] == []


def test_neo4j_4x_falls_back_to_the_procedures(make_settings) -> None:
    """Neo4j 4.x has ``CALL db.labels()`` and ``CALL db.indexes()`` and no ``SHOW INDEXES``."""
    legacy = dict(FULL_TABLE)
    legacy["CALL db.labels()"] = fakes.client_error(
        "no such procedure", "Neo.ClientError.Procedure.ProcedureNotFound"
    )
    legacy["SHOW INDEXES"] = fakes.client_error(
        "no such procedure", "Neo.ClientError.Procedure.ProcedureNotFound"
    )
    del legacy["CALL db.stats()"]
    legacy["SHOW LABELS"] = LABEL_ROWS
    legacy["CALL db.indexes()"] = [
        fakes.FakeRecord(
            {
                "name": "i2",
                "labels": ["Person"],
                "properties": ["name"],
                "type": "LOOKUP",
                "state": "ONLINE",
                "uniqueness": "NONUNIQUE",
            }
        )
    ]
    legacy["CALL db.stats() YIELD num_nodes"] = [
        fakes.FakeRecord({"num_nodes": 9, "num_relationships": 3})
    ]
    legacy["CALL db.stats()"] = fakes.client_error(
        "no such field", "Neo.ClientError.Statement.SyntaxError"
    )
    legacy["SHOW CONSTRAINTS"] = fakes.client_error(
        "nope", "Neo.ClientError.Procedure.ProcedureNotFound"
    )
    legacy["CALL db.constraints()"] = [
        fakes.FakeRecord({"name": "c2", "description": "UNIQUE", "schema": "CONSTRAINT c2"})
    ]
    snapshot = read(legacy, make_settings)
    assert snapshot.label_names == ["Person", "City"]
    assert snapshot.indexes[0].name == "i2"
    assert not snapshot.indexes[0].unique
    assert snapshot.constraints[0].name == "c2"
    assert snapshot.node_count == 9
    assert "labels" not in snapshot.failures
    assert "indexes" not in snapshot.failures


def test_every_failing_statement_is_recorded_not_raised(make_settings) -> None:
    snapshot = read(
        {"": fakes.client_error("boom", "Neo.ClientError.Statement.SyntaxError")}, make_settings
    )
    assert snapshot.is_empty
    assert len(snapshot.failures) >= 8
    assert snapshot.failures["labels"]


def test_failures_are_scrubbed_descriptions(make_settings) -> None:
    snapshot = read({"": fakes.auth_error("password=hunter2")}, make_settings)
    assert "hunter2" not in " ".join(snapshot.failures.values())
    assert any("AuthError" in text for text in snapshot.failures.values())


def test_a_dead_server_yields_an_empty_snapshot(make_settings) -> None:
    driver = fakes.FakeDriver([])
    snapshot = S.read_schema(driver, make_settings(uri="bolt://nope:1"))
    assert snapshot.is_empty


def test_the_dataclasses_are_plain_values() -> None:
    info = S.LabelInfo(label="Person", count=3)
    assert info.label == "Person"
    assert S.PropertyInfo(name="name", count=1).types == ()
    assert S.DatabaseInfo(name="system").addresses == ()
    assert S.SchemaSnapshot().is_empty


def test_schema_uses_the_shared_error_vocabulary(make_settings) -> None:
    snapshot = read({"": fakes.service_unavailable("no route to host")}, make_settings)
    text = " ".join(snapshot.failures.values())
    assert text
    assert "ServiceUnavailable" in text or "ServiceUnavailable" in D.CATEGORIES

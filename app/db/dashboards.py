"""Storing saved dashboards as ``:Dashboard`` nodes - Cypher and nothing else.

One node per dashboard, keyed by ``d.key`` (the case-folded name) with a uniqueness
constraint on it, and the document itself in ``d.document`` as JSON text.  The few extra
properties (``name``, ``kind``, ``tab``, ``query``, the timestamps) exist only so the
browser and the picker can list dashboards without parsing every document.

Two rules:

* **Writes are opt-in, twice over.**  A save needs ``NEO4J_ALLOW_DASHBOARD_WRITES=true``
  *and* a non-read-only connection: the app opens ``READ_ACCESS`` by default, and a
  visualiser that quietly writes to a production database would be a bad tool.
  :func:`require_writes` says so in one sentence before anything is sent.
* **The document is built by :mod:`app.core.dashboards`.**  This module never assembles a
  document, never judges a name, and never inspects the theme - it encodes what it is
  given and runs statements.

The constraint is created on demand (:func:`ensure_store`); a database where the user may
not create constraints simply reports the failure through the normal error path.
"""

from __future__ import annotations

from typing import Any

import neo4j

from app.config import Settings
from app.core import dashboards as docs
from app.db import queries as queries_module
from app.db.results import counters_from_summary

__all__ = [
    "CONSTRAINT_STATEMENT",
    "DASHBOARD_LABEL",
    "DashboardStoreError",
    "count_dashboards",
    "ensure_store",
    "load_document",
    "load_documents",
    "remove_document",
    "require_writes",
    "save_document",
    "statement_for_key",
    "statement_for_list",
]

#: The label every saved dashboard carries, and the property that makes the name unique.
DASHBOARD_LABEL = "Dashboard"
KEY_PROPERTY = "key"

CONSTRAINT_NAME = "nv_dashboard_key_unique"
CONSTRAINT_STATEMENT = (
    f"CREATE CONSTRAINT {CONSTRAINT_NAME} IF NOT EXISTS "
    f"FOR (d:{DASHBOARD_LABEL}) REQUIRE d.{KEY_PROPERTY} IS UNIQUE"
)

#: Listing is capped in Cypher, so a long-lived database cannot stall the picker.
LIST_LIMIT = docs.MAX_SAVED

_STATEMENT_LIST = f"MATCH (d:{DASHBOARD_LABEL})"

LIST_STATEMENT = (
    _STATEMENT_LIST
    + " RETURN d.name AS name, d.key AS key, d.document AS document, d.kind AS kind,"
    " d.tab AS tab, d.query AS query, d.notes AS notes,"
    " toString(d.created_at) AS created_at, toString(d.updated_at) AS updated_at"
    " ORDER BY coalesce(d.updated_at, d.created_at) DESC, d.name ASC"
    " LIMIT $limit"
)

LOAD_STATEMENT = (
    _STATEMENT_LIST
    + f" WHERE d.{KEY_PROPERTY} = $key"
    + " RETURN d.name AS name, d.key AS key, d.document AS document,"
    " toString(d.created_at) AS created_at, toString(d.updated_at) AS updated_at"
    " LIMIT 1"
)

COUNT_STATEMENT = _STATEMENT_LIST + " RETURN count(d) AS count"

#: ``MERGE`` on the key, then write every property: saving twice under one name updates it.
SAVE_STATEMENT = (
    f"MERGE (d:{DASHBOARD_LABEL} {{{KEY_PROPERTY}: $key}}) "
    "ON CREATE SET d.created_at = datetime() "
    "SET d.name = $name, d.document = $document, d.query = $query, d.kind = $kind, "
    "d.tab = $tab, d.notes = $notes, d.app = $app, d.updated_at = datetime()"
)

DELETE_STATEMENT = f"{_STATEMENT_LIST} WHERE d.{KEY_PROPERTY} = $key DELETE d"


class DashboardStoreError(RuntimeError):
    """A dashboard cannot be stored here: writes are off, or the database refused them."""


def require_writes(settings: Settings) -> None:
    """Raise unless this connection is allowed to store dashboards (never touches the driver)."""
    if not settings.allow_dashboard_writes:
        raise DashboardStoreError(
            "Saving dashboards is switched off. Set NEO4J_ALLOW_DASHBOARD_WRITES=true "
            "(environment, .env, secrets, or the deployment's ConfigMap) to store dashboards "
            "in this database."
        )
    if settings.readonly:
        raise DashboardStoreError(
            "The app is connected read-only, so nothing can be stored. Start it with "
            "NEO4J_READONLY=false on a connection that may write to this database."
        )


def statement_for_list(limit: int = LIST_LIMIT) -> str:
    """The read statement the picker runs (exposed for tests and for the query preview)."""
    return LIST_STATEMENT


def statement_for_key() -> str:
    """The read statement that fetches one dashboard by key."""
    return LOAD_STATEMENT


def _write_kwargs(settings: Settings) -> dict[str, Any]:
    """Session arguments for a write: the connection's own settings, in WRITE_ACCESS."""
    kwargs = settings.session_kwargs()
    kwargs["default_access_mode"] = neo4j.WRITE_ACCESS
    return kwargs


def _run_read(
    driver: Any, settings: Settings, statement: str, parameters: dict[str, Any]
) -> list[dict[str, Any]]:
    result = queries_module.run_read_query(driver, settings, statement, parameters)
    return list(result.to_dicts())


def _run_write(
    driver: Any, settings: Settings, statement: str, parameters: dict[str, Any]
) -> dict[str, int]:
    """Run one write statement in its own WRITE_ACCESS session and return the counters."""
    with driver.session(**_write_kwargs(settings)) as session:
        summary = session.run(statement, parameters).consume()
    return counters_from_summary(summary)


# ---------------------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------------------


def ensure_store(driver: Any, settings: Settings) -> str:
    """Create the uniqueness constraint for ``:Dashboard`` (idempotent) and say what happened.

    A database that forbids constraint creation (a read replica, a restricted user) raises
    through the driver, and the UI classifies the message like any other query failure.
    """
    require_writes(settings)
    _run_write(driver, settings, CONSTRAINT_STATEMENT, {})
    return f"Prepared the {DASHBOARD_LABEL} store on {settings.database_label}."


def save_document(driver: Any, settings: Settings, document: dict[str, Any]) -> dict[str, Any]:
    """Store *document* under its own name, replacing any dashboard with the same name.

    Returns the stored document, so the caller can show what is now on the server.
    """
    require_writes(settings)
    clean = docs.normalise_document(document)
    name = docs.normalise_name(clean.get(docs.KEY_NAME))
    if not docs.is_dashboard_name(name):
        raise DashboardStoreError("That name cannot be saved - it is empty or too long.")

    chart = clean.get(docs.KEY_CHART)
    kind = str(chart.get("kind") or "") if isinstance(chart, dict) else ""
    text = docs.encode(clean)
    if len(text) > docs.MAX_DOCUMENT_CHARS:
        raise DashboardStoreError(
            f"That dashboard is larger than {docs.MAX_DOCUMENT_CHARS // 1000} KB."
        )

    _run_write(
        driver,
        settings,
        SAVE_STATEMENT,
        {
            "key": docs.lookup_key(name),
            "name": name,
            "document": text,
            "query": str(clean.get(docs.KEY_QUERY) or "")[: docs.MAX_QUERY_CHARS],
            "kind": kind,
            "tab": str(clean.get(docs.KEY_TAB) or docs.DEFAULT_TAB),
            "notes": str(clean.get(docs.KEY_NOTES) or ""),
            "app": str(settings.app_title),
        },
    )
    return clean


def load_documents(
    driver: Any, settings: Settings, limit: int = LIST_LIMIT
) -> list[dict[str, Any]]:
    """Every stored dashboard, newest first, as picker rows.

    Each row is ``{"name", "key", "document", "summary", "preview", "updated_at",
    "created_at", "problems"}`` - the document decoded once, here, so the UI never parses JSON.
    """
    cap = max(1, min(int(limit), docs.MAX_SAVED))
    rows = _run_read(driver, settings, LIST_STATEMENT, {"limit": cap})
    return [_row_document(row) for row in rows]


def load_document(driver: Any, settings: Settings, name: Any) -> dict[str, Any] | None:
    """One stored dashboard, decoded, or ``None`` when no dashboard has that name."""
    key = docs.lookup_key(name)
    if not key:
        return None
    rows = _run_read(driver, settings, LOAD_STATEMENT, {"key": key})
    if not rows:
        return None
    return _row_document(rows[0])


def remove_document(driver: Any, settings: Settings, name: Any) -> bool:
    """Delete the dashboard named *name*; ``True`` when a node was actually removed."""
    require_writes(settings)
    key = docs.lookup_key(name)
    if not key:
        return False
    counters = _run_write(driver, settings, DELETE_STATEMENT, {"key": key})
    return int(counters.get("nodes-deleted", 0) or 0) > 0


def count_dashboards(driver: Any, settings: Settings) -> int:
    """How many dashboards are stored (a cheap count for the tab's header)."""
    rows = _run_read(driver, settings, COUNT_STATEMENT, {})
    if not rows:
        return 0
    try:
        return int(rows[0].get("count", 0))
    except (TypeError, ValueError):
        return 0


def _row_document(row: dict[str, Any]) -> dict[str, Any]:
    """A picker row: the decoded document plus the properties the node already carries."""
    document = docs.decode(row.get("document"))
    if not document.get(docs.KEY_NAME):
        document[docs.KEY_NAME] = docs.normalise_name(row.get("name"))
    problems = docs.problems_for(document)
    query = str(document.get(docs.KEY_QUERY) or row.get("query") or "")
    return {
        "name": str(document.get(docs.KEY_NAME) or row.get("name") or ""),
        "key": str(row.get("key") or docs.lookup_key(document.get(docs.KEY_NAME))),
        "document": document,
        "summary": docs.summarise(document),
        "preview": docs.describe_document({docs.KEY_QUERY: query}),
        "kind": str(row.get("kind") or ""),
        "tab": str(document.get(docs.KEY_TAB) or row.get("tab") or docs.DEFAULT_TAB),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "problems": problems,
    }

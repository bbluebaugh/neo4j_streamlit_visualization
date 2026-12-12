"""The shape of a saved dashboard - plain data, no driver, no Streamlit.

A *dashboard* is the smallest thing that reproduces a view: the query, its parameters, the
chart configuration, the theme, and a name to find it by.  This module owns that shape: the
caps, the name rules, the JSON round trip, and the "no secrets in here" rule.  Saving and
reading it is :mod:`app.db.dashboards`; rendering the picker is :mod:`app.ui.dashboards_tab`.

Three rules:

* **JSON-safe and bounded.**  Every document round-trips through :func:`encode` and
  :func:`decode`, and every size is capped, so a dashboard stored as a node property can
  never grow into a megabyte string that the browser has to pull across the wire.
* **No credentials, ever.**  A dashboard is shared data.  Any key that smells like a secret
  (``password``, ``token``, ``NEO4J_*``, ``api_key``) is rejected, and a value that looks
  like a connection string with a user in it is rejected too - a saved view must not become
  a place to park a password.
* **Foreign documents degrade, never crash.**  :func:`validate_document` returns the usable
  part plus a list of problems, so a hand-edited node, or one written by a newer version of
  the app, still opens with a caption saying what was dropped.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "DEFAULT_TAB",
    "KEY_CHART",
    "KEY_NAME",
    "KEY_NOTES",
    "KEY_PARAMETERS",
    "KEY_QUERY",
    "KEY_TAB",
    "KEY_THEME",
    "KEY_VERSION",
    "MAX_CHART_DEPTH",
    "MAX_DOCUMENT_CHARS",
    "MAX_NAME_CHARS",
    "MAX_NOTES_CHARS",
    "MAX_PARAMETER_KEYS",
    "MAX_QUERY_CHARS",
    "MAX_SAVED",
    "TABS",
    "VERSION",
    "DashboardError",
    "decode",
    "defaults",
    "describe_document",
    "document_from_state",
    "document_from_state_matches",
    "encode",
    "is_dashboard_name",
    "lookup_key",
    "normalise_document",
    "normalise_name",
    "notes_for",
    "problems_for",
    "summarise",
    "validate_document",
]

#: The document's own version, so a future release can read what this one wrote.
VERSION = 1

KEY_NAME = "name"
KEY_QUERY = "query"
KEY_PARAMETERS = "parameters"
KEY_CHART = "chart"
KEY_THEME = "theme"
KEY_NOTES = "notes"
KEY_TAB = "tab"
KEY_VERSION = "version"

DEFAULT_TAB = "Charts"

#: Tabs the app can open a saved dashboard on.  Anything else falls back to *Charts*.
TABS = ("Graph", "Table", "Charts", "Cypher", "Schema", "Insights", "Dashboards")

MAX_NAME_CHARS = 120
MAX_QUERY_CHARS = 20_000
MAX_NOTES_CHARS = 2_000
MAX_PARAMETER_KEYS = 40
MAX_DOCUMENT_CHARS = 256_000
MAX_SAVED = 100
MAX_CHART_DEPTH = 6
MAX_TEXT_VALUE_CHARS = 4_000

#: A name is one line of printable text; a control character would break the picker list.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")

#: Key names that must never appear in a shared document, whatever the value looks like.
_SECRET_KEY_RE = re.compile(
    r"(password|passwd|secret|token|credential|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|authorization|bearer|session[_-]?id|cookie)",
    re.IGNORECASE,
)
#: The app's own settings keys: they are where a URI and a password live.
_SETTINGS_KEY_RE = re.compile(r"^NEO4J_", re.IGNORECASE)
#: ``bolt://user:pw@host`` and friends - a connection string with a user in it, anywhere in text.
_CONNECTION_VALUE_RE = re.compile(
    r"(neo4j(\+s)?(s)?|bolt(\+s)?(s)?|https?)://[^/@\s]+:[^/@\s]+@", re.IGNORECASE
)


class DashboardError(ValueError):
    """A dashboard that cannot be saved: bad name, oversized, or carrying a secret."""


# ---------------------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------------------


def normalise_name(value: Any) -> str:
    """A display name: trimmed, inner whitespace collapsed, ``""`` when there is nothing."""
    text = str(value if value is not None else "")
    text = _CONTROL_RE.sub(" ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def lookup_key(value: Any) -> str:
    """The storage key a name maps to: case-folded, so ``Sales`` and ``sales`` are one dashboard."""
    return normalise_name(value).casefold()


def is_dashboard_name(value: Any) -> bool:
    """Whether *value* is a usable dashboard name (non-empty, within the cap)."""
    text = normalise_name(value)
    return bool(text) and len(text) <= MAX_NAME_CHARS


def _name_or_raise(value: Any) -> str:
    text = normalise_name(value)
    if not text:
        raise DashboardError("A dashboard needs a name to save it under.")
    if len(text) > MAX_NAME_CHARS:
        raise DashboardError(f"A dashboard name is limited to {MAX_NAME_CHARS} characters.")
    return text


# ---------------------------------------------------------------------------------------
# JSON safety, secrets
# ---------------------------------------------------------------------------------------


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    """A JSON-encodable copy of *value*: scalars kept, containers mapped, the rest text.

    Driver types (a ``Date`` from a parameter form, a node from a widget) become their
    string form, which is what a parameter box would show anyway.  Depth is capped so a
    self-referencing structure cannot hang the save.
    """
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT_VALUE_CHARS else value[:MAX_TEXT_VALUE_CHARS]
    if depth >= MAX_CHART_DEPTH:
        return None
    if isinstance(value, Mapping):
        safe: dict[str, Any] = {}
        for name, item in value.items():
            text = str(name)
            if len(text) > MAX_NAME_CHARS:
                continue
            safe[text] = _json_safe(item, depth=depth + 1)
        return safe
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [_json_safe(item, depth=depth + 1) for item in list(value)[:500]]
    text = str(value)
    return text if len(text) <= MAX_TEXT_VALUE_CHARS else text[:MAX_TEXT_VALUE_CHARS]


def _secret_paths(value: Any, *, path: str = "", depth: int = 0) -> list[str]:
    """Every path in *value* whose key smells like a secret, or whose text is a connection string."""
    found: list[str] = []
    if depth >= MAX_CHART_DEPTH:
        return found
    if isinstance(value, Mapping):
        for name, item in value.items():
            text = str(name)
            here = f"{path}.{text}" if path else text
            if (
                _SECRET_KEY_RE.search(text)
                or _SETTINGS_KEY_RE.search(text)
                or (isinstance(item, str) and _CONNECTION_VALUE_RE.search(item))
            ):
                found.append(here)
            else:
                found.extend(_secret_paths(item, path=here, depth=depth + 1))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, item in enumerate(list(value)[:500]):
            found.extend(_secret_paths(item, path=f"{path}[{index}]", depth=depth + 1))
    return found


def _bounded_text(value: Any, limit: int) -> str:
    text = str(value if value is not None else "")
    return text if len(text) <= limit else text[:limit]


# ---------------------------------------------------------------------------------------
# building a document
# ---------------------------------------------------------------------------------------


def document_from_state(
    name: Any,
    query: Any,
    parameters: Any = None,
    chart: Any = None,
    theme: Any = None,
    notes: Any = None,
    tab: Any = DEFAULT_TAB,
) -> dict[str, Any]:
    """A saveable document from the app's current view, with every cap applied.

    *parameters* is the parsed query-parameters mapping (never the raw text of the box:
    a document stores values, not a half-typed form).  *chart* and *theme* are kept as
    they are, JSON-safened and bounded, so a future chart picker gains fields without
    this module having to know about them.

    Raises :class:`DashboardError` for a name that cannot be used, a document with no
    query, or anything carrying a credential.
    """
    title = _name_or_raise(name)
    statement = _bounded_text(query, MAX_QUERY_CHARS).strip()
    if not statement:
        raise DashboardError("There is no query to save - run one, or type one in the Cypher tab.")

    document: dict[str, Any] = {
        KEY_VERSION: VERSION,
        KEY_NAME: title,
        KEY_QUERY: statement,
        KEY_PARAMETERS: _json_safe(parameters if isinstance(parameters, Mapping) else {}),
        KEY_CHART: _json_safe(chart if isinstance(chart, Mapping) else {}),
        KEY_THEME: _json_safe(theme if isinstance(theme, Mapping) else {}),
        KEY_NOTES: _bounded_text(notes, MAX_NOTES_CHARS).strip(),
        KEY_TAB: str(tab) if str(tab) in TABS else DEFAULT_TAB,
    }

    stored_parameters = document[KEY_PARAMETERS]
    if isinstance(stored_parameters, dict) and len(stored_parameters) > MAX_PARAMETER_KEYS:
        document[KEY_PARAMETERS] = dict(list(stored_parameters.items())[:MAX_PARAMETER_KEYS])

    secrets = _secret_paths(document)
    if secrets:
        raise DashboardError(
            "A saved dashboard cannot hold credentials - remove these from the view: "
            + ", ".join(sorted(secrets)[:5])
        )

    if len(encode(document)) > MAX_DOCUMENT_CHARS:
        raise DashboardError(
            f"That dashboard is larger than {MAX_DOCUMENT_CHARS // 1000} KB - trim the "
            "query, the parameters, or the colour overrides before saving."
        )
    return document


# ---------------------------------------------------------------------------------------
# reading a document back
# ---------------------------------------------------------------------------------------


def normalise_document(raw: Any) -> dict[str, Any]:
    """A clean document built from *raw* (what Neo4j handed back), dropping what is unusable."""
    source = raw if isinstance(raw, Mapping) else {}
    name = normalise_name(source.get(KEY_NAME))
    try:
        version = int(source.get(KEY_VERSION, VERSION))
    except (TypeError, ValueError):
        version = 0
    tab = str(source.get(KEY_TAB) or DEFAULT_TAB)
    return {
        KEY_VERSION: version,
        KEY_NAME: name,
        KEY_QUERY: _bounded_text(source.get(KEY_QUERY), MAX_QUERY_CHARS).strip(),
        KEY_PARAMETERS: _json_safe(
            source.get(KEY_PARAMETERS) if isinstance(source.get(KEY_PARAMETERS), Mapping) else {}
        ),
        KEY_CHART: _json_safe(
            source.get(KEY_CHART) if isinstance(source.get(KEY_CHART), Mapping) else {}
        ),
        KEY_THEME: _json_safe(
            source.get(KEY_THEME) if isinstance(source.get(KEY_THEME), Mapping) else {}
        ),
        KEY_NOTES: _bounded_text(source.get(KEY_NOTES), MAX_NOTES_CHARS).strip(),
        KEY_TAB: tab if tab in TABS else DEFAULT_TAB,
    }


def notes_for(document: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """What is *wrong* with a document, and what is only worth knowing.

    Plain-language notes, computed from *document* as stored (never raises). The first
    list is for a warning; the second - "it carries its own colours" - is a fact about a
    dashboard that loaded fine, and must not read like a fault.
    """
    problems: list[str] = []
    facts: list[str] = []
    version = document.get(KEY_VERSION)
    if isinstance(version, int) and version > VERSION:
        problems.append(
            f"Saved by a newer version of the app (format {version}); some fields may be ignored."
        )
    if not str(document.get(KEY_QUERY) or "").strip():
        problems.append("This dashboard has no query.")
    theme = document.get(KEY_THEME)
    if isinstance(theme, Mapping) and theme:
        facts.append("It carries its own colours.")
    parameters = document.get(KEY_PARAMETERS)
    if isinstance(parameters, Mapping) and parameters:
        facts.append(f"{len(parameters)} parameter value(s) are stored with it.")
    return problems, facts


def problems_for(document: Mapping[str, Any]) -> list[str]:
    """Every note about a document, faults first (kept for callers that do not split them)."""
    problems, facts = notes_for(document)
    return [*problems, *facts]


def validate_document(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """The usable part of *raw*, plus what was dropped or looked wrong."""
    document = normalise_document(raw)
    problems = problems_for(document)
    if isinstance(raw, Mapping):
        secrets = _secret_paths(raw)
        if secrets:
            problems.insert(
                0, "Dropped credential-looking fields: " + ", ".join(sorted(secrets)[:5])
            )
            document = normalise_document(_without_keys(raw, secrets))
    return document, problems


def _without_keys(raw: Mapping[str, Any], paths: Sequence[str]) -> dict[str, Any]:
    """A copy of *raw* with every dotted path in *paths* removed (``chart.password``)."""
    result = _json_safe(raw)
    for path in sorted((str(path) for path in paths), key=len, reverse=True):
        node: Any = result
        parts = path.replace("[", ".[").split(".")
        tail = parts[-1]
        for part in parts[:-1]:
            if part.startswith("[") and isinstance(node, list):
                try:
                    node = node[int(part[1:-1])]
                except (IndexError, ValueError):
                    node = None
                    break
            elif isinstance(node, Mapping):
                node = node.get(part)
            else:
                node = None
                break
        if isinstance(node, Mapping) and tail and not tail.startswith("["):
            node.pop(tail, None)
    return result if isinstance(result, dict) else {}


# ---------------------------------------------------------------------------------------
# JSON round trip
# ---------------------------------------------------------------------------------------


def encode(document: Mapping[str, Any]) -> str:
    """The JSON text stored in the node's ``document`` property (sorted, no whitespace)."""
    return json.dumps(
        normalise_document(document),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )


def decode(text: Any) -> dict[str, Any]:
    """A document from stored JSON text; an empty document for anything that is not one.

    Never raises: a property written by another tool, an older layout, a truncated
    string all come back as the empty shape, and :func:`problems_for` says what is off.
    """
    raw = str(text if text is not None else "")
    if len(raw) > MAX_DOCUMENT_CHARS:
        return defaults()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return defaults()
    return normalise_document(parsed) if isinstance(parsed, Mapping) else defaults()


# ---------------------------------------------------------------------------------------
# for the picker
# ---------------------------------------------------------------------------------------


def summarise(document: Mapping[str, Any]) -> str:
    """One line describing a saved dashboard: ``bar · count of rows · 2 parameters``."""
    chart = document.get(KEY_CHART) if isinstance(document.get(KEY_CHART), Mapping) else {}
    parts: list[str] = []
    kind = str(chart.get("kind") or "").strip()
    if kind:
        parts.append(kind)
    aggregate = str(chart.get("aggregate") or "").strip()
    measure = str(chart.get("value_field") or "").strip()
    if aggregate and measure:
        parts.append(f"{aggregate} of {measure}")
    elif aggregate:
        parts.append(aggregate)
    elif measure:
        parts.append(f"of {measure}")
    parameters = document.get(KEY_PARAMETERS)
    if isinstance(parameters, Mapping) and parameters:
        parts.append(f"{len(parameters)} parameter(s)")
    if not parts:
        parts.append(str(document.get(KEY_TAB) or DEFAULT_TAB))
    return " · ".join(parts[:4])


def describe_document(document: Mapping[str, Any]) -> str:
    """A short preview of a document for the tab: the query's first line, trimmed."""
    query = str(document.get(KEY_QUERY) or "")
    first = next((line.strip() for line in query.splitlines() if line.strip()), "")
    return first if len(first) <= 90 else first[:87] + "..."


def document_from_state_matches(document: Mapping[str, Any], name: Any) -> bool:
    """Whether *document* is the one named *name* (case-insensitive, like the store)."""
    return lookup_key(document.get(KEY_NAME)) == lookup_key(name) and bool(lookup_key(name))


def defaults() -> dict[str, Any]:
    """An empty document, the shape the state layer seeds with."""
    return normalise_document({})

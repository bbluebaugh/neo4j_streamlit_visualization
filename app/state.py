"""The single writer of ``st.session_state``.

Every cached value lives under a ``nv_`` prefixed key, seeded by :func:`init_state` and
read everywhere else through :class:`Store`.  Keeping one module in charge means a rerun
cannot invent a key nobody seeds, and it is obvious where a value is reset.

Nothing in here holds a driver, a session, or a result view: those are tied to a Streamlit
script run and raise once the run ends.  What is cached - ``Settings``, a
``ConnectionProbe``, a ``SchemaSnapshot``, a ``GraphData``, a ``QueryResult`` - is plain
Python data, safe to keep across reruns.

When the active connection changes (a URI, a user, a database, a password), every cached
fact about the *old* server is dropped: a schema read from one database must never render
as if it described another.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

import streamlit as st

from app.config import Settings, SettingsError
from app.core import theme as theme_lib
from app.core.prefs import ThemeFile, load_theme_file

__all__ = [
    "CREDENTIAL_KEYS",
    "KEY_CHART_PREFS",
    "KEY_CONNECTION",
    "KEY_DASHBOARDS",
    "KEY_DASHBOARD_NAME",
    "KEY_DASHBOARD_NOTES",
    "KEY_DASHBOARD_PICK",
    "KEY_DASHBOARD_STATUS",
    "KEY_DATABASE",
    "KEY_DEPTH",
    "KEY_ERRORS",
    "KEY_GRAPH",
    "KEY_HISTORY",
    "KEY_LABEL",
    "KEY_OVERRIDES",
    "KEY_PARAMETERS",
    "KEY_PROBE",
    "KEY_QUERY_TEXT",
    "KEY_RESULT",
    "KEY_SELECTED",
    "KEY_SETTINGS",
    "KEY_TAB",
    "KEY_THEME",
    "KEY_THEME_DIRTY",
    "KEY_THEME_FILE",
    "KEY_THEME_STATUS",
    "KEY_TYPES",
    "MAX_HISTORY",
    "TABS",
    "Store",
    "apply_overrides",
    "clear",
    "clear_data",
    "get",
    "init_state",
    "key",
    "load_theme",
    "pop",
    "record_history",
    "set_value",
    "swap",
]

#: Keys are namespaced so a stray widget key can never collide with app state.
PREFIX = "nv_"

KEY_SETTINGS = "settings"
KEY_PROBE = "probe"
KEY_SCHEMA = "schema"
KEY_GRAPH = "graph"
KEY_RESULT = "result"
KEY_TAB = "tab"
KEY_LABEL = "label"
KEY_SELECTED = "selected"
KEY_QUERY_TEXT = "query_text"
KEY_PARAMETERS = "parameters"
KEY_HISTORY = "history"
KEY_DEPTH = "depth"
KEY_TYPES = "types"
KEY_DATABASE = "database"
KEY_ERRORS = "errors"
KEY_CONNECTION = "connection_key"
KEY_SEEDED = "seeded"
KEY_OVERRIDES = "overrides"
#: The colour theme as a JSON-safe dict, plus the file it came from and a one-shot
#: message ("Saved to …") for the sidebar.  Colours only - never credentials.
KEY_THEME = "theme"
KEY_THEME_FILE = "theme_file"
KEY_THEME_DIRTY = "theme_dirty"
KEY_THEME_STATUS = "theme_status"
#: Last chart configuration, so the Charts tab remembers what you were looking at.
KEY_CHART_PREFS = "chart_prefs"
#: Saved dashboards.  The documents live in Neo4j (``app.db.dashboards``); the session
#: only caches the list, the name in the field, the picked row, and a one-shot message.
KEY_DASHBOARDS = "dashboards"
KEY_DASHBOARD_NAME = "dashboard_name"
KEY_DASHBOARD_PICK = "dashboard_pick"
KEY_DASHBOARD_NOTES = "dashboard_notes"
KEY_DASHBOARD_STATUS = "dashboard_status"

#: Credential fields the sidebar may override at runtime (mirrors
#: :meth:`app.config.Settings.replace_credentials`, plus the ``readonly`` switch).
CREDENTIAL_KEYS = (
    "uri",
    "user",
    "password",
    "database",
    "encrypt",
    "ca_cert_file",
    "impersonated_user",
    "readonly",
)

#: Most recent queries kept in the picker, newest first.
MAX_HISTORY = 25

TABS = ("Graph", "Table", "Charts", "Cypher", "Schema", "Insights", "Dashboards")

DEFAULT_QUERY = "MATCH (n)\nRETURN n\nLIMIT $limit"
DEFAULT_PARAMETERS = '{\n  "limit": 25\n}'

#: Defaults for every seeded key.  ``init_state`` writes each one exactly once.
DEFAULTS: dict[str, Any] = {
    KEY_SETTINGS: None,
    KEY_PROBE: None,
    KEY_SCHEMA: None,
    KEY_GRAPH: None,
    KEY_RESULT: None,
    KEY_TAB: TABS[0],
    KEY_LABEL: None,
    KEY_SELECTED: None,
    KEY_QUERY_TEXT: DEFAULT_QUERY,
    KEY_PARAMETERS: DEFAULT_PARAMETERS,
    KEY_HISTORY: [],
    KEY_DEPTH: 1,
    KEY_TYPES: [],
    KEY_DATABASE: None,
    KEY_ERRORS: [],
    KEY_SEEDED: False,
    KEY_OVERRIDES: {},
    KEY_THEME: {},
    KEY_THEME_FILE: {},
    KEY_THEME_DIRTY: False,
    KEY_THEME_STATUS: None,
    KEY_CHART_PREFS: {},
    #: ``None`` means "not read from the database yet" - the Dashboards tab fetches once.
    KEY_DASHBOARDS: None,
    KEY_DASHBOARD_NAME: "",
    KEY_DASHBOARD_PICK: "",
    KEY_DASHBOARD_NOTES: "",
    KEY_DASHBOARD_STATUS: None,
}

#: Cached facts about the server behind the active connection.
DATA_KEYS = (
    KEY_PROBE,
    KEY_SCHEMA,
    KEY_GRAPH,
    KEY_RESULT,
    KEY_LABEL,
    KEY_SELECTED,
    KEY_TYPES,
    KEY_DATABASE,
    KEY_ERRORS,
    KEY_DASHBOARDS,
)


def key(name: str) -> str:
    """Session-state key for a short state name."""
    return f"{PREFIX}{name}"


def get(name: str, default: Any = None) -> Any:
    """Read ``nv_{name}``, falling back to *default* (and, when seeded, to the default)."""
    return st.session_state.get(key(name), default)


def set_value(name: str, value: Any) -> None:
    """Write ``nv_{name}``."""
    st.session_state[key(name)] = value


def pop(name: str) -> Any:
    """Remove ``nv_{name}`` and return what was there (``None`` when absent)."""
    return st.session_state.pop(key(name), None)


def swap(name: str, value: Any) -> Any:
    """Set ``nv_{name}``, returning the previous value."""
    previous = get(name)
    set_value(name, value)
    return previous


def clear(prefix: str = PREFIX) -> int:
    """Drop every ``nv_`` key (or every key under *prefix*); returns how many went away."""
    names = [name for name in list(st.session_state.keys()) if str(name).startswith(prefix)]
    for name in names:
        del st.session_state[name]
    return len(names)


def clear_data() -> list[str]:
    """Drop the cached facts about the current server, restoring their defaults."""
    for name in DATA_KEYS:
        st.session_state.pop(key(name), None)
    _seed_defaults()
    return list(DATA_KEYS)


def record_history(statement: str) -> list[str]:
    """Remember *statement* (newest first, deduplicated, capped at :data:`MAX_HISTORY`)."""
    statement = statement.strip()
    if not statement:
        return get(KEY_HISTORY, []) or []
    history = [item for item in (get(KEY_HISTORY, []) or []) if item != statement]
    history.insert(0, statement)
    history = history[:MAX_HISTORY]
    set_value(KEY_HISTORY, history)
    return history


def apply_overrides(settings: Settings, overrides: Mapping[str, Any] | None) -> Settings:
    """Layer the sidebar's runtime overrides onto resolved settings.

    Unknown keys and ``None`` values are ignored, and a half-filled form is swallowed:
    the app must keep running on the last good settings rather than raise mid-render.
    """
    changes = {
        name: value
        for name, value in (overrides or {}).items()
        if name in CREDENTIAL_KEYS and value is not None
    }
    if not changes:
        return settings
    credentials = {name: value for name, value in changes.items() if name != "readonly"}
    try:
        if credentials:
            settings = settings.replace_credentials(**credentials)
        if "readonly" in changes:
            settings = dataclasses.replace(settings, readonly=bool(changes["readonly"]))
    except SettingsError:
        return settings
    return settings


def load_theme(store: Store) -> ThemeFile:
    """Read the theme file, install it as the active theme, and cache what it said.

    Called on every rerun: the active theme lives in module state, and a Streamlit
    rerun may land in a fresh script context, so "read the file, set the theme" has to
    happen each time - which also picks up an edit made outside the app.

    Unsaved work in the colour panel wins over the file, so typing a colour survives
    the rerun it triggers; ``Revert`` and ``Save`` hand control back to the file, and
    the next rerun picks up anything edited outside the app.

    A missing file is normal (first run): colours start from ``NEO4J_THEME`` when it
    names a preset, and from the built-in palette otherwise.  A file that cannot be
    parsed, is too big, or is not JSON is reported through *record* and the defaults
    are used, so a damaged theme file can never stop the app from connecting.
    """
    settings = store.settings
    record = load_theme_file(settings.theme_file)
    if settings.theme_name and not record.exists:
        preset = theme_lib.preset_theme(settings.theme_name)
        record = dataclasses.replace(record, theme=preset)
    if store.theme_dirty:
        record = dataclasses.replace(record, theme=store.theme)
    theme_lib.set_active_theme(record.theme)
    store.set_theme(record.theme, record=record)
    return record


def _seed_defaults() -> None:
    for name, value in DEFAULTS.items():
        if key(name) not in st.session_state:
            # Copy the mutable defaults so two sessions never share a container.
            if isinstance(value, dict):
                st.session_state[key(name)] = dict(value)
            elif isinstance(value, list):
                st.session_state[key(name)] = list(value)
            else:
                st.session_state[key(name)] = value


def init_state() -> Store:
    """Seed every key, refresh settings, and reset cached data when the connection moved.

    Called first in ``main()`` and idempotent, so any widget callback may call it again.
    Environment and secrets win on every rerun; the sidebar's overrides are re-applied on
    top of them, so a redeploy that changes ``NEO4J_URI`` is picked up immediately.
    """
    _seed_defaults()
    set_value(KEY_SEEDED, True)
    settings = apply_overrides(Settings.resolve(), get(KEY_OVERRIDES))
    store = Store()
    previous = get(KEY_CONNECTION)
    if previous and previous != settings.connection_key:
        clear_data()
    set_value(KEY_CONNECTION, settings.connection_key)
    set_value(KEY_SETTINGS, settings)
    load_theme(store)
    return store


class Store:
    """Typed-ish handle on the ``nv_*`` slice of session state.

    The UI layer takes a ``Store`` and only ever touches state through it, which keeps
    ``st.session_state`` free of ad-hoc keys.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        if settings is not None:
            set_value(KEY_SETTINGS, settings)

    # -- generic access -------------------------------------------------------------

    def key(self, name: str) -> str:
        return key(name)

    def get(self, name: str, default: Any = None) -> Any:
        value = get(name)
        return default if value is None else value

    def set_value(self, name: str, value: Any) -> None:
        set_value(name, value)

    def pop(self, name: str) -> Any:
        return pop(name)

    def swap(self, name: str, value: Any) -> Any:
        return swap(name, value)

    def clear(self, prefix: str = PREFIX) -> int:
        return clear(prefix)

    def clear_data(self) -> list[str]:
        return clear_data()

    # -- named accessors ------------------------------------------------------------

    @property
    def settings(self) -> Settings:
        settings = get(KEY_SETTINGS)
        return settings if isinstance(settings, Settings) else Settings.resolve()

    @property
    def overrides(self) -> dict[str, Any]:
        return dict(get(KEY_OVERRIDES, {}) or {})

    def apply_changes(self, **changes: Any) -> Settings:
        """Apply sidebar changes (credentials, ``readonly``) and return the new settings.

        Cached server facts are dropped when the connection identity moves, so a new
        server never renders with the previous server's schema or graph.
        """
        merged = self.overrides
        merged.update({name: value for name, value in changes.items() if name in CREDENTIAL_KEYS})
        merged = {name: value for name, value in merged.items() if value is not None}
        set_value(KEY_OVERRIDES, merged)
        settings = apply_overrides(Settings.resolve(), merged)
        previous = self.connection_key
        set_value(KEY_SETTINGS, settings)
        set_value(KEY_CONNECTION, settings.connection_key)
        if previous and previous != settings.connection_key:
            clear_data()
        return settings

    def clear_overrides(self) -> Settings:
        """Forget the sidebar's changes and fall back to environment/secrets."""
        set_value(KEY_OVERRIDES, {})
        settings = Settings.resolve()
        previous = self.connection_key
        set_value(KEY_SETTINGS, settings)
        set_value(KEY_CONNECTION, settings.connection_key)
        if previous and previous != settings.connection_key:
            clear_data()
        return settings

    @property
    def probe(self) -> Any:
        return get(KEY_PROBE)

    def set_probe(self, probe: Any) -> None:
        set_value(KEY_PROBE, probe)

    @property
    def schema(self) -> Any:
        return get(KEY_SCHEMA)

    def set_schema(self, schema: Any) -> None:
        set_value(KEY_SCHEMA, schema)

    @property
    def graph(self) -> Any:
        return get(KEY_GRAPH)

    def set_graph(self, graph: Any) -> None:
        set_value(KEY_GRAPH, graph)

    @property
    def result(self) -> Any:
        return get(KEY_RESULT)

    def set_result(self, result: Any) -> None:
        set_value(KEY_RESULT, result)

    @property
    def tab(self) -> str:
        return get(KEY_TAB, TABS[0]) or TABS[0]

    def set_tab(self, tab: str) -> None:
        set_value(KEY_TAB, tab)

    @property
    def selected(self) -> str | None:
        return get(KEY_SELECTED)

    def set_selected(self, node_id: str | None) -> None:
        set_value(KEY_SELECTED, node_id)

    @property
    def label(self) -> str | None:
        return get(KEY_LABEL)

    def set_label(self, label: str | None) -> None:
        set_value(KEY_LABEL, label)

    @property
    def types(self) -> list[str]:
        return list(get(KEY_TYPES, []) or [])

    def set_types(self, types: list[str]) -> None:
        set_value(KEY_TYPES, list(types))

    @property
    def depth(self) -> int:
        return int(get(KEY_DEPTH, 1) or 1)

    def set_depth(self, depth: int) -> None:
        set_value(KEY_DEPTH, int(depth))

    @property
    def database(self) -> str | None:
        return get(KEY_DATABASE)

    def set_database(self, database: str | None) -> None:
        set_value(KEY_DATABASE, database)

    @property
    def query_text(self) -> str:
        return get(KEY_QUERY_TEXT, DEFAULT_QUERY) or DEFAULT_QUERY

    def set_query_text(self, statement: str) -> None:
        set_value(KEY_QUERY_TEXT, statement)

    @property
    def parameters(self) -> str:
        return get(KEY_PARAMETERS, DEFAULT_PARAMETERS) or DEFAULT_PARAMETERS

    def set_parameters(self, parameters: str) -> None:
        set_value(KEY_PARAMETERS, parameters)

    @property
    def history(self) -> list[str]:
        return list(get(KEY_HISTORY, []) or [])

    def record_history(self, statement: str) -> list[str]:
        return record_history(statement)

    @property
    def errors(self) -> list[str]:
        return list(get(KEY_ERRORS, []) or [])

    def add_error(self, message: str) -> list[str]:
        errors = [item for item in self.errors if item != message]
        errors.insert(0, message)
        errors = errors[:10]
        set_value(KEY_ERRORS, errors)
        return errors

    def clear_errors(self) -> None:
        set_value(KEY_ERRORS, [])

    # -- appearance ------------------------------------------------------------

    @property
    def theme(self) -> theme_lib.Theme:
        """The active theme (the saved file's colours, repaired on the way in)."""
        resolved, _issues = theme_lib.theme_from_json(get(KEY_THEME) or {})
        return resolved

    def set_theme(
        self,
        theme: theme_lib.Theme,
        *,
        record: ThemeFile | None = None,
        unsaved: bool | None = None,
    ) -> None:
        """Store the theme as plain JSON, and refresh the file snapshot when given one.

        *unsaved* tracks the panel: ``True`` marks colours that are only in this
        session, ``False`` means the file and the session agree, and ``None`` leaves
        the flag alone (the per-rerun reload).
        """
        set_value(KEY_THEME, theme.to_json())
        if unsaved is not None:
            set_value(KEY_THEME_DIRTY, bool(unsaved))
        if record is not None:
            self.set_theme_file(record)

    @property
    def theme_dirty(self) -> bool:
        """True while the panel holds colours that were never written to the file."""
        return bool(get(KEY_THEME_DIRTY))

    def set_theme_dirty(self, dirty: bool) -> None:
        set_value(KEY_THEME_DIRTY, bool(dirty))

    @property
    def theme_file(self) -> dict[str, Any]:
        """Snapshot of the theme file: path, exists, writable, status, issues."""
        return dict(get(KEY_THEME_FILE, {}) or {})

    def set_theme_file(self, record: ThemeFile) -> None:
        set_value(
            KEY_THEME_FILE,
            {
                "path": str(record.path),
                "exists": bool(record.exists),
                "writable": bool(record.writable),
                "status": record.status,
                "issues": list(record.issue_texts()),
            },
        )

    def set_theme_status(self, text: str, kind: str = "ok") -> None:
        """A one-shot line for the sidebar after a save/reset ("Saved to …")."""
        set_value(KEY_THEME_STATUS, {"text": str(text), "kind": str(kind)})

    def pop_theme_status(self) -> dict[str, Any] | None:
        """Read and clear the one-shot status (so it shows once, after the action)."""
        status = get(KEY_THEME_STATUS)
        set_value(KEY_THEME_STATUS, None)
        return status if isinstance(status, Mapping) else None

    # -- charts ----------------------------------------------------------------

    @property
    def chart_prefs(self) -> dict[str, Any]:
        """Last chart configuration, so switching tabs does not reset the chart."""
        return dict(get(KEY_CHART_PREFS, {}) or {})

    def remember_chart(self, **changes: Any) -> dict[str, Any]:
        """Merge chart picker values into the session's last-used configuration."""
        prefs = self.chart_prefs
        prefs.update({name: value for name, value in changes.items() if value is not None})
        set_value(KEY_CHART_PREFS, prefs)
        return prefs

    # -- dashboards --------------------------------------------------------------

    @property
    def dashboards(self) -> list[dict[str, Any]] | None:
        """The saved dashboards read from the database, or ``None`` before the first read."""
        rows = get(KEY_DASHBOARDS)
        return list(rows) if isinstance(rows, (list, tuple)) else None

    def set_dashboards(self, rows: Any) -> None:
        """Cache the list; ``None`` asks the next render to read it from the database again."""
        set_value(KEY_DASHBOARDS, list(rows) if isinstance(rows, (list, tuple)) else None)

    @property
    def dashboard_name(self) -> str:
        """The name in the field: the last one saved or loaded in this session."""
        return str(get(KEY_DASHBOARD_NAME, "") or "")

    def set_dashboard_name(self, name: Any) -> None:
        set_value(KEY_DASHBOARD_NAME, str(name or ""))

    @property
    def dashboard_pick(self) -> str:
        """Which stored dashboard is selected in the list."""
        return str(get(KEY_DASHBOARD_PICK, "") or "")

    def set_dashboard_pick(self, name: Any) -> None:
        set_value(KEY_DASHBOARD_PICK, str(name or ""))

    @property
    def dashboard_notes(self) -> str:
        """The note line that goes with the next save."""
        return str(get(KEY_DASHBOARD_NOTES, "") or "")

    def set_dashboard_notes(self, notes: Any) -> None:
        set_value(KEY_DASHBOARD_NOTES, str(notes or ""))

    def set_dashboard_status(self, text: str, kind: str = "ok") -> None:
        """A one-shot line after a save/delete ("Saved 'Ratings' to neo4j")."""
        set_value(KEY_DASHBOARD_STATUS, {"text": str(text), "kind": str(kind)})

    def pop_dashboard_status(self) -> dict[str, Any] | None:
        """Read and clear the one-shot status (so it shows once, after the action)."""
        status = get(KEY_DASHBOARD_STATUS)
        set_value(KEY_DASHBOARD_STATUS, None)
        return status if isinstance(status, Mapping) else None

    @property
    def seeded(self) -> bool:
        return bool(get(KEY_SEEDED, False))

    def set_seeded(self, value: bool = True) -> None:
        set_value(KEY_SEEDED, bool(value))

    # -- connection identity --------------------------------------------------------

    @property
    def connection_key(self) -> str:
        return str(get(KEY_CONNECTION, "") or "")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Store(tab={self.tab!r}, connection={self.connection_key[:8]!r})"

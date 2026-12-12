"""Configuration resolution - the one mechanism behind every deployment mode.

Resolution order, everywhere:

1. **environment variable** (``NEO4J_*``), including anything loaded from a ``.env``
   file at startup (dev only, ``NEO4J_DISABLE_DOTENV=true`` skips it);
2. ``.streamlit/secrets.toml`` - flat ``NEO4J_URI = "..."`` keys, or a ``[neo4j]``
   table with lower-case keys;
3. the built-in default in :class:`Settings`.

A container, a pod and a laptop terminal therefore behave identically: nothing here
reads a deployment-specific file, and :meth:`Settings.safe_summary` is the only
representation that is ever rendered or logged (the password never appears in it).
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_URI",
    "DEFAULT_VIS_JS_URL",
    "ENCRYPTION_MODES",
    "ENV_KEYS",
    "LOG_LEVELS",
    "SECURED_SCHEMES",
    "SUPPORTED_SCHEMES",
    "Settings",
    "SettingsError",
    "load_dotenv_once",
    "parse_bool",
    "parse_float",
    "parse_int",
]

ENV_PREFIX = "NEO4J_"
DEFAULT_URI = "bolt://localhost:7687"
DEFAULT_APP_TITLE = "Neo4j Graph Visualizer"
DEFAULT_VIS_JS_URL = "https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js"
DEFAULT_VIS_JS_PATH = "assets/vis-network/vis-network.min.js"

#: ``NEO4J_ENCRYPT`` is a mode, not a boolean: ``true`` is not accepted.
ENCRYPTION_MODES: tuple[str, ...] = ("auto", "on", "off", "ssc")
LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
SUPPORTED_SCHEMES: tuple[str, ...] = (
    "bolt",
    "bolt+s",
    "bolt+ssc",
    "neo4j",
    "neo4j+s",
    "neo4j+sso",
)
#: Schemes that imply TLS; the driver rejects ``encrypted=``/``trusted_certificates=``
#: for them, so the resolver must omit those kwargs rather than pass them through.
SECURED_SCHEMES: tuple[str, ...] = ("bolt+s", "bolt+ssc", "neo4j+s", "neo4j+sso")

TRUE_VALUES = frozenset({"1", "true", "t", "yes", "y", "on"})
FALSE_VALUES = frozenset({"0", "false", "f", "no", "n", "off"})

_HOME_DATABASE = "<home database>"

#: Every key the resolver reads, in the order the docs list them.
ENV_KEYS: tuple[str, ...] = (
    "NEO4J_URI",
    "NEO4J_USER",
    "NEO4J_PASSWORD",
    "NEO4J_DATABASE",
    "NEO4J_ENCRYPT",
    "NEO4J_CA_CERT_FILE",
    "NEO4J_IMPERSONATED_USER",
    "NEO4J_READONLY",
    "NEO4J_ALLOW_DASHBOARD_WRITES",
    "NEO4J_ALLOW_BROWSER_CONFIG",
    "NEO4J_MAX_GRAPH_NODES",
    "NEO4J_MAX_GRAPH_EDGES",
    "NEO4J_DEFAULT_DEPTH",
    "NEO4J_MAX_DEPTH",
    "NEO4J_MAX_QUERY_ROWS",
    "NEO4J_QUERY_TIMEOUT_SECS",
    "NEO4J_CONNECTION_TIMEOUT_SECS",
    "NEO4J_CONNECTION_ACQUISITION_TIMEOUT_SECS",
    "NEO4J_MAX_CONNECTION_POOL_SIZE",
    "NEO4J_MAX_CONNECTION_LIFETIME_SECS",
    "NEO4J_LIVENESS_CHECK_TIMEOUT_SECS",
    "NEO4J_CANVAS_NODE_CAP",
    "NEO4J_APP_TITLE",
    "NEO4J_LOG_LEVEL",
    "NEO4J_VIS_JS_PATH",
    "NEO4J_VIS_JS_URL",
    "NEO4J_THEME_PATH",
    "NEO4J_THEME",
    "NEO4J_DISABLE_DOTENV",
)

_SCHEME_RE = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*)://(?P<rest>.+)$")


class SettingsError(RuntimeError):
    """Raised for invalid configuration.  The message always names the key."""


def parse_bool(raw: Any, *, key: str) -> bool:
    """Parse a truthy/falsy string.  Anything unrecognised names the key."""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    text = str(raw).strip().lower()
    if text in TRUE_VALUES:
        return True
    if text in FALSE_VALUES:
        return False
    raise SettingsError(f"{key} must be a boolean (true/false), got {raw!r}")


def parse_int(raw: Any, *, key: str, minimum: int = 1, maximum: int | None = None) -> int:
    """Parse a positive integer bound, naming the offending key on failure."""
    if raw is None or str(raw).strip() == "":
        raise SettingsError(f"{key} must be an integer, got {raw!r}")
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise SettingsError(f"{key} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise SettingsError(f"{key} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise SettingsError(f"{key} must be <= {maximum}, got {value}")
    return value


def parse_float(raw: Any, *, key: str, minimum: float = 0.0) -> float:
    """Parse a non-negative duration (seconds), naming the offending key."""
    if raw is None or str(raw).strip() == "":
        raise SettingsError(f"{key} must be a number of seconds, got {raw!r}")
    try:
        value = float(str(raw).strip())
    except ValueError as exc:
        raise SettingsError(f"{key} must be a number of seconds, got {raw!r}") from exc
    if value < minimum:
        raise SettingsError(f"{key} must be >= {minimum}, got {value}")
    return value


def _scheme_of(uri: str) -> str:
    match = _SCHEME_RE.match(uri)
    return match.group("scheme") if match else ""


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


_DOTENV_LOADED: bool | None = None


def load_dotenv_once() -> bool:
    """Load ``.env`` into ``os.environ`` once; never overrides real env vars.

    Returns whether the file was loaded.  Containers inject env vars, so the
    ``.env`` tier matters only for manual runs; ``NEO4J_DISABLE_DOTENV=true``
    skips it entirely (the image ships no ``.env``).  An empty value counts as
    unset, which is how a Kubernetes ``KEY=`` entry in a ConfigMap arrives.
    """
    global _DOTENV_LOADED
    if _DOTENV_LOADED is not None:
        return _DOTENV_LOADED
    raw_disable = (os.environ.get("NEO4J_DISABLE_DOTENV") or "").strip()
    if raw_disable and parse_bool(raw_disable, key="NEO4J_DISABLE_DOTENV"):
        _DOTENV_LOADED = False
        return False
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv is a declared dependency; degrade quietly
        _DOTENV_LOADED = False
        return False
    loaded = bool(load_dotenv(os.path.join(_project_root(), ".env"), override=False))
    _DOTENV_LOADED = loaded
    return loaded


@dataclass(frozen=True)
class Settings:
    """Immutable, validated configuration.  Built by :meth:`from_env`,
    :meth:`from_secrets` or (the one the app uses) :meth:`resolve`."""

    # connection --------------------------------------------------------------
    uri: str = DEFAULT_URI
    user: str = "neo4j"
    password: str = ""
    database: str | None = None
    encrypt: str = "auto"
    ca_cert_file: str = ""
    impersonated_user: str = ""
    # pool / timeouts ---------------------------------------------------------
    connection_timeout_secs: float = 15.0
    connection_acquisition_timeout_secs: float = 60.0
    max_connection_pool_size: int = 100
    max_connection_lifetime_secs: float = 3600.0
    liveness_check_timeout_secs: float = 30.0
    query_timeout_secs: float = 30.0
    # safety ------------------------------------------------------------------
    readonly: bool = True
    allow_browser_config: bool = True
    #: Storing dashboards writes ``:Dashboard`` nodes, so it is off until asked for.
    allow_dashboard_writes: bool = False
    # caps (they become LIMIT clauses and node budgets) -----------------------
    max_graph_nodes: int = 300
    max_graph_edges: int = 800
    default_depth: int = 1
    max_depth: int = 3
    max_query_rows: int = 1000
    canvas_node_cap: int = 1200
    # ui / rendering ----------------------------------------------------------
    app_title: str = DEFAULT_APP_TITLE
    log_level: str = "INFO"
    vis_js_path: str = ""
    vis_js_url: str = DEFAULT_VIS_JS_URL
    # appearance (the one thing the app remembers between runs) ---------------
    theme_path: str = ""
    theme_name: str = ""

    def __post_init__(self) -> None:
        # Frozen dataclass: normalise through object.__setattr__, then validate.
        object.__setattr__(self, "uri", (self.uri or "").strip())
        object.__setattr__(self, "user", (self.user or "").strip() or "neo4j")
        object.__setattr__(self, "encrypt", (self.encrypt or "auto").strip().lower())
        object.__setattr__(self, "log_level", (self.log_level or "INFO").strip().upper())
        object.__setattr__(self, "database", (self.database or "").strip() or None)
        object.__setattr__(self, "ca_cert_file", (self.ca_cert_file or "").strip())
        object.__setattr__(self, "impersonated_user", (self.impersonated_user or "").strip())
        object.__setattr__(self, "app_title", (self.app_title or DEFAULT_APP_TITLE).strip())
        object.__setattr__(self, "theme_path", (self.theme_path or "").strip())
        object.__setattr__(self, "theme_name", (self.theme_name or "").strip())
        self.validate()

    # -- validation ----------------------------------------------------------

    def validate(self) -> None:
        """Raise :class:`SettingsError` naming the first broken key."""
        if not self.uri:
            raise SettingsError("NEO4J_URI must not be empty")
        scheme = _scheme_of(self.uri)
        if not scheme:
            raise SettingsError(
                f"NEO4J_URI must include a scheme, e.g. bolt://host:7687, got {self.uri!r}"
            )
        if scheme not in SUPPORTED_SCHEMES:
            raise SettingsError(
                f"NEO4J_URI scheme {scheme!r} is not supported; use one of "
                + ", ".join(SUPPORTED_SCHEMES)
            )
        if self.encrypt not in ENCRYPTION_MODES:
            # A mode, not a boolean: `true` is a typo.  For `+` schemes TLS is implied
            # and the mode is ignored by driver_kwargs(), so it must still parse.
            raise SettingsError(
                f"NEO4J_ENCRYPT must be one of {list(ENCRYPTION_MODES)}, got {self.encrypt!r}"
            )
        if self.ca_cert_file and not os.path.isfile(self.ca_cert_file):
            raise SettingsError(f"NEO4J_CA_CERT_FILE does not exist: {self.ca_cert_file!r}")
        if self.log_level not in LOG_LEVELS:
            raise SettingsError(
                f"NEO4J_LOG_LEVEL must be one of {list(LOG_LEVELS)}, got {self.log_level!r}"
            )
        if self.theme_path:
            target = Path(self.theme_path).expanduser()
            if target.is_dir():
                raise SettingsError(
                    f"NEO4J_THEME_PATH is a directory ({self.theme_path!r}); give a file path "
                    "such as /data/theme.json"
                )
        if self.default_depth > self.max_depth:
            raise SettingsError(
                f"NEO4J_DEFAULT_DEPTH ({self.default_depth}) cannot exceed "
                f"NEO4J_MAX_DEPTH ({self.max_depth})"
            )
        if not self.user:
            raise SettingsError("NEO4J_USER must not be empty")

    # -- derived views -------------------------------------------------------

    @property
    def scheme(self) -> str:
        return _scheme_of(self.uri)

    @property
    def uses_secured_scheme(self) -> bool:
        """True for ``bolt+s`` / ``neo4j+s`` / ``neo4j+sso``: TLS is implied."""
        return self.scheme in SECURED_SCHEMES

    @property
    def encrypt_effective(self) -> str | None:
        """The mode handed to the driver, or ``None`` when the scheme implies TLS."""
        return None if self.uses_secured_scheme else self.encrypt

    @property
    def database_label(self) -> str:
        return self.database or _HOME_DATABASE

    @property
    def server_description(self) -> str:
        """``host:port`` from the URI, for the sidebar and smoke output."""
        match = _SCHEME_RE.match(self.uri)
        rest = match.group("rest") if match else self.uri
        authority = rest.split("?", 1)[0].rsplit("/", 1)[0]
        return authority or self.uri

    @property
    def connection_key(self) -> str:
        """Stable identity of a connection: the driver registry's cache key.

        Includes the password so a credential change rotates the driver, and never
        returns the secret itself.
        """
        parts = (
            self.uri,
            self.user,
            self.password,
            self.database or "",
            self.encrypt,
            self.ca_cert_file,
            self.impersonated_user,
            repr(self.readonly),
            f"{self.connection_timeout_secs:g}",
        )
        digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
        return digest[:24]

    def driver_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for :func:`neo4j.GraphDatabase.driver`."""
        kwargs: dict[str, Any] = {
            "connection_timeout": self.connection_timeout_secs,
            "connection_acquisition_timeout": self.connection_acquisition_timeout_secs,
            "max_connection_pool_size": self.max_connection_pool_size,
            "max_connection_lifetime": self.max_connection_lifetime_secs,
            "liveness_check_timeout": self.liveness_check_timeout_secs,
            "user_agent": f"neo4j-graph-visualizer/{os.environ.get('NEO4J_APP_VERSION', '0.1.0')}",
            "keep_alive": True,
        }
        # Secured schemes reject `encrypted` / `trusted_certificates` outright.
        if not self.uses_secured_scheme:
            kwargs["encrypted"] = {
                "on": True,
                "off": False,
                "ssc": "ssc_only",
            }.get(self.encrypt, None)
            if self.ca_cert_file:
                kwargs["trusted_certificates"] = self.ca_cert_file
        return {key: value for key, value in kwargs.items() if value is not None}

    def auth(self) -> tuple[str, str]:
        return (self.user, self.password)

    def session_kwargs(self, *, database: str | None = None) -> dict[str, Any]:
        """Keyword arguments for ``driver.session(...)`` (minus the access mode,
        which callers choose explicitly)."""
        chosen = database if database is not None else self.database
        kwargs: dict[str, Any] = {}
        if chosen:
            kwargs["database"] = chosen
        if self.impersonated_user:
            kwargs["impersonated_user"] = self.impersonated_user
        return kwargs

    # -- copies for the browser-configurable panel ---------------------------

    def replace_credentials(self, **changes: Any) -> Settings:
        """Validated copy with new connection fields; unknown keys are rejected."""
        allowed = {"uri", "user", "password", "database", "encrypt", "ca_cert_file"}
        unknown = set(changes) - allowed
        if unknown:
            raise SettingsError(f"cannot change setting(s): {', '.join(sorted(unknown))}")
        if "password" in changes and changes["password"] is None:
            changes.pop("password")
        updated = replace(self, **changes)
        return updated

    def with_database(self, database: str | None) -> Settings:
        return replace(self, database=database)

    # -- the only printable representation -----------------------------------

    def safe_summary(self) -> dict[str, str]:
        """Ordered, secret-free summary.  Rendered by the sidebar, printed by the
        smoke script, logged on connect - the password never appears here."""
        # Both branches are string literals.  The row reports a fact about the
        # configuration, and nothing in this dict is assembled from the password, so
        # every consumer of the summary - sidebar, smoke script, connect log, the
        # probe payload this script prints as JSON - prints values that cannot carry
        # credential text.
        password_state = "<set>" if self.password else "<NOT SET>"
        summary = {
            "URI": self.uri,
            "Scheme": self.scheme,
            "Server": self.server_description,
            "User": self.user,
            "Password": password_state,
            "Database": self.database_label,
            "Encryption": self.encrypt_effective or f"implied by {self.scheme}://",
            "CA certificate": self.ca_cert_file or "-",
            "Impersonated user": self.impersonated_user or "-",
            "Read-only": "on" if self.readonly else "OFF",
            "Browser config": "allowed" if self.allow_browser_config else "env/secrets only",
            "Dashboard writes": "allowed" if self.allow_dashboard_writes else "off",
            "Query timeout": f"{self.query_timeout_secs:g}s",
            "Node cap": str(self.max_graph_nodes),
            "Edge cap": str(self.max_graph_edges),
            "Depth": f"{self.default_depth} (max {self.max_depth})",
            "Row cap": str(self.max_query_rows),
            "Canvas cap": str(self.canvas_node_cap),
            "Vis asset": self.vis_asset_label,
            "Theme": self.theme_label,
            "Theme file": str(self.theme_file),
        }
        return summary

    @property
    def theme_file(self) -> Path:
        """Absolute path of the colour theme file (``NEO4J_THEME_PATH``, default ``theme.json``)."""
        from app.core.prefs import resolve_theme_path

        return resolve_theme_path(self.theme_path)

    @property
    def theme_label(self) -> str:
        """The preset the saved colours start from (``NEO4J_THEME``)."""
        return self.theme_name or "default"

    @property
    def vis_asset_label(self) -> str:
        """Where the browser gets vis-network from - stated in the Graph tab."""
        if self.vis_js_path and os.path.isfile(self.vis_js_path):
            return f"local: {self.vis_js_path}"
        return f"CDN: {self.vis_js_url}"

    @property
    def vis_asset_source(self) -> str:
        """``local`` / ``cdn`` for the caption + tests."""
        return "local" if (self.vis_js_path and os.path.isfile(self.vis_js_path)) else "cdn"

    # -- constructors --------------------------------------------------------

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Read the ``NEO4J_*`` environment (loading ``.env`` first, dev only)."""
        load_dotenv_once()
        env = os.environ if environ is None else environ
        return cls(**_fields_from(env, prefix=ENV_PREFIX, secrets=None))

    @classmethod
    def from_secrets(cls, secrets: Mapping[str, Any] | None = None) -> Settings:
        """Read ``st.secrets``: flat ``NEO4J_*`` keys, or ``[neo4j]`` lower-case keys.

        Env vars win over secrets, so :meth:`resolve` passes both layers.
        """
        source = streamlit_secrets() if secrets is None else secrets
        return cls(**_fields_from(os.environ, prefix=ENV_PREFIX, secrets=source))

    @classmethod
    def resolve(
        cls,
        environ: Mapping[str, str] | None = None,
        secrets: Mapping[str, Any] | None = None,
    ) -> Settings:
        """The app's entry point: env var > secrets > default, then validated."""
        load_dotenv_once()
        env = os.environ if environ is None else environ
        if secrets is None:
            secrets = streamlit_secrets()
        return cls(**_fields_from(env, prefix=ENV_PREFIX, secrets=secrets))

    def as_dict(self) -> dict[str, Any]:
        """Full dict **including** the password - for in-process plumbing only,
        never for display, logging or export."""
        return dataclasses.asdict(self)


def streamlit_secrets() -> Mapping[str, Any]:
    """The ``.streamlit/secrets.toml`` tier as a mapping (``{}`` when absent).

    Uses the running Streamlit runtime when there is one, and parses the file
    directly otherwise, so ``scripts/smoke_connect.py`` reads exactly the values
    the app will use.
    """
    data = _runtime_secrets()
    if not data:
        data = _secrets_file()
    return data


def _runtime_secrets() -> Mapping[str, Any]:
    try:
        from streamlit import secrets as st_secrets
    except ImportError:
        return {}
    getter = getattr(st_secrets, "_main_get_secrets", None)
    if getter is None:
        return {}
    try:
        data = getter()
    except Exception:  # noqa: BLE001 - no secrets file, malformed TOML, no runtime
        return {}
    return dict(data) if data else {}


def _secrets_file() -> Mapping[str, Any]:
    path = os.path.join(_project_root(), ".streamlit", "secrets.toml")
    if not os.path.isfile(path):
        return {}
    try:
        import tomllib

        with open(path, "rb") as handle:
            return dict(tomllib.load(handle))
    except (OSError, ValueError):  # TOMLDecodeError subclasses ValueError
        return {}


def _lookup(name: str, env: Mapping[str, str], secrets: Mapping[str, Any] | None) -> str | None:
    """Env var, then secret (flat upper-case key, then ``[neo4j]`` lower-case key)."""
    raw = env.get(name)
    if raw is not None and str(raw).strip() != "":
        return str(raw)
    if raw is not None:
        # Present but empty: meaningful for NEO4J_DATABASE / NEO4J_VIS_JS_PATH.
        return ""
    if secrets:
        section = secrets.get("neo4j")
        key = name[len(ENV_PREFIX) :] if name.startswith(ENV_PREFIX) else name
        if isinstance(section, Mapping) and section.get(key.lower()) is not None:
            return str(section[key.lower()])
        flat = secrets.get(name)
        if flat is not None:
            return str(flat)
    return None


def _fields_from(
    env: Mapping[str, str], *, prefix: str, secrets: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Build the :class:`Settings` constructor kwargs from the two config layers."""

    def get(name: str) -> str | None:
        return _lookup(prefix + name, env, secrets)

    def text(name: str, default: str = "") -> str:
        value = get(name)
        return default if value is None else value

    def optional(name: str) -> str | None:
        value = get(name)
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    def flag(name: str, default: bool) -> bool:
        value = get(name)
        return default if value is None else parse_bool(value, key=prefix + name)

    def number(name: str, default: float) -> float:
        value = get(name)
        return default if value is None else parse_float(value, key=prefix + name)

    def whole(name: str, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
        value = get(name)
        return (
            default
            if value is None
            else parse_int(value, key=prefix + name, minimum=minimum, maximum=maximum)
        )

    encrypt = text("ENCRYPT", "auto").lower() or "auto"
    fields: dict[str, Any] = {
        "uri": text("URI", DEFAULT_URI) or DEFAULT_URI,
        "user": text("USER", "neo4j") or "neo4j",
        "password": text("PASSWORD", ""),
        "database": optional("DATABASE"),
        "encrypt": encrypt,
        "ca_cert_file": text("CA_CERT_FILE", ""),
        "impersonated_user": text("IMPERSONATED_USER", ""),
        "connection_timeout_secs": number("CONNECTION_TIMEOUT_SECS", 15.0),
        "connection_acquisition_timeout_secs": number("CONNECTION_ACQUISITION_TIMEOUT_SECS", 60.0),
        "max_connection_pool_size": whole("MAX_CONNECTION_POOL_SIZE", 100),
        "max_connection_lifetime_secs": number("MAX_CONNECTION_LIFETIME_SECS", 3600.0),
        "liveness_check_timeout_secs": number("LIVENESS_CHECK_TIMEOUT_SECS", 30.0),
        "query_timeout_secs": number("QUERY_TIMEOUT_SECS", 30.0),
        "readonly": flag("READONLY", True),
        "allow_browser_config": flag("ALLOW_BROWSER_CONFIG", True),
        "allow_dashboard_writes": flag("ALLOW_DASHBOARD_WRITES", False),
        "max_graph_nodes": whole("MAX_GRAPH_NODES", 300),
        "max_graph_edges": whole("MAX_GRAPH_EDGES", 800),
        "default_depth": whole("DEFAULT_DEPTH", 1),
        "max_depth": whole("MAX_DEPTH", 3, maximum=10),
        "max_query_rows": whole("MAX_QUERY_ROWS", 1000),
        "canvas_node_cap": whole("CANVAS_NODE_CAP", 1200),
        "app_title": text("APP_TITLE", DEFAULT_APP_TITLE) or DEFAULT_APP_TITLE,
        "log_level": text("LOG_LEVEL", "INFO") or "INFO",
        "vis_js_path": text("VIS_JS_PATH", ""),
        "vis_js_url": text("VIS_JS_URL", DEFAULT_VIS_JS_URL) or DEFAULT_VIS_JS_URL,
        "theme_path": text("THEME_PATH", ""),
        "theme_name": text("THEME", ""),
    }
    return fields

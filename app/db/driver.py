"""Driver lifecycle: one probe path, one pooled registry, one friendly error message.

Rules this module enforces:

* A driver is created from :meth:`app.config.Settings.driver_kwargs` **only**, so every
  transport decision (encryption mode, CA file, pool, timeouts) lives in one place.
* Drivers are pooled by ``settings.connection_key`` in a :class:`DriverRegistry`.  They
  never go into Streamlit session state - only the key does - because a driver holds
  sockets and cannot be pickled, hashed, or diffed by Streamlit's widget machinery.
* Every exception leaving this module is classified into a category plus *actionable*
  hints, and messages never echo the password.
"""

from __future__ import annotations

import atexit
import re
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

import neo4j
from neo4j.exceptions import Neo4jError

from app.config import Settings

__all__ = [
    "ConnectionProbe",
    "DriverRegistry",
    "classify_exception",
    "default_registry",
    "describe_error",
    "install_shutdown_hook",
    "open_driver",
    "probe",
    "reset_default_registry",
    "safe_error_text",
    "session_for",
]

CATEGORIES = (
    "unreachable",
    "auth",
    "tls",
    "config",
    "database",
    "query",
    "server",
    "unknown",
)

# Resolved lazily by name: not every driver release ships every class, and a missing
# name simply never matches.  Every name here exists in neo4j 5.28; the guard is for the
# release where one of them moves.  ``Neo4jError`` / ``ClientError`` are deliberately
# absent - their server-side ``code`` is what identifies the failure, see _CODE_MARKERS.
_EXCEPTION_NAMES: dict[str, str] = {
    "ServiceUnavailable": "unreachable",
    "ReadServiceUnavailable": "unreachable",
    "WriteServiceUnavailable": "unreachable",
    "RoutingServiceUnavailable": "unreachable",
    "SessionExpired": "server",
    "SessionError": "server",
    "TransientError": "server",
    "NotALeader": "server",
    "IncompleteCommit": "server",
    "BrokenRecordError": "server",
    "UnsupportedServerProduct": "server",
    "TransactionError": "server",
    "TransactionNestingError": "server",
    "AuthError": "auth",
    "TokenExpired": "auth",
    "Forbidden": "auth",
    "ForbiddenOnReadOnlyDatabase": "config",
    "AuthConfigurationError": "config",
    "CertificateConfigurationError": "tls",
    "ConfigurationError": "config",
    "CypherSyntaxError": "query",
    "CypherTypeError": "query",
    "ConstraintError": "query",
    "DatabaseUnavailable": "database",
}

#: Hints for failures whose category alone would send the user hunting the wrong knob.
_CLASS_HINTS: dict[str, tuple[str, ...]] = {
    "ForbiddenOnReadOnlyDatabase": (
        "The server refused a write because this app runs read-only. That is the safety "
        "layer working: set `NEO4J_READONLY=false` only when you mean to write.",
    ),
    "AuthConfigurationError": (
        "The server offered an auth scheme these credentials cannot satisfy: check "
        "`NEO4J_USER` / `NEO4J_PASSWORD`, and for a bearer-token deployment the realm.",
    ),
    "CertificateConfigurationError": (
        "`NEO4J_CA_CERT_FILE` is unreadable or not a PEM file; for a self-signed "
        "certificate use `bolt+ssc://` instead.",
    ),
    "NotALeader": (
        "The routing table pointed at a follower. With a cluster use the `neo4j://` "
        "routing scheme rather than `bolt://` to a single member.",
    ),
}

#: ``Neo.ClientError.<area>`` fragments that identify the failure category.
_CODE_MARKERS: tuple[tuple[str, str], ...] = (
    ("security.unauthorized", "auth"),
    ("security.forbidden", "auth"),
    ("security.authorizationexpired", "auth"),
    ("security.auth", "auth"),
    ("security.tokenexpired", "auth"),
    ("security.rate", "server"),
    ("database.databasenotfound", "database"),
    ("database.notfound", "database"),
    ("database.unavailable", "database"),
    ("transaction.database", "database"),
    ("procedure.procedurenotfound", "query"),
    ("procedure.procedureruntime", "query"),
    ("statement.syntaxerror", "query"),
    ("statement.semanticerror", "query"),
    ("statement.parameter", "query"),
    ("statement.typemismatch", "query"),
    ("statement.dynamicparametertype", "query"),
    ("schema", "query"),
    ("consumer", "query"),
    ("server.clientregistration", "server"),
    ("server.outofmemory", "server"),
    ("server.transaction", "server"),
)

_HINTS: dict[str, tuple[str, ...]] = {
    "unreachable": (
        "Neo4j is not listening on that address: check `NEO4J_URI` (host and Bolt port, "
        "usually 7687) and start the database.",
        "From Docker Desktop / a container the host is usually `bolt://host.docker.internal:7687`.",
        "Firewall, VPN, or a stopped container produces the same failure; try "
        "`Test-NetConnection <host> -Port 7687`.",
    ),
    "auth": (
        "Check `NEO4J_USER` and `NEO4J_PASSWORD` (the sidebar form can override them per "
        "browser session when `NEO4J_ALLOW_BROWSER_CONFIG=true`).",
        "Aura needs a `neo4j+s://` URI and its own credentials; a fresh Neo4j 5 install "
        "forces a password change on first login.",
    ),
    "tls": (
        "Use `bolt+s://` for a certificate a CA signed and `bolt+ssc://` for a self-signed "
        "certificate.",
        "For a private CA, keep `bolt://` and point `NEO4J_CA_CERT_FILE` at the CA file; "
        "`NEO4J_ENCRYPT=off` is a debugging escape hatch, not a deployment setting.",
    ),
    "config": (
        "A setting value is unusable: check `NEO4J_URI` (scheme `bolt://`, `neo4j://`, "
        "`bolt+s://`, `bolt+ssc://`), `NEO4J_CA_CERT_FILE` and the numeric limits.",
        "`scripts/smoke_connect.py` prints the resolved configuration without the password.",
    ),
    "database": (
        "`NEO4J_DATABASE` names a database that does not exist here. Run "
        "`SHOW DATABASES` and set the name, or leave `NEO4J_DATABASE` empty to use the "
        "home database of the logged-in user.",
    ),
    "query": (
        "Cypher rejected the statement: check the syntax, the parameters, and whether a "
        "procedure exists in this edition (APOC/GDS are optional).",
    ),
    "server": (
        "The database refused or dropped the request: check its memory settings, its "
        "cluster state, and that this user's role allows the work.",
        "Transient failures are usually load-balancer related: with Aura or a cluster "
        "prefer the `neo4j+s://` routing scheme over a single `bolt://` member.",
    ),
    "unknown": (
        "Unclassified driver failure: the message above is the starting point; the "
        "Neo4j log under `logs/debug.log` usually has the detail.",
    ),
}

_PASSWORD_PATTERN = re.compile(r"(?i)(password[\"']?\s*[:=]\s*)([^\s,;\"'}]+)")
_CREDENTIAL_URI_PATTERN = re.compile(r"(?i)(\w+://)([^/\s@]+):([^@\s]+)@")


def scrub_secrets(text: str) -> str:
    """Remove anything that looks like a password from a message."""
    cleaned = _PASSWORD_PATTERN.sub(r"\1***", text or "")
    return _CREDENTIAL_URI_PATTERN.sub(r"\1\2:***@", cleaned)


MAX_ERROR_CHARS = 240


def safe_error_text(value: BaseException | str, *, limit: int = MAX_ERROR_CHARS) -> str:
    """One bounded, credential-free line from a failure: an exception, or the server's
    own text as stored by a partial read.

    The server's words are the only useful clue to an auth, TLS, routing, or
    permission problem, so the scripts and the sidebar print them.  Driver failures
    quote the connection string, so the text goes through :func:`scrub_secrets` -
    this project's redactor, declared as a sanitizer for the code scanner under
    ``codeql/`` - is collapsed onto one line, and is cut to ``limit`` characters so a
    stack of server detail never lands in a log.
    """
    text = scrub_secrets(" ".join(str(value).split()))
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


@dataclass
class ConnectionProbe:
    """The outcome of one connectivity check - safe to render, safe to log."""

    ok: bool
    message: str = ""
    hints: tuple[str, ...] = ()
    server_version: str = ""
    address: str = ""
    edition: str = ""
    database: str = ""
    elapsed_ms: float = 0.0
    summary: dict[str, str] = field(default_factory=dict)
    category: str = ""

    @property
    def badge(self) -> str:
        return "connected" if self.ok else "not connected"

    @property
    def elapsed_label(self) -> str:
        return f"{self.elapsed_ms:.0f} ms" if self.elapsed_ms >= 1 else "<1 ms"

    @property
    def detail_lines(self) -> tuple[str, ...]:
        lines = [f"Server: {self.server_version}" if self.server_version else ""]
        if self.edition:
            lines.append(f"Edition: {self.edition}")
        if self.address:
            lines.append(f"Address: {self.address}")
        if self.database:
            lines.append(f"Database: {self.database}")
        lines.append(f"Check: {self.elapsed_label}")
        return tuple(line for line in lines if line)


def _exception_categories() -> dict[type, tuple[str, str]]:
    mapping: dict[type, tuple[str, str]] = {}
    for name, category in _EXCEPTION_NAMES.items():
        cls = getattr(neo4j.exceptions, name, None)
        if isinstance(cls, type) and issubclass(cls, BaseException):
            mapping.setdefault(cls, (category, name))
    return mapping


def classify_exception(exc: BaseException) -> tuple[str, tuple[str, ...]]:
    """Map an exception to ``(category, hints)`` - the only thing the UI shows.

    The hints are the product of this module: a category that only says "auth" is a
    shrug, so every category ships hints naming the exact setting to change, and a few
    classes prepend a hint that names the one knob that actually matters.
    """
    category, matched = _category_for(exc)
    hints = _HINTS.get(category, _HINTS["unknown"])
    extra = _CLASS_HINTS.get(matched)
    if extra:
        hints = (*extra, *hints)
    return category, hints


def _category_for(exc: BaseException) -> tuple[str, str]:
    """``(category, matched_class_name)`` - class hierarchy first, server code as the tie-break."""
    categories = _exception_categories()
    best = ""
    matched = ""
    for cls in type(exc).__mro__:
        entry = categories.get(cls)
        if entry:
            best, matched = entry
            break
    if isinstance(exc, Neo4jError):
        code = str(getattr(exc, "code", "") or "").lower()
        for marker, marker_category in _CODE_MARKERS:
            if marker in code:
                # The server's own code is more specific than the class it maps to.
                if best in ("", "unknown", "server", "query") and marker_category not in (
                    "",
                    "unknown",
                    "query",
                ):
                    best = marker_category
                break
        if best == "" and code.startswith("neo.clienterror"):
            best = "query"
        if best == "" and code.startswith("neo.transienterror"):
            best = "server"
    if best == "":
        text = f"{type(exc).__name__} {exc}".lower()
        if "ssl" in text or "certificate" in text or "handshake" in text:
            best, matched = "tls", "CertificateConfigurationError"
        elif "connection refused" in text or "getaddrinfo" in text or "timed out" in text:
            best = "unreachable"
    return (best or "unknown"), matched


def describe_error(exc: BaseException) -> str:
    """One secret-free line for a failure (the full class name is kept, the password is not)."""
    text = scrub_secrets(" ".join(str(exc).split())) if exc is not None else ""
    name = type(exc).__name__
    if not text:
        return name
    if name.lower() not in text.lower():
        text = f"{name}: {text}"
    return text[:400]


def open_driver(settings: Settings) -> neo4j.Driver:
    """Open a driver from settings, translating configuration failures into ``config``."""
    return neo4j.GraphDatabase.driver(
        settings.uri, auth=settings.auth(), **settings.driver_kwargs()
    )


@contextmanager
def session_for(
    registry: DriverRegistry,
    settings: Settings,
    *,
    database: str | None = None,
    readonly: bool | None = None,
) -> Iterator[neo4j.Session]:
    """Yield a session from the pooled driver, in the right access mode.

    ``readonly`` defaults to ``settings.readonly``; ``READ_ACCESS`` is what the server
    enforces, the Cypher screen in :mod:`app.core.safety` is what the app *shows*.
    """
    driver = registry.get(settings)
    kwargs = settings.session_kwargs(database=database)
    read_only = settings.readonly if readonly is None else bool(readonly)
    kwargs["default_access_mode"] = neo4j.READ_ACCESS if read_only else neo4j.WRITE_ACCESS
    with driver.session(**kwargs) as session:
        yield session


class DriverRegistry:
    """Pooled drivers keyed by ``settings.connection_key`` (thread-safe).

    One key per distinct credential/URI/database combination.  When the *active* key
    changes - a user edited the sidebar form - the drivers for the previous keys are
    closed, so rotating credentials cannot leak a live pool.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._drivers: dict[str, neo4j.Driver] = {}
        self._active: str | None = None

    def get(self, settings: Settings) -> neo4j.Driver:
        key = settings.connection_key
        with self._lock:
            driver = self._drivers.get(key)
            if driver is None:
                driver = open_driver(settings)
                self._drivers[key] = driver
            if self._active != key:
                self._close_others(key)
                self._active = key
            return driver

    def _close_others(self, keep: str) -> None:
        for stale in [name for name in self._drivers if name != keep]:
            self.close(stale)

    def close(self, key: str | None = None) -> None:
        """Close one pooled driver, or every driver when ``key`` is omitted."""
        if key is None:
            self.close_all()
            return
        with self._lock:
            driver = self._drivers.pop(key, None)
            if driver is not None:
                _quiet_close(driver)
            if self._active == key:
                self._active = next(iter(self._drivers), None)

    def close_all(self) -> None:
        with self._lock:
            for key in list(self._drivers):
                self.close(key)
            self._active = None

    def keys(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._drivers)

    def __contains__(self, key: str) -> bool:
        with self._lock:
            return key in self._drivers

    def __enter__(self) -> DriverRegistry:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close_all()

    def __len__(self) -> int:
        with self._lock:
            return len(self._drivers)


def _quiet_close(driver: neo4j.Driver) -> None:
    with suppress(Exception):  # closing must never raise on shutdown
        driver.close()


_DEFAULT: DriverRegistry | None = None
_HOOK_INSTALLED = False


def default_registry() -> DriverRegistry:
    """The process-wide registry (installed shutdown hook closes it at exit)."""
    global _DEFAULT
    with threading.Lock():
        if _DEFAULT is None:
            _DEFAULT = DriverRegistry()
            install_shutdown_hook()
    return _DEFAULT


def reset_default_registry() -> None:
    """Close and drop the process-wide registry (used by the tests)."""
    global _DEFAULT
    with threading.Lock():
        if _DEFAULT is not None:
            _DEFAULT.close_all()
        _DEFAULT = None


def install_shutdown_hook() -> None:
    """Close pooled drivers at interpreter exit (idempotent)."""
    global _HOOK_INSTALLED
    if _HOOK_INSTALLED:
        return
    atexit.register(lambda: _DEFAULT.close_all() if _DEFAULT is not None else None)
    _HOOK_INSTALLED = True


# ---------------------------------------------------------------------------------------
# probe
# ---------------------------------------------------------------------------------------


def _scalar(session: neo4j.Session, statement: str) -> Mapping[str, Any] | None:
    """Run a read statement, returning the first record as a dict, or ``None``."""
    result = session.run(statement)
    for record in result:
        return dict(record)
    return None


def _server_facts(session: neo4j.Session, settings: Settings) -> dict[str, str]:
    facts: dict[str, str] = {}
    try:
        row = _scalar(
            session,
            "CALL dbms.components() YIELD name, versions, edition "
            "RETURN name AS name, versions[0] AS version, edition AS edition",
        )
        if row:
            facts["server_version"] = str(row.get("version") or "")
            facts["edition"] = str(row.get("edition") or "")
    except Exception:  # noqa: BLE001 - Aura forbids dbms.components; the fallback is SHOW
        pass
    for statement in (
        "SHOW DEFAULT DATABASE YIELD name RETURN name AS name",
        "SHOW HOME DATABASE YIELD name RETURN name AS name",
        "SHOW DATABASES YIELD name, current, default WHERE current = true "
        "RETURN name AS name, default AS default",
    ):
        try:
            row = _scalar(session, statement)
        except Exception:  # noqa: BLE001 - old servers lack these commands
            continue
        if not row:
            continue
        name = str(row.get("name") or "")
        if name:
            facts.setdefault("database", name)
        if settings.database_label.startswith("<") and name:
            facts["database"] = name
    return facts


def probe(settings: Settings) -> ConnectionProbe:
    """Open a driver, verify connectivity, collect server facts, close the driver.

    Self-contained on purpose: the sidebar runs this on demand, so it must not touch the
    pooled registry (a half-open pool under a bad password would poison later queries).
    """
    started = time.perf_counter()
    driver = None
    try:
        driver = open_driver(settings)
        driver.verify_connectivity()
        facts: dict[str, str] = {}
        with driver.session(**settings.session_kwargs()) as session:
            facts = _server_facts(session, settings)
        address = ""
        version = facts.get("server_version", "")
        try:
            info = driver.get_server_info()
            address = str(getattr(info, "address", "") or "")
            version = version or str(getattr(info, "protocol_version", "") or "")
        except Exception:  # noqa: BLE001 - informational only
            pass
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        summary = dict(settings.safe_summary())
        summary.update(
            {
                "Server version": version,
                "Edition": facts.get("edition", ""),
                "Database in use": facts.get("database", settings.database_label),
                "Check time": f"{elapsed_ms:.0f} ms",
            }
        )
        summary = {key: value for key, value in summary.items() if value}
        return ConnectionProbe(
            ok=True,
            message=f"Connected to {settings.server_description}",
            server_version=version,
            address=address,
            edition=facts.get("edition", ""),
            database=facts.get("database", ""),
            elapsed_ms=elapsed_ms,
            summary=summary,
            category="ok",
        )
    except Exception as exc:  # noqa: BLE001 - the probe's contract is "never raises"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        category, hints = classify_exception(exc)
        message = describe_error(exc)
        summary = dict(settings.safe_summary())
        summary["Category"] = category
        summary["Check time"] = f"{elapsed_ms:.0f} ms"
        return ConnectionProbe(
            ok=False,
            message=message,
            hints=hints,
            elapsed_ms=elapsed_ms,
            summary=summary,
            category=category,
        )
    finally:
        if driver is not None:
            _quiet_close(driver)

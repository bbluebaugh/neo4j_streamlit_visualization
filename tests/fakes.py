"""Duck-typed Neo4j objects for the offline suite.

The driver's own ``Node``/``Relationship``/``Path`` classes have private constructor shapes
(``Node(graph, element_id, id_, labels, properties)``) and are never built in tests;
``app.db.results`` only ever *reads* the public surface - ``element_id``, ``labels``,
``items()``, ``type``, ``start_node``, ``end_node``, ``nodes``, ``relationships`` - so these
fakes implement exactly that, and the coercion code is exercised for real.

A statement table (needle -> result or exception) drives :class:`FakeSession`; matching is
substring, in insertion order, so put specific needles before general ones.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, ClassVar

from neo4j.exceptions import (
    AuthError,
    ClientError,
    Forbidden,
    ForbiddenOnReadOnlyDatabase,
    Neo4jError,
    ServiceUnavailable,
    TokenExpired,
    TransactionNestingError,
)

# The driver's exception classes are re-exported so tests can name them in ``pytest.raises``.
__all__ = [
    "AuthError",
    "ClientError",
    "Forbidden",
    "ForbiddenOnReadOnlyDatabase",
    "Neo4jError",
    "ServiceUnavailable",
    "TokenExpired",
    "TransactionNestingError",
]


def with_code(error: BaseException, code: str) -> BaseException:
    """Attach a server ``code``. Neo4j 5.28 deprecates the setter, so silence the warning."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        error.code = code  # type: ignore[attr-defined]
    return error


def client_error(
    message: str = "There is no such statement",
    code: str = "Neo.ClientError.Statement.SyntaxError",
) -> ClientError:
    return with_code(ClientError(message), code)  # type: ignore[return-value]


def forbidden(
    message: str = "Permission denied", code: str = "Neo.ClientError.Forbidden.Forbidden"
) -> Forbidden:
    return with_code(Forbidden(message), code)  # type: ignore[return-value]


def read_only_error(
    message: str = "Writing in read access mode not allowed",
) -> ForbiddenOnReadOnlyDatabase:
    return with_code(
        ForbiddenOnReadOnlyDatabase(message),
        "Neo.ClientError.Forbidden.ForbiddenOnReadOnlyDatabase",
    )  # type: ignore[return-value]


def service_unavailable(message: str = "Couldn't connect to 127.0.0.1:7687") -> ServiceUnavailable:
    return ServiceUnavailable(message)


def auth_error(message: str = "Unable to authenticate due to invalid credentials") -> AuthError:
    return with_code(AuthError(message), "Neo.ClientError.Security.Unauthorized")  # type: ignore[return-value]


def token_expired(message: str = "Token expired") -> TokenExpired:
    return with_code(TokenExpired(message), "Neo.ClientError.Security.TokenExpired")  # type: ignore[return-value]


def nesting_error(message: str = "Nested queries are not allowed") -> TransactionNestingError:
    return TransactionNestingError(message)


class FakeNode:
    """Stands in for ``neo4j.graph.Node``: labels, element id, and property items."""

    def __init__(
        self,
        element_id: str,
        labels: Iterable[str] = (),
        properties: Mapping[str, Any] | None = None,
    ) -> None:
        self.element_id = str(element_id)
        self.id = int(element_id) if str(element_id).lstrip("-").isdigit() else 0
        self.labels = frozenset(labels)
        self._properties = dict(properties or {})

    def items(self) -> Iterator[tuple[str, Any]]:
        return iter(self._properties.items())

    def keys(self) -> list[str]:
        return list(self._properties)

    def get(self, name: str, default: Any = None) -> Any:
        return self._properties.get(name, default)


class FakeRelationship:
    """Stands in for ``neo4j.graph.Relationship``: type, endpoints, and properties."""

    def __init__(
        self,
        element_id: str,
        rel_type: str = "REL",
        start: str = "0",
        end: str = "1",
        properties: Mapping[str, Any] | None = None,
    ) -> None:
        self.element_id = str(element_id)
        self.id = int(element_id) if str(element_id).lstrip("-").isdigit() else 0
        self.type = rel_type
        self.start_node = FakeNode(start)
        self.end_node = FakeNode(end)
        self._properties = dict(properties or {})

    def items(self) -> Iterator[tuple[str, Any]]:
        return iter(self._properties.items())

    def keys(self) -> list[str]:
        return list(self._properties)


class FakePath:
    """Stands in for ``neo4j.graph.Path``: the node and relationship sequences."""

    def __init__(
        self, nodes: Iterable[FakeNode] = (), relationships: Iterable[FakeRelationship] = ()
    ) -> None:
        self.nodes = list(nodes)
        self.relationships = list(relationships)


def node(element_id: str, labels: Iterable[str] = ("Person",), **properties: Any) -> FakeNode:
    return FakeNode(element_id, labels, properties)


def rel(
    element_id: str,
    rel_type: str = "KNOWS",
    start: str = "1",
    end: str = "2",
    **properties: Any,
) -> FakeRelationship:
    return FakeRelationship(element_id, rel_type, start, end, properties)


def path(*members: FakeNode | FakeRelationship) -> FakePath:
    nodes = [item for item in members if isinstance(item, FakeNode)]
    relationships = [item for item in members if isinstance(item, FakeRelationship)]
    return FakePath(nodes, relationships)


class FakeRecord(dict):
    """A record: a mapping plus the column order ``Result.keys()`` would report."""

    _keys: ClassVar[list[str]] = []

    def __init__(
        self, mapping: Mapping[str, Any] | None = None, keys: Iterable[str] | None = None
    ) -> None:
        super().__init__(mapping or {})
        self._record_keys = list(keys) if keys is not None else list(self)

    def keys(self) -> list[str]:  # type: ignore[override]
        return list(self._record_keys)


class FakeCounters:
    """Summary counters, attribute-shaped like the driver's ``SummaryCounters``."""

    def __init__(self, **values: int) -> None:
        for name, value in values.items():
            setattr(self, name, value)


class FakeNotification:
    def __init__(
        self,
        code: str = "Neo.ClientNotification.Statement.UnknownLabelWarning",
        severity: str = "WARNING",
        description: str = "The label is not in the schema.",
        line: int | None = 1,
    ) -> None:
        self.code = code
        self.severity = severity
        self.description = description
        self.position = FakePosition(line)


class FakePosition:
    def __init__(self, line: int | None = 1) -> None:
        self.line = line
        self.column = 1
        self.offset = -1


class FakeSummary:
    def __init__(
        self,
        counters: Mapping[str, int] | None = None,
        notifications: Iterable[FakeNotification] = (),
        *,
        database: str = "neo4j",
        server_version: str = "5.26.0",
        query: str = "RETURN 1",
    ) -> None:
        self.counters = FakeCounters(**dict(counters or {}))
        self.notifications = list(notifications)
        self.database = database
        self.server = FakeServerInfo(version=server_version)
        self.query = FakeQuery(query)
        self.result_available_after = 1.0
        self.consumed_after = 2.0


class FakeServerInfo:
    def __init__(self, version: str = "5.26.0", address: str = "127.0.0.1:7687") -> None:
        self.address = address
        self.agent = f"Neo4jGraph/{version}"
        self.protocol_version = 54
        self.server = version


class FakeQuery:
    def __init__(self, text: str = "RETURN 1") -> None:
        self.text = text
        self.parameters = {}


class FakeResult:
    """A ``Result``: iterable records, ``keys``, ``single``, and ``consume``."""

    def __init__(
        self,
        keys: Iterable[str] = (),
        records: Iterable[Mapping[str, Any]] = (),
        summary: FakeSummary | None = None,
    ) -> None:
        self._keys = list(keys)
        self._records = [
            record if isinstance(record, FakeRecord) else FakeRecord(record, self._keys)
            for record in records
        ]
        self._summary = summary or FakeSummary()
        self.consumed = False

    def __iter__(self) -> Iterator[FakeRecord]:
        return iter(self._records)

    def keys(self) -> list[str]:
        return list(self._keys)

    def single(self) -> FakeRecord | None:
        return self._records[0] if self._records else None

    def consume(self) -> FakeSummary:
        self.consumed = True
        return self._summary

    def data(self) -> list[dict[str, Any]]:
        return [dict(zip(self._keys, record.values(), strict=False)) for record in self._records]


Statement = FakeResult | BaseException | list[FakeRecord]


class FakeSession:
    """A session driven by a statement table: needle -> result, records, or exception."""

    def __init__(
        self, table: Mapping[str, Statement] | None = None, *, summary: FakeSummary | None = None
    ) -> None:
        self.table: dict[str, Statement] = dict(table or {})
        self.summary = summary or FakeSummary()
        self.runs: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self.session_kwargs: dict[str, Any] = {}

    def run(
        self, statement: str, parameters: Mapping[str, Any] | None = None, **kwargs: Any
    ) -> FakeResult:
        merged = dict(parameters or {})
        merged.update(kwargs)
        self.runs.append((statement, merged))
        for needle, value in self.table.items():
            if needle in statement:
                if isinstance(value, BaseException):
                    raise value
                if isinstance(value, FakeResult):
                    return value
                return FakeResult(keys=_keys_of(value), records=value, summary=self.summary)
        raise client_error(f"No test table entry matches: {statement[:60]}")

    def last_statement(self) -> str:
        return self.runs[-1][0] if self.runs else ""

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False


def _keys_of(records: Iterable[Mapping[str, Any]]) -> list[str]:
    keys: list[str] = []
    for record in records:
        for name in record:
            if name not in keys:
                keys.append(str(name))
    return keys


class FakeDriver:
    """A driver handed to code that expects ``neo4j.Driver``.

    ``sessions`` is the list handed out by :meth:`session` in order, so a test can watch
    how many sessions a call opens - and ``closed`` proves the lifecycle was respected.
    """

    def __init__(
        self,
        sessions: Iterable[FakeSession] = (),
        *,
        server_info: FakeServerInfo | None = None,
        connectivity_error: BaseException | None = None,
    ) -> None:
        self._sessions = list(sessions)
        self.server_info = server_info or FakeServerInfo()
        self.connectivity_error = connectivity_error
        self.closed = False
        self.sessions_opened = 0
        self.verify_calls = 0

    def verify_connectivity(self) -> None:
        self.verify_calls += 1
        if self.connectivity_error is not None:
            raise self.connectivity_error

    def session(self, **kwargs: Any) -> FakeSession:
        self.sessions_opened += 1
        session = self._sessions.pop(0) if self._sessions else FakeSession()
        session.session_kwargs = kwargs
        return session

    def get_server_info(self) -> FakeServerInfo:
        return self.server_info

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeDriver:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False

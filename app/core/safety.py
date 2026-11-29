"""The read-only Cypher screen: classify a statement before it reaches the server.

Two independent guarantees back the app's "it never writes" promise:

1. every session is opened with ``default_access_mode=neo4j.READ_ACCESS`` (the server
   rejects writes in a read transaction) - implemented in :mod:`app.db.queries`;
2. this module refuses mutating statements **locally**, so a typo never costs a
   round-trip and the reason is shown in the user's language.

Detection is lexical, deliberately conservative, and string/comment aware: literals are
masked (so ``WHERE n.name = 'DELETE'`` is a read) and comments are dropped (so
``// CREATE`` is not a write).  A false refusal is always explainable and can be
switched off for a scratch database with ``NEO4J_READONLY=false``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "PROCEDURE_ALLOWLIST",
    "READ_PROCEDURE_PREFIXES",
    "READ_STARTERS",
    "SCHEMA_STARTERS",
    "WRITE_KEYWORDS",
    "WRITE_PROCEDURE_PREFIXES",
    "SafetyVerdict",
    "check_statement",
    "classify_statement",
    "is_read_only",
    "parameter_names",
    "read_only_suggestions",
    "refusal_message",
    "split_statements",
    "strip_comments",
]

#: Clause keywords that mutate the graph.  ``TRANSACTIONS`` only appears in
#: ``CALL { … } IN TRANSACTIONS``, which is a batch mutation.
WRITE_KEYWORDS: frozenset[str] = frozenset(
    {
        "CREATE",
        "MERGE",
        "DELETE",
        "DETACH",
        "SET",
        "REMOVE",
        "DROP",
        "LOAD",
        "FOREACH",
        "GRANT",
        "REVOKE",
        "DENY",
        "ALTER",
        "RENAME",
        "IMPORT",
        "TRANSACTIONS",
        "REPLACEMENT",  # CALL db.index... / TEXT INDEX REPLACEMENT
    }
)

#: Statements that start a read.  Anything else is "unknown" and refused in read-only mode.
READ_STARTERS: frozenset[str] = frozenset(
    {"MATCH", "OPTIONAL", "WITH", "RETURN", "UNWIND", "CALL", "WHERE", "LIMIT", "SKIP", "ORDER"}
)
SCHEMA_STARTERS: frozenset[str] = frozenset({"SHOW", "DESCRIBE", "DESC", "EXPLAIN", "PROFILE"})

#: Procedure namespaces that are reads (case-insensitive prefixes).
READ_PROCEDURE_PREFIXES: tuple[str, ...] = ("db.", "gds.", "algo.", "apoc.")
#: ...minus these, which mutate even inside a read namespace.
WRITE_PROCEDURE_PREFIXES: tuple[str, ...] = (
    "apoc.create.",
    "apoc.merge.",
    "apoc.delete.",
    "apoc.remove.",
    "apoc.set.",
    "apoc.refactor.",
    "apoc.node.",
    "apoc.periodic.",
    "apoc.do.",
    "apoc.cypher.doit",
    "apoc.cypher.runmany",
    "apoc.cypher.runfirstcolumn",
    "apoc.text.",  # not a write, but never useful here; kept out to keep the surface small
)
#: Admin surface: refused in read-only mode, allowed when the operator opts out.
PROCEDURE_ALLOWLIST: tuple[str, ...] = READ_PROCEDURE_PREFIXES

_WRITE_PROCEDURES = WRITE_PROCEDURE_PREFIXES
_CALL_RE = re.compile(r"(?i)\bCALL\s*\{")
_PROC_RE = re.compile(r"(?i)\bCALL\s+([A-Za-z_][A-Za-z0-9_.]*)")
_PARAM_RE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MULTI_HINT = "Run one statement at a time: the driver rejects multi-statement strings."


@dataclass(frozen=True)
class SafetyVerdict:
    """The screen's answer.  ``kind`` is one of the :func:`classify_statement` kinds."""

    allowed: bool
    kind: str
    reason: str
    statement: str
    suggestions: tuple[str, ...] = field(default_factory=tuple)
    keyword: str = ""


def strip_comments(cypher: str) -> str:
    """Remove comments and mask string literals, preserving length and newlines.

    One pass over the text tracks quotes (``'``, ``"``, back-tick identifiers, with
    ``\\`` and doubled-back-tick escapes), ``//`` and ``--`` line comments and ``/* */``
    block comments.  Masking with spaces keeps offsets and clause structure intact, so
    callers can tokenize the result without re-parsing strings.
    """
    out: list[str] = []
    i = 0
    n = len(cypher)
    while i < n:
        char = cypher[i]
        nxt = cypher[i + 1] if i + 1 < n else ""
        if char == "/" and nxt == "/":
            out.extend(" " for _ in range(2))
            i += 2
            while i < n and cypher[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if char == "-" and nxt == "-":
            out.extend("  ")
            i += 2
            while i < n and cypher[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if char == "/" and nxt == "*":
            out.extend("  ")
            i += 2
            while i < n and not (cypher[i] == "*" and i + 1 < n and cypher[i + 1] == "/"):
                out.append("\n" if cypher[i] == "\n" else " ")
                i += 1
            out.extend("  ")
            i += 2
            continue
        if char in ("'", '"'):
            out.append(char)
            i += 1
            while i < n:
                current = cypher[i]
                if current == "\\" and i + 1 < n:
                    out.extend("  ")
                    i += 2
                    continue
                if current == char:
                    out.append(char)
                    i += 1
                    break
                out.append("\n" if current == "\n" else " ")
                i += 1
            continue
        if char == "`":
            out.append(char)
            i += 1
            while i < n:
                if cypher[i] == "`":
                    if i + 1 < n and cypher[i + 1] == "`":  # escaped back-tick
                        out.extend("  ")
                        i += 2
                        continue
                    out.append("`")
                    i += 1
                    break
                out.append("\n" if cypher[i] == "\n" else " ")
                i += 1
            continue
        out.append(char)
        i += 1
    return "".join(out)


def split_statements(cypher: str) -> list[str]:
    """Split on top-level ``;`` (comments and literals masked first).

    The scan runs over the masked text (so a ``;`` inside a string or comment is
    invisible) but the returned parts are slices of the **original**: what the user
    typed is what gets executed, comments included.
    """
    original = cypher or ""
    masked = strip_comments(original)
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(masked):
        if char in "({[":
            depth += 1
        elif char in ")}]":
            depth = max(0, depth - 1)
        if char == ";" and depth == 0:
            parts.append(original[start:index])
            start = index + 1
    parts.append(original[start:])
    return [part for part in (chunk.strip() for chunk in parts) if part]


def _neighbours(masked: str, start: int, end: int) -> tuple[str, str]:
    """The nearest non-space characters before and after a token."""
    before = ""
    index = start - 1
    while index >= 0:
        if not masked[index].isspace():
            before = masked[index]
            break
        index -= 1
    after = ""
    index = end
    while index < len(masked):
        if not masked[index].isspace():
            after = masked[index]
            break
        index += 1
    return before, after


def write_keywords(masked: str) -> list[str]:
    """Clause-level write keywords, ignoring property keys, accessors and map keys.

    ``n.start`` and ``{start: 1}`` are data, not the deprecated ``START`` clause, so a
    token preceded by ``.``/``$`` or followed by ``:`` (a map key) never counts.  A token
    followed by ``(`` **does** count: ``CREATE``, ``MERGE``, ``DELETE`` and ``SET`` are
    never function names, and the parenthesised form ``MERGE (n:P {x: 1})`` is the
    commonest write there is.
    """
    hits: list[str] = []
    for match in _WORD_RE.finditer(masked):
        word = match.group(0).upper()
        if word not in WRITE_KEYWORDS:
            continue
        before, after = _neighbours(masked, match.start(), match.end())
        if before in (".", "$") or after == ":":
            continue
        hits.append(word)
    return hits


def procedure_names(masked: str) -> list[str]:
    """Lower-cased procedure names referenced by ``CALL name(...)``."""
    return [match.group(1).lower() for match in _PROC_RE.finditer(masked)]


def classify_statement(cypher: str) -> str:
    """``empty`` · ``multi`` · ``write`` · ``procedure`` · ``schema`` · ``read`` ·
    ``parameter`` · ``unknown``."""
    masked = strip_comments(cypher)
    if not masked.strip():
        return "empty"
    if len(split_statements(masked)) > 1:
        return "multi"
    if write_keywords(masked):
        return "write"
    names = procedure_names(masked)
    if names:
        lowered = [name + "." for name in names]
        if any(name.startswith(_WRITE_PROCEDURES) for name in lowered):
            return "write"
        if not any(name.startswith(READ_PROCEDURE_PREFIXES) for name in lowered):
            return "procedure"
    if _CALL_RE.search(masked):
        return "read"  # CALL { } subquery: keywords inside were screened above
    first = _WORD_RE.search(masked)
    if first is None:
        return "unknown"
    starter = first.group(0).upper()
    if masked.lstrip().startswith("$"):
        return "parameter"
    if starter in SCHEMA_STARTERS:
        return "schema"
    if starter in READ_STARTERS:
        return "read"
    return "unknown"


def is_read_only(cypher: str) -> bool:
    """True when the statement is a read, a schema read or a read procedure."""
    return classify_statement(cypher) in {"read", "schema", "parameter"}


def read_only_suggestions() -> tuple[str, ...]:
    return (
        "Remove the mutating clause - this app runs every session with "
        "default_access_mode=neo4j.READ_ACCESS, so the server would reject it anyway.",
        "Use the Graph tab to explore, the Table tab and SHOW/RETURN statements to read.",
        "For a scratch database, set the environment variable NEO4J_READONLY=false "
        "(never in a shared deployment).",
    )


def check_statement(cypher: str, *, readonly: bool = True) -> SafetyVerdict:
    """The single decision point used by the Cypher tab and :mod:`app.db.queries`."""
    masked = strip_comments(cypher)
    kind = classify_statement(cypher)
    statement = " ".join(masked.split())
    hits = write_keywords(masked)
    keyword = hits[0] if hits else ""

    if kind == "empty":
        return SafetyVerdict(False, kind, "The statement is empty.", statement, ("Type a query.",))
    if kind == "multi":
        return SafetyVerdict(False, kind, _MULTI_HINT, statement, (_MULTI_HINT,))
    if kind == "write":
        reason = (
            f"{keyword} is a write keyword"
            if keyword
            else "This calls a write procedure"
            if procedure_names(masked)
            else "This statement mutates the graph"
        )
        if readonly:
            return SafetyVerdict(False, kind, reason, statement, read_only_suggestions(), keyword)
        return SafetyVerdict(
            True, kind, f"{reason} - allowed because NEO4J_READONLY=false.", statement
        )
    if kind == "procedure":
        names = ", ".join(sorted(set(procedure_names(masked)))) or "unknown procedure"
        reason = (
            f"{names} is not in the read procedure allow-list "
            f"({', '.join(READ_PROCEDURE_PREFIXES)}…)."
        )
        if readonly:
            return SafetyVerdict(
                False,
                kind,
                reason,
                statement,
                (
                    *read_only_suggestions(),
                    f"Allowed namespaces: {', '.join(READ_PROCEDURE_PREFIXES)}…",
                ),
            )
        return SafetyVerdict(
            True, kind, f"{reason} Allowed because NEO4J_READONLY=false.", statement
        )
    if kind == "unknown":
        starter = (_WORD_RE.search(masked) or _NO_MATCH).group(0).upper()
        reason = f"Statements may not start with {starter}; the screen expects a read."
        if readonly:
            return SafetyVerdict(
                False,
                kind,
                reason,
                statement,
                (
                    "Start with MATCH, MATCH … RETURN, CALL db…, SHOW, DESCRIBE, EXPLAIN, "
                    "UNWIND, WITH, RETURN or UNWIND.",
                    "For a scratch database, set NEO4J_READONLY=false.",
                ),
            )
        return SafetyVerdict(
            True, kind, f"{reason} Allowed because NEO4J_READONLY=false.", statement
        )
    return SafetyVerdict(True, kind, "Read-only statement.", statement)


_NO_MATCH = _WORD_RE.match("__none__")  # never None: the pattern matches an identifier


def refusal_message(verdict: SafetyVerdict) -> str:
    """The markdown the Cypher tab prints when the screen refuses."""
    lines = [
        f"**Refused before sending:** {verdict.reason}",
        "",
        f"- kind: `{verdict.kind}`"
        + (f" (keyword `{verdict.keyword}`)" if verdict.keyword else ""),
        f"- statement: `{verdict.statement[:200]}`" if verdict.statement else "",
    ]
    if verdict.suggestions:
        lines += ["", "What to do instead:"]
        lines += [f"- {suggestion}" for suggestion in verdict.suggestions]
    return "\n".join(line for line in lines if line is not None)


def parameter_names(cypher: str) -> list[str]:
    """Parameters referenced by a statement (``$name`` and ``$obj.field`` → ``name``)."""
    masked = strip_comments(cypher)
    names: list[str] = []
    for match in _PARAM_RE.finditer(masked):
        name = match.group(1)
        if name not in names:
            names.append(name)
    return names

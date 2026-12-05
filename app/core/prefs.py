"""File-backed storage for the user's colour theme, so colours survive a restart.

The app is otherwise stateless: closing the browser loses everything.  Colours are the
one thing worth remembering, so they go in a small JSON file - **colours only**, never
credentials, queries, or graph data - at a path the user controls:

* no ``NEO4J_THEME_PATH`` ⇒ ``theme.json`` in the working directory (next to ``app/``
  on a manual ``streamlit run``, git-ignored);
* ``NEO4J_THEME_PATH`` ⇒ that path, ``~`` expanded, relative to the working directory;
  in a container point it at a writable mount (``/data/theme.json``), in Kubernetes at
  an ``emptyDir`` for a session or a ``PersistentVolumeClaim`` for durability.

Writes are atomic (temp file in the same directory, then ``os.replace``) and every
failure raises :class:`ThemeStoreError` carrying a hint the UI can show verbatim - a
read-only root filesystem is a deployment shape, not a crash.  Reads never raise: a
missing file is "use the defaults", a corrupt file is "use the defaults, and tell the
user what was ignored".
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

from app.core.theme import (
    DEFAULT_THEME,
    Theme,
    ThemeIssue,
    preset_names,
    theme_from_json,
)

__all__ = [
    "DEFAULT_THEME_FILENAME",
    "ENV_THEME_PATH",
    "MAX_THEME_FILE_BYTES",
    "ThemeFile",
    "ThemeStoreError",
    "delete_theme_file",
    "describe_theme_file",
    "load_theme_file",
    "resolve_theme_path",
    "save_theme_file",
    "theme_file_text",
]

#: Default file name, resolved against the working directory.
DEFAULT_THEME_FILENAME = "theme.json"

#: Config knob for the path (see :mod:`app.config`); documented in ``.env.example``.
ENV_THEME_PATH = "NEO4J_THEME_PATH"

#: A theme file is ~1 KB; anything larger is not a theme file and is not parsed.
MAX_THEME_FILE_BYTES = 256 * 1024

_TMP_SUFFIX = ".nv-tmp"


class ThemeStoreError(RuntimeError):
    """A theme file could not be written, with a hint saying what to do instead."""

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message if not hint else f"{message} {hint}")
        self.message = message
        self.hint = hint


@dataclasses.dataclass(frozen=True)
class ThemeFile:
    """What was read, where from, and how much of it had to be repaired."""

    path: Path
    theme: Theme = DEFAULT_THEME
    exists: bool = False
    issues: tuple[ThemeIssue, ...] = ()
    writable: bool = True

    @property
    def is_default(self) -> bool:
        """No file, and nothing in the theme differs from the built-in default."""
        return not self.exists and not self.theme.overrides()

    @property
    def status(self) -> str:
        """One line for the sidebar: where the colours came from."""
        if self.exists:
            return f"loaded from {self.path}"
        return f"no theme file yet (would save to {self.path})"

    def issue_texts(self) -> tuple[str, ...]:
        return tuple(message for message, _field in self.issues)


def resolve_theme_path(
    explicit: str | None = None,
    *,
    cwd: str | os.PathLike[str] | None = None,
) -> Path:
    """Absolute path for a theme file (``""`` ⇒ ``<cwd>/theme.json``).

    Relative paths are anchored at the working directory, never at the process's idea
    of "home", so a manual run and a container run of the same command agree.
    """
    base = Path(cwd) if cwd is not None else Path.cwd()
    raw = str(explicit or "").strip()
    if not raw:
        return (base / DEFAULT_THEME_FILENAME).expanduser()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    return candidate


def theme_file_text(theme: Theme) -> str:
    """The JSON body to store (stable key order, so diffs stay readable)."""
    return json.dumps(theme.to_json(), indent=2, ensure_ascii=True, sort_keys=True) + "\n"


def load_theme_file(path: str | os.PathLike[str]) -> ThemeFile:
    """Read a theme; never raises, always reports what it had to repair.

    Missing → the default theme (``exists=False``).  Unreadable, oversized, not JSON,
    or JSON of the wrong shape → the default theme plus an issue naming the file, so
    the sidebar can say "your theme file was ignored because …" instead of silently
    showing the default colours.
    """
    target = Path(path).expanduser()
    writable = _probe_writable(target.parent)
    if not target.is_file():
        return ThemeFile(path=target, theme=DEFAULT_THEME, exists=False, writable=writable)
    try:
        if target.stat().st_size > MAX_THEME_FILE_BYTES:
            return ThemeFile(
                path=target,
                theme=DEFAULT_THEME,
                exists=True,
                issues=((f"{target.name} is larger than a theme file; using defaults", "root"),),
                writable=writable,
            )
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ThemeFile(
            path=target,
            theme=DEFAULT_THEME,
            exists=True,
            issues=(
                (f"could not read {target} ({exc.__class__.__name__}); using defaults", "root"),
            ),
            writable=writable,
        )
    if not text.strip():
        return ThemeFile(path=target, theme=DEFAULT_THEME, exists=True, writable=writable)
    try:
        data: Any = json.loads(text)
    except (ValueError, RecursionError) as exc:
        return ThemeFile(
            path=target,
            theme=DEFAULT_THEME,
            exists=True,
            issues=(
                (
                    f"{target.name} is not valid JSON ({exc.__class__.__name__}); using defaults",
                    "root",
                ),
            ),
            writable=writable,
        )
    theme, issues = theme_from_json(data)
    return ThemeFile(path=target, theme=theme, exists=True, issues=tuple(issues), writable=writable)


def save_theme_file(path: str | os.PathLike[str], theme: Theme, *, ensure_dir: bool = True) -> Path:
    """Write ``theme`` atomically and return the path it landed on.

    ``os.replace`` on a temporary file in the **same directory** is the whole point:
    a reader never sees a half-written theme, and a failed write leaves the previous
    file untouched.
    """
    target = Path(path).expanduser()
    body = theme_file_text(theme)
    parent = target.parent
    try:
        if ensure_dir and not parent.exists():
            parent.mkdir(parents=True, exist_ok=True)
        temp = parent / f".{target.name}{_TMP_SUFFIX}"
        temp.write_text(body, encoding="utf-8", newline="\n")
        os.replace(temp, target)
    except OSError as exc:
        _discard_temp(target)
        raise ThemeStoreError(
            f"Could not save the theme to {target} ({exc.__class__.__name__}: {exc.strerror or exc}).",
            hint=_write_hint(target),
        ) from exc
    return target


def delete_theme_file(path: str | os.PathLike[str]) -> bool:
    """Remove the stored theme (``True`` when a file was removed). Never raises."""
    target = Path(path).expanduser()
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError:
        return False
    return False


def describe_theme_file(record: ThemeFile) -> list[str]:
    """Human lines for the sidebar: path, origin, repairs, and a write hint."""
    lines = [str(record.path), record.status]
    lines.extend(record.issue_texts())
    if not record.writable:
        lines.append(_write_hint(record.path))
    return lines


def _probe_writable(directory: Path) -> bool:
    """``os.access`` is a cheap hint, not a promise - the UI only shows a warning."""
    try:
        if directory.exists():
            return os.access(directory, os.W_OK)
        parent = directory.parent
        return bool(parent.exists()) and os.access(parent, os.W_OK)
    except OSError:  # pragma: no cover - platform-specific stat failures
        return False


def _discard_temp(target: Path) -> None:
    temp = target.parent / f".{target.name}{_TMP_SUFFIX}"
    try:
        if temp.exists():
            temp.unlink()
    except OSError:  # pragma: no cover - nothing useful left to do
        pass


def _write_hint(target: Path) -> str:
    """Actionable text for the two failures that actually happen in a container."""
    return (
        "Point NEO4J_THEME_PATH at a writable location - for example /data/theme.json in "
        "a container, a mounted emptyDir or PersistentVolumeClaim in Kubernetes, or a path "
        "under your home directory. The theme file only ever holds colours, never passwords."
    )


def preset_name_list() -> tuple[str, ...]:
    """Presets the sidebar can offer (import indirection keeps tests honest)."""
    return preset_names()

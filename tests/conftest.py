"""Shared fixtures. The suite is offline: no Neo4j, no socket, no network, no ``tmp_path``.

Two autouse fixtures keep the suite hermetic:

* ``clean_environment`` deletes every ``NEO4J_*`` variable and switches the ``.env`` loader
  off, so a developer's real ``.env`` - or a CI secret - cannot change a test's outcome.
  Configuration tests then set exactly the variables they mean to test.
* ``reset_registry`` clears the process-wide driver registry before and after each test, so
  a test that installs a fake driver cannot leak into the next one.

pytest is configured with ``pythonpath = ["."]`` (see ``pyproject.toml``), so ``import app``
works from any test module without an installed package.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import ENV_KEYS, ENV_PREFIX  # noqa: E402  (after the sys.path insert above)

EXTRA_ENV_KEYS = (
    "NEO4J_DISABLE_DOTENV",
    "NEO4J_VIS_JS_PATH",
    "NEO4J_VIS_JS_URL",
    "NEO4J_THEME",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with no Neo4j configuration in the environment."""
    for key in (*ENV_KEYS, *EXTRA_ENV_KEYS):
        monkeypatch.delenv(key, raising=False)
        if not key.startswith(ENV_PREFIX):
            monkeypatch.delenv(f"{ENV_PREFIX}{key}", raising=False)
    monkeypatch.setenv("NEO4J_DISABLE_DOTENV", "1")


@pytest.fixture(autouse=True)
def reset_active_theme() -> Iterator[None]:
    """Keep the process-wide active theme from leaking between tests."""
    from app.core import theme as theme_module

    theme_module.set_active_theme(None)
    yield
    theme_module.set_active_theme(None)


@pytest.fixture(autouse=True)
def reset_registry() -> Iterator[None]:
    """Keep the shared driver registry out of tests' way."""
    from app.db import driver as driver_module

    driver_module.reset_default_registry()
    yield
    driver_module.reset_default_registry()


@pytest.fixture
def make_settings():
    """Build a validated :class:`~app.config.Settings` with test-friendly defaults."""
    from app.config import Settings

    def build(**changes: object) -> Settings:
        values: dict[str, object] = {
            "uri": "bolt://testhost:7687",
            "user": "tester",
            "password": "test-secret",
        }
        values.update({key: value for key, value in changes.items() if value is not None})
        settings = Settings(**values)
        settings.validate()
        return settings

    return build


@pytest.fixture
def scratch_dir() -> Iterator[Path]:
    """A writable, self-cleaning directory inside the repo.

    ``tmp_path`` is deliberately unused: on Windows the pytest basetemp cleanup runs once at
    session end, and a sandboxed ``rmtree`` there surfaces as scary-looking noise.  A
    repo-local directory that each test deletes itself is portable, and it keeps the suite
    from ever touching a real ``theme.json`` next to ``app/main.py``.
    """
    root = PROJECT_ROOT / ".pytest-scratch"
    root.mkdir(parents=True, exist_ok=True)
    path = root / uuid4().hex
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def theme_file_env(scratch_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``NEO4J_THEME_PATH`` at a scratch file and return that path."""
    from app.core.prefs import ENV_THEME_PATH

    target = scratch_dir / "theme.json"
    monkeypatch.setenv(ENV_THEME_PATH, str(target))
    return target

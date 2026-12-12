"""The driver layer: pooling, classification, and the connection probe.

No socket is opened: ``open_driver`` is replaced with a factory returning
``fakes.FakeDriver``, so the pooling, the READ/WRITE access mode and the error triage are
exercised for real.  The point of this module is that a broken connection produces a
short, scrubbed, actionable message - never a password and never a traceback.
"""

from __future__ import annotations

import contextlib

import fakes
import pytest

from app.config import Settings
from app.db import driver as D

SERVER_TABLE = {
    "CALL dbms.components()": [
        fakes.FakeRecord(
            {"name": "neo4j", "versions": ["5.26.0"], "version": "5.26.0", "edition": "community"}
        )
    ],
    "SHOW DEFAULT DATABASE": [fakes.FakeRecord({"name": "neo4j"})],
    "SHOW HOME DATABASE": [fakes.FakeRecord({"name": "neo4j"})],
    "SHOW DATABASES YIELD name, current": [fakes.FakeRecord({"name": "neo4j", "current": True})],
}


def healthy_driver() -> fakes.FakeDriver:
    return fakes.FakeDriver(
        [fakes.FakeSession(dict(SERVER_TABLE))], server_info=fakes.FakeServerInfo("5.26.0")
    )


# ---- secrets and triage -------------------------------------------------------------


def test_scrub_secrets_removes_credentials_from_uris_and_messages() -> None:
    assert "secret" not in D.scrub_secrets("bolt://neo4j:secret@localhost:7687")
    assert "hunter2" not in D.scrub_secrets("password=hunter2 for user neo4j")
    assert "hunter2" not in D.scrub_secrets("Password: hunter2")
    assert "bolt://localhost:7687" in D.scrub_secrets("bolt://localhost:7687")


def test_safe_error_text_redacts_collapses_and_bounds() -> None:
    """One line, no credentials, no wall of text - what the scripts print on failure."""
    failure = RuntimeError(
        "Auth failed for user neo4j\npassword=hunter2 against bolt://neo4j:hunter2@db:7687"
    )
    line = D.safe_error_text(failure)
    assert "hunter2" not in line
    assert line.count("\n") == 0
    assert "Auth failed for user neo4j" in line
    assert len(line) <= D.MAX_ERROR_CHARS


def test_safe_error_text_cuts_long_server_replies_with_an_ellipsis() -> None:
    line = D.safe_error_text("boom " * 400)
    assert len(line) == D.MAX_ERROR_CHARS
    assert line.endswith("…")


def test_safe_error_text_survives_an_exception_with_no_message() -> None:
    assert D.safe_error_text(RuntimeError()) == ""


def test_describe_error_names_the_exception_and_scrubs_the_message() -> None:
    text = D.describe_error(fakes.auth_error("password=hunter2 for neo4j"))
    assert "AuthError" in text
    assert "hunter2" not in text


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (fakes.service_unavailable, "unreachable"),
        (fakes.auth_error, "auth"),
        (fakes.token_expired, "auth"),
        (fakes.forbidden, "auth"),
        (fakes.read_only_error, "config"),
        (fakes.client_error, "query"),
    ],
)
def test_driver_errors_are_classified(error, category: str) -> None:
    assert D.classify_exception(error())[0] == category


def test_classification_falls_back_to_unknown() -> None:
    assert D.classify_exception(RuntimeError("boom"))[0] == "unknown"


def test_every_category_comes_from_the_shared_vocabulary() -> None:
    for factory in (
        fakes.service_unavailable,
        fakes.auth_error,
        fakes.forbidden,
        fakes.client_error,
        lambda: RuntimeError("x"),
    ):
        assert D.classify_exception(factory())[0] in D.CATEGORIES


@pytest.mark.parametrize("category", D.CATEGORIES)
def test_each_category_ships_actionable_hints(category: str) -> None:
    hints = D._HINTS[category]
    assert hints
    assert all(len(hint) > 12 for hint in hints)


def test_hints_point_at_the_settings_the_user_can_actually_change() -> None:
    assert any("NEO4J_PASSWORD" in hint for hint in D._HINTS["auth"])
    assert any("bolt+ssc" in hint for hint in D._HINTS["tls"])
    assert any("NEO4J_DATABASE" in hint for hint in D._HINTS["database"])


# ---- pooling ------------------------------------------------------------------------


@pytest.fixture
def fake_open(monkeypatch: pytest.MonkeyPatch) -> list[Settings]:
    """Swap the real Bolt factory for a counting fake."""
    opened: list[Settings] = []

    def factory(settings: Settings) -> fakes.FakeDriver:
        opened.append(settings)
        return fakes.FakeDriver([])

    monkeypatch.setattr(D, "open_driver", factory)
    return opened


def test_the_registry_pools_one_driver_per_connection_key(fake_open: list[Settings]) -> None:
    settings = Settings(uri="bolt://testhost:7687", user="tester", password="test-secret")
    with D.DriverRegistry() as registry:
        first = registry.get(settings)
        assert registry.get(settings) is first
        assert len(registry) == 1
        assert len(fake_open) == 1


def test_rotating_the_credentials_closes_the_old_driver(fake_open: list[Settings]) -> None:
    settings = Settings(uri="bolt://testhost:7687", user="tester", password="test-secret")
    with D.DriverRegistry() as registry:
        first = registry.get(settings)
        rotated = registry.get(settings.replace_credentials(password="other"))
        assert rotated is not first
        assert len(registry) == 1
        assert first.closed
        assert registry.get(settings.replace_credentials(password="other")) is rotated
        assert (
            settings.connection_key != settings.replace_credentials(password="other").connection_key
        )


def test_no_driver_is_ever_stored_in_the_registry_after_closing() -> None:
    settings = Settings(uri="bolt://testhost:7687", user="tester", password="test-secret")
    registry = D.DriverRegistry()
    registry.get(settings)
    assert settings.connection_key in registry
    registry.close_all()
    assert len(registry) == 0
    registry.close()
    assert registry.keys() == ()


def test_the_registry_is_a_context_manager(fake_open: list[Settings]) -> None:
    settings = Settings(uri="bolt://testhost:7687", user="tester", password="test-secret")
    with D.DriverRegistry() as scoped:
        driver = scoped.get(settings)
    assert driver.closed
    assert len(scoped) == 0


def test_a_single_key_can_be_closed_on_its_own(fake_open: list[Settings]) -> None:
    settings = Settings(uri="bolt://testhost:7687", user="tester", password="test-secret")
    registry = D.DriverRegistry()
    driver = registry.get(settings)
    registry.close(settings.connection_key)
    assert driver.closed
    assert len(registry) == 0


def test_the_default_registry_is_a_singleton_and_can_be_reset() -> None:
    with contextlib.closing(D.default_registry()):
        assert D.default_registry() is D.default_registry()
    D.reset_default_registry()
    assert D._DEFAULT is None


def test_the_shutdown_hook_is_installed_once() -> None:
    D.install_shutdown_hook()
    D.install_shutdown_hook()
    assert D._HOOK_INSTALLED is True


# ---- sessions -----------------------------------------------------------------------


def test_sessions_default_to_read_access(fake_open: list[Settings], make_settings) -> None:
    registry = D.DriverRegistry()
    with D.session_for(registry, make_settings()) as session:
        assert session.session_kwargs["default_access_mode"] == "READ"
    assert session.closed
    registry.close()


def test_an_explicit_write_session_asks_for_write_access(
    fake_open: list[Settings], make_settings
) -> None:
    registry = D.DriverRegistry()
    with D.session_for(registry, make_settings(), readonly=False) as session:
        assert session.session_kwargs["default_access_mode"] == "WRITE"
    registry.close()


def test_the_database_is_only_sent_when_one_is_selected(
    fake_open: list[Settings], make_settings
) -> None:
    registry = D.DriverRegistry()
    with D.session_for(registry, make_settings()) as plain:
        assert "database" not in plain.session_kwargs
    with D.session_for(registry, make_settings(), database="movies") as scoped:
        assert scoped.session_kwargs["database"] == "movies"
    registry.close()


def test_a_session_reuses_the_pooled_driver(fake_open: list[Settings], make_settings) -> None:
    registry = D.DriverRegistry()
    settings = make_settings()
    with D.session_for(registry, settings), D.session_for(registry, settings):
        pass
    assert len(fake_open) == 1
    registry.close()


# ---- the probe ----------------------------------------------------------------------


def test_a_healthy_probe_reports_the_server_and_closes_everything(
    monkeypatch: pytest.MonkeyPatch, make_settings
) -> None:
    driver = healthy_driver()
    monkeypatch.setattr(D, "open_driver", lambda settings: driver)
    result = D.probe(make_settings())
    assert result.ok and result.category == "ok"
    assert result.server_version == "5.26.0"
    assert result.edition == "community"
    assert result.message.startswith("Connected")
    assert result.badge == "connected"
    assert result.elapsed_label.endswith("ms")
    assert any(line.startswith("Server:") for line in result.detail_lines)
    assert driver.closed and driver.verify_calls == 1
    assert driver.sessions_opened == 1


def test_the_probe_summary_never_leaks_the_password(
    monkeypatch: pytest.MonkeyPatch, make_settings
) -> None:
    monkeypatch.setattr(D, "open_driver", lambda settings: healthy_driver())
    result = D.probe(make_settings())
    assert "test-secret" not in str(result.summary)
    assert result.summary.get("Password") == "<set>"


def test_an_unreachable_server_is_reported_with_hints(
    monkeypatch: pytest.MonkeyPatch, make_settings
) -> None:
    def refuse(settings: Settings) -> fakes.FakeDriver:
        raise fakes.service_unavailable("Couldn't connect to 127.0.0.1:7687")

    monkeypatch.setattr(D, "open_driver", refuse)
    result = D.probe(make_settings())
    assert not result.ok
    assert result.category == "unreachable"
    assert len(result.hints) >= 2
    assert "test-secret" not in result.message
    assert result.badge != "connected"


def test_bad_credentials_are_classified_as_authentication(
    monkeypatch: pytest.MonkeyPatch, make_settings
) -> None:
    driver = fakes.FakeDriver([], connectivity_error=fakes.auth_error())
    monkeypatch.setattr(D, "open_driver", lambda settings: driver)
    result = D.probe(make_settings())
    assert not result.ok
    assert result.category == "auth"
    assert any("NEO4J_PASSWORD" in hint for hint in result.hints)
    assert driver.closed


def test_a_probe_never_raises_whatever_the_driver_does(
    monkeypatch: pytest.MonkeyPatch, make_settings
) -> None:
    def explode(settings: Settings) -> fakes.FakeDriver:
        raise RuntimeError("unexpected internal failure")

    monkeypatch.setattr(D, "open_driver", explode)
    result = D.probe(make_settings())
    assert result.ok is False
    assert result.category in D.CATEGORIES
    assert result.message


def test_a_probe_reports_the_database_it_reached(
    monkeypatch: pytest.MonkeyPatch, make_settings
) -> None:
    monkeypatch.setattr(D, "open_driver", lambda settings: healthy_driver())
    result = D.probe(make_settings(database="neo4j"))
    assert result.database == "neo4j"

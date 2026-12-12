"""Configuration contract: env var > ``st.secrets`` > default, then validated.

Everything here is offline.  ``Settings.from_env``/``from_secrets``/``resolve`` all accept the
layers explicitly, so the tests hand in plain dicts and never depend on a real environment,
a ``.env`` file, or a running Streamlit session.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from app import config as config_module
from app.config import (
    DEFAULT_URI,
    ENV_KEYS,
    ENV_PREFIX,
    Settings,
    SettingsError,
    parse_bool,
    parse_float,
    parse_int,
    streamlit_secrets,
)

HERE = os.path.dirname(os.path.abspath(__file__))
A_REAL_FILE = os.path.join(HERE, "conftest.py")


def test_defaults_match_the_documented_contract() -> None:
    settings = Settings.from_env({})
    assert settings.uri == DEFAULT_URI == "bolt://localhost:7687"
    assert settings.user == "neo4j"
    assert settings.password == ""
    assert settings.database is None
    assert settings.encrypt == "auto"
    assert settings.readonly is True
    assert settings.allow_browser_config is True
    assert settings.max_graph_nodes == 300
    assert settings.max_graph_edges == 800
    assert settings.default_depth == 1
    assert settings.max_depth == 3
    assert settings.max_query_rows == 1000
    assert settings.canvas_node_cap == 1200
    assert settings.connection_timeout_secs == 15.0
    assert settings.query_timeout_secs == 30.0
    assert settings.log_level == "INFO"
    assert settings.app_title == "Neo4j Graph Visualizer"


def test_environment_overrides_every_layer_of_defaults() -> None:
    settings = Settings.from_env(
        {
            "NEO4J_URI": "neo4j+s://db.example:7687",
            "NEO4J_USER": "viewer",
            "NEO4J_PASSWORD": "s3cret",
            "NEO4J_DATABASE": "movies",
            "NEO4J_MAX_GRAPH_NODES": "50",
            "NEO4J_MAX_QUERY_ROWS": "250",
            "NEO4J_QUERY_TIMEOUT_SECS": "5.5",
            "NEO4J_APP_TITLE": "Team Graph",
            "NEO4J_LOG_LEVEL": "DEBUG",
            "NEO4J_IMPERSONATED_USER": "analyst",
        }
    )
    assert settings.uri == "neo4j+s://db.example:7687"
    assert settings.user == "viewer"
    assert settings.password == "s3cret"
    assert settings.database == "movies"
    assert settings.max_graph_nodes == 50
    assert settings.max_query_rows == 250
    assert settings.query_timeout_secs == 5.5
    assert settings.app_title == "Team Graph"
    assert settings.log_level == "DEBUG"
    assert settings.impersonated_user == "analyst"


def test_blank_environment_values_fall_back_to_defaults() -> None:
    """Kubernetes renders ``KEY=`` as an empty string; that means "unset"."""
    settings = Settings.from_env({"NEO4J_URI": "", "NEO4J_USER": "  ", "NEO4J_APP_TITLE": ""})
    assert settings.uri == DEFAULT_URI
    assert settings.user == "neo4j"
    assert settings.app_title == "Neo4j Graph Visualizer"


def test_empty_database_and_asset_path_are_meaningful() -> None:
    """Two keys treat an empty value as a real choice, not as unset."""
    settings = Settings.from_env({"NEO4J_DATABASE": "", "NEO4J_VIS_JS_PATH": ""})
    assert settings.database in (None, "")
    assert settings.vis_js_path == ""
    assert settings.vis_asset_source == "cdn"


@pytest.mark.parametrize("raw", ["true", "TRUE", "1", "yes", "y", "on", "t"])
def test_parse_bool_accepts_the_truthy_spellings(raw: str) -> None:
    assert parse_bool(raw, key="NEO4J_READONLY") is True


@pytest.mark.parametrize("raw", ["false", "0", "no", "n", "off", "f", "OFF"])
def test_parse_bool_accepts_the_falsy_spellings(raw: str) -> None:
    assert parse_bool(raw, key="NEO4J_READONLY") is False


@pytest.mark.parametrize("raw", ["", "   ", "maybe", "1..0"])
def test_parse_bool_rejects_ambiguity_by_name(raw: str) -> None:
    with pytest.raises(SettingsError, match="NEO4J_READONLY"):
        parse_bool(raw, key="NEO4J_READONLY")


def test_parse_int_bounds_are_reported_by_key() -> None:
    assert parse_int(" 25 ", key="NEO4J_MAX_GRAPH_NODES") == 25
    with pytest.raises(SettingsError, match="NEO4J_MAX_GRAPH_NODES must be an integer"):
        parse_int("many", key="NEO4J_MAX_GRAPH_NODES")
    with pytest.raises(SettingsError, match=r"must be >= 1, got 0"):
        parse_int("0", key="NEO4J_MAX_GRAPH_NODES")
    with pytest.raises(SettingsError, match=r"must be <= 10, got 11"):
        parse_int("11", key="NEO4J_MAX_DEPTH", maximum=10)


def test_parse_float_is_for_durations() -> None:
    assert parse_float("2.5", key="NEO4J_QUERY_TIMEOUT_SECS") == 2.5
    with pytest.raises(SettingsError, match="NEO4J_QUERY_TIMEOUT_SECS"):
        parse_float("soon", key="NEO4J_QUERY_TIMEOUT_SECS")


def test_readonly_flag_comes_from_the_environment() -> None:
    assert Settings.from_env({"NEO4J_READONLY": "false"}).readonly is False
    assert Settings.from_env({"NEO4J_READONLY": "true"}).readonly is True
    with pytest.raises(SettingsError, match="NEO4J_READONLY"):
        Settings.from_env({"NEO4J_READONLY": "sort of"})


def test_encrypt_is_a_mode_not_a_boolean() -> None:
    """``true`` is the classic mistake: the key name is a mode, so say so by name."""
    with pytest.raises(SettingsError, match="NEO4J_ENCRYPT"):
        Settings.from_env({"NEO4J_ENCRYPT": "true"})
    assert Settings.from_env({"NEO4J_ENCRYPT": "ON"}).encrypt == "on"
    assert Settings.from_env({"NEO4J_ENCRYPT": "ssc"}).encrypt == "ssc"


@pytest.mark.parametrize(
    "uri", ["http://h:7687", "https://h:7687", "file://h", "bolt+quantum://h:7687"]
)
def test_unsupported_uri_schemes_are_refused(uri: str) -> None:
    with pytest.raises(SettingsError, match="NEO4J_URI scheme"):
        Settings(uri=uri)


@pytest.mark.parametrize(
    "uri", ["bolt://h:7687", "neo4j://h:7687", "bolt+s://h:7687", "neo4j+sso://h:7687"]
)
def test_supported_uri_schemes_are_accepted(uri: str) -> None:
    assert Settings(uri=uri).scheme in {"bolt", "neo4j", "bolt+s", "neo4j+sso"}


def test_depth_limits_must_be_consistent() -> None:
    settings = Settings(default_depth=2, max_depth=3)
    assert settings.default_depth == 2
    with pytest.raises(SettingsError, match="NEO4J_DEFAULT_DEPTH"):
        Settings(default_depth=9, max_depth=3)


def test_max_depth_is_capped_when_it_comes_from_the_environment() -> None:
    assert Settings.from_env({"NEO4J_MAX_DEPTH": "10"}).max_depth == 10
    with pytest.raises(SettingsError, match="NEO4J_MAX_DEPTH must be <= 10, got 99"):
        Settings.from_env({"NEO4J_MAX_DEPTH": "99"})


def test_log_level_is_validated() -> None:
    assert Settings(log_level="warning").log_level == "WARNING"
    with pytest.raises(SettingsError, match="NEO4J_LOG_LEVEL"):
        Settings(log_level="chatty")


@pytest.mark.parametrize("scheme", ["bolt+s", "neo4j+s", "bolt+ssc", "neo4j+sso"])
def test_secured_schemes_own_encryption(scheme: str) -> None:
    """``bolt+s`` already means TLS: sending ``encrypted`` would contradict the scheme."""
    settings = Settings(uri=f"{scheme}://h:7687", encrypt="off", ca_cert_file="")
    kwargs = settings.driver_kwargs()
    assert settings.uses_secured_scheme is True
    assert settings.encrypt_effective is None
    assert "encrypted" not in kwargs
    assert "trusted_certificates" not in kwargs


@pytest.mark.parametrize(
    ("encrypt", "driver_value"),
    [("auto", None), ("on", True), ("off", False)],
)
def test_plain_schemes_honour_the_encrypt_mode(encrypt: str, driver_value: bool | None) -> None:
    """``encrypt_effective`` echoes the mode; the driver only hears about it when it is explicit."""
    settings = Settings(uri="bolt://h:7687", encrypt=encrypt)
    kwargs = settings.driver_kwargs()
    assert settings.encrypt_effective == encrypt
    if driver_value is None:
        assert "encrypted" not in kwargs
    else:
        assert kwargs["encrypted"] is driver_value


def test_self_signed_mode_is_valid_for_a_plain_scheme() -> None:
    settings = Settings(uri="bolt://h:7687", encrypt="ssc")
    assert settings.encrypt_effective == "ssc"
    assert settings.uses_secured_scheme is False


def test_ca_certificate_is_checked_on_disk_and_passed_through() -> None:
    with pytest.raises(SettingsError, match="NEO4J_CA_CERT_FILE does not exist"):
        Settings(uri="bolt://h:7687", encrypt="on", ca_cert_file="no-such-ca.pem")
    settings = Settings(uri="bolt://h:7687", encrypt="on", ca_cert_file=A_REAL_FILE)
    assert settings.driver_kwargs()["trusted_certificates"] == A_REAL_FILE


def test_pool_and_timeout_settings_reach_the_driver() -> None:
    settings = Settings(
        uri="bolt://h:7687",
        connection_timeout_secs=3.0,
        connection_acquisition_timeout_secs=9.0,
        max_connection_pool_size=7,
        max_connection_lifetime_secs=60.0,
        liveness_check_timeout_secs=12.0,
    )
    kwargs = settings.driver_kwargs()
    assert kwargs["connection_timeout"] == 3.0
    assert kwargs["connection_acquisition_timeout"] == 9.0
    assert kwargs["max_connection_pool_size"] == 7
    assert kwargs["max_connection_lifetime"] == 60.0
    assert kwargs["liveness_check_timeout"] == 12.0
    assert kwargs["keep_alive"] is True
    assert kwargs["user_agent"].startswith("neo4j-")


def test_auth_and_session_kwargs_carry_identity() -> None:
    settings = Settings(uri="bolt://h:7687", user="viewer", password="pw", database="movies")
    assert settings.auth() == ("viewer", "pw")
    assert settings.session_kwargs() == {"database": "movies"}
    assert Settings(uri="bolt://h:7687").session_kwargs() == {}


def test_server_description_and_database_label_are_display_safe() -> None:
    plain = Settings(uri="neo4j://db.example:7687")
    assert plain.server_description == "db.example:7687"
    assert plain.database_label == "<home database>"
    named = plain.with_database("movies")
    assert named.database == "movies"
    assert named.database_label == "movies"
    assert plain.database is None


def test_safe_summary_never_leaks_the_password() -> None:
    secret = Settings(uri="bolt://h:7687", password="hunter2")
    summary = secret.safe_summary()
    assert summary["Password"] == "<set>"
    assert "hunter2" not in repr(summary)
    assert Settings(uri="bolt://h:7687").safe_summary()["Password"] == "<NOT SET>"
    assert summary["Read-only"] == "on"
    assert summary["Vis asset"]


def test_safe_summary_password_row_is_one_of_two_literals() -> None:
    """The row is chosen by the password, and is never built out of it.

    A clear-text-logging scanner follows values that flow out of a field named
    ``password`` to every print they reach.  This summary is printed by the sidebar,
    by ``scripts/smoke_connect.py``, and in the connect log, so both of its possible
    values are string constants: the reader of the summary learns the same fact as
    before, and carries no password-derived text.
    """
    summary = Settings(uri="bolt://h:7687", password="hunter2").safe_summary()
    assert summary["Password"] == "<set>"
    assert Settings(uri="bolt://h:7687", password="").safe_summary()["Password"] == "<NOT SET>"
    for name, value in summary.items():
        assert "hunter2" not in value, name
        assert "hunter2" not in str(type(value)), name


def test_as_dict_is_the_full_record_and_for_plumbing_only() -> None:
    settings = Settings(uri="bolt://h:7687", password="hunter2")
    payload = settings.as_dict()
    assert payload["password"] == "hunter2"
    field_names = {field.name for field in dataclasses.fields(Settings)}
    assert set(payload) == field_names


def test_connection_key_is_stable_and_secret_sensitive() -> None:
    settings = Settings(uri="bolt://h:7687", user="neo4j", password="one")
    assert settings.connection_key == settings.connection_key
    assert len(settings.connection_key) == 24
    assert settings.connection_key != settings.replace_credentials(password="two").connection_key
    assert settings.connection_key != settings.with_database("movies").connection_key


def test_replace_credentials_only_moves_credential_fields() -> None:
    settings = Settings(uri="bolt://h:7687", user="neo4j", password="one", max_graph_nodes=300)
    moved = settings.replace_credentials(user="analyst", password="two", database="movies")
    assert (moved.user, moved.password, moved.database) == ("analyst", "two", "movies")
    assert settings.user == "neo4j"
    assert settings.password == "one"
    assert moved.max_graph_nodes == settings.max_graph_nodes
    with pytest.raises(SettingsError, match="cannot change setting"):
        settings.replace_credentials(readonly=False)
    with pytest.raises(SettingsError, match="cannot change setting"):
        settings.replace_credentials(max_graph_nodes=99)


def test_settings_are_immutable() -> None:
    settings = Settings(uri="bolt://h:7687")
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.uri = "bolt://elsewhere:7687"  # type: ignore[misc]


def test_vis_asset_prefers_a_real_file_and_reports_the_fallback() -> None:
    local = Settings(uri="bolt://h:7687", vis_js_path=A_REAL_FILE)
    assert local.vis_asset_source == "local"
    assert local.vis_asset_label == f"local: {A_REAL_FILE}"
    missing = Settings(uri="bolt://h:7687", vis_js_path="assets/nope.js")
    assert missing.vis_asset_source == "cdn"
    assert missing.vis_asset_label.startswith("CDN:")
    custom = Settings(uri="bolt://h:7687", vis_js_url="https://cdn.example/vis.js")
    assert custom.vis_asset_label.endswith("https://cdn.example/vis.js")


def test_secrets_layer_is_read_after_the_environment() -> None:
    """env > secrets > default, in one call."""
    flat = Settings.resolve(
        {"NEO4J_URI": "bolt://from-env:7687"}, {"NEO4J_URI": "bolt://from-secret:7687"}
    )
    assert flat.uri == "bolt://from-env:7687"

    from_secrets = Settings.resolve(
        {}, {"NEO4J_URI": "bolt://from-secret:7687", "NEO4J_USER": "viewer"}
    )
    assert from_secrets.uri == "bolt://from-secret:7687"
    assert from_secrets.user == "viewer"

    nested = Settings.resolve({}, {"neo4j": {"uri": "bolt://nested:7687", "password": "pw"}})
    assert nested.uri == "bolt://nested:7687"
    assert nested.password == "pw"

    assert Settings.resolve({}, {}).uri == DEFAULT_URI


def test_nested_secrets_beat_flat_secrets() -> None:
    settings = Settings.resolve({}, {"NEO4J_USER": "flat", "neo4j": {"user": "nested"}})
    assert settings.user == "nested"


def test_from_secrets_and_from_env_stay_separate_layers() -> None:
    assert Settings.from_secrets({"NEO4J_USER": "viewer"}).user == "viewer"
    assert Settings.from_env({"NEO4J_USER": "env-user"}).user == "env-user"
    assert Settings.from_secrets({}).user == "neo4j"


def test_streamlit_secrets_is_a_mapping_without_a_runtime() -> None:
    """No Streamlit process is running here, so the secrets layer degrades to ``{}``."""
    assert isinstance(streamlit_secrets(), dict)


def test_dotenv_is_skipped_when_asked_and_empty_means_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A developer's own ``.env`` sits in the project root on a real checkout, so point the
    # loader at a directory in this repo that never holds one: this case tests the loader.
    quiet_root = os.path.join(config_module._project_root(), "tests")
    monkeypatch.setattr(config_module, "_project_root", lambda: quiet_root)

    monkeypatch.setattr(config_module, "_DOTENV_LOADED", None)
    monkeypatch.setenv("NEO4J_DISABLE_DOTENV", "true")
    assert config_module.load_dotenv_once() is False

    monkeypatch.setattr(config_module, "_DOTENV_LOADED", None)
    monkeypatch.setenv("NEO4J_DISABLE_DOTENV", "")
    assert config_module.load_dotenv_once() is False

    monkeypatch.setattr(config_module, "_DOTENV_LOADED", True)
    assert config_module.load_dotenv_once() is True

    monkeypatch.setattr(config_module, "_DOTENV_LOADED", None)
    monkeypatch.setenv("NEO4J_DISABLE_DOTENV", "yes-please")
    with pytest.raises(SettingsError, match="NEO4J_DISABLE_DOTENV"):
        config_module.load_dotenv_once()


def test_env_keys_are_prefixed_and_unique() -> None:
    assert len(ENV_KEYS) == len(set(ENV_KEYS))
    assert all(key.startswith(ENV_PREFIX) for key in ENV_KEYS)
    for key in ("NEO4J_URI", "NEO4J_PASSWORD", "NEO4J_READONLY", "NEO4J_CANVAS_NODE_CAP"):
        assert key in ENV_KEYS


# ---------------------------------------------------------------------------------------
# the colour-theme knobs
# ---------------------------------------------------------------------------------------


def test_the_theme_knobs_are_part_of_the_documented_environment() -> None:
    assert "NEO4J_THEME_PATH" in ENV_KEYS
    assert "NEO4J_THEME" in ENV_KEYS
    assert "NEO4J_ALLOW_DASHBOARD_WRITES" in ENV_KEYS
    assert len(ENV_KEYS) == 29


def test_theme_settings_start_blank_and_are_trimmed() -> None:
    plain = Settings.from_env({})
    assert plain.theme_path == ""
    assert plain.theme_name == ""
    assert plain.theme_label == "default"

    trimmed = Settings.from_env(
        {"NEO4J_THEME_PATH": "  /data/theme.json ", "NEO4J_THEME": "  warm "}
    )
    assert trimmed.theme_path == "/data/theme.json"
    assert trimmed.theme_name == "warm"
    assert trimmed.theme_label == "warm"


def test_the_theme_file_is_absolute_and_relative_paths_sit_next_to_the_app() -> None:
    target = Path(HERE) / "theme.json"
    explicit = Settings(uri="bolt://h:7687", theme_path=str(target))
    assert explicit.theme_file == target

    relative = Settings(uri="bolt://h:7687", theme_path="colours/theme.json")
    assert relative.theme_file.is_absolute()
    assert relative.theme_file.parent.name == "colours"

    default = Settings(uri="bolt://h:7687")
    assert default.theme_file == Path.cwd() / "theme.json"


def test_a_theme_path_must_name_a_file_not_a_folder() -> None:
    with pytest.raises(SettingsError, match="NEO4J_THEME_PATH is a directory"):
        Settings(uri="bolt://h:7687", theme_path=HERE)
    kept = Settings(uri="bolt://h:7687", theme_path="nowhere/theme.json")
    assert kept.theme_path == "nowhere/theme.json"


def test_safe_summary_reports_the_theme_and_still_hides_the_password() -> None:
    settings = Settings(
        uri="bolt://h:7687",
        password="hunter2",
        theme_name="warm",
        theme_path=str(Path(HERE) / "theme.json"),
    )
    summary = settings.safe_summary()
    assert summary["Theme"] == "warm"
    assert summary["Theme file"] == str(Path(HERE) / "theme.json")
    assert summary["Password"] == "<set>"
    assert "hunter2" not in repr(summary)
    assert len(summary) == 21
    assert {"Theme", "Theme file", "Vis asset"} <= set(summary)


# ---------------------------------------------------------------------------------------
# the dashboard-writes switch
# ---------------------------------------------------------------------------------------


def test_storing_dashboards_is_off_until_the_environment_asks_for_it() -> None:
    plain = Settings.from_env({})
    assert plain.allow_dashboard_writes is False
    assert plain.safe_summary()["Dashboard writes"] == "off"

    on = Settings.from_env({"NEO4J_ALLOW_DASHBOARD_WRITES": "true", "NEO4J_READONLY": "false"})
    assert on.allow_dashboard_writes is True
    assert on.safe_summary()["Dashboard writes"] == "allowed"
    assert "hunter2" not in repr(on.safe_summary())


def test_the_dashboard_switch_reads_the_secrets_tier_and_fails_on_junk() -> None:
    from_secrets = Settings.from_secrets({"NEO4J_ALLOW_DASHBOARD_WRITES": "yes"})
    assert from_secrets.allow_dashboard_writes is True

    sectioned = Settings.from_secrets({"neo4j": {"allow_dashboard_writes": "on"}})
    assert sectioned.allow_dashboard_writes is True

    with pytest.raises(SettingsError, match="must be a boolean"):
        Settings.from_env({"NEO4J_ALLOW_DASHBOARD_WRITES": "whenever"})


def test_the_environment_outvotes_the_secrets_file_for_the_switch() -> None:
    resolved = Settings.resolve(
        {"NEO4J_ALLOW_DASHBOARD_WRITES": "false"},
        {"NEO4J_ALLOW_DASHBOARD_WRITES": "true"},
    )
    assert resolved.allow_dashboard_writes is False

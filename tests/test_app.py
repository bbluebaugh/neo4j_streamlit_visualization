"""The app boots, renders, and survives a click - without a Neo4j server.

This is the only test module that imports Streamlit, and it is deliberately shallow:
``AppTest`` runs ``app/main.py`` as the real script, so a crash in any tab, a missing
session-state key, or a widget that Streamlit rejects shows up here.  Deep logic lives in
the pure modules and is tested there.

Every test patches ``app.db.driver.open_driver`` so the app can never open a socket from a
test run: a click on *Test connection* fails the same way it would against a stopped server,
fast and offline.
"""

from __future__ import annotations

import json
import pickle
from pathlib import Path

import fakes
import pytest
from streamlit.proto.TextInput_pb2 import TextInput as TextInputProto
from streamlit.testing.v1 import AppTest

from app.db import driver as driver_module
from app.state import DEFAULT_PARAMETERS, DEFAULT_QUERY, TABS
from app.ui import explorer

ENTRY = str(Path(__file__).resolve().parent.parent / "app" / "main.py")


def refuse_connection(settings) -> fakes.FakeDriver:
    raise fakes.service_unavailable("no test server is listening")


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No socket, ever: the driver factory fails like a stopped database."""
    monkeypatch.setattr(driver_module, "open_driver", refuse_connection)


def boot() -> AppTest:
    """Run the real entry point once and return the app."""
    app = AppTest.from_file(ENTRY, default_timeout=30)
    app.run()
    return app


def widget_keys(elements) -> set[str]:
    return {element.key for element in elements}


def click(app: AppTest, key: str) -> AppTest:
    app.button(key=key).click()
    app.run()
    return app


def tab_of(app: AppTest, label: str):
    return next(tab for tab in app.tabs if tab.label == label)


def query_area(app: AppTest):
    """The Cypher tab's statement box: the parameters box is its other keyless area."""
    areas = [area for area in tab_of(app, "Cypher").text_area if area.value != DEFAULT_PARAMETERS]
    return areas[0]


# ---- boot ---------------------------------------------------------------------------


def test_the_app_boots_without_a_database(offline: None) -> None:
    app = boot()
    assert app.exception == []


def test_the_five_tabs_render_in_the_documented_order(offline: None) -> None:
    app = boot()
    assert [tab.label for tab in app.tabs] == list(TABS)


def test_session_state_is_seeded_before_the_first_widget(offline: None) -> None:
    app = boot()
    state = app.session_state
    assert state["nv_query_text"] == DEFAULT_QUERY
    assert json.loads(state["nv_parameters"]) == {"limit": 25}
    assert state["nv_depth"] == 1
    assert state["nv_graph"] is None
    assert state["nv_seeded"] is True
    # The sidebar probes once at boot, so the banner has something honest to show.
    assert state["nv_probe"] is not None
    assert state["nv_probe"].ok is False


def test_the_parameters_default_parses_as_json(offline: None) -> None:
    app = boot()
    assert app.session_state["nv_parameters"] == DEFAULT_PARAMETERS
    assert json.loads(DEFAULT_PARAMETERS)["limit"] == 25


def test_the_banner_says_the_connection_has_not_been_tested(offline: None) -> None:
    app = boot()
    assert app.error
    assert app.error[0].value.startswith("Not connected")


def test_the_footer_reports_the_version_and_the_caps(offline: None) -> None:
    app = boot()
    text = " ".join(caption.value for caption in app.caption)
    assert "0.1.0" in text
    assert "300 nodes" in text and "800 edges" in text


def test_the_page_reports_its_settings_through_the_sidebar(offline: None) -> None:
    app = boot()
    assert "nv_input_test" in widget_keys(app.sidebar.button)
    assert "nv_input_schema" in widget_keys(app.sidebar.button)
    assert "nv_input_clear" in widget_keys(app.sidebar.button)


# ---- the sidebar --------------------------------------------------------------------


def test_the_credential_form_is_available_by_default(offline: None) -> None:
    app = boot()
    keys = widget_keys(app.sidebar.text_input)
    assert {"nv_input_uri", "nv_input_user", "nv_input_password"} <= keys


def test_the_password_field_never_echoes_what_is_typed(offline: None) -> None:
    app = boot()
    field = app.sidebar.text_input(key="nv_input_password")
    assert field.proto.type == TextInputProto.PASSWORD


def test_the_credential_form_disappears_when_browser_configuration_is_denied(
    offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``NEO4J_ALLOW_BROWSER_CONFIG=false`` is how an operator keeps the form out of a pod."""
    monkeypatch.setenv("NEO4J_ALLOW_BROWSER_CONFIG", "false")
    app = boot()
    assert app.exception == []
    assert "nv_input_uri" not in widget_keys(app.sidebar.text_input)


def test_testing_the_connection_records_a_probe_and_does_not_crash(offline: None) -> None:
    app = click(boot(), "nv_input_test")
    assert app.exception == []
    probe = app.session_state["nv_probe"]
    assert probe.ok is False
    assert probe.category == "unreachable"
    assert probe.hints


def test_a_failed_probe_never_puts_the_password_in_session_state(offline: None) -> None:
    app = boot()
    app.sidebar.text_input(key="nv_input_password").set_value("hunter2")
    click(app, "nv_input_test")
    assert app.exception == []
    assert "hunter2" not in str(app.session_state["nv_probe"].summary)


def test_refreshing_the_schema_without_a_server_is_an_error_not_a_crash(offline: None) -> None:
    app = click(boot(), "nv_input_schema")
    assert app.exception == []
    assert app.session_state["nv_schema"] is None


# ---- the tabs -----------------------------------------------------------------------


def test_the_explorer_offers_its_three_graph_sources(offline: None) -> None:
    app = boot()
    source = app.selectbox(key="nv_input_source")
    assert list(source.options) == list(explorer.SOURCES)
    # With no schema loaded the label picker degrades to a single honest option.
    assert list(app.selectbox(key="nv_input_label").options) == ["(any label)"]
    assert app.multiselect(key="nv_input_types").value == []
    assert app.slider(key="nv_input_depth").value == 1


def test_the_graph_tab_gives_the_canvas_controls(offline: None) -> None:
    app = boot()
    keys = widget_keys(app.button)
    assert {"nv_input_load", "nv_input_clear_graph"} <= keys
    assert app.exception == []


def test_the_cypher_tab_starts_with_the_safe_starter_query(offline: None) -> None:
    app = boot()
    areas = [area.value for area in tab_of(app, "Cypher").text_area]
    assert DEFAULT_QUERY in areas
    assert DEFAULT_PARAMETERS in areas
    assert json.loads(DEFAULT_PARAMETERS) == {"limit": 25}


def test_a_write_statement_is_refused_before_it_reaches_the_driver(offline: None) -> None:
    app = boot()
    query_area(app).set_value("CREATE (n:Invented {name: 'nope'})")
    click(app, "nv_input_run")
    assert app.exception == []
    refusal = app.session_state["nv_last_refusal"]
    assert refusal
    assert "CREATE" in str(refusal)


def test_the_refusal_is_shown_to_the_user(offline: None) -> None:
    app = boot()
    query_area(app).set_value("MATCH (n) DETACH DELETE n")
    click(app, "nv_input_run")
    text = " ".join(mark.value for mark in app.markdown)
    text += " " + " ".join(pane.value for pane in app.warning)
    text += " " + " ".join(pane.value for pane in app.error)
    assert "Refused" in text
    assert app.exception == []


def test_a_query_that_runs_is_recorded_in_history(offline: None, monkeypatch) -> None:
    """A statement only reaches history once it has been executed."""
    record = fakes.FakeRecord({"node": fakes.node("1", ("Person",), name="Ada")})
    table = {"MATCH (n) RETURN n LIMIT 1": [record]}
    monkeypatch.setattr(
        driver_module,
        "open_driver",
        lambda settings: fakes.FakeDriver([fakes.FakeSession(table)]),
    )
    app = boot()
    assert list(app.session_state["nv_history"]) == []
    query_area(app).set_value("MATCH (n) RETURN n LIMIT 1")
    click(app, "nv_input_run")
    assert app.exception == []
    assert "MATCH (n) RETURN n LIMIT 1" in list(app.session_state["nv_history"])


def test_the_insights_tab_lists_the_server_aggregates(offline: None) -> None:
    app = boot()
    options = app.selectbox(key="nv_input_insight").options
    assert len(options) >= 6


# ---- state invariants ---------------------------------------------------------------


def test_no_neo4j_object_is_ever_stored_in_session_state(offline: None) -> None:
    """Session state is pickled by Streamlit's cache; a live driver cannot survive that."""
    app = click(boot(), "nv_input_test")
    payload = {
        key: value
        for key, value in dict(app.session_state.filtered_state).items()
        if key.startswith("nv_")
    }
    assert payload
    assert not any(type(value).__module__.startswith("neo4j") for value in payload.values())
    pickle.dumps(payload)


def test_the_app_survives_a_second_rerun_with_its_state(offline: None) -> None:
    app = boot()
    app.run()
    app.run()
    assert app.exception == []
    assert app.session_state["nv_query_text"] == DEFAULT_QUERY

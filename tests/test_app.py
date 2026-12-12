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

from app.core import charts, dashboards, theme
from app.db import dashboards as dashboards_db
from app.db import driver as driver_module
from app.db.results import QueryResult
from app.state import DEFAULT_PARAMETERS, DEFAULT_QUERY, KEY_CHART_PREFS, TABS
from app.ui import charts_tab, explorer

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


def test_the_seven_tabs_render_in_the_documented_order(offline: None) -> None:
    app = boot()
    assert [tab.label for tab in app.tabs] == [
        "Graph",
        "Table",
        "Charts",
        "Cypher",
        "Schema",
        "Insights",
        "Dashboards",
    ]
    assert list(TABS) == [tab.label for tab in app.tabs]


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
        # Every tab that reads takes a session, so hand out more than one.
        lambda settings: fakes.FakeDriver([fakes.FakeSession(table) for _ in range(4)]),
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


# ---- the charts tab -------------------------------------------------------------------

CHART_COLUMNS = ["label", "title", "year", "rating", "genre"]


def chart_result(rows: int = 40) -> QueryResult:
    """A finished query, shaped the way the Cypher tab leaves one, for charts to read."""
    return QueryResult(
        columns=CHART_COLUMNS,
        rows=[
            [
                "Movie" if index % 3 else "Person",
                f"Title {index}",
                1970 + (index % 25),
                round(((index * 7) % 50) / 10.0, 1),
                f"Genre {index % 4}",
            ]
            for index in range(rows)
        ],
        elapsed_ms=12.0,
        record_count=rows,
    )


def with_result(app: AppTest) -> AppTest:
    app.session_state["nv_result"] = chart_result()
    app.run()
    return app


def test_the_charts_tab_is_empty_before_any_query_runs(offline: None) -> None:
    app = boot()
    text = " ".join(mark.value for mark in tab_of(app, "Charts").markdown)
    assert "Nothing to chart yet" in text
    assert "nv_chart_kind" not in widget_keys(app.selectbox)


def test_the_charts_tab_offers_its_controls_for_a_finished_query(offline: None) -> None:
    app = with_result(boot())
    assert app.exception == []
    assert list(app.selectbox(key="nv_chart_kind").options) == [
        charts.kind_label(kind) for kind in charts.KINDS
    ]
    assert list(app.selectbox(key="nv_chart_source").options) == list(charts_tab.SOURCES)
    assert {"Rows", "Fields"} <= {metric.label for metric in app.metric}


@pytest.mark.parametrize("kind_label", ["Bar", "Scatter", "Heat map", "Trend", "Distribution"])
def test_every_chart_kind_draws_without_an_exception(offline: None, kind_label: str) -> None:
    app = with_result(boot())
    app.selectbox(key="nv_chart_kind").set_value(kind_label)
    app.run()
    assert app.exception == []
    assert len(app.get("arrow_vega_lite_chart")) == 1


def text_number_result(rows: int = 30) -> QueryResult:
    """A finished query whose numbers arrived as text - what a CSV import leaves behind."""
    return QueryResult(
        columns=["genre", "year", "rating"],
        rows=[
            [f"Genre {index % 4}", str(1970 + (index % 25)), f"{((index * 7) % 50) / 10.0:.1f}"]
            for index in range(rows)
        ],
        elapsed_ms=9.0,
        record_count=rows,
    )


def test_a_bar_over_numbers_written_as_text_draws(offline: None) -> None:
    """Issue #3: the bar chart came up empty over a column of ``"1990"``-style values."""
    app = boot()
    app.session_state["nv_result"] = text_number_result()
    app.run()
    app.selectbox(key="nv_chart_kind").set_value("Bar")
    app.run()
    app.selectbox(key="nv_chart_aggregate").set_value("sum")
    app.run()
    assert "year" in list(app.selectbox(key="nv_chart_value_field").options)
    app.selectbox(key="nv_chart_value_field").set_value("year")
    app.run()
    assert app.exception == []
    assert len(app.get("arrow_vega_lite_chart")) == 1
    captions = " ".join(caption.value for caption in app.caption)
    assert "row(s) charted" in captions
    text = " ".join(mark.value for mark in tab_of(app, "Charts").markdown)
    assert "Nothing to plot" not in text


def test_a_bar_offers_count_when_a_result_has_no_numbers(offline: None) -> None:
    """A text-only result cannot be summed, so the picker says so instead of drawing air."""
    app = boot()
    app.session_state["nv_result"] = QueryResult(
        columns=["genre", "note"],
        rows=[[f"Genre {index % 4}", "free text"] for index in range(12)],
        elapsed_ms=9.0,
        record_count=12,
    )
    app.run()
    app.selectbox(key="nv_chart_kind").set_value("Bar")
    app.run()
    assert app.exception == []
    assert list(app.selectbox(key="nv_chart_aggregate").options) == ["count of rows"]
    assert len(app.get("arrow_vega_lite_chart")) == 1
    captions = " ".join(caption.value for caption in app.caption)
    assert "no column that measures numbers" in captions


def test_a_scatter_coloured_by_a_field_draws_its_legend(offline: None) -> None:
    """altair validates the legend's parameters only when a colour-by field puts one on
    the chart, so this is the path a plain per-kind sweep never reaches."""
    app = with_result(boot())
    app.selectbox(key="nv_chart_kind").set_value("Scatter")
    app.run()
    app.selectbox(key="nv_chart_color_field").set_value("genre")
    app.run()
    assert app.exception == []
    assert len(app.get("arrow_vega_lite_chart")) == 1


def test_a_trend_split_by_a_series_field_draws_its_legend(offline: None) -> None:
    app = with_result(boot())
    app.selectbox(key="nv_chart_kind").set_value("Trend")
    app.run()
    app.selectbox(key="nv_chart_series_field").set_value("genre")
    app.run()
    assert app.exception == []
    assert len(app.get("arrow_vega_lite_chart")) == 1


def test_the_charts_tab_can_switch_to_a_loaded_graph(offline: None) -> None:
    app = with_result(boot())
    app.selectbox(key="nv_chart_source").set_value(charts_tab.SOURCE_NODES)
    app.run()
    assert app.exception == []
    text = " ".join(mark.value for mark in tab_of(app, "Charts").markdown)
    assert "Nothing to chart yet" in text or "nv_chart_field" in widget_keys(app.selectbox)


# ---- the colour panel -----------------------------------------------------------------

SAVED_KEYS = ("nv_ap_edge", "nv_ap_edge_hover", "nv_ap_ring", "nv_ap_background")


def test_the_appearance_panel_offers_presets_and_swatches(
    offline: None, theme_file_env: Path
) -> None:
    app = boot()
    assert app.exception == []
    assert list(app.selectbox(key="nv_ap_preset").options) == list(theme.preset_names())
    assert set(SAVED_KEYS) <= widget_keys(app.color_picker)
    assert app.color_picker(key="nv_ap_edge").value == theme.EDGE_COLOR
    assert {"nv_ap_save", "nv_ap_revert", "nv_ap_reset"} <= widget_keys(app.button)


def save_colours(app: AppTest, key: str, colour: str) -> AppTest:
    """Pick a colour, then press Save, exactly as a user does."""
    app.color_picker(key=key).set_value(colour)
    app.run()
    return click(app, "nv_ap_save")


def test_a_saved_colour_is_written_to_the_theme_file(offline: None, theme_file_env: Path) -> None:
    app = save_colours(boot(), "nv_ap_edge", "#ff0000")
    assert app.exception == []
    assert app.session_state["nv_theme"]["edge_color"] == "#ff0000"
    assert any("Saved" in note.value for note in app.success)
    saved = json.loads(theme_file_env.read_text(encoding="utf-8"))
    assert saved["edge_color"] == "#ff0000"
    assert "password" not in json.dumps(saved).lower()


def test_a_reopened_app_reads_the_saved_colour_back(offline: None, theme_file_env: Path) -> None:
    edited = save_colours(boot(), "nv_ap_edge", "#ff0000")
    assert theme_file_env.exists()
    assert edited.color_picker(key="nv_ap_edge").value == "#ff0000"

    again = boot()
    assert again.exception == []
    assert again.color_picker(key="nv_ap_edge").value == "#ff0000"
    assert again.session_state["nv_theme"]["edge_color"] == "#ff0000"


def test_a_preset_switch_repaints_without_touching_the_file(
    offline: None, theme_file_env: Path
) -> None:
    app = boot()
    app.selectbox(key="nv_ap_preset").set_value("warm")
    app.run()
    # The preset is applied on that pass; the swatches repaint on the next one.
    app.run()
    assert app.exception == []
    assert app.session_state["nv_theme"]["preset"] == "warm"
    assert app.color_picker(key="nv_ap_edge").value == theme.preset_theme("warm").edge_color
    assert not theme_file_env.exists()


def test_resetting_the_colours_removes_the_theme_file(offline: None, theme_file_env: Path) -> None:
    app = save_colours(boot(), "nv_ap_edge", "#ff0000")
    assert theme_file_env.exists()

    app = click(app, "nv_ap_reset")
    assert app.exception == []
    assert not theme_file_env.exists()
    assert app.session_state["nv_theme"]["edge_color"] == theme.EDGE_COLOR


# ---- the dashboards tab ---------------------------------------------------------------


def dashboards_view(app: AppTest) -> AppTest:
    """Open the Dashboards tab and return the app."""
    app.session_state["nv_tab"] = "Dashboards"
    app.run()
    return app


def stored_row(**changes: object) -> dict[str, object]:
    """A row in the shape Neo4j hands back to :mod:`app.db.dashboards`."""
    document: dict[str, object] = {
        dashboards.KEY_VERSION: dashboards.VERSION,
        dashboards.KEY_NAME: "Sales",
        dashboards.KEY_QUERY: "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount",
        dashboards.KEY_PARAMETERS: {"year": 2024},
        dashboards.KEY_CHART: {"kind": "bar", "aggregate": "avg", "value_field": "amount"},
        dashboards.KEY_THEME: {
            "preset": "warm",
            "edge_color": "#123456",
            "node_colors": {"Sale": "#00ff00"},
            "series_palette": ["#00ff00", "#0000ff"],
        },
        dashboards.KEY_NOTES: "quarterly review",
        dashboards.KEY_TAB: "Charts",
    }
    document.update(dict(changes.pop("document", {}) or {}))
    row: dict[str, object] = {
        "name": "Sales",
        "key": "sales",
        "document": json.dumps(document),
        "kind": "bar",
        "tab": "Charts",
        "query": "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount",
        "notes": "quarterly review",
        "created_at": "2026-01-01T00:00:00.000000Z",
        "updated_at": "2026-01-02T00:00:00.000000Z",
    }
    row.update(changes)
    return row


class _Registry:
    """Stand-in for the driver registry, so the tab can read and write without a server."""

    def __init__(self, driver: fakes.FakeDriver) -> None:
        self._driver = driver

    def get(self, settings: object) -> fakes.FakeDriver:
        return self._driver


def listings_return(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, object]]) -> None:
    """Serve *rows* (and a write) from a fake driver: the real decoding runs in the test."""
    session = fakes.FakeSession(
        {
            dashboards_db.LIST_STATEMENT[:24]: rows,
            dashboards_db.LOAD_STATEMENT[:24]: rows,
            dashboards_db.SAVE_STATEMENT[:20]: [],
        },
        summary=fakes.FakeSummary({"nodes-created": 1, "properties-set": 8}),
    )
    driver = fakes.FakeDriver([session, session, session])
    monkeypatch.setattr(driver_module, "default_registry", lambda: _Registry(driver))


def test_the_dashboards_tab_explains_the_writes_switch(offline: None) -> None:
    app = dashboards_view(boot())
    assert app.exception == []
    assert "nv_input_dash_save" in widget_keys(app.button)
    assert app.button(key="nv_input_dash_save").disabled is True
    assert any("NEO4J_ALLOW_DASHBOARD_WRITES" in note.value for note in app.warning)
    text = " ".join(mark.value for mark in tab_of(app, "Dashboards").markdown)
    assert "No dashboards stored here yet" in text
    # The offline list failure is a line in the sidebar, not a crash.
    notes = " ".join(mark.value for mark in app.markdown)
    assert "Dashboard list failed" in notes


def test_the_stored_list_is_readable_with_writes_off(
    offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings_return(monkeypatch, [stored_row()])
    app = dashboards_view(boot())
    assert app.exception == []
    assert list(app.radio(key="nv_input_dash_pick").options) == ["Sales"]
    assert app.checkbox(key="nv_input_dash_colours").value is True
    assert app.button(key="nv_input_dash_load").disabled is False
    assert app.button(key="nv_input_dash_delete").disabled is True
    captions = " ".join(caption.value for caption in app.caption)
    assert "avg of amount" in captions


def test_loading_a_dashboard_fills_the_app_in_without_running_anything(
    offline: None, monkeypatch: pytest.MonkeyPatch, theme_file_env: Path
) -> None:
    listings_return(monkeypatch, [stored_row()])
    app = click(dashboards_view(boot()), "nv_input_dash_load")
    assert app.exception == []
    assert (
        app.session_state["nv_query_text"]
        == "MATCH (s:Sale) RETURN s.year AS year, s.amount AS amount"
    )
    assert json.loads(app.session_state["nv_parameters"]) == {"year": 2024}
    assert app.session_state[f"nv_{KEY_CHART_PREFS}"]["value_field"] == "amount"
    assert app.session_state["nv_tab"] == "Charts"
    # The whole palette rides along: preset, edge colour, label colours, series ramp.
    colours = app.session_state["nv_theme"]
    assert colours["preset"] == "warm"
    assert colours["edge_color"] == "#123456"
    assert colours["node_colors"]["Sale"] == "#00ff00"
    assert colours["series_palette"] == ["#00ff00", "#0000ff"]
    # Loading never writes: no theme file, and nothing was run.
    assert not theme_file_env.exists()
    app = dashboards_view(app)
    assert any(
        "Loaded 'Sales'" in note.value and "colours restored" in note.value for note in app.info
    )
    app.run()
    assert not any("Loaded 'Sales'" in note.value for note in app.info)


def test_a_dashboard_can_be_loaded_without_its_colours(
    offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings_return(monkeypatch, [stored_row()])
    app = dashboards_view(boot())
    app.checkbox(key="nv_input_dash_colours").set_value(False)
    app.run()
    app = click(app, "nv_input_dash_load")
    assert app.exception == []
    assert app.session_state["nv_query_text"].startswith("MATCH (s:Sale)")
    assert app.session_state["nv_theme"]["preset"] != "warm"
    app = dashboards_view(app)
    assert any("colours left as they are" in note.value for note in app.info)


def test_saving_the_current_view_stores_one_document(
    offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEO4J_ALLOW_DASHBOARD_WRITES", "true")
    monkeypatch.setenv("NEO4J_READONLY", "false")
    listings_return(monkeypatch, [])
    written: list[dict[str, object]] = []

    def fake_save(driver, settings, document):
        written.append(document)
        return document

    monkeypatch.setattr(dashboards_db, "save_document", fake_save)

    app = dashboards_view(boot())
    assert app.exception == []
    assert app.button(key="nv_input_dash_save").disabled is False
    app.text_input(key="nv_input_dash_name").set_value("Ratings")
    app.run()
    app = click(app, "nv_input_dash_save")
    assert app.exception == []
    assert len(written) == 1
    stored = written[0]
    assert stored[dashboards.KEY_NAME] == "Ratings"
    assert stored[dashboards.KEY_QUERY] == DEFAULT_QUERY
    assert stored[dashboards.KEY_PARAMETERS] == json.loads(DEFAULT_PARAMETERS)
    assert stored[dashboards.KEY_TAB] == "Dashboards"
    assert str(stored[dashboards.KEY_THEME]["preset"]) in theme.preset_names()
    assert "password" not in json.dumps(stored).lower()
    assert app.session_state["nv_dashboard_name"] == "Ratings"
    assert app.session_state["nv_dashboards"] is None
    app.run()
    assert any("Saved 'Ratings'" in note.value for note in app.info)


def test_a_dashboard_without_a_name_is_refused_before_anything_is_written(
    offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEO4J_ALLOW_DASHBOARD_WRITES", "true")
    monkeypatch.setenv("NEO4J_READONLY", "false")
    listings_return(monkeypatch, [])
    written: list[dict[str, object]] = []
    monkeypatch.setattr(
        dashboards_db,
        "save_document",
        lambda driver, settings, document: written.append(document) or document,
    )

    app = dashboards_view(boot())
    app.text_input(key="nv_input_dash_name").set_value("   ")
    app.run()
    app = click(app, "nv_input_dash_save")
    assert app.exception == []
    assert written == []
    app.run()
    assert any("needs a name" in note.value for note in app.warning)

"""The canvas builder: it owns the asset resolution, the palette and the iframe page."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest

from app.core import theme
from app.core.graph import Edge, GraphData, Node
from app.core.render import (
    DEFAULT_CANVAS_NODE_CAP,
    DEFAULT_VIS_JS_URL,
    CanvasSpec,
    VisSource,
    build_canvas,
    build_vis_datasets,
    graph_options,
    render_graph_html,
    render_legend,
    render_property_table,
    vis_source_from,
)

A_REAL_FILE = str(Path(__file__).resolve().parent / "conftest.py")


def sample_graph() -> GraphData:
    graph = GraphData()
    for index in range(1, 4):
        graph.add_node(Node(id=str(index), labels=["Person"], properties={"name": f"P{index}"}))
    graph.add_node(Node(id="9", labels=["Company"], properties={"name": "Acme"}))
    for index in range(1, 4):
        graph.add_edge(Edge(id=f"e{index}", start=str(index), end="9", type="KNOWS"))
    return graph


def nodes_json() -> list[dict[str, object]]:
    return sample_graph().to_nodes_json()


def edges_json() -> list[dict[str, object]]:
    return sample_graph().to_edges_json()


# ---- asset resolution ---------------------------------------------------------------


def test_no_local_path_means_the_cdn_and_says_why() -> None:
    for path in (None, ""):
        source = vis_source_from(path)
        assert source.kind == "cdn"
        assert source.url == DEFAULT_VIS_JS_URL
        assert source.payload == ""
        assert source.origin == "no local path set"
        assert source.label.startswith("CDN ")


def test_a_missing_file_falls_back_to_the_cdn_and_names_the_path() -> None:
    source = vis_source_from("definitely-not-here.js")
    assert source.kind == "cdn"
    assert source.origin == "local asset not found: definitely-not-here.js"
    assert source.label.startswith("CDN ")


def test_a_readable_file_is_inlined() -> None:
    """Air-gapped deployments vendor the asset; inlining keeps the browser off the network."""
    source = vis_source_from(A_REAL_FILE)
    assert source.kind == "local"
    assert source.payload
    assert source.origin == A_REAL_FILE
    assert source.label == f"local asset {A_REAL_FILE}"
    assert source.url == ""


def test_an_empty_or_unreadable_asset_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """A truncated download would paint a blank canvas, so it is treated as missing."""

    def empty_read_text(self: Path, **kwargs: object) -> str:
        return "   "

    monkeypatch.setattr(Path, "is_file", lambda self: True)
    monkeypatch.setattr(Path, "read_text", empty_read_text)
    source = vis_source_from("vendor/vis-network.min.js")
    assert source.kind == "cdn"
    assert "local asset empty" in source.origin

    def broken_read_text(self: Path, **kwargs: object) -> str:
        raise OSError("EACCES")

    monkeypatch.setattr(Path, "read_text", broken_read_text)
    source = vis_source_from("vendor/vis-network.min.js")
    assert source.kind == "cdn"
    assert "local asset unreadable (OSError)" in source.origin


def test_vis_source_is_a_plain_dataclass() -> None:
    source = VisSource(kind="cdn", url="https://example/x.js")
    assert {field.name for field in fields(source)} == {"kind", "url", "payload", "origin"}
    assert source.label == "CDN https://example/x.js"


# ---- datasets and options -----------------------------------------------------------


def test_datasets_stringify_ids_and_inject_the_palette() -> None:
    """Python owns the colours so the canvas, the legend and the schema tab agree."""
    nodes_js, edges_js = build_vis_datasets(
        [{"id": 5, "group": "Person", "label": "Ada"}, {"id": "7", "label": "x"}],
        [{"from": "5", "to": "7", "label": "KNOWS"}, {"id": "e1", "from": "5", "to": "7"}],
    )
    assert '"id":"5"' in nodes_js
    assert f'"background":"{theme.color_for_label("Person")}"' in nodes_js
    assert '"group":"(unlabelled)"' in nodes_js
    assert '"id":"5~KNOWS~7"' in edges_js
    assert f'"color":"{theme.EDGE_COLOR}"' in edges_js


def test_graph_options_are_json_and_tune_the_view() -> None:
    plain = graph_options()
    assert plain.startswith("{")
    assert '"autoResize":true' in plain
    assert '"shape":"dot"' in plain
    assert '"physics"' in plain
    assert graph_options(physics=False) != plain
    assert graph_options(seeded_id="1") != plain


def test_json_encoding_never_ends_a_script_element_early() -> None:
    """A property value containing ``</script>`` would close the inlined block and run as HTML."""
    from app.core.render import _json_js

    assert "</script>" not in _json_js("</script>")
    assert "\\u003c" in _json_js("</script>")
    assert _json_js(None) == "null"
    assert _json_js(3) == "3"


# ---- page ---------------------------------------------------------------------------


def test_rendered_page_is_complete_self_contained_html() -> None:
    graph = sample_graph()
    html = render_graph_html(nodes_json(), edges_json(), graph=graph)
    assert html.startswith("<!DOCTYPE html>")
    for placeholder in (
        "__ASSET__",
        "__CSS__",
        "__NODES__",
        "__EDGES__",
        "__OPTIONS__",
        "__LEGEND__",
        "__STATS__",
    ):
        assert placeholder not in html
    assert "new vis.Network" in html
    assert "new vis.DataSet" in html
    assert DEFAULT_VIS_JS_URL in html
    assert theme.CSS in html


def test_a_local_asset_replaces_the_script_tag() -> None:
    html = render_graph_html(
        nodes_json(), edges_json(), vis_source=vis_source_from(A_REAL_FILE), graph=sample_graph()
    )
    assert "src=" not in html
    assert DEFAULT_VIS_JS_URL not in html


def test_the_page_carries_the_legend_and_the_stats() -> None:
    graph = sample_graph()
    graph.note("query capped")
    html = render_graph_html(
        graph.to_nodes_json(), graph.to_edges_json(), graph=graph, notes=["note one"]
    )
    assert "nv-legend" in html
    assert "Person" in html
    assert "note one" in html
    assert "Company" in html


def test_render_legend_badges_labels_and_types_and_reports_overflow() -> None:
    graph = sample_graph()
    legend = render_legend(graph)
    assert legend.startswith('<div class="nv-legend">')
    assert "Person" in legend
    assert "KNOWS" in legend
    assert "more labels" not in legend
    assert "3 node(s) labelled Person" in legend
    assert "more labels" in render_legend(graph, max_labels=1)
    assert "more types" in render_legend(graph, max_types=0)


def test_property_table_is_html_safe() -> None:
    node = Node(id="1", labels=["Person", "Dev"], properties={"name": "<b>x</b>", "n": 1})
    table = render_property_table(node)
    assert table.startswith('<table class="nv-kv">')
    assert "Person · Dev" in table
    assert "&lt;b&gt;x&lt;/b&gt;" in table
    assert "<b>x</b>" not in table


# ---- the canvas spec the Graph tab embeds -------------------------------------------


def test_build_canvas_defaults_describe_the_result() -> None:
    spec = build_canvas(sample_graph())
    assert isinstance(spec, CanvasSpec)
    assert (spec.node_count, spec.edge_count) == (4, 3)
    assert spec.height == 620
    assert spec.truncated is False
    assert spec.source_kind == "cdn"
    assert spec.notes == ()
    assert spec.caption == "4 nodes · 3 relationships · vis-network from the cdn"
    assert len(spec.html) > 5000


def test_the_canvas_cap_protects_the_browser_and_leaves_a_note() -> None:
    spec = build_canvas(sample_graph(), node_cap=2)
    assert (spec.node_count, spec.edge_count) == (2, 0)
    assert spec.truncated is True
    assert spec.notes[0].startswith("Canvas cap 2: showing 2 of 4 nodes")
    assert "NEO4J_CANVAS_NODE_CAP" in spec.notes[0]
    assert "Canvas cap" in spec.caption


def test_no_canvas_cap_means_no_truncation_and_extra_notes_show_up() -> None:
    spec = build_canvas(sample_graph(), node_cap=None, extra_notes=["pasted import"])
    assert spec.node_count == 4
    assert spec.notes == ("pasted import",)
    assert spec.truncated is True


def test_query_notes_travel_to_the_caption() -> None:
    graph = sample_graph()
    graph.note("Node cap 300 reached: 40 node(s) not shown.")
    spec = build_canvas(graph)
    assert "Node cap 300 reached" in spec.caption
    assert spec.notes == ("Node cap 300 reached: 40 node(s) not shown.",)
    assert spec.truncated is False


def test_height_is_clamped_to_a_usable_range() -> None:
    graph = sample_graph()
    assert build_canvas(graph, height=10).height == 260
    assert build_canvas(graph, height=99_999).height == 1400
    assert build_canvas(graph, height=400).height == 400


def test_selection_only_seeds_a_node_that_exists() -> None:
    graph = sample_graph()
    seeded = build_canvas(graph, selected_id="9")
    assert seeded.html != build_canvas(graph).html
    assert build_canvas(graph, selected_id="ghost").html == build_canvas(graph).html


def test_empty_graph_still_produces_a_renderable_page() -> None:
    spec = build_canvas(GraphData())
    assert (spec.node_count, spec.edge_count) == (0, 0)
    assert spec.caption.startswith("0 nodes · 0 relationships")
    assert "new vis.Network" in spec.html


def test_default_canvas_cap_is_larger_than_the_query_caps() -> None:
    assert DEFAULT_CANVAS_NODE_CAP == 1200


@pytest.mark.parametrize("source", [None, VisSource(kind="local", payload="/* v */")])
def test_both_asset_modes_render_a_page(source: VisSource | None) -> None:
    spec = build_canvas(sample_graph(), vis_source=source)
    assert spec.html.startswith("<!DOCTYPE html>")
    assert spec.source_kind == ("local" if source else "cdn")

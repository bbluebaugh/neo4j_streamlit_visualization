"""The pure graph model: ids are strings, caps are enforced here, exports are browser-safe."""

from __future__ import annotations

import pytest

from app.core.graph import (
    MAX_PROPERTY_CHARS,
    Edge,
    GraphData,
    Node,
    build_graph,
    coerce_property,
)


def person(node_id: str = "1", **props: object) -> Node:
    return Node(id=node_id, labels=["Person"], properties={"name": "Ada", **props})


def rel(
    edge_id: str = "e1", start: str = "1", end: str = "2", type: str = "KNOWS", **props: object
) -> Edge:
    return Edge(id=edge_id, start=start, end=end, type=type, properties=dict(props))


def sample_graph() -> GraphData:
    graph = GraphData()
    graph.add_node(person())
    graph.add_node(Node(id="2", labels=["Company", "Org"], properties={"name": "Acme"}))
    graph.add_node(Node(id="3", labels=[], properties={}))
    graph.add_edge(rel(since=1999))
    graph.add_edge(rel("e2", start="1", end="1", type="SELF"))
    return graph


# ---- nodes and edges ----------------------------------------------------------------


def test_node_uses_its_first_label_as_group() -> None:
    node = Node(id="2", labels=["Company", "Org"], properties={"name": "Acme"})
    assert node.label == "Company"
    assert node.title == "Acme"
    assert node.as_dict()["labels"] == ["Company", "Org"]


def test_node_title_prefers_a_readable_property_then_falls_back_to_the_id() -> None:
    assert person().title == "Ada"
    assert Node(id="7", labels=["Person"], properties={"born": 1815}).title == "Person #7"
    bare = Node(id="3", labels=[], properties={})
    assert bare.title == "#3"
    assert bare.label == "(unlabelled)"


def test_node_tooltip_is_human_readable() -> None:
    tooltip = person().tooltip
    assert "Ada" in tooltip
    assert "Person" in tooltip
    assert "born: 1815" in person(born=1815).tooltip


def test_node_as_dict_round_trips_the_identity() -> None:
    node = person(born=1815)
    assert node.as_dict() == {
        "id": "1",
        "labels": ["Person"],
        "properties": {"name": "Ada", "born": 1815},
    }


def test_edge_defaults_and_tooltip() -> None:
    plain = Edge(id="e", start="1", end="2")
    assert plain.type == "REL"
    edge = rel(since=1999)
    assert "KNOWS" in edge.tooltip
    assert "1 -[KNOWS]-> 2" in edge.tooltip
    assert "since: 1999" in edge.tooltip
    assert edge.as_dict()["properties"] == {"since": 1999}


# ---- property coercion --------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, "true"),
        (False, "false"),
        (1815, "1815"),
        (1.5, "1.5"),
        (None, ""),
        ([1, 2], "[1, 2]"),
        ({"a": 1}, "a=1"),
    ],
)
def test_coerce_property_produces_display_text(value: object, expected: str) -> None:
    assert coerce_property(value) == expected


def test_long_property_is_truncated_in_the_middle() -> None:
    """Head and tail carry the meaning; the middle of a 20 KB payload is noise."""
    value = "x" * 500
    result = coerce_property(value)
    assert len(result) == MAX_PROPERTY_CHARS + 3
    assert " … " in result
    assert result.startswith("xxxxx")
    assert result.endswith("xxxxx")


# ---- graph container ----------------------------------------------------------------


def test_add_node_and_add_edge_are_idempotent() -> None:
    graph = GraphData()
    assert graph.add_node(person()) is True
    assert graph.add_node(person()) is False
    assert graph.add_edge(rel()) is True
    assert graph.add_edge(rel()) is False
    assert (graph.node_count, graph.edge_count, len(graph)) == (1, 1, 1)


def test_add_edge_is_a_container_operation_and_trusts_the_caller() -> None:
    """Endpoint filtering belongs to :func:`build_graph`, which knows the caps; the container
    just stores what it is given, so a hand-built graph can point at a missing node."""
    graph = GraphData()
    graph.add_node(person())
    assert graph.add_edge(rel(end="ghost")) is True
    assert graph.edge_count == 1
    assert graph.node_ids == {"1"}
    assert [node.id for node in graph.isolated_nodes()] == []


def test_empty_graph_reports_itself() -> None:
    graph = GraphData()
    assert graph.is_empty is True
    assert graph.is_truncated is False
    assert graph.node_ids == set()
    assert graph.get_node("nope") is None


def test_degree_counts_a_self_loop_twice_and_neighbours_include_the_self() -> None:
    graph = sample_graph()
    assert graph.degree("1") == 3
    assert graph.degree("2") == 1
    assert graph.degree("3") == 0
    assert graph.degree("nope") == 0
    assert graph.neighbours("1") == ["1", "2"]
    assert graph.neighbours("nope") == []


def test_edges_of_and_isolated_nodes() -> None:
    graph = sample_graph()
    assert [edge.id for edge in graph.edges_of("1")] == ["e1", "e2"]
    assert [node.id for node in graph.isolated_nodes()] == ["3"]


def test_label_and_type_counts_treat_unlabelled_nodes_as_a_group() -> None:
    graph = sample_graph()
    assert graph.label_counts() == {"(unlabelled)": 1, "Company": 1, "Person": 1}
    assert graph.type_counts() == {"KNOWS": 1, "SELF": 1}


def test_note_explains_without_marking_truncation() -> None:
    graph = GraphData()
    graph.note("first")
    graph.note("first")
    assert graph.notes == ["first"]
    assert graph.is_truncated is False


def test_merge_unions_nodes_and_edges_in_place() -> None:
    graph = sample_graph()
    graph.note("kept")
    other = GraphData()
    other.add_node(Node(id="9", labels=["Other"]))
    merged = graph.merge(other)
    assert merged is graph
    assert graph.node_count == 4
    assert "kept" in graph.notes


def test_filter_nodes_by_labels_types_and_degree() -> None:
    graph = sample_graph()
    by_label = graph.filter_nodes(labels=["Person"])
    assert (by_label.node_count, by_label.edge_count) == (1, 1)
    by_type = graph.filter_nodes(types=["KNOWS"])
    assert (by_type.node_count, by_type.edge_count) == (3, 1)
    by_degree = graph.filter_nodes(min_degree=1)
    assert (by_degree.node_count, by_degree.edge_count) == (2, 2)
    assert graph.node_count == 3


def test_subgraph_grows_by_depth_and_only_keeps_internal_edges() -> None:
    graph = sample_graph()
    seeds = graph.subgraph(["1"], depth=0)
    assert seeds.node_ids == {"1"}
    assert [edge.id for edge in seeds.edges] == ["e2"]
    hop = graph.subgraph(["1"], depth=1)
    assert sorted(hop.node_ids) == ["1", "2"]
    assert hop.edge_count == 2
    assert graph.subgraph(["nope"], depth=3).is_empty is True


# ---- exports ------------------------------------------------------------------------


def test_to_json_carries_counts_and_notes() -> None:
    graph = sample_graph()
    payload = graph.to_json()
    assert payload["generated_by"] == "neo4j-graph-visualizer"
    assert payload["counts"] == {"nodes": 3, "edges": 2, "labels": 3, "types": 2}
    assert payload["truncated"] is False
    assert payload["notes"] == []
    assert {node["id"] for node in payload["nodes"]} == {"1", "2", "3"}
    assert payload["edges"][0]["type"] == "KNOWS"


def test_vis_datasets_keep_ids_as_strings() -> None:
    """JS numbers lose int64 precision, so Neo4j element ids must stay strings."""
    graph = sample_graph()
    nodes = graph.to_nodes_json()
    edges = graph.to_edges_json()
    assert all(isinstance(node["id"], str) for node in nodes)
    assert nodes[0] == {
        "id": "1",
        "label": "Ada",
        "group": "Person",
        "labels": ["Person"],
        "title": graph.get_node("1").tooltip,
        "properties": {"name": "Ada"},
    }
    assert edges[0]["from"] == "1"
    assert edges[0]["to"] == "2"
    assert edges[0]["arrows"] == "to"
    assert edges[0]["properties"] == {"since": "1999"}


def test_csv_rows_union_the_property_columns() -> None:
    node_rows, edge_rows = sample_graph().to_csv_rows()
    assert node_rows[0] == {"id": "1", "labels": "Person", "title": "Ada", "name": "Ada"}
    assert node_rows[2] == {"id": "3", "labels": "", "title": "#3", "name": ""}
    assert edge_rows[0] == {"id": "e1", "start": "1", "end": "2", "type": "KNOWS", "since": "1999"}
    assert edge_rows[1] == {"id": "e2", "start": "1", "end": "1", "type": "SELF", "since": ""}


def test_csv_text_has_two_labeled_sections() -> None:
    text = sample_graph().to_csv_text()
    assert text.startswith("# nodes")
    assert "# edges" in text
    assert GraphData().to_csv_text() == "# nodes\n\n\n# edges\n\n\n"


# ---- build_graph --------------------------------------------------------------------


def node_row(node_id: str, labels: list[str] | None = None) -> dict[str, object]:
    return {
        "id": node_id,
        "labels": labels if labels is not None else ["Person"],
        "properties": {"name": node_id},
    }


def rel_row(edge_id: str, start: str, end: str, type: str = "KNOWS") -> dict[str, object]:
    return {"id": edge_id, "start": start, "end": end, "type": type, "properties": {}}


def test_build_graph_from_plain_rows() -> None:
    rows = [node_row(str(i)) for i in range(1, 4)]
    rels = [rel_row("r1", "1", "2"), rel_row("r2", "2", "3")]
    graph = build_graph(rows, rels)
    assert graph.to_json()["counts"] == {"nodes": 3, "edges": 2, "labels": 1, "types": 1}
    assert graph.is_truncated is False
    assert graph.notes == []


def test_node_cap_marks_the_graph_truncated_and_says_so() -> None:
    rows = [node_row(str(i)) for i in range(1, 4)]
    graph = build_graph(rows, [rel_row("r1", "1", "2")], node_cap=2)
    assert graph.node_count == 2
    assert graph.is_truncated is True
    assert "Node cap 2 reached: 1 node(s) not shown." in graph.notes


def test_edge_cap_marks_the_graph_truncated() -> None:
    rows = [node_row(str(i)) for i in range(1, 4)]
    rels = [rel_row("r1", "1", "2"), rel_row("r2", "2", "3")]
    graph = build_graph(rows, rels, edge_cap=1)
    assert graph.edge_count == 1
    assert graph.is_truncated is True
    assert "Edge cap 1 reached: 1 relationship(s) not shown." in graph.notes


def test_relationships_leaving_the_result_are_skipped_with_a_note() -> None:
    graph = build_graph([node_row("1")], [rel_row("r1", "1", "ghost")])
    assert graph.edge_count == 0
    assert graph.notes == ["1 relationship(s) skipped: their endpoints are outside this result."]
    assert graph.is_truncated is False


def test_build_graph_accepts_the_driver_endpoint_spellings() -> None:
    graph = build_graph(
        [node_row("1"), node_row("2")],
        [{"id": "r", "start_node": "1", "end_node": "2", "rel_type": "K"}],
    )
    assert graph.edge_count == 1
    assert graph.edges[0].type == "K"


def test_rows_without_ids_are_dropped() -> None:
    graph = build_graph([{"id": "", "labels": ["Person"]}, node_row("2")], [])
    assert graph.node_ids == {"2"}
    assert graph.is_truncated is False


def test_empty_result_says_so_in_the_notes() -> None:
    graph = build_graph([], [])
    assert graph.is_empty is True
    assert graph.notes == ["The query returned no nodes."]

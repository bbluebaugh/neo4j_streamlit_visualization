"""Build the canvas: a self-contained vis-network HTML page embedded via components.html.

Why hand-built HTML and not pyvis/plotly: the app runs in a Docker container and in a
Kubernetes pod with **no egress**, so the visualisation must work offline.  That leaves
two asset modes, both handled here:

* ``cdn``   - a ``<script src>`` to the public vis-network build (dev convenience);
* ``local`` - the JS inlined from ``assets/vis-network/vis-network.min.js`` (vendored by
  ``scripts/fetch_vis_assets.py``), which is what the Docker image and the pod ship.

Everything the page renders is built with :func:`escape` and ``json.dumps`` with
``<``/``>``/``&`` escaped, so a property value containing ``</script>`` cannot break out
of the iframe.  Node ids stay JSON **strings**: vis-network keys them in JS, and JS
numbers lose precision past 2^53 (Neo4j ids are int64).

Streamlit's ``components.v1.html`` iframe has no channel back to Python, so node
selection is handled **inside** the iframe (inspector panel); the Python side drives the
canvas with ``seeded_id`` (focus + highlight of the node picked in the Explorer).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from html import escape as _html_escape
from pathlib import Path
from typing import Any

from app.core import theme as theme_lib
from app.core.graph import GraphData, Node, coerce_property
from app.core.theme import CSS, badge

__all__ = [
    "DEFAULT_VIS_JS_URL",
    "CanvasSpec",
    "VisSource",
    "build_canvas",
    "build_vis_datasets",
    "escape",
    "graph_options",
    "render_graph_html",
    "render_legend",
    "render_property_table",
    "vis_source_from",
]

DEFAULT_VIS_JS_URL = "https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js"

#: A canvas bigger than this is unusable in a browser; the cap is a UX guard, and the
#: query already has its own (smaller) caps.
DEFAULT_CANVAS_NODE_CAP = 1200
_CANVAS_HEIGHT = 620
_MIN_CANVAS_HEIGHT = 260
_MAX_CANVAS_HEIGHT = 1400


@dataclass(frozen=True)
class VisSource:
    """Where the canvas gets vis-network: ``cdn`` (a URL) or ``local`` (inlined ``payload``)."""

    kind: str
    url: str = ""
    payload: str = ""
    origin: str = ""

    @property
    def label(self) -> str:
        """What the caption says about the asset, e.g. ``local /app/assets/…``."""
        if self.kind == "local":
            return f"local asset {self.origin or 'inline'}"
        return f"CDN {self.url}"


@dataclass(frozen=True)
class CanvasSpec:
    """Everything the Graph tab needs to render one canvas."""

    html: str
    height: int
    caption: str
    node_count: int
    edge_count: int
    truncated: bool
    source_kind: str
    notes: tuple[str, ...] = field(default_factory=tuple)


def escape(text: Any) -> str:
    """HTML-escape any value (attributes included).  ``None`` renders as empty."""
    if text is None:
        return ""
    return _html_escape(str(text), quote=True)


def _json_js(value: Any) -> str:
    """JSON for embedding in an inline ``<script>``: ASCII-safe, no ``</script>`` escape."""
    text = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    for char, replacement in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        text = text.replace(char, replacement)
    return text


def vis_source_from(path: str | None, url: str = DEFAULT_VIS_JS_URL) -> VisSource:
    """Resolve the asset: read ``path`` when it exists, fall back to ``url`` and say why."""
    raw = (path or "").strip()
    if not raw:
        return VisSource(kind="cdn", url=url or DEFAULT_VIS_JS_URL, origin="no local path set")
    candidate = Path(raw).expanduser()
    if not candidate.is_file():
        return VisSource(
            kind="cdn",
            url=url or DEFAULT_VIS_JS_URL,
            origin=f"local asset not found: {candidate}",
        )
    try:
        payload = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:  # unreadable file is a config problem, not a crash
        return VisSource(
            kind="cdn",
            url=url or DEFAULT_VIS_JS_URL,
            origin=f"local asset unreadable ({exc.__class__.__name__}): {candidate}",
        )
    if not payload.strip():
        return VisSource(
            kind="cdn", url=url or DEFAULT_VIS_JS_URL, origin=f"local asset empty: {candidate}"
        )
    return VisSource(kind="local", payload=payload, origin=str(candidate))


# ---------------------------------------------------------------------------------------
# datasets and options
# ---------------------------------------------------------------------------------------


def _theme(theme: theme_lib.Theme | None = None) -> theme_lib.Theme:
    """The theme to draw with: the one passed in, else the app's active theme.

    The default is the built-in palette, so a caller that passes nothing renders
    exactly what it always rendered.
    """
    return theme if theme is not None else theme_lib.active_theme()


def _node_color(label: str, theme: theme_lib.Theme | None = None) -> dict[str, str]:
    colors = _theme(theme)
    fill = colors.color_for(label)
    return {
        "background": fill,
        "border": colors.background,
        "highlight": {"background": colors.highlight_color, "border": colors.background},
        "hover": {"background": fill, "border": colors.selected_color},
    }


def build_vis_datasets(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    *,
    theme: theme_lib.Theme | None = None,
) -> tuple[str, str]:
    """``(nodes_js, edges_js)``: JS literals for ``new vis.DataSet(...)``.

    Colours are resolved server-side (Python owns the palette) so the JS stays dumb and
    the legend, the canvas and the schema tab agree.
    """
    colors = _theme(theme)
    node_items: list[dict[str, Any]] = []
    for node in nodes:
        label = str(node.get("group") or "(unlabelled)")
        item = dict(node)
        item["id"] = str(node.get("id", ""))
        item["group"] = label
        item["color"] = _node_color(label, colors)
        node_items.append(item)
    edge_items: list[dict[str, Any]] = []
    for edge in edges:
        item = dict(edge)
        item["id"] = str(
            edge.get("id") or f"{edge.get('from')}~{edge.get('label')}~{edge.get('to')}"
        )
        item["from"] = str(edge.get("from", ""))
        item["to"] = str(edge.get("to", ""))
        item["color"] = {
            "color": colors.edge_color,
            "highlight": colors.edge_highlight,
            "hover": colors.edge_highlight,
            "opacity": 0.85,
        }
        edge_items.append(item)
    return _json_js(node_items), _json_js(edge_items)


def graph_options(
    *, seeded_id: str | None = None, physics: bool = True, theme: theme_lib.Theme | None = None
) -> str:
    """The vis-network options literal (physics tuned for ≤ ~1200 nodes)."""
    colors = _theme(theme)
    options: dict[str, Any] = {
        "autoResize": True,
        "nodes": {
            "shape": "dot",
            "size": 13,
            "font": {
                "color": colors.text_color(colors.background),
                "size": 12,
                "face": "sans-serif",
                "strokeWidth": 0,
            },
            "borderWidth": 1.5,
            "shadow": False,
        },
        "edges": {
            "width": 1.4,
            "selectionWidth": 2.4,
            "smooth": {"enabled": True, "type": "continuous", "roundness": 0.35},
            "font": {
                "color": "#9aa3b2",
                "size": 10,
                "align": "middle",
                "background": colors.background,
            },
        },
        "layout": {"improvedLayout": False, "randomize": False},
        "physics": {
            "enabled": bool(physics),
            "barnesHut": {
                "gravitationalConstant": -11000,
                "centralGravity": 0.22,
                "springLength": 130,
                "springConstant": 0.032,
                "damping": 0.42,
                "avoidOverlap": 0.2,
            },
            "stabilization": {
                "enabled": bool(physics),
                "iterations": 220,
                "update": 25,
                "fit": True,
            },
            "minVelocity": 0.75,
        },
        "interaction": {
            "hover": True,
            "tooltipDelay": 120,
            "navigationButtons": True,
            "keyboard": False,
            "multiselect": False,
            "dragNodes": True,
            "zoomView": True,
        },
        "locale": "en",
    }
    if seeded_id:
        options["nodes"]["chosen"] = {"node": True, "label": True}
    return _json_js(options)


# ---------------------------------------------------------------------------------------
# the page
# ---------------------------------------------------------------------------------------

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
__ASSET__
<style>
html, body { margin: 0; padding: 0; height: 100%; background: __BG__; color: __FG__;
             font-family: "Source Sans Pro", "Segoe UI", Arial, sans-serif; }
__CSS__
#wrap { display: flex; flex-direction: column; height: 100vh; }
#canvas { flex: 1 1 auto; min-height: 180px; }
#bar { display: flex; flex-wrap: wrap; gap: .35rem .8rem; align-items: center;
       padding: .35rem .5rem; border-top: 1px solid #262b33; font-size: .74rem; }
#bar .nv-item { display: inline-flex; align-items: center; gap: .3rem; }
#side { display: flex; gap: .5rem; padding: .45rem .5rem; border-top: 1px solid #262b33; }
#inspector { flex: 1 1 60%; max-height: 190px; overflow: auto; font-size: .78rem; }
#inspector h4 { margin: 0 0 .3rem; font-size: .8rem; color: #e8eaf0; font-weight: 600; }
#stats { flex: 0 0 34%; max-height: 190px; overflow: auto; font-size: .74rem;
         color: #9aa3b2; }
#status { padding: .3rem .5rem; color: #f2a65a; font-size: .76rem; }
.nv-swatch { display: inline-block; width: 1.1rem; height: 0; border-top: 2px solid; }
.nv-loading { padding: .5rem; color: #9aa3b2; font-size: .8rem; }
</style>
</head>
<body>
<div id="wrap">
  <div id="canvas"><div class="nv-loading">Stabilising __NODE_COUNT__ nodes…</div></div>
  <div id="status"></div>
  <div id="bar">__LEGEND__</div>
  <div id="side">
    <div id="inspector"><h4>Node inspector</h4>
      <div class="nv-hint">Click a node to inspect its properties. Drag to move,
      scroll to zoom, click the background to deselect.</div></div>
    <div id="stats">__STATS__</div>
  </div>
</div>
<script>
(function () {
  "use strict";
  var NODES = __NODES__;
  var EDGES = __EDGES__;
  var OPTIONS = __OPTIONS__;
  var SEEDED = __SEEDED__;
  var status = document.getElementById("status");
  var canvas = document.getElementById("canvas");
  var inspector = document.getElementById("inspector");
  var byId = {};
  NODES.forEach(function (node) { byId[String(node.id)] = node; });

  if (typeof vis === "undefined" || !vis || !vis.Network) {
    canvas.innerHTML = '<div class="nv-warn">vis-network did not load. The canvas needs '
      + 'the JS asset: set <code>NEO4J_VIS_JS_PATH</code> to a vendored copy '
      + '(<code>python scripts/fetch_vis_assets.py</code>) for offline use, '
      + 'or allow the CDN URL.</div>';
    return;
  }

  var nodes, edges, network;
  try {
    nodes = new vis.DataSet(NODES);
    edges = new vis.DataSet(EDGES);
    network = new vis.Network(canvas, { nodes: nodes, edges: edges, options: OPTIONS });
  } catch (err) {
    canvas.innerHTML = '<div class="nv-warn">vis-network failed to start: '
      + String(err && err.message ? err.message : err) + '</div>';
    return;
  }

  function describe(id) {
    var node = byId[String(id)];
    if (!node) { return; }
    var rows = ['<h4>' + escapeHtml(node.label || node.id) + '</h4>'];
    var labels = (node.labels || [node.group]).map(function (label) {
      return '<span class="nv-badge" style="background:' + (node.color && node.color.background
        ? node.color.background : "#7f9bb3") + ';color:#14161a">' + escapeHtml(label) + '</span>';
    });
    rows.push('<div class="nv-badges">' + labels.join("") + '</div>');
    rows.push('<table class="nv-kv"><tbody>');
    rows.push('<tr><td class="nv-key">id</td><td>' + escapeHtml(String(node.id)) + '</td></tr>');
    var props = node.properties || {};
    Object.keys(props).forEach(function (key) {
      rows.push('<tr><td class="nv-key">' + escapeHtml(key) + '</td><td>'
        + escapeHtml(String(props[key])) + '</td></tr>');
    });
    rows.push('</tbody></table>');
    inspector.innerHTML = rows.join("");
  }

  function escapeHtml(text) {
    var div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function neighbours(id) {
    var ids = network.getConnectedNodes(id);
    var links = network.getConnectedEdges(id);
    var types = {};
    links.forEach(function (edgeId) {
      var edge = edges.get(edgeId);
      if (!edge) { return; }
      var key = edge.label || "REL";
      types[key] = (types[key] || 0) + 1;
    });
    var parts = Object.keys(types).map(function (key) {
      return escapeHtml(key) + " x" + types[key];
    });
    return '<div class="nv-hint">degree ' + ids.length + (parts.length ? " — " + parts.join(", ") : "")
      + '</div>';
  }

  network.on("selectNode", function (params) {
    var id = params.nodes[0];
    describe(id);
    var extra = document.createElement("div");
    extra.innerHTML = neighbours(id);
    inspector.appendChild(extra);
  });
  network.on("deselectNode", function () {
    inspector.innerHTML = '<h4>Node inspector</h4><div class="nv-hint">Click a node to inspect '
      + 'its properties.</div>';
  });
  network.once("stabilized", function () {
    try { network.fit({ animation: { duration: 400, easingFunction: "easeInOutQuad" } }); } catch (e) {}
  });
  network.on("startStabilizing", function () {
    status.textContent = "Laying out the graph…";
  });
  network.on("stabilizationProgress", function (params) {
    status.textContent = "Laying out the graph… "
      + Math.round((params.iterations / params.total) * 100) + "%";
  });
  network.once("stabilizationIterationsDone", function () {
    status.textContent = "";
  });

  if (SEEDED && byId[String(SEEDED)]) {
    try {
      network.selectNodes([String(SEEDED)]);
      network.focus(String(SEEDED), { scale: 0.95, animation: { duration: 400 } });
      describe(String(SEEDED));
      var box = document.createElement("div");
      box.innerHTML = neighbours(String(SEEDED));
      inspector.appendChild(box);
      status.textContent = "Focused the node selected in the Explorer.";
    } catch (e) {
      status.textContent = "Could not focus the selected node.";
    }
  }
})();
</script>
</body>
</html>
"""


def _legend_html(
    graph: GraphData, edge_limit: int = 8, theme: theme_lib.Theme | None = None
) -> str:
    """Legend inside the iframe (the page must stand on its own)."""
    colors = _theme(theme)
    labels = list(graph.label_counts().items())[:12]
    types = list(graph.type_counts().items())[:edge_limit]
    items = [badge(label, count) for label, count in labels]
    if len(graph.label_counts()) > len(labels):
        items.append(
            f'<span class="nv-item">+{len(graph.label_counts()) - len(labels)} labels</span>'
        )
    for name, count in types:
        items.append(
            f'<span class="nv-item"><span class="nv-swatch" '
            f'style="border-color:{colors.edge_color}"></span>'
            f'{escape(name)} <span class="nv-count">{count}</span></span>'
        )
    return "".join(items)


def _stats_html(graph: GraphData, source: VisSource, extra: Sequence[str] = ()) -> str:
    lines = [
        f"nodes {graph.node_count} · relationships {graph.edge_count}",
        f"labels {len(graph.label_counts())} · types {len(graph.type_counts())}",
        f"vis-network: {escape(source.label)}",
    ]
    notes = list(graph.notes) + [str(note) for note in extra]
    lines += [f'<span style="color:#f2a65a">{escape(note)}</span>' for note in notes]
    return "<div>" + "<br>".join(lines) + "</div>"


def render_graph_html(
    nodes: Sequence[Mapping[str, Any]],
    edges: Sequence[Mapping[str, Any]],
    *,
    vis_source: VisSource | None = None,
    seeded_id: str | None = None,
    height: int = _CANVAS_HEIGHT,
    legend: str = "",
    stats: str = "",
    notes: Sequence[str] = (),
    graph: GraphData | None = None,
    theme: theme_lib.Theme | None = None,
) -> str:
    """The standalone page: datasets + options inlined, asset inlined or referenced."""
    colors = _theme(theme)
    source = vis_source or VisSource(kind="cdn", url=DEFAULT_VIS_JS_URL)
    nodes_js, edges_js = build_vis_datasets(nodes, edges, theme=colors)
    if source.kind == "local":
        asset = f"<script>\n{source.payload}\n</script>"
    else:
        asset = f'<script src="{escape(source.url)}" crossorigin="anonymous"></script>'
    height = max(_MIN_CANVAS_HEIGHT, min(int(height), _MAX_CANVAS_HEIGHT))
    model = graph if graph is not None else None
    legend_html = legend or (_legend_html(model, theme=colors) if model is not None else "")
    stats_html = stats or (_stats_html(model, source, notes) if model is not None else "")
    page = (
        _PAGE.replace("__ASSET__", asset)
        .replace("__CSS__", CSS)
        .replace("__LEGEND__", legend_html)
        .replace("__STATS__", stats_html)
        .replace("__NODES__", nodes_js)
        .replace("__EDGES__", edges_js)
        .replace("__OPTIONS__", graph_options(seeded_id=seeded_id, theme=colors))
        .replace("__SEEDED__", _json_js(str(seeded_id)) if seeded_id else "null")
        .replace("__NODE_COUNT__", str(len(nodes)))
        .replace("__BG__", colors.background)
        .replace("__FG__", colors.text_color(colors.background))
    )
    return page


def render_legend(
    graph: GraphData,
    *,
    max_labels: int = 12,
    max_types: int = 8,
    theme: theme_lib.Theme | None = None,
) -> str:
    """The legend the Graph tab shows under the canvas (also used inside the iframe)."""
    colors = _theme(theme)
    counts = graph.label_counts()
    types = graph.type_counts()
    parts = [_badge_row(label, count) for label, count in list(counts.items())[:max_labels]]
    if len(counts) > max_labels:
        parts.append(
            f'<span class="nv-item nv-hint">+{len(counts) - max_labels} more labels</span>'
        )
    for name, count in list(types.items())[:max_types]:
        parts.append(
            f'<span class="nv-item"><span class="nv-swatch" style="border-color:{colors.edge_color};'
            f'display:inline-block;width:1.1rem;border-top:2px solid"></span>'
            f'{escape(name)} <span class="nv-count">{count}</span></span>'
        )
    if len(types) > max_types:
        parts.append(f'<span class="nv-item nv-hint">+{len(types) - max_types} more types</span>')
    return f'<div class="nv-legend">{"".join(parts)}</div>'


def _badge_row(label: str, count: int) -> str:
    return badge(label, count, title=f"{count} node(s) labelled {label}")


def render_property_table(node: Node) -> str:
    """Property table for one node (the Graph tab's inspector panel)."""
    rows = [f'<tr><td class="nv-key">id</td><td>{escape(node.id)}</td></tr>']
    rows.append(
        f'<tr><td class="nv-key">labels</td><td>{escape(" · ".join(node.labels))}</td></tr>'
    )
    for key, value in node.properties.items():
        rows.append(
            f'<tr><td class="nv-key">{escape(key)}</td><td>{escape(coerce_property(value))}</td></tr>'
        )
    return f'<table class="nv-kv"><tbody>{"".join(rows)}</tbody></table>'


def build_canvas(
    graph: GraphData,
    *,
    vis_source: VisSource | None = None,
    selected_id: str | None = None,
    node_cap: int | None = DEFAULT_CANVAS_NODE_CAP,
    height: int = _CANVAS_HEIGHT,
    extra_notes: Sequence[str] = (),
    theme: theme_lib.Theme | None = None,
) -> CanvasSpec:
    """Turn a :class:`GraphData` into an iframe-ready page plus its caption.

    ``node_cap`` is the **canvas** cap (browser-side): queries are already capped, this
    protects a hand-built result (a pasted JSON import, a huge subgraph) from freezing
    the tab.  Excess nodes are dropped (with a caption note), and edges whose endpoints
    survive are kept.
    """
    source = vis_source or VisSource(kind="cdn", url=DEFAULT_VIS_JS_URL)
    cap = int(node_cap) if node_cap else 0
    notes: list[str] = [str(note) for note in extra_notes]
    shown = graph
    if cap and graph.node_count > cap:
        kept = graph.nodes[:cap]
        kept_ids = {node.id for node in kept}
        shown = GraphData(
            nodes=kept,
            edges=[edge for edge in graph.edges if edge.start in kept_ids and edge.end in kept_ids],
        )
        shown.truncated = True
        notes.append(
            f"Canvas cap {cap}: showing {cap} of {graph.node_count} nodes "
            f"(raise NEO4J_CANVAS_NODE_CAP or narrow the query)."
        )

    nodes = shown.to_nodes_json()
    edges = shown.to_edges_json()
    colors = _theme(theme)
    legend = render_legend(shown, theme=colors)
    stats = _stats_html(shown, source, notes)
    html = render_graph_html(
        nodes,
        edges,
        vis_source=source,
        seeded_id=selected_id if shown.get_node(selected_id or "") is not None else None,
        height=height,
        legend=legend,
        stats=stats,
        notes=notes,
        graph=shown,
        theme=colors,
    )
    truncated = bool(shown.truncated) or bool(notes)
    caption_bits = [
        f"{shown.node_count} nodes",
        f"{shown.edge_count} relationships",
        f"vis-network from the {source.kind}",
    ]
    caption_bits += notes
    if graph.notes:
        caption_bits += list(graph.notes)
    return CanvasSpec(
        html=html,
        height=max(_MIN_CANVAS_HEIGHT, min(int(height), _MAX_CANVAS_HEIGHT)),
        caption=" · ".join(str(bit) for bit in caption_bits),
        node_count=shown.node_count,
        edge_count=shown.edge_count,
        truncated=truncated,
        source_kind=source.kind,
        notes=tuple(str(note) for note in caption_bits[3:]),
    )

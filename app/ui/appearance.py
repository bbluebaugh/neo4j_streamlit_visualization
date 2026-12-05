"""The sidebar colour panel: what the graph and the charts look like, and where that is kept.

Colours live in one place - :mod:`app.core.theme` - and everything that draws reads the
*active* theme: the canvas, its legend, the badges, and the Altair charts.  This panel is
the only editor.  It writes through :mod:`app.core.prefs`, which persists to a JSON file
(``theme.json`` next to the app by default, ``NEO4J_THEME_PATH`` anywhere else), so the
palette survives a restart and travels with a mounted volume in Docker or Kubernetes.

The panel is deliberately small.  It edits the labels the schema (or the current canvas)
actually has, capped so the sidebar stays usable, and offers Save / Revert / Reset against
the file - the file itself stays the source of truth, and hand-editing it is supported.
Nothing but colours goes in it: no credentials, no queries.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from app import state as state_module
from app.core import prefs
from app.core import theme as theme_lib
from app.ui import widgets

__all__ = ["render"]

#: Labels the panel offers a swatch for; the rest keep the palette, and stay editable in the file.
MAX_LABEL_SWATCHES = 12
PALETTE_SLOTS = 5


def _safe_key(name: str) -> str:
    """A widget-key fragment from a Neo4j label (which may contain punctuation)."""
    return "".join(char if char.isalnum() else "_" for char in name)[:64]


def _colour(
    panel: Any, store: Any, label: str, value: str, pref: str, *, help_text: str = ""
) -> str:
    """One colour picker, seeded from the theme and validated before Streamlit sees it."""
    seed = theme_lib.normalize_hex(value) or theme_lib.PALETTE[0]
    picked = panel.color_picker(
        label, value=seed, key=store.key(f"ap_{pref}"), help=help_text or None
    )
    return theme_lib.normalize_hex(str(picked)) or seed


def _status(panel: Any, store: Any) -> None:
    """Show the one-shot result of the last save/revert/reset, then forget it."""
    status = store.pop_theme_status()
    if not status:
        return
    text = str(status.get("text") or "")
    if not text:
        return
    if str(status.get("kind")) == "error":
        panel.error(text)
    else:
        panel.success(text)


def _file_panel(store: Any, panel: Any) -> None:
    """Sidebar captions (and a download) describing where the colours live."""
    info = store.theme_file
    path = str(info.get("path") or "")
    panel.caption(f"Theme file: `{path}`")
    panel.caption(str(info.get("status") or ""))
    for issue in info.get("issues") or []:
        panel.caption(str(issue))
    if not info.get("writable", True):
        panel.warning(
            "This theme file is not writable, so colours reset on restart. Point "
            "``NEO4J_THEME_PATH`` at a writable path (a mounted volume in a container)."
        )


def _label_choices(store: Any) -> tuple[list[tuple[str, str]], int]:
    """``[(label, caption)]`` for the swatches, and how many labels exist in total."""
    counts: dict[str, int] = {}
    schema = store.schema
    for item in getattr(schema, "labels", None) or []:
        name = str(getattr(item, "name", "") or "")
        if name:
            counts[name] = int(getattr(item, "count", 0) or 0)
    graph = store.graph
    if graph is not None and not graph.is_empty:
        for label, count in (graph.label_counts() or {}).items():
            name = str(label)
            counts[name] = max(counts.get(name, 0), int(count))
    ordered = sorted(counts, key=lambda name: (-counts[name], name))
    shown = [(name, f"{name} ({counts[name]:,})") for name in ordered[:MAX_LABEL_SWATCHES]]
    return shown, len(ordered)


def _save(store: Any, theme: Any) -> None:
    """Write the theme, then refresh the file snapshot so the panel tells the truth."""
    target = store.settings.theme_file
    try:
        written = prefs.save_theme_file(target, theme)
    except prefs.ThemeStoreError as exc:
        hint = f" {exc.hint}" if exc.hint else ""
        store.set_theme_status(f"{exc}{hint}", kind="error")
        return
    record = dataclasses.replace(prefs.load_theme_file(written), theme=theme)
    theme_lib.set_active_theme(theme)
    store.set_theme(theme, record=record, unsaved=False)
    labels = len(theme.node_colors)
    detail = f"{labels} label colour(s)" if labels else "graph and chart colours"
    store.set_theme_status(f"Saved {detail} to {written}")


def _revert(store: Any) -> None:
    """Throw away unsaved edits and reload the file (or the ``NEO4J_THEME`` preset)."""
    store.set_theme_dirty(False)
    record = state_module.load_theme(store)
    where = record.path if record.exists else "defaults"
    store.set_theme_status(f"Reloaded colours from {where}")


def _reset(store: Any) -> None:
    """Delete the saved file: the app goes back to the built-in palette."""
    target = store.settings.theme_file
    try:
        removed = prefs.delete_theme_file(target)
    except OSError as exc:
        store.set_theme_status(f"Could not remove {target}: {exc}", kind="error")
        return
    store.set_theme_dirty(False)
    state_module.load_theme(store)
    if removed:
        store.set_theme_status(f"Removed {target}; the built-in palette is in use")
    else:
        store.set_theme_status(f"No saved file at {target}; the built-in palette is in use")


def _editor(panel: Any, store: Any) -> None:
    """The swatches: presets, node labels, graph chrome, chart palette, heat ramp."""
    theme = store.theme

    presets = list(theme_lib.preset_names())
    index = presets.index(theme.preset) if theme.preset in presets else 0
    chosen = panel.selectbox(
        "Preset",
        presets,
        index=index,
        key=store.key("ap_preset"),
        help="A starting palette. Your per-label colours are kept when you switch.",
    )
    if chosen != theme.preset:
        preset = theme_lib.preset_theme(chosen)
        store.set_theme(
            preset.replace(name=theme.name, node_colors=theme.node_colors), unsaved=True
        )
        panel.caption(f"{chosen} applied - press Save to keep it.")
        return

    shown, total = _label_choices(store)
    overrides = dict(theme.node_colors)
    if shown:
        panel.caption("Node colours:")
        for name, caption in shown:
            picked = _colour(
                panel,
                store,
                caption,
                theme.color_for(name),
                f"label_{_safe_key(name)}",
                help_text="Nodes with this label draw in this colour, everywhere.",
            )
            if overrides.get(name) != picked:
                overrides[name] = picked
        if total > len(shown):
            panel.caption(
                f"{total - len(shown)} more label(s) follow the palette; name them in the file."
            )
    else:
        panel.caption(
            "No labels yet - refresh the schema on the Schema tab, or load a graph, "
            "and label swatches appear here."
        )

    columns = panel.columns(2)
    edge = _colour(columns[0], store, "Relationships", theme.edge_color, "edge")
    edge_hover = _colour(
        columns[1], store, "Relationship hover", theme.edge_highlight, "edge_hover"
    )
    ring = _colour(columns[0], store, "Selection ring", theme.highlight_color, "ring")
    selected = _colour(columns[1], store, "Selected node", theme.selected_color, "selected")
    background = _colour(columns[0], store, "Canvas", theme.background, "background")

    panel.caption("Chart palette:")
    palette = list(theme.series_palette)
    picked_palette: list[str] = []
    slots = panel.columns(min(PALETTE_SLOTS, 3))
    for position in range(PALETTE_SLOTS):
        column = slots[position % len(slots)]
        default = (
            palette[position]
            if position < len(palette)
            else theme_lib.PALETTE[position % len(theme_lib.PALETTE)]
        )
        picked_palette.append(
            _colour(column, store, f"Series {position + 1}", default, f"series_{position}")
        )
    for tail in palette[len(picked_palette) :]:
        picked_palette.append(str(tail))

    heat_low = _colour(panel, store, "Heat map low", theme.heat_colors[0], "heat_low")
    heat_high = _colour(panel, store, "Heat map high", theme.heat_colors[1], "heat_high")

    candidate = theme.replace(
        node_colors=overrides,
        edge_color=edge,
        edge_highlight=edge_hover,
        highlight_color=ring,
        selected_color=selected,
        background=background,
        series_palette=tuple(picked_palette),
        heat_colors=(heat_low, heat_high),
    )
    if candidate != theme:
        theme_lib.set_active_theme(candidate)
        store.set_theme(candidate, unsaved=True)


def render(st: Any, store: Any) -> None:
    """Render the colour panel in the sidebar, below the connection controls."""
    sidebar = st.sidebar
    _status(sidebar, store)
    with sidebar.expander("Colours", expanded=False):
        _editor(sidebar, store)
        name = sidebar.text_input(
            "Theme name",
            value=store.theme.name,
            key=store.key("ap_name"),
            max_chars=theme_lib.MAX_THEME_NAME,
            help="Saved in the file, and shown in the caption on the Charts tab.",
        )
        columns = sidebar.columns(3)
        save = columns[0].button(
            "Save",
            key=store.key("ap_save"),
            use_container_width=True,
            help="Write to the theme file.",
        )
        revert = columns[1].button(
            "Revert",
            key=store.key("ap_revert"),
            use_container_width=True,
            help="Reload the saved file and drop unsaved edits.",
        )
        reset = columns[2].button(
            "Reset",
            key=store.key("ap_reset"),
            use_container_width=True,
            help="Delete the file and go back to the built-in palette.",
        )
        _file_panel(store, sidebar)
        widgets.download_button(
            sidebar,
            "theme.json",
            prefs.theme_file_text(store.theme.replace(name=name.strip() or store.theme.name)),
            "theme.json",
            "application/json",
        )
        if save:
            _save(store, store.theme.replace(name=name.strip() or store.theme.name))
            st.rerun()
            return
        if revert:
            _revert(store)
            st.rerun()
            return
        if reset:
            _reset(store)
            st.rerun()
            return

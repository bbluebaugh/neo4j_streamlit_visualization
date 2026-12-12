"""Theming: label→colour mapping, HTML badges, chart colours, and the inline CSS.

Colours must be **stable** across reruns and processes - a hash, not ``hash()``
(which is salted per interpreter run) - so the same label is the same colour in the
legend, the canvas, the schema tab and a colleague's browser.

On top of that stability sits a **user theme**: a :class:`Theme` naming a palette,
per-label overrides, edge/highlight colours and a heat ramp.  The active theme lives
in this module (:func:`set_active_theme`), which every renderer reads, so one write
from the sidebar recolours the canvas, the badges, the legend and the charts at once
without threading a palette through eight call sites.  :func:`color_for_label` with
no theme set is byte-for-byte the original behaviour, so the default look is the
built-in ``default`` preset.

Themes are plain data: :func:`theme_from_json` / :meth:`Theme.to_json` round-trip
them, and :mod:`app.core.prefs` owns the file that stores them.  Nothing in here
imports Streamlit, Neo4j, or Altair.
"""

from __future__ import annotations

import dataclasses
import hashlib
import html
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = [
    "CSS",
    "DEFAULT_HEAT",
    "DIM_OPACITY",
    "EDGE_COLOR",
    "EDGE_HIGHLIGHT",
    "HEX_PATTERN",
    "HIGHLIGHT_COLOR",
    "PALETTE",
    "PRESET_NAMES",
    "SELECTED_COLOR",
    "THEME_VERSION",
    "Theme",
    "ThemeIssue",
    "active_theme",
    "badge",
    "badge_for",
    "color_for_label",
    "css",
    "escape",
    "heat_colors",
    "label_color_map",
    "normalize_hex",
    "preset_names",
    "preset_theme",
    "presets",
    "series_palette",
    "set_active_theme",
    "theme_from_json",
    "truncate",
]

from app.core.graph import MAX_PROPERTY_CHARS

#: Ten hues that stay distinguishable on the dark theme of .streamlit/config.toml.
PALETTE: tuple[str, ...] = (
    "#00b2a9",  # teal (matches the Streamlit primaryColor)
    "#4f8bf7",  # blue
    "#f2a65a",  # amber
    "#e06c75",  # red
    "#9c86dd",  # violet
    "#5ec48a",  # green
    "#d96bab",  # magenta
    "#7f9bb3",  # slate
    "#e8c46b",  # sand
    "#64b5c4",  # cyan
)

EDGE_COLOR = "#5a6472"
EDGE_HIGHLIGHT = "#00b2a9"
HIGHLIGHT_COLOR = "#ffd166"
SELECTED_COLOR = "#f7f7f7"
DIM_OPACITY = 0.15
DEFAULT_HEAT = ("#14161a", "#00b2a9")
BACKGROUND = "#14161a"

#: Bumped only when the stored JSON layout changes; readers accept older versions.
THEME_VERSION = 1

MAX_THEME_COLORS = 24
MAX_LABEL_OVERRIDES = 200
MAX_LABEL_NAME = 64
MAX_THEME_NAME = 64

#: What counts as a colour once :func:`normalize_hex` has normalised it.  Anything that
#: fails this never reaches CSS, the canvas, or a chart scale.
HEX_PATTERN = re.compile(r"^#[0-9a-f]{6}$")

# ---------------------------------------------------------------------------------------
# colour plumbing
# ---------------------------------------------------------------------------------------


def normalize_hex(value: Any) -> str | None:
    """``#rrggbb`` for a hex colour, else ``None``.

    Accepts ``#abc`` (expanded), a missing ``#``, and any case.  Rejecting junk here is
    what lets a hand-edited ``theme.json`` degrade to the default colour instead of
    injecting a broken value into CSS, a canvas, or a chart scale.
    """
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return None
    if not text.startswith("#"):
        text = f"#{text}"
    digits = text[1:]
    if len(digits) == 3:
        digits = "".join(char * 2 for char in digits)
    if not HEX_PATTERN.match(f"#{digits}"):
        return None
    return f"#{digits}"


def _text_color_for(background: str) -> str:
    """Pick black/white badge text from the background luminance."""
    digits = background.lstrip("#")
    if len(digits) != 6:  # pragma: no cover - palette is always 6 hex digits
        return "#14161a"
    red, green, blue = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
    luminance = (0.299 * red + 0.587 * green + 0.114 * blue) / 255.0
    return "#14161a" if luminance > 0.55 else "#f4f6fa"


# ---------------------------------------------------------------------------------------
# the Theme value
# ---------------------------------------------------------------------------------------

#: ``(message, field)`` pair describing one repaired or discarded value from a file.
ThemeIssue = tuple[str, str]


@dataclasses.dataclass(frozen=True)
class Theme:
    """Every colour a user can change, in one immutable value.

    ``node_colors`` is the override layer (label → colour); anything absent falls back
    to the hash of the label into ``series_palette``, which is what keeps a graph
    stable when a new label appears.
    """

    name: str = "default"
    preset: str = "default"
    node_colors: Mapping[str, str] = dataclasses.field(default_factory=dict)
    series_palette: tuple[str, ...] = PALETTE
    edge_color: str = EDGE_COLOR
    edge_highlight: str = EDGE_HIGHLIGHT
    highlight_color: str = HIGHLIGHT_COLOR
    selected_color: str = SELECTED_COLOR
    heat_colors: tuple[str, str] = DEFAULT_HEAT
    background: str = BACKGROUND

    # -- lookups ----------------------------------------------------------------------

    def palette(self) -> tuple[str, ...]:
        """The series palette, never empty (falls back to the built-in one)."""
        colors = tuple(color for color in self.series_palette if normalize_hex(color))
        return colors or PALETTE

    def color_for(self, label: str) -> str:
        """Stable colour for one label: an override wins, else the palette hash."""
        override = normalize_hex(self.node_colors.get(str(label or ""), ""))
        if override:
            return override
        digest = hashlib.sha1(str(label or "").encode("utf-8")).digest()  # stable, not security
        palette = self.palette()
        return palette[digest[0] % len(palette)]

    def color_map(self, labels: Iterable[str]) -> dict[str, str]:
        """``{label: colour}`` for a legend, a canvas group table, or a chart scale."""
        return {str(label): self.color_for(label) for label in sorted(set(labels))}

    def series_colors(self, count: int = 0) -> tuple[str, ...]:
        """``count`` palette colours, cycled; all of them when ``count`` is 0."""
        palette = self.palette()
        if count <= 0:
            return palette
        return tuple(palette[index % len(palette)] for index in range(int(count)))

    def heat_range(self) -> tuple[str, str]:
        """``(low, high)`` endpoints of the heat-map ramp."""
        low = normalize_hex(self.heat_colors[0] if self.heat_colors else "") or DEFAULT_HEAT[0]
        high = (
            normalize_hex(self.heat_colors[1] if len(self.heat_colors) > 1 else "")
            or DEFAULT_HEAT[1]
        )
        return low, high

    def text_color(self, background: str) -> str:
        """Readable text colour on ``background``."""
        return _text_color_for(normalize_hex(background) or BACKGROUND)

    # -- serialisation ----------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """JSON-safe dict (the stored layout; see :func:`theme_from_json`)."""
        return {
            "version": THEME_VERSION,
            "name": str(self.name),
            "preset": str(self.preset),
            "node_colors": {str(k): str(v) for k, v in sorted(self.node_colors.items())},
            "series_palette": list(self.palette()),
            "edge_color": self.edge_color,
            "edge_highlight": self.edge_highlight,
            "highlight_color": self.highlight_color,
            "selected_color": self.selected_color,
            "heat_colors": [str(color) for color in self.heat_range()],
            "background": self.background,
        }

    def replace(self, **changes: Any) -> Theme:
        """A copy with fields replaced (colours normalised, junk ignored)."""
        cleaned: dict[str, Any] = {}
        for field, value in changes.items():
            if value is None:
                continue
            if field == "node_colors":
                cleaned[field] = _clean_node_colors(value, [])
            elif field == "series_palette":
                cleaned[field] = _clean_palette(value, [])
            elif field == "heat_colors":
                cleaned[field] = _clean_heat(value, [])
            elif field in _COLOR_FIELDS:
                colour = normalize_hex(value)
                if colour:
                    cleaned[field] = colour
            else:
                cleaned[field] = value
        return dataclasses.replace(self, **cleaned)

    def overrides(self) -> dict[str, Any]:
        """Only the fields that differ from the built-in default theme (the diff to save)."""
        base = DEFAULT_THEME
        diff: dict[str, Any] = {}
        if dict(self.node_colors):
            diff["node_colors"] = dict(self.node_colors)
        if self.series_palette != base.series_palette:
            diff["series_palette"] = list(self.series_palette)
        for field in _COLOR_FIELDS:
            if getattr(self, field) != getattr(base, field):
                diff[field] = getattr(self, field)
        if self.heat_colors != base.heat_colors:
            diff["heat_colors"] = list(self.heat_range())
        if self.name != base.name:
            diff["name"] = self.name
        if self.preset != base.preset:
            diff["preset"] = self.preset
        return diff

    def summary(self) -> str:
        """One line for the sidebar: name, preset, and how many overrides are set."""
        count = len(self.node_colors)
        parts = [str(self.name)]
        if self.preset and self.preset != self.name:
            parts.append(f"from {self.preset}")
        parts.append(
            f"{count} label colour{'s' if count != 1 else ''}" if count else "no overrides"
        )
        return " · ".join(parts)


_COLOR_FIELDS = (
    "edge_color",
    "edge_highlight",
    "highlight_color",
    "selected_color",
    "background",
)


def _clean_node_colors(value: Any, issues: list[ThemeIssue]) -> dict[str, str]:
    """Label→colour mapping, sanitised: no junk colours, no absurd keys, capped."""
    if not isinstance(value, Mapping):
        issues.append(("node_colors is not a mapping; label colours ignored", "node_colors"))
        return {}
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in list(value.items())[: MAX_LABEL_OVERRIDES * 2]:
        key = str(raw_key).strip()
        if not key or len(key) > MAX_LABEL_NAME:
            issues.append((f"skipped label colour for {key[:24]!r}: name too long", "node_colors"))
            continue
        colour = normalize_hex(raw_value)
        if not colour:
            issues.append((f"skipped {key!r}: {raw_value!r} is not a hex colour", "node_colors"))
            continue
        if len(cleaned) >= MAX_LABEL_OVERRIDES:
            issues.append(
                (f"too many label colours; kept the first {MAX_LABEL_OVERRIDES}", "node_colors")
            )
            break
        cleaned[key] = colour
    return cleaned


def _clean_palette(value: Any, issues: list[ThemeIssue]) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        issues.append(("series_palette is not a list; using the default palette", "series_palette"))
        return PALETTE
    colors = tuple(normalize_hex(color) or "" for color in value)
    kept = tuple(color for color in colors if color)
    if len(kept) != len(colors):
        issues.append(
            (f"{len(colors) - len(kept)} palette entries were not hex colours", "series_palette")
        )
    kept = kept[:MAX_THEME_COLORS]
    return kept or PALETTE


def _clean_heat(value: Any, issues: list[ThemeIssue]) -> tuple[str, str]:
    if isinstance(value, str) or not isinstance(value, Sequence) or len(value) < 2:
        issues.append(("heat_colors needs two colours; using the default ramp", "heat_colors"))
        return DEFAULT_HEAT
    low = normalize_hex(value[0])
    high = normalize_hex(value[1])
    if not low or not high:
        issues.append(("heat_colors were not hex colours; using the default ramp", "heat_colors"))
        return DEFAULT_HEAT
    return (low, high)


def theme_from_json(
    data: Any, *, preset_lookup: Mapping[str, Theme] | None = None
) -> tuple[Theme, list[ThemeIssue]]:
    """``(theme, issues)`` from decoded JSON.

    Never raises and never trusts the file: an unknown field is dropped, a broken
    colour is reported and replaced by the preset's, and a file from a future
    ``version`` degrades to the built-in defaults with one issue to show the user.
    """
    issues: list[ThemeIssue] = []
    if data is None:
        return DEFAULT_THEME, issues
    if not isinstance(data, Mapping):
        issues.append(("theme file is not an object; using defaults", "root"))
        return DEFAULT_THEME, issues

    version = data.get("version", THEME_VERSION)
    try:
        version_number = int(version)
    except (TypeError, ValueError):
        version_number = THEME_VERSION
        issues.append(("theme version was not a number; assuming this one", "version"))
    if version_number > THEME_VERSION:
        issues.append(
            (
                f"theme file version {version_number} is newer than {THEME_VERSION}; using defaults",
                "version",
            ),
        )
        return DEFAULT_THEME, issues

    table = preset_lookup if preset_lookup is not None else PRESETS
    preset_name = str(data.get("preset") or "").strip()
    base = table.get(preset_name) if preset_name else DEFAULT_THEME
    if preset_name and base is None:
        issues.append((f"unknown preset {preset_name!r}; using the default colours", "preset"))
        base = DEFAULT_THEME
    if not preset_name:
        preset_name = base.name

    node_colors = _clean_node_colors(data.get("node_colors", base.node_colors), issues)
    palette = _clean_palette(data.get("series_palette", base.series_palette), issues)
    heat = _clean_heat(data.get("heat_colors", base.heat_colors), issues)

    changes: dict[str, Any] = {
        "name": str(data.get("name") or base.name)[:MAX_THEME_NAME],
        "preset": preset_name,
        "node_colors": node_colors,
        "series_palette": palette,
        "heat_colors": heat,
    }
    for field in _COLOR_FIELDS:
        if field not in data:
            continue
        colour = normalize_hex(data[field])
        if colour:
            changes[field] = colour
        else:
            issues.append((f"{field} was not a hex colour; kept the preset's", field))
    return dataclasses.replace(base, **changes), issues


# ---------------------------------------------------------------------------------------
# presets
# ---------------------------------------------------------------------------------------


def _build_presets() -> dict[str, Theme]:
    default = Theme()
    colorblind = Theme(
        name="colorblind",
        preset="colorblind",
        series_palette=(
            "#0072b2",
            "#009e73",
            "#f0e442",
            "#56b4e9",
            "#d55e00",
            "#cc79a7",
            "#999999",
            "#e69f00",
        ),
        edge_color="#6f7681",
        edge_highlight="#56b4e9",
        highlight_color="#f0e442",
        heat_colors=("#14161a", "#009e73"),
    )
    warm = Theme(
        name="warm",
        preset="warm",
        series_palette=(
            "#e8613c",
            "#f2a65a",
            "#e8c46b",
            "#d96bab",
            "#e06c75",
            "#c9704f",
            "#b5838d",
            "#9c86dd",
            "#64b5c4",
            "#5ec48a",
        ),
        edge_color="#6b5a52",
        edge_highlight="#f2a65a",
        highlight_color="#ffd166",
        heat_colors=("#1a1414", "#e8613c"),
    )
    cool = Theme(
        name="cool",
        preset="cool",
        series_palette=(
            "#4f8bf7",
            "#00b2a9",
            "#64b5c4",
            "#9c86dd",
            "#5b8def",
            "#7f9bb3",
            "#5ec48a",
            "#0072b2",
            "#6d9eeb",
            "#a2b8dd",
        ),
        edge_color="#4a5568",
        edge_highlight="#4f8bf7",
        highlight_color="#9ad0ff",
        heat_colors=("#101418", "#4f8bf7"),
    )
    mono = Theme(
        name="mono",
        preset="mono",
        series_palette=(
            "#e8eaf0",
            "#c7ccd6",
            "#9aa3b2",
            "#7f9bb3",
            "#64748b",
            "#4b5563",
            "#94a3b8",
            "#cbd5e1",
            "#d1d5db",
            "#a3aebd",
        ),
        edge_color="#3f4650",
        edge_highlight="#e8eaf0",
        highlight_color="#f7f7f7",
        heat_colors=("#14161a", "#e8eaf0"),
    )
    return {theme.name: theme for theme in (default, colorblind, warm, cool, mono)}


#: Built-in themes, keyed by name; the sidebar offers these as starting points.
PRESETS: Mapping[str, Theme] = _build_presets()

#: The built-in default theme (``theme.json`` absent ⇒ exactly this).
DEFAULT_THEME: Theme = PRESETS["default"]

PRESET_NAMES: tuple[str, ...] = tuple(PRESETS)

_ACTIVE: Theme = DEFAULT_THEME


def presets() -> dict[str, Theme]:
    """The built-in presets, as a plain dict (copies are not needed: Themes are frozen)."""
    return dict(PRESETS)


def preset_names() -> tuple[str, ...]:
    """Preset names in display order."""
    return PRESET_NAMES


def preset_theme(name: str) -> Theme:
    """The named preset, or the default theme when the name is unknown."""
    return PRESETS.get(str(name or "").strip(), DEFAULT_THEME)


def set_active_theme(theme: Theme | Mapping[str, Any] | None) -> Theme:
    """Install the theme every renderer reads; ``None`` restores the built-in default.

    Called once per Streamlit run from :func:`app.state.init_state`, and by tests.
    A mapping (the shape ``st.session_state`` holds) is accepted so the UI never has
    to rebuild the dataclass itself.
    """
    global _ACTIVE
    if theme is None:
        _ACTIVE = DEFAULT_THEME
    elif isinstance(theme, Theme):
        _ACTIVE = theme
    else:
        resolved, _issues = theme_from_json(theme)
        _ACTIVE = resolved
    return _ACTIVE


def active_theme() -> Theme:
    """The theme in force for this process (the built-in default before anything sets one)."""
    return _ACTIVE


# ---------------------------------------------------------------------------------------
# CSS
# ---------------------------------------------------------------------------------------

#: CSS embedded in the main app (st.markdown with unsafe_allow_html) and inside the
#: canvas iframe. Class names are namespaced so they cannot clash with Streamlit's own.
_CSS = """
.nv-metrics { display: flex; flex-wrap: wrap; gap: .5rem; margin: .25rem 0 .75rem; }
.nv-metric { flex: 1 1 8rem; min-width: 7rem; border: 1px solid #2a2f38;
             border-radius: .5rem; padding: .5rem .65rem; background: #1a1d22; }
.nv-metric .nv-value { font-size: 1.35rem; font-weight: 600; color: #e8eaf0;
                       line-height: 1.2; }
.nv-metric .nv-name { font-size: .7rem; text-transform: uppercase;
                      letter-spacing: .05em; color: #9aa3b2; }
.nv-badges { display: flex; flex-wrap: wrap; gap: .3rem; margin: .25rem 0; }
.nv-badge { display: inline-flex; align-items: center; gap: .3rem; font-size: .72rem;
            padding: .1rem .45rem; border-radius: .7rem; color: #14161a;
            background: #7f9bb3; white-space: nowrap; }
.nv-badge .nv-count { opacity: .75; font-variant-numeric: tabular-nums; }
.nv-dot { display: inline-block; width: .55rem; height: .55rem; border-radius: 50%; }
.nv-legend { display: flex; flex-wrap: wrap; gap: .35rem .8rem; font-size: .75rem;
             color: #c7ccd6; margin: .35rem 0 .5rem; }
.nv-legend .nv-item { display: inline-flex; align-items: center; gap: .3rem; }
.nv-hint { color: #9aa3b2; font-size: .78rem; }
.nv-empty { border: 1px dashed #3a4150; border-radius: .5rem; padding: .9rem 1rem;
            color: #c7ccd6; background: #181b20; }
.nv-empty .nv-title { font-weight: 600; color: #e8eaf0; margin-bottom: .3rem; }
.nv-empty-title { font-weight: 600; color: #e8eaf0; margin-bottom: .3rem; }
.nv-empty-hint { color: #9aa3b2; font-size: .8rem; }
.nv-section { font-size: .8rem; font-weight: 600; text-transform: uppercase;
              letter-spacing: .06em; color: #9aa3b2; margin: .7rem 0 .25rem; }
.nv-warn { border-left: 3px solid #f2a65a; background: #1d2026; padding: .5rem .7rem;
           border-radius: .25rem; color: #e8eaf0; font-size: .82rem; margin: .4rem 0; }
.nv-kv { width: 100%; border-collapse: collapse; font-size: .8rem; }
.nv-kv td { border-bottom: 1px solid #262b33; padding: .22rem .4rem;
            vertical-align: top; word-break: break-word; }
.nv-kv td.nv-key { color: #9aa3b2; width: 38%; }
.nv-canvas { background: #14161a; }
.nv-swatches { display: flex; flex-wrap: wrap; gap: .3rem; margin: .3rem 0; }
.nv-swatch { display: inline-block; width: 1.4rem; height: 1rem; border-radius: .2rem;
             border: 1px solid #2a2f38; }
.nv-theme-path { font-size: .72rem; color: #9aa3b2; word-break: break-all; }
"""

CSS = _CSS


# ---------------------------------------------------------------------------------------
# the shared colour entry points
# ---------------------------------------------------------------------------------------


def color_for_label(label: str) -> str:
    """Stable palette colour for a label (same label ⇒ same colour everywhere)."""
    return active_theme().color_for(label)


def label_color_map(labels: Iterable[str]) -> dict[str, str]:
    """``{label: colour}`` for a legend or a vis-network group table."""
    return active_theme().color_map(labels)


def series_palette(count: int = 0) -> tuple[str, ...]:
    """Chart series colours in the active theme (all of them when ``count`` is 0)."""
    return active_theme().series_colors(count)


def heat_colors() -> tuple[str, str]:
    """The active theme's heat ramp endpoints, ``(low, high)``."""
    return active_theme().heat_range()


def badge(label: str, count: int | None = None, *, title: str = "") -> str:
    """One pill: coloured dot + label (+ optional count). Text is escaped."""
    colour = color_for_label(label)
    text = html.escape(str(label), quote=True)
    count_html = f' <span class="nv-count">{int(count)}</span>' if count is not None else ""
    title_attr = f' title="{html.escape(title, quote=True)}"' if title else ""
    return (
        f'<span class="nv-badge" style="background:{colour};'
        f'color:{_text_color_for(colour)}"{title_attr}>'
        f'<span class="nv-dot" style="background:{colour};border:1px solid #14161a"></span>'
        f"{text}{count_html}</span>"
    )


def badge_for(labels: Iterable[str], counts: dict[str, int] | None = None) -> str:
    """A row of pills for a node's labels (primary label first)."""
    items = list(labels)
    if not items:
        return '<span class="nv-badge" style="background:#7f9bb3">(unlabelled)</span>'
    return (
        '<div class="nv-badges">'
        + "".join(badge(label, (counts or {}).get(label)) for label in items)
        + "</div>"
    )


def escape(text: Any, quote: bool = True) -> str:
    """HTML-escape any value for safe embedding in generated markup."""
    return html.escape(str(text), quote=quote)


def truncate(text: Any, limit: int = MAX_PROPERTY_CHARS) -> str:
    """Middle-truncate long values: the head and tail carry the meaning."""
    value = text if isinstance(text, str) else str(text)
    if limit <= 0 or len(value) <= limit:
        return value
    head = (limit + 1) // 2
    tail = limit - head
    return f"{value[:head]} … {value[-tail:] if tail > 0 else ''}".rstrip()


def css() -> str:
    """The stylesheet, embedded by the UI and by the canvas HTML."""
    return _CSS

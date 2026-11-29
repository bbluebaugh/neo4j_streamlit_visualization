"""Theming: label→colour mapping, HTML badges and the inline CSS the app embeds.

Colours must be **stable** across reruns and processes - a hash, not ``hash()``
(which is salted per interpreter run) - so the same label is the same colour in the
legend, the canvas, the schema tab and a colleague's browser.
"""

from __future__ import annotations

import hashlib
import html
from collections.abc import Iterable
from typing import Any

__all__ = [
    "CSS",
    "DIM_OPACITY",
    "EDGE_COLOR",
    "EDGE_HIGHLIGHT",
    "HIGHLIGHT_COLOR",
    "PALETTE",
    "SELECTED_COLOR",
    "badge",
    "badge_for",
    "color_for_label",
    "css",
    "escape",
    "label_color_map",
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
"""

CSS = _CSS


def color_for_label(label: str) -> str:
    """Stable palette colour for a label (same label ⇒ same colour everywhere)."""
    digest = hashlib.sha1((label or "").encode("utf-8")).digest()  # stable, not security
    return PALETTE[digest[0] % len(PALETTE)]


def label_color_map(labels: Iterable[str]) -> dict[str, str]:
    """``{label: colour}`` for a legend or a vis-network group table."""
    return {label: color_for_label(label) for label in sorted(set(labels))}


def _text_color_for(background: str) -> str:
    """Pick black/white badge text from the background luminance."""
    digits = background.lstrip("#")
    if len(digits) != 6:  # pragma: no cover - palette is always 6 hex digits
        return "#14161a"
    red, green, blue = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
    luminance = (0.299 * red + 0.587 * green + 0.114 * blue) / 255.0
    return "#14161a" if luminance > 0.55 else "#f4f6fa"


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

"""Streamlit-facing widgets: the only place the app calls ``st.*`` on shared layouts.

Every function takes the ``streamlit`` module as its first argument.  The app imports it
once as ``st`` and hands it down, which keeps this layer's dependencies explicit and makes
each widget trivially callable from a test with a stub module.

Layout, colour, and badge markup come from :mod:`app.core.theme`, so the look lives in one
file that never imports Streamlit.
"""

from __future__ import annotations

import csv
import io
from typing import Any

import streamlit.components.v1 as components

from app.core import theme

__all__ = [
    "canvas",
    "code",
    "csv_text",
    "download_button",
    "empty_state",
    "error",
    "info",
    "json_viewer",
    "metric_row",
    "section",
    "warning",
]


def csv_text(rows: list[dict[str, Any]]) -> str:
    """A CSV body for a list of mappings (the union of their keys, sorted)."""
    if not rows:
        return ""
    columns = sorted({key for row in rows for key in row})
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def empty_state(st: Any, title: str, hint: str = "") -> None:
    """A calm placeholder for a panel with nothing to show yet."""
    st.markdown(
        f'<div class="nv-empty"><div class="nv-empty-title">{theme.escape(title)}</div>'
        + (f'<div class="nv-empty-hint">{theme.escape(hint)}</div>' if hint else "")
        + "</div>",
        unsafe_allow_html=True,
    )


def metric_row(st: Any, items: Any) -> None:
    """Render metrics in one row.

    *items* is a sequence of ``(label, value)`` pairs, or of dicts with ``label``,
    ``value`` and optional ``help``/``delta``.
    """
    normalised: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            normalised.append(item)
        else:
            label, value = item
            normalised.append({"label": label, "value": value})
    if not normalised:
        return
    columns = st.columns(len(normalised))
    for column, item in zip(columns, normalised, strict=True):
        column.metric(
            str(item.get("label", "")),
            item.get("value", ""),
            delta=item.get("delta"),
            help=item.get("help"),
        )


def download_button(
    st: Any, label: str, data: Any, filename: str, mime: str = "text/plain"
) -> None:
    """A download button that ignores its own return value (export is fire-and-forget)."""
    st.download_button(label=label, data=data, file_name=filename, mime=mime)


def section(st: Any, title: str, help_text: str = "") -> None:
    """A small heading with optional tooltip."""
    st.markdown(f'<div class="nv-section">{theme.escape(title)}</div>', unsafe_allow_html=True)
    if help_text:
        st.caption(help_text)


def info(st: Any, message: str) -> None:
    st.info(message)


def warning(st: Any, message: str) -> None:
    st.warning(message)


def error(st: Any, message: str) -> None:
    st.error(message)


def code(st: Any, text: str, language: str = "cypher") -> None:
    st.code(text, language=language)


def json_viewer(st: Any, payload: Any, label: str = "JSON") -> None:
    """A collapsed JSON view (expander keeps the page short)."""
    with st.expander(label, expanded=False):
        st.json(payload)


def canvas(st: Any, html: str, height: int) -> None:
    """Embed the vis-network page; the height is computed by ``app.core.render``."""
    components.html(html, height=height, scrolling=False)

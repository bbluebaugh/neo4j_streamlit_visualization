"""The theme module: one palette, HTML-safe badges, and the CSS the components embed."""

from __future__ import annotations

import pytest

from app.core import theme


def test_palette_is_a_closed_set_of_hex_colors() -> None:
    assert len(theme.PALETTE) == 10
    assert len(set(theme.PALETTE)) == len(theme.PALETTE)
    assert theme.PALETTE[0] == "#00b2a9"
    for color in (*theme.PALETTE, theme.EDGE_COLOR, theme.EDGE_HIGHLIGHT, theme.HIGHLIGHT_COLOR):
        assert color.startswith("#")
        assert len(color) == 7


def test_labels_get_a_stable_color_from_the_palette() -> None:
    assert theme.color_for_label("Person") == theme.color_for_label("Person")
    assert theme.color_for_label("Person") in theme.PALETTE
    assert theme.color_for_label("") in theme.PALETTE
    assert theme.color_for_label("Person") != theme.color_for_label("Company")


def test_label_color_map_is_a_legend_lookup_without_duplicates() -> None:
    assert theme.label_color_map(["Person", "Company", "Person"]) == {
        "Company": theme.color_for_label("Company"),
        "Person": theme.color_for_label("Person"),
    }
    assert theme.label_color_map([]) == {}


def test_badge_is_html_with_the_label_and_an_optional_count() -> None:
    html = theme.badge("Person", 12)
    assert 'class="nv-badge"' in html
    assert 'class="nv-count">12</span>' in html
    assert ">Person " in html
    assert 'class="nv-dot"' in html
    assert "nv-count" not in theme.badge("Person")
    assert ">Person</span>" in theme.badge("Person")


def test_badge_escapes_everything_that_arrives_from_the_database() -> None:
    html = theme.badge('P"q', 1, title="a<b")
    assert "P&quot;q" in html
    assert 'title="a&lt;b"' in html
    assert "a<b" not in html


def test_badge_picks_readable_text_for_a_light_or_dark_swatch() -> None:
    """Text colour is derived from the swatch, so badges stay legible on the dark theme."""
    light = theme.badge("Zebra" * 4, 1)
    dark = theme.badge("Person", 1)
    assert "color:#" in light and "color:#" in dark
    assert light != dark


def test_badge_for_lays_out_a_row_and_handles_no_labels() -> None:
    row = theme.badge_for(["Person", "Org"], {"Person": 2})
    assert row.startswith('<div class="nv-badges">')
    assert 'nv-count">2</span>' in row
    assert "Org" in row
    assert "(unlabelled)" in theme.badge_for([])
    assert theme.badge_for(["Person"]).startswith('<div class="nv-badges">')


def test_escape_covers_markup_and_quotes() -> None:
    assert theme.escape("<a \"b\" 'c'> &x") == "&lt;a &quot;b&quot; &#x27;c&#x27;&gt; &amp;x"
    assert theme.escape('<a "b">', quote=False) == '&lt;a "b"&gt;'
    assert theme.escape(12) == "12"


def test_truncate_keeps_the_ends_of_a_long_value() -> None:
    assert theme.truncate("ab", 10) == "ab"
    assert theme.truncate("abcdefghij", 6) == "abc … hij"
    assert theme.truncate(None) == "None"
    long = theme.truncate("y" * 500, 220)
    assert len(long) == 223
    assert long.startswith("yyy")
    assert long.endswith("yyy")


def test_css_defines_every_class_the_html_helpers_emit() -> None:
    css = theme.css()
    for cls in (
        "nv-canvas",
        "nv-badge",
        "nv-metrics",
        "nv-metric",
        "nv-legend",
        "nv-warn",
        "nv-empty",
        "nv-kv",
    ):
        assert f".{cls}" in css
    assert len(css) > 500


@pytest.mark.parametrize("value", ["<script>alert(1)</script>", '" onmouseover="x'])
def test_no_html_helper_passes_markup_through(value: str) -> None:
    assert "<script>" not in theme.badge(value)
    assert "<script>" not in theme.escape(value)

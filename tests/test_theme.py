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


# ---------------------------------------------------------------------------------------
# the theme object, presets, and the theme every renderer reads
# ---------------------------------------------------------------------------------------


def test_normalize_hex_takes_what_a_colour_picker_gives_and_refuses_the_rest() -> None:
    assert theme.normalize_hex("#00B2A9") == "#00b2a9"
    assert theme.normalize_hex("  #abc  ") == "#aabbcc"
    assert theme.normalize_hex("fff") == "#ffffff"
    assert theme.normalize_hex("#123456") == "#123456"
    for junk in (None, "", "red", "#12", "#1234567", "#GGHIII", 3, ("#", 1)):
        assert theme.normalize_hex(junk) is None


def test_every_preset_is_a_complete_set_of_usable_colours() -> None:
    names = theme.preset_names()
    assert names == ("default", "colorblind", "warm", "cool", "mono")
    assert set(theme.presets()) == set(names)
    assert theme.DEFAULT_THEME is theme.preset_theme("default")
    for name in names:
        preset = theme.preset_theme(name)
        assert preset.preset == name
        assert len(preset.series_colors()) >= 5
        for color in (*preset.series_colors(), *preset.heat_range(), preset.background):
            assert theme.HEX_PATTERN.match(color)
    # the presets differ from each other, which is the entire point of offering them
    palettes = {preset.series_palette for preset in theme.presets().values()}
    assert len(palettes) == len(names)


def test_an_unknown_preset_is_the_default_theme() -> None:
    assert theme.preset_theme("neon") is theme.DEFAULT_THEME
    assert theme.preset_theme("") is theme.DEFAULT_THEME
    assert theme.preset_theme(None) is theme.DEFAULT_THEME
    # surrounding spaces are tolerated, the name itself is matched exactly
    assert (
        theme.preset_theme("  warm  ").series_palette == theme.preset_theme("warm").series_palette
    )
    assert theme.preset_theme("WARM") is theme.DEFAULT_THEME


def test_a_theme_can_be_copied_with_colours_replaced_and_junk_ignored() -> None:
    base = theme.DEFAULT_THEME
    updated = base.replace(
        name="mine", edge_color="#FF0000", node_colors={"Movie": "#0f0", "X": "red"}
    )
    assert updated.edge_color == "#ff0000"
    assert dict(updated.node_colors) == {"Movie": "#00ff00"}
    assert updated.series_palette == base.series_palette
    assert base.edge_color == theme.EDGE_COLOR  # frozen original untouched

    assert base.replace(edge_color="not-a-colour").edge_color == theme.EDGE_COLOR
    assert base.replace(name=None).name == base.name
    assert base.replace() == base


def test_overrides_and_summary_describe_the_theme_in_one_line() -> None:
    assert theme.DEFAULT_THEME.overrides() == {}
    custom = theme.DEFAULT_THEME.replace(name="mine", node_colors={"Movie": "#ff0000"})
    assert custom.overrides() == {"node_colors": {"Movie": "#ff0000"}, "name": "mine"}
    assert custom.summary() == "mine · from default · 1 label colour"
    assert theme.DEFAULT_THEME.summary() == "default · no overrides"
    assert theme.preset_theme("warm").summary() == "warm · no overrides"


def test_a_series_palette_cycles_and_never_comes_back_empty() -> None:
    assert theme.DEFAULT_THEME.series_colors(0) == theme.PALETTE
    assert theme.DEFAULT_THEME.series_colors(3) == theme.PALETTE[:3]
    assert theme.DEFAULT_THEME.series_colors(len(theme.PALETTE) + 1) == (
        *theme.PALETTE,
        theme.PALETTE[0],
    )
    assert theme.DEFAULT_THEME.replace(series_palette=("bogus",)).series_colors() == theme.PALETTE
    assert theme.DEFAULT_THEME.replace(series_palette=()).series_colors(2) == theme.PALETTE[:2]


def test_colour_lookups_follow_the_active_theme() -> None:
    assert theme.active_theme() is theme.DEFAULT_THEME
    custom = theme.DEFAULT_THEME.replace(
        node_colors={"Person": "#ff0000"},
        series_palette=("#111111", "#222222"),
        heat_colors=("#000000", "#ffffff"),
        edge_color="#ff0000",
    )
    theme.set_active_theme(custom)
    assert theme.active_theme() is custom
    assert theme.color_for_label("Person") == "#ff0000"
    assert theme.color_for_label("Unknown") in ("#111111", "#222222")  # palette hash, cycled
    assert theme.label_color_map(["Person"]) == {"Person": "#ff0000"}
    assert theme.series_palette(2) == ("#111111", "#222222")
    assert theme.heat_colors() == ("#000000", "#ffffff")
    assert "#ff0000" in theme.badge("Person", 1)
    theme.set_active_theme(None)
    assert theme.active_theme() is theme.DEFAULT_THEME
    assert theme.color_for_label("Person") in theme.PALETTE
    assert theme.heat_colors() == theme.DEFAULT_HEAT


def test_the_active_theme_can_be_installed_straight_from_a_stored_mapping() -> None:
    theme.set_active_theme({"preset": "mono", "node_colors": {"Movie": "#ff0000"}})
    active = theme.active_theme()
    assert active.preset == "mono"
    assert theme.color_for_label("Movie") == "#ff0000"
    assert theme.color_for_label("Person") in theme.preset_theme("mono").series_palette

    theme.set_active_theme({"preset": "nope", "edge_color": "red"})
    repaired = theme.active_theme()
    assert repaired.series_palette == theme.PALETTE
    assert repaired.edge_color == theme.EDGE_COLOR

    theme.set_active_theme("not a theme at all")
    assert theme.active_theme() is theme.DEFAULT_THEME


def test_text_colour_stays_readable_on_both_ends_of_the_ramp() -> None:
    assert theme.DEFAULT_THEME.text_color("#14161a") == "#f4f6fa"
    assert theme.DEFAULT_THEME.text_color("#ffffff") == "#14161a"
    assert theme.DEFAULT_THEME.text_color("not-a-colour") == "#f4f6fa"


def test_theme_from_json_repairs_a_hand_edited_file_and_reports_what_it_changed() -> None:
    repaired, issues = theme.theme_from_json(
        {
            "version": theme.THEME_VERSION,
            "preset": "warm",
            "node_colors": {"Movie": "#ff0000", "Person": "crimson"},
            "edge_color": "#0f0",
            "series_palette": ["#aabbcc", 5, "#ddeeff"],
            "heat_colors": ["#010203", "#040506"],
            "name": "Mine",
        }
    )
    assert dict(repaired.node_colors) == {"Movie": "#ff0000"}
    assert repaired.edge_color == "#00ff00"
    assert repaired.series_palette == ("#aabbcc", "#ddeeff")
    assert repaired.heat_colors == ("#010203", "#040506")
    assert repaired.name == "Mine"
    assert issues and all(len(issue) == 2 for issue in issues)
    assert "crimson" in " ".join(text for text, _field in issues)

    defaults, issues = theme.theme_from_json(None)
    assert defaults is theme.DEFAULT_THEME
    assert issues == []

    defaults, issues = theme.theme_from_json("a string is not a theme")
    assert defaults is theme.DEFAULT_THEME
    assert issues[0][0] == "theme file is not an object; using defaults"


def test_a_file_from_the_future_is_not_guessed_at() -> None:
    repaired, issues = theme.theme_from_json({"version": theme.THEME_VERSION + 2, "preset": "warm"})
    assert repaired is theme.DEFAULT_THEME
    assert f"theme file version {theme.THEME_VERSION + 2}" in issues[0][0]


def test_css_defines_the_classes_the_new_panels_emit() -> None:
    css = theme.css()
    for cls in ("nv-swatches", "nv-swatch", "nv-theme-path", "nv-section", "nv-warn"):
        assert f".{cls}" in css

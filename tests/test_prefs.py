"""Theme persistence: the file that makes colours survive a restart, and its hard edges.

The contract these tests guard:

* a theme file is a *colour* file. It never carries a credential, and nothing read from it
  is trusted - every field is validated, capped, and reported when repaired.
* writing is atomic: a reader sees the old file or the new one, never half of either.
* every failure is data, not an exception: unreadable, oversized, or malformed files give
  back the built-in theme plus an issue to show the user; a failed *write* raises
  :class:`ThemeStoreError` with a hint that names ``NEO4J_THEME_PATH``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core import prefs, theme


def write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------------------
# where the file lives
# ---------------------------------------------------------------------------------------


def test_the_default_path_is_a_file_next_to_the_working_directory(scratch_dir: Path) -> None:
    resolved = prefs.resolve_theme_path(cwd=scratch_dir)
    assert resolved == scratch_dir / prefs.DEFAULT_THEME_FILENAME
    assert prefs.DEFAULT_THEME_FILENAME == "theme.json"


def test_an_explicit_path_wins_over_the_default(scratch_dir: Path) -> None:
    resolved = prefs.resolve_theme_path(str(scratch_dir / "colours.json"), cwd=scratch_dir)
    assert resolved == scratch_dir / "colours.json"


def test_relative_paths_are_anchored_at_the_working_directory(scratch_dir: Path) -> None:
    assert prefs.resolve_theme_path("nested/theme.json", cwd=scratch_dir) == (
        scratch_dir / "nested" / "theme.json"
    )


def test_a_home_relative_path_is_expanded(scratch_dir: Path) -> None:
    resolved = prefs.resolve_theme_path("~/.nv-theme/theme.json", cwd=scratch_dir)
    assert str(resolved).startswith(str(Path.home()))
    assert resolved.name == "theme.json"


def test_the_environment_variable_is_config_side_not_resolver_side(
    theme_file_env: Path,
) -> None:
    assert prefs.ENV_THEME_PATH == "NEO4J_THEME_PATH"
    # core.prefs takes the path as an argument; app/config.py reads the environment and
    # passes it in, which is what keeps core/ free of Streamlit and of configuration.
    assert prefs.resolve_theme_path(str(theme_file_env), cwd=Path("C:/elsewhere")) == theme_file_env


# ---------------------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------------------


def test_the_text_is_stable_json_that_round_trips() -> None:
    theme_data = theme.DEFAULT_THEME.replace(name="mine", edge_color="#ff0000")
    text = prefs.theme_file_text(theme_data)
    assert text.endswith("\n")
    assert json.loads(text)["edge_color"] == "#ff0000"
    assert text == prefs.theme_file_text(theme_data)
    assert list(json.loads(text)) == sorted(json.loads(text))


def test_a_saved_theme_comes_back_unchanged(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    stored = theme.Theme(
        name="Brian",
        preset="warm",
        node_colors={"Movie": "#ff0000", "Person": "#00ff00"},
        series_palette=("#112233", "#445566"),
        edge_color="#ff00aa",
        edge_highlight="#0a0a0a",
        highlight_color="#ffd166",
        selected_color="#ffffff",
        heat_colors=("#000000", "#ffffff"),
        background="#101010",
    )
    written = prefs.save_theme_file(target, stored)
    assert written == target
    record = prefs.load_theme_file(target)
    assert record.exists is True
    assert record.is_default is False
    assert record.issues == ()
    assert record.theme == stored
    assert record.status == f"loaded from {target}"
    assert target.read_text(encoding="utf-8") == prefs.theme_file_text(stored)


def test_saving_creates_the_parent_directory(scratch_dir: Path) -> None:
    target = scratch_dir / "deep" / "nested" / "theme.json"
    prefs.save_theme_file(target, theme.DEFAULT_THEME)
    assert target.is_file()


def test_saving_leaves_no_temporary_file_behind(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    prefs.save_theme_file(target, theme.DEFAULT_THEME)
    prefs.save_theme_file(target, theme.DEFAULT_THEME.replace(name="second"))
    assert sorted(entry.name for entry in scratch_dir.iterdir()) == ["theme.json"]


def test_saving_overwrites_the_whole_file(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    prefs.save_theme_file(target, theme.DEFAULT_THEME.replace(node_colors={"A": "#111111"}))
    prefs.save_theme_file(target, theme.DEFAULT_THEME.replace(name="only-name"))
    record = prefs.load_theme_file(target)
    assert record.theme.name == "only-name"
    assert dict(record.theme.node_colors) == {}


def test_a_failed_write_raises_with_a_hint_and_leaves_the_old_file_alone(
    scratch_dir: Path,
) -> None:
    target = scratch_dir / "theme.json"
    prefs.save_theme_file(target, theme.DEFAULT_THEME.replace(name="keep-me"))
    with pytest.raises(prefs.ThemeStoreError) as caught:
        prefs.save_theme_file(scratch_dir, theme.DEFAULT_THEME.replace(name="never"))
    assert "NEO4J_THEME_PATH" in str(caught.value.hint)
    assert "/data/theme.json" in str(caught.value.hint)
    assert "never passwords" in str(caught.value.hint)
    assert prefs.load_theme_file(target).theme.name == "keep-me"
    assert not list(scratch_dir.glob("*.nv-tmp"))


def test_the_writable_probe_is_a_hint_not_a_promise(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(scratch_dir / "theme.json")
    assert record.writable is True


# ---------------------------------------------------------------------------------------
# reading, including everything a hand-edited file can do
# ---------------------------------------------------------------------------------------


def test_a_missing_file_is_the_default_theme_not_an_error(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    record = prefs.load_theme_file(target)
    assert record.exists is False
    assert record.is_default is True
    assert record.theme == theme.DEFAULT_THEME
    assert record.issues == ()
    assert "no theme file yet" in record.status
    assert str(target) in record.status


def test_an_empty_file_is_tolerated(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    target.write_text("", encoding="utf-8")
    record = prefs.load_theme_file(target)
    assert record.exists is True
    assert record.theme == theme.DEFAULT_THEME
    assert record.issues == ()


def test_broken_json_is_reported_rather_than_raised(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    target.write_text("{this is not json", encoding="utf-8")
    record = prefs.load_theme_file(target)
    assert record.theme == theme.DEFAULT_THEME
    assert "not valid JSON" in record.issue_texts()[0]
    assert record.issues[0][1] == "root"


def test_a_json_array_is_reported(scratch_dir: Path) -> None:
    target = write_json(scratch_dir / "theme.json", ["Movie", "#ff0000"])
    record = prefs.load_theme_file(target)
    assert record.theme == theme.DEFAULT_THEME
    assert "not an object" in record.issue_texts()[0]


def test_an_oversized_file_is_refused(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    target.write_text(json.dumps({"name": "x" * prefs.MAX_THEME_FILE_BYTES}), encoding="utf-8")
    record = prefs.load_theme_file(target)
    assert record.theme == theme.DEFAULT_THEME
    assert "larger than a theme file" in record.issue_texts()[0]


def test_colours_that_are_not_hex_are_skipped_with_an_issue(scratch_dir: Path) -> None:
    target = write_json(
        scratch_dir / "theme.json",
        {"node_colors": {"Movie": "#ff0000", "Person": "red", "Genre": "not-a-hex"}},
    )
    record = prefs.load_theme_file(target)
    assert dict(record.theme.node_colors) == {"Movie": "#ff0000"}
    texts = " ".join(record.issue_texts())
    assert "not-a-hex" in texts
    assert "red" in texts


def test_short_uppercase_and_missing_hash_forms_are_normalised(scratch_dir: Path) -> None:
    target = write_json(
        scratch_dir / "theme.json",
        {
            "node_colors": {"A": "#ABC", "B": "ffffff", "C": "#123456"},
            "edge_color": "#FF0000",
        },
    )
    theme_data = prefs.load_theme_file(target).theme
    assert dict(theme_data.node_colors) == {
        "A": "#aabbcc",
        "B": "#ffffff",
        "C": "#123456",
    }
    assert theme_data.edge_color == "#ff0000"


def test_the_number_of_label_colours_is_capped(scratch_dir: Path) -> None:
    payload = {
        "node_colors": {f"Label{i}": "#00b2a9" for i in range(theme.MAX_LABEL_OVERRIDES * 3)}
    }
    record = prefs.load_theme_file(write_json(scratch_dir / "theme.json", payload))
    assert len(record.theme.node_colors) == theme.MAX_LABEL_OVERRIDES
    assert f"kept the first {theme.MAX_LABEL_OVERRIDES}" in " ".join(record.issue_texts())


def test_the_series_palette_is_capped_and_purified(scratch_dir: Path) -> None:
    payload = {"series_palette": [f"#0000{i:02d}" for i in range(theme.MAX_THEME_COLORS + 20)]}
    payload["series_palette"][3] = "bogus"
    record = prefs.load_theme_file(write_json(scratch_dir / "theme.json", payload))
    palette = record.theme.series_palette
    assert len(palette) <= theme.MAX_THEME_COLORS
    assert "bogus" not in palette
    assert all(theme.HEX_PATTERN.match(color) for color in palette)


def test_a_theme_name_longer_than_the_field_is_truncated(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(
        write_json(scratch_dir / "theme.json", {"name": "n" * (theme.MAX_THEME_NAME + 100)})
    )
    assert len(record.theme.name) == theme.MAX_THEME_NAME


def test_heat_colours_have_to_be_a_pair(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(
        write_json(scratch_dir / "theme.json", {"heat_colors": ["#123456"]})
    )
    assert record.theme.heat_colors == theme.DEFAULT_HEAT
    assert "heat" in " ".join(record.issue_texts()).lower()

    record = prefs.load_theme_file(write_json(scratch_dir / "theme.json", {"heat_colors": "red"}))
    assert record.theme.heat_colors == theme.DEFAULT_HEAT

    record = prefs.load_theme_file(
        write_json(scratch_dir / "theme.json", {"heat_colors": ["#123456", "#654321"]})
    )
    assert record.theme.heat_colors == ("#123456", "#654321")


def test_an_unknown_preset_keeps_the_default_colours_and_says_so(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(write_json(scratch_dir / "theme.json", {"preset": "neon"}))
    assert record.theme.series_palette == theme.DEFAULT_THEME.series_palette
    assert "unknown preset 'neon'" in record.issue_texts()[0]


def test_a_known_preset_is_the_base_for_the_file(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(write_json(scratch_dir / "theme.json", {"preset": "colorblind"}))
    assert record.theme.preset == "colorblind"
    assert record.theme.series_palette == theme.preset_theme("colorblind").series_palette
    assert record.issues == ()


def test_a_file_from_the_future_is_refused(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(
        write_json(
            scratch_dir / "theme.json", {"version": theme.THEME_VERSION + 1, "preset": "warm"}
        )
    )
    assert record.theme == theme.DEFAULT_THEME
    assert "newer than" in record.issue_texts()[0]


def test_a_theme_file_can_never_smuggle_a_credential(scratch_dir: Path) -> None:
    payload = {
        "password": "hunter2",
        "uri": "bolt://evil:7687",
        "neo4j": {"password": "hunter2"},
        "series_palette": ["#00b2a9"],
    }
    record = prefs.load_theme_file(write_json(scratch_dir / "theme.json", payload))
    assert "hunter2" not in json.dumps(record.theme.to_json())
    assert "evil" not in json.dumps(record.theme.to_json())
    assert prefs.theme_file_text(record.theme).count("hunter2") == 0


def test_unknown_fields_are_dropped(scratch_dir: Path) -> None:
    record = prefs.load_theme_file(
        write_json(scratch_dir / "theme.json", {"query": "MATCH (n) RETURN n"})
    )
    assert "query" not in record.theme.to_json()
    assert record.theme == theme.DEFAULT_THEME


# ---------------------------------------------------------------------------------------
# deleting and describing
# ---------------------------------------------------------------------------------------


def test_delete_reports_whether_a_file_was_removed(scratch_dir: Path) -> None:
    target = scratch_dir / "theme.json"
    assert prefs.delete_theme_file(target) is False
    prefs.save_theme_file(target, theme.DEFAULT_THEME)
    assert prefs.delete_theme_file(target) is True
    assert target.exists() is False
    assert prefs.delete_theme_file(target) is False


def test_delete_of_a_directory_is_not_a_removal(scratch_dir: Path) -> None:
    assert prefs.delete_theme_file(scratch_dir) is False
    assert scratch_dir.exists()


def test_describe_shows_the_path_the_status_and_the_repairs(scratch_dir: Path) -> None:
    target = write_json(scratch_dir / "theme.json", {"node_colors": {"Movie": "red"}})
    lines = prefs.describe_theme_file(prefs.load_theme_file(target))
    assert lines[0] == str(target)
    assert lines[1] == f"loaded from {target}"
    assert any("red" in line for line in lines[2:])


def test_describe_adds_the_write_hint_when_the_directory_is_read_only(scratch_dir: Path) -> None:
    record = prefs.ThemeFile(path=scratch_dir / "theme.json", writable=False)
    lines = prefs.describe_theme_file(record)
    assert "NEO4J_THEME_PATH" in lines[-1]
    assert "never passwords" in lines[-1]


def test_is_default_only_holds_for_a_missing_plain_theme(scratch_dir: Path) -> None:
    missing = prefs.ThemeFile(path=scratch_dir / "theme.json")
    assert missing.is_default is True

    edited = theme.DEFAULT_THEME.replace(node_colors={"Movie": "#ff0000"})
    assert prefs.ThemeFile(path=scratch_dir / "theme.json", theme=edited).is_default is False

    on_disk = prefs.ThemeFile(path=scratch_dir / "theme.json", exists=True)
    assert on_disk.is_default is False

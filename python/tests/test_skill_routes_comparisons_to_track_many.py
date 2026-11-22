"""Comparisons of many movies go to one connector call, mt_track_many.

In Claude Science the assistant first looped mt_suggest and mt_track from a
code cell, which returns no values and stops at 60 s. The skill's first screen
and the Claude Science quickstart route "compare these movies", "track this
folder" and "control against drug" to mt_track_many, and the connector must
register that tool with the inputs the skill names.
"""

from __future__ import annotations

from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills" / "microtubule-tracking" / "SKILL.md"
QUICKSTART = REPO / "docs" / "CLAUDE_SCIENCE_QUICKSTART.md"
SERVER = REPO / "connector" / "src" / "server.ts"
DOCTOR = REPO / "connector" / "scripts" / "doctor.mjs"


#: Fresh assistants acted on the skill's first screen and skimmed the rest, so
#: the whole skill is now that screen; the detail is in
#: docs/ASSISTANT_REFERENCE.md.
MAX_SKILL_WORDS = 2000


def _first_screen() -> str:
    return SKILL.read_text(encoding="utf-8")


def test_the_skill_is_one_screen_an_assistant_reads_whole() -> None:
    text = _first_screen()
    assert len(text.split()) <= MAX_SKILL_WORDS, len(text.split())
    last = text.rstrip().splitlines()[-1]
    assert "docs/ASSISTANT_REFERENCE.md" in last, last
    assert (REPO / "docs" / "ASSISTANT_REFERENCE.md").is_file()


def _route_rows() -> list[str]:
    return [line for line in _first_screen().splitlines() if line.startswith("| ")]


def test_comparison_phrases_route_to_track_many() -> None:
    rows = [row for row in _route_rows() if "mt_track_many(" in row.split("|")[2]]
    assert len(rows) == 1, rows
    asked = rows[0].split("|")[1]
    for phrase in ("Compare these movies", "track this folder", "control against drug"):
        assert phrase in asked, (phrase, asked)
    # The tool's own description says to resend while movies remain; the row does not repeat it.
    description = re.split(r"registerTool\(\s*'mt_track_many'", SERVER.read_text(encoding="utf-8"), maxsplit=1)[1][:1200]
    assert "send the same call again" in description, description


def test_skill_says_a_cell_loop_returns_nothing() -> None:
    facts = _first_screen().split("## Facts", 1)[1]
    item = " ".join(next(entry for entry in facts.split("\n- ") if "host.mcp" in entry).split())
    assert "A cell that loops over movies or `mt_*` calls stops at 60 s" in item
    assert "many movies take one `mt_track_many`" in item


def test_quickstart_compare_section_uses_track_many() -> None:
    text = QUICKSTART.read_text(encoding="utf-8")
    section = text.split("## Compare conditions", 1)[1].split("\n## ", 1)[0]
    assert "mt_track_many" in section
    assert "60 s" in section
    assert "same call again" in section
    assert "code cell" in section


def test_connector_registers_the_inputs_the_skill_names() -> None:
    source = SERVER.read_text(encoding="utf-8")
    assert re.search(r"registerTool\(\s*'mt_track_many'", source)
    block = source.split("const trackManyInput = z.object({", 1)[1].split("}).strict()", 1)[0]
    keys = set(re.findall(r"^    ([a-z_]+): ", block, flags=re.MULTILINE))
    row = next(row for row in _route_rows() if "mt_track_many" in row)
    named = set(re.findall(r"\b(movies|folder|groups|marker_mode)\b", row))
    assert named == {"movies", "folder", "groups", "marker_mode"}
    assert named <= keys, sorted(named - keys)
    assert "'mt_track_many'," in DOCTOR.read_text(encoding="utf-8")


def _row_for(phrase: str) -> list[str]:
    rows = [row.split("|") for row in _route_rows() if phrase in row.split("|")[1]]
    assert len(rows) == 1, (phrase, rows)
    return rows[0]


def test_the_skill_routes_fiji_rois_and_pasted_marks_to_marks_and_a_look() -> None:
    call = _row_for("A Fiji `.roi`")[2]
    assert "`mt_marks(roi_file,result_path)`" in call
    assert "`roi_file` on `mt_track`" in call
    marks = _row_for("Pastes `mtrack mark`")[2]
    assert "`mt_marks(text)`" in marks
    assert "`movie_path` also works" in marks
    assert "then `mt_look` on a mark" in marks


def test_open_the_viewer_routes_to_the_page_file() -> None:
    """In the app "Open the viewer for this movie" went to the docked panel, which never mounted there."""
    assert "mt_export_viewer" in _row_for('"open the viewer"')[2]


def test_the_opening_says_what_mtrack_does() -> None:
    """"What can mtrack do?" is answered from the opening, which states it."""
    opening = " ".join(_first_screen().split("# Microtubule tracking with mtrack", 1)[1].split("## Route", 1)[0].split())
    assert "mtrack measures microtubule growth and dynamics in fluorescence time-lapse movies." in opening, opening
    assert "It tracks EB comets (EB1 or EB3 at growing ends)" in opening, opening
    assert "growth and comet disappearance rates, each with a trust status" in opening, opening


def test_the_z_stack_row_names_the_gallery_3d_view() -> None:
    """The z-stack row names the 3D view on the page mt_track_planes writes."""
    (row,) = [row for row in _route_rows() if row.startswith("| A z-stack")]
    assert "The gallery page `mt_track_planes` writes has a 3D view of the stack" in row, row


def test_the_trust_methods_and_shrinkage_lines_say_what_the_tools_do() -> None:
    """A fresh assistant quoted a 0.4% spread from 2 of 5 linking distances as robust,
    put one movie's methods under a group comparison, and sent tubulin to a tip route."""
    assert "only two linking distances give a rate" in _row_for('"Can I trust this?"')[2]
    assert "It covers one movie; a group comparison's line comes from" in _row_for('"Write the methods"')[2]
    text = " ".join(_first_screen().split())
    assert "**A comet disappearance is not a catastrophe**: comets also vanish out of focus or dim." in text
    # Shrinkage has its own route; tubulin goes to kymographs (No label named, pinned elsewhere).
    assert 'marker_mode="labelled_tip"' in _row_for('"Shrinkage and rescue"')[2]


def test_a_kymograph_median_is_descriptive() -> None:
    """The skill reports a descriptive median and its streak count."""
    text = " ".join(_first_screen().split())
    assert "**A kymograph median is descriptive**: it comes with its streak count and no error bound." in text
    assert "within about 25%" not in text


def test_the_longest_process_has_a_route() -> None:
    """The skill selects the longest automatic kymograph line."""
    call = _row_for('"Kymograph along the longest process"')[2]
    assert 'mode="auto"' in call and "n_lines=8" in call and '"Longest first"' in call, call

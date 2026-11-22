"""The skill gives tools and facts, and no order about the answer.

The skill once told the assistant to answer in 60 words, to quote the reply's
words, to say set sentences, which words never to use, and never to judge a
track from an image. In the app the assistant then wrote "I can't confirm from
the image whether it's a real comet, so that call is yours." Each such order is
now the fact behind it, or gone. These tests hold the facts and keep the orders
out.
"""

from __future__ import annotations

import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "microtubule-tracking" / "SKILL.md"


def _text() -> str:
    return " ".join(SKILL.read_text(encoding="utf-8").split())


def _row(label: str) -> str:
    (row,) = [line for line in SKILL.read_text(encoding="utf-8").splitlines() if line.startswith(f"| {label}")]
    return row


def test_the_skill_holds_no_order_about_the_answer() -> None:
    text = _text()
    for order in (r"\bsay so\b", r"\bquote\b", r"\b60 words\b", r"\bnever (call|write|say)\b",
                  r"\bgive no number\b", r"\bNotes are comments\b", r"\bexplicit chat request\b",
                  r"\bonly once the person accepts\b", r"\bOnce the person agrees\b",
                  r"\bsearch no folder\b", r"\bonly when the person named\b", r"\bnothing else is\b",
                  r"\bstay unconfirmed until\b"):
        assert not re.search(order, text, flags=re.IGNORECASE), order
    assert not re.search(r"^## (Never|Every reply)", SKILL.read_text(encoding="utf-8"), flags=re.MULTILINE)


def test_a_picture_may_be_read_and_one_track_has_its_own_evidence() -> None:
    text = _text()
    assert "from an image yourself" not in text
    # mt_look's crop is the evidence for "is this a real comet?", and for one track.
    row = _row('"Is this a real comet?"')
    assert "`mt_look(result_path, frame, x, y)`" in row and "`mt_look(result_path, track_id)`" in row, row
    assert "including any requested `frame`" in row


def test_each_status_is_a_fact_about_the_measurement() -> None:
    text = _text()
    assert ("**withheld**: mtrack measured the movie and does not trust the number; "
            "the reply gives the reason and a next step.") in text
    assert "**usable with caveats**: the number stands under the printed caveat." in text
    assert "**not measured**: the movie cannot give it; the reply says why." in text


def test_a_missing_rate_is_no_estimate_and_computed_rates_skip_the_checks() -> None:
    text = _text()
    assert "the difference, 95% CI and no p-value" in _row('"Compare the groups"')
    # The comparison's own reply says a group with no usable rate gives no estimate;
    # the skill does not repeat it as a rule about what to conclude.
    from mtrack import table

    source = Path(table.__file__).read_text(encoding="utf-8")
    assert "no estimate, since a group has no usable growth rate." in source
    assert "a missing rate is not a finding of no difference" not in text
    assert "mtrack computes no SEM or p-value, and a rate computed from its CSVs has not passed the trust checks" in text


def test_distance_questions_go_first_to_the_regions_tool_then_to_the_segments_file() -> None:
    row = _row('"Faster far from the cell body?"')
    assert "`mt_regions(result_path, movie_path)` gives growth rate by distance" in row, row
    assert "its medians by distance are segment speeds, not the growth rate, with no error bound" in row, row


def test_the_skill_says_how_to_change_and_rebuild_mtrack() -> None:
    text = SKILL.read_text(encoding="utf-8")
    section = " ".join(text.split("## Changing mtrack", 1)[1].split("\n## ", 1)[0].split())
    for words in ("`python/src/mtrack/`", "`connector/src/`", "`AGENTS.md`", "-m pytest python/tests",
                  "node viewer/build.mjs", "node kymograph-viewer/build.mjs",
                  "npm --prefix connector run build", "node connector/scripts/regression-tests.mjs",
                  "node scripts/setup_claude_science.mjs"):
        assert words in section, (words, section)


def test_imagej_and_fiji_go_both_ways() -> None:
    assert '`mt_export(result_path, to="imagej")`' in _row('"Open in Fiji"')
    roi = _row("A Fiji `.roi` or `RoiSet.zip`")
    assert "`roi_file` on `mt_track`" in roi and "`mt_marks(roi_file,result_path)`" in roi, roi
    assert "`fiji_results_units`" in _row('"Use my Spotiflow spots"')
    assert "`mt_import_tracks(movie_path, tracks_path, tracker_name)`" in _row('"I tracked this in TrackMate"')

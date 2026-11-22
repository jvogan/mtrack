"""Check that the skill's QC advice agrees with the flags. The linking warning calls for
comparison across linking distances and a shuffled-frame control. The default speed
band is wide.
"""

from __future__ import annotations

import re
from pathlib import Path

from mtrack import qc

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "docs" / "ASSISTANT_REFERENCE.md"
SKILL = REPO / "skills" / "microtubule-tracking" / "SKILL.md"


def _row(text: str, code: str) -> str:
    match = re.search(rf"^\| `{code}` \|.*$", text, flags=re.MULTILINE)
    assert match, code
    return match.group(0)


def test_linking_advice_compares_gates_instead_of_only_lowering() -> None:
    text = REFERENCE.read_text(encoding="utf-8")
    row = _row(text, "linking_too_permissive")
    assert "Lower it." not in row
    assert "Compare narrower and wider gates and a frame-shuffle control" in row
    assert "only detection counts are reliable" in row
    assert "calls for a lower `max_speed_um_min`" not in text
    # The tracking call runs the gate comparison itself, and
    # the skill says so instead of asking for one by hand.
    assert "The tracking call follows that advice itself" in text
    assert "Do not re-run it at another\n  distance by hand." in text
    # The skill never tells an assistant to narrow the gate by hand; it says
    # what a withheld number is.
    skill = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "Lower it." not in skill
    assert "max_speed_um_min" not in skill
    assert "**withheld**: mtrack measured the movie and does not trust the number" in skill


def test_the_flag_still_says_what_the_skill_now_says() -> None:
    source = Path(qc.__file__).read_text(encoding="utf-8")
    # Join adjacent string literals so a phrase split across source lines reads whole.
    joined = re.sub(r'"\s*\n\s*(?:f)?"', "", source)
    assert "Compare wider distances and a shuffled-frame control" in joined
    assert "If results move, only detection counts are reliable." in joined


def test_implausible_speed_row_states_the_default_band_from_the_code() -> None:
    row = _row(REFERENCE.read_text(encoding="utf-8"), "implausible_speed")
    lo, hi = qc.PLAUSIBLE_SPEED_UM_MIN["unknown"]["growth"]
    cell_lo, cell_hi = qc.PLAUSIBLE_SPEED_UM_MIN["in_cell_comet"]["growth"]
    assert f"By default the band is {lo:g}–{hi:g} µm/min" in row
    assert f"applies {cell_lo:g}–{cell_hi:g} µm/min" in row
    assert "--assay in_cell_comet" in row


def test_the_sentences_the_connector_suite_reads_are_unchanged() -> None:
    text = REFERENCE.read_text(encoding="utf-8")
    assert "`not_requested` means no viewer bundle was requested or retained" in text
    assert re.search(
        r"`missing`, `stale`, `malformed`, or `unavailable` mean tracking succeeded but"
        r"\s+there is no trustworthy mounted viewer to claim",
        text,
    )
    assert not re.search(r"`not_requested`[^.]*overlay[^.]*empty layer", text)


def test_the_plugin_page_and_reference_say_what_a_flag_s_first_sentence_is() -> None:
    plugin = " ".join((REPO / "docs" / "PLUGIN.md").read_text(encoding="utf-8").split())
    reference = " ".join(REFERENCE.read_text(encoding="utf-8").split())
    assert "Each message opens with one plain sentence that says what is wrong and what it means for the numbers" in reference
    assert "A QC flag's message opens with one sentence that says what the flag means for the numbers." in plugin
    # A rate's status is stated as a fact, not as an order to quote.
    assert "A rate holds when its line says usable, or usable with caveats under its caveat." in plugin
    for text in (plugin, reference):
        assert "Quote a rate only when" not in text
        assert "never count from an image yourself" not in text

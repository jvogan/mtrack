"""A movie path with no label named: the skill gives the facts that decide the method.

In Claude Science the assistant searched for the label, found none, wrote "I'll
treat it as a lattice label and use kymographs", and asked anyway. The skill
then scripted one question. It now states the facts instead: what `mt_track`
does without a label, when the label is unknown, and which method each label
takes. No code generates these sentences, so these tests hold them.
"""

from __future__ import annotations

import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "microtubule-tracking" / "SKILL.md"


def _section(text: str) -> str:
    match = re.search(r"^## No label named\n(.*?)(?=^## )", text, flags=re.MULTILINE | re.DOTALL)
    assert match, "SKILL.md has no 'No label named' section"
    return " ".join(match.group(1).split())


def test_the_label_decides_the_method_for_each_label() -> None:
    section = _section(SKILL.read_text(encoding="utf-8"))
    assert "The label decides the method" in section, section
    # Comets and a lattice label are analysed differently, so both are named, and the tip route too.
    assert "EB comets (moving dots at growing tips) give growth rates with `mt_track`" in section, section
    assert "tubulin along whole filaments gives kymographs" in section, section
    assert '`marker_mode="labelled_tip"`' in section, section


def test_the_section_says_what_an_unnamed_label_leaves_unknown() -> None:
    section = _section(SKILL.read_text(encoding="utf-8"))
    assert "`mt_track` without `marker_mode` judges the label from the image" in section
    assert "leaves the label unknown; the rate holds only for EB comets" in section
    # No sentence of the section hands the assistant a default label.
    assert not re.search(r"\b(assume|default to|treat it as)\b", section, flags=re.IGNORECASE), section


def test_the_track_a_path_row_points_to_that_section() -> None:
    text = SKILL.read_text(encoding="utf-8")
    row = re.search(r'^\| "Track this movie" \(a path\) \|.*$', text, flags=re.MULTILINE)
    assert row, "the 'Track this movie' row is gone"
    # "Track the comets" names the marker. The row says what marker_mode does;
    # the section says it skips the judgement.
    assert "`marker_mode` names the label (No label named, below)" in row.group(0)
    assert "only when the person named" not in row.group(0)
    assert "`marker_mode` names the label and skips it" in _section(text)
    assert text.index("## No label named") < text.index("## Facts")


def test_the_skill_loads_before_any_repository_document() -> None:
    # The description, which decides when the skill loads, puts the skill
    # before AGENTS.md, the README and docs/; the opening says those documents
    # are for changing mtrack, so tracking needs none of them.
    text = SKILL.read_text(encoding="utf-8")
    front = " ".join(text.split("\n---\n", 1)[0].split())
    assert "Load it before AGENTS.md, a README or docs/" in front, front
    opening = " ".join(text.split("# Microtubule tracking with mtrack", 1)[1].split("## Route", 1)[0].split())
    assert "AGENTS.md, README and docs/ are for changing mtrack" in opening, opening


def test_the_description_names_questions_about_a_microscope_file() -> None:
    # The description names the words of "pixel size of this Leica file" and
    # "inspect this Nikon file", so such questions load the skill.
    front = " ".join(SKILL.read_text(encoding="utf-8").split("\n---\n", 1)[0].split())
    for words in ("pixel size", "frame interval", "images a microscope file", "Leica", "Nikon", "ImageJ and Fiji",
                  "changing mtrack itself"):
        assert words in front, (words, front)

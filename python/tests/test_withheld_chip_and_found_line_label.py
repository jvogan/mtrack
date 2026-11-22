"""Two labels a reader saw without their meaning.

The gallery's status chip said only "Withheld"; it now adds the first clause
of the growth rate's reason when that clause is 6 words or fewer, and keeps
the full line in its title. A kymograph line mtrack found itself was labelled
"Auto ROI 1"; it is now "Line A (found by mtrack)", or "(along comet tracks)" when
the line follows tracked comets.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import mtrack

PACKAGE = Path(mtrack.__file__).parent


def _withheld_why_source() -> str:
    page = (PACKAGE / "_gallery.html").read_text(encoding="utf-8")
    match = re.search(r"^const withheldWhy = d => \{\n.*?^\};\n", page, re.S | re.M)
    assert match, "the gallery page has no withheldWhy helper"
    assert "withheldWhy(d)" in page.split("function trustChip(d)", 1)[1].split("\n}\n", 1)[0]
    return match.group(0)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_withheld_chip_shows_a_short_first_clause():
    lines = {
        "Growth rate withheld: comets too close to follow; image faster.": "comets too close to follow",
        "Growth rate withheld: pixel size unknown; supply it to get µm/min.": "pixel size unknown",
        "Growth rate withheld: stage drift (not removed), re-run.": "stage drift",
        # 8 words: the chip stays "Withheld".
        "Growth rate withheld: comets move too far between frames to follow, and leave this plane.": "",
        "Growth rate withheld.": "",
    }
    script = _withheld_why_source() + (
        "const lines = " + json.dumps(list(lines)) + ";\n"
        "console.log(JSON.stringify(lines.map(line => withheldWhy({trust: {growth_rate: {line}}}))));\n"
        "console.log(JSON.stringify([withheldWhy({}), withheldWhy({trust: null})]));\n"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.splitlines()
    assert json.loads(out[0]) == list(lines.values())
    assert json.loads(out[1]) == ["", ""]


def test_a_line_mtrack_found_is_named_in_words():
    source = (PACKAGE / "kymograph.py").read_text(encoding="utf-8")
    assert '"(along comet tracks)" if line_method == "comet_traffic" else "(found by mtrack)"' in source
    assert 'f"Line {_letter(index)} "' in source
    assert "Auto ROI" not in source

"""The regions page shows where comets disappear above the growth table, in
the colours regions.png gives each region, with no text under 13 px
(yW findings 2 and 13)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from mtrack import dynamics, events, region_viewer


def _template() -> str:
    return region_viewer.template_text()


def test_disappearance_rows_come_before_the_growth_table():
    page = _template()
    assert page.index('id="disappearance"') < page.index('id="growth-by-region"')
    for column in ("Rate", "Vanished comets", "Status"):
        assert f">{column}<" in page
    assert "D.disappearance||R.disappearance" in page


def test_region_colours_match_the_picture():
    found = re.search(r"const PALETTE=(\[\[.*?\]\]);", _template())
    assert found
    rgb = [[int(h[i:i + 2], 16) for i in (1, 3, 5)] for h in events.REGION_COLOURS]
    assert json.loads(found.group(1)) == rgb


def test_no_text_under_13_px():
    sizes = [float(size) for size in re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", _template())]
    sizes += [float(size) for size in re.findall(r"--mt-t-[a-z]+:\s*(\d+(?:\.\d+)?)px", _template())]
    assert sizes and min(sizes) >= 13


def test_the_reply_first_line_sits_under_the_title():
    """The page opens with the reply's answer, as the kymograph page does (aL finding 6)."""
    page = _template()
    assert page.index('id="title"') < page.index('id="answer"') < page.index('id="source"')
    assert "(D.disappearance||R.disappearance||{}).first_line" in page
    assert "setText('answer',text)" in page


def test_the_rate_tooltip_names_the_recorded_cutoff():
    """A report that printed "seventh detection" had a tooltip saying "fifth"."""
    page = _template()
    assert "fifth detection" not in page
    assert "$('dis-rate-col').title='Vanished comets per minute of '+exposure(DIS.qualifying_detections);" in page
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required to run the page's wording")
    defs = "\n".join(re.search(rf"^const {name}=.*$", page, re.M).group(0)
                     for name in ("ORDINAL", "ordinal", "exposure"))
    cases = [None, 0, 5, 7, 12, 13, 21, 22, 111, 112, True, 5.5]
    script = defs + f"\nprocess.stdout.write(JSON.stringify({json.dumps(cases)}.map(exposure)));"
    shown = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
    assert shown == [dynamics.ending_rate_exposure(n) for n in cases]

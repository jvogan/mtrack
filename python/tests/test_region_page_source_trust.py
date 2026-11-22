"""The region page carries the source growth-rate status in ``source_growth_trust``.
Check the value from ``qc.trust``. ``viewer/region-smoke.mjs`` checks the rendered
status.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re

import numpy as np
import pandas as pd

from mtrack.region_viewer import write_html
from mtrack.regions import assign_regions
from mtrack.types import Calibration, Movie, Result, SourceMeta

LINE = "Growth rate withheld: pixel size unknown; supply it to get µm/min."


def _fixture():
    rng = np.random.default_rng(7)
    shape = (4, 32, 48)
    movie = Movie(rng.normal(10, 2, shape).astype(np.float32),
                  calib=Calibration(pixel_size_um=.2, frame_interval_s=2, source="user"),
                  meta=SourceMeta(filename="movie.tif", sha256="a" * 64, effective_axes="TYX",
                                  axis_interpretation_source="user"))
    points = pd.DataFrame({"track_id": [0] * 4 + [1] * 4, "frame": list(range(4)) * 2,
                           "y_px": [12.] * 4 + [22.] * 4, "x_px": [10., 11., 12., 13., 33., 34., 35., 36.],
                           "det_id": list(range(8)), "gap": [False] * 8})
    result = Result(source=deepcopy(movie.meta), calib=deepcopy(movie.calib), points=points,
                    params={"measurement_contract": {"marker_mode": "comet"}})
    labels = np.zeros(shape[1:], dtype=np.uint16)
    labels[4:20, 4:22] = 1
    labels[18:30, 27:44] = 2
    return result, movie, labels


#: A withheld entry names its reason; one withheld with no reason is a block
#: the pages cannot read.
REASON = {"code": "pixel_size_unknown", "source": "calibration",
          "reason": "Pixel size unknown; supply it to get µm/min."}


def _trust(status, line):
    entry = {"status": status, "blocking": [REASON] if status == "withheld" else [],
             "caveats": [], "line": line}
    return {"growth_rate": entry, "event_rates": dict(entry), "routine_notes": []}


def _payload(path):
    text = path.read_text(encoding="utf-8")
    raw = re.search(r'<script id="mtrack-region-data" type="application/json">(.*?)</script>', text, re.S).group(1)
    return json.loads(raw)


def test_source_growth_trust_copies_the_status_and_line():
    from mtrack.regions import source_growth_trust

    result, _movie, _labels = _fixture()
    result.qc["trust"] = _trust("withheld", LINE)
    assert source_growth_trust(result) == {"status": "withheld", "line": LINE,
                                           "calibration_blocked": True, "path_speed_shown": True}
    result.qc.pop("trust")
    assert source_growth_trust(result) is None


def test_the_page_carries_the_source_status_and_the_report_does_not(tmp_path):
    result, movie, labels = _fixture()
    before = assign_regions(result, labels)
    result.summary["growth_rate_um_min"] = {"median": 12.8}
    result.qc["trust"] = _trust("withheld", LINE)
    payload = _payload(write_html(result, labels, tmp_path / "page.html", movie=movie))
    assert payload["source_growth_trust"] == {"status": "withheld", "line": LINE,
                                              "calibration_blocked": True, "path_speed_shown": True}
    # The exported report (mtrack.regions.v1) gains no field.
    assert "source_growth_trust" not in json.dumps(payload["report"])
    assert sorted(payload["report"]) == sorted(before)


def test_the_page_carries_the_reportable_whole_field_median(tmp_path):
    result, movie, labels = _fixture()
    line = "Growth rate usable with caveats: median 12.8 µm/min."
    result.qc["trust"] = _trust("usable_with_caveats", line)
    result.summary["growth_rate_um_min"] = {"median": 12.804}
    payload = _payload(write_html(result, labels, tmp_path / "page.html", movie=movie))
    assert payload["source_growth_trust"] == {
        "status": "usable_with_caveats", "line": line, "median": 12.804,
        "calibration_blocked": False, "path_speed_shown": True,
    }
    assert "growth_rate_um_min" not in payload["report"]["summary"]


def test_a_result_without_trust_gives_a_null_status(tmp_path):
    result, movie, labels = _fixture()
    assert "trust" not in result.qc
    payload = _payload(write_html(result, labels, tmp_path / "old.html", movie=movie))
    assert payload["source_growth_trust"] is None


def test_an_unreadable_trust_block_is_not_read_as_an_old_file():
    """A block that fails the shared rule was read as "no record" and the
    regional medians printed under the old banner (rd-pages B2). It now gives
    the status "unreadable", which hides every regional median, for the same
    files the tracking page and the gallery call unreadable."""
    from mtrack.regions import source_growth_trust

    result, _movie, _labels = _fixture()
    for edit in (
        lambda t: t["growth_rate"].update(blocking=[]),
        lambda t: t["event_rates"].update(status="provisional"),
        lambda t: t.pop("routine_notes"),
        lambda t: t["growth_rate"].update(status="usable"),
    ):
        trust = _trust("withheld", LINE)
        edit(trust)
        result.qc["trust"] = trust
        got = source_growth_trust(result)
        assert got["status"] == "unreadable", got
        assert got["line"].startswith("Status unreadable: ") and "predates" not in got["line"]
    result.qc["trust"] = "usable"
    assert source_growth_trust(result)["status"] == "unreadable"


#: A trust block without a ``next_step`` field on either quantity.
LEGACY_TRUST = {
    "growth_rate": {
        "status": "usable_with_caveats", "blocking": [],
        "caveats": [{"code": "few_tracks", "source": "flag",
                     "reason": "Too few tracks for reliable statistics; pool more cells or fields of view first."}],
        "line": "Growth rate usable with caveats: median 14.33 µm/min (IQR 12.57–16.64), "
                "4 segments from 4 tracks; too few tracks for reliable statistics; "
                "pool more cells or fields of view first (+1 more).",
    },
    "event_rates": {
        "status": "usable_with_caveats", "blocking": [],
        "caveats": [{"code": "segments_from_comets", "source": "flag",
                     "reason": "EB comets mark growing ends only; a vanished comet is not necessarily a catastrophe."}],
        "line": "Comet-disappearance rates usable with caveats: 2.14 unexplained endings and "
                "0 back-gap reappearances per minute of growth; too few tracks for reliable "
                "statistics; pool more cells or fields of view first (+4 more).",
    },
    "routine_notes": ["many_short_tracks"],
}


def test_a_block_written_before_next_step_keeps_its_status():
    """Requiring ``next_step`` made every result written before it read
    "Status unreadable" on the gallery and the region page, while the tracking
    page printed its status. Both readers now give the stored status."""
    from mtrack import trust
    from mtrack.gallery import read_trust_block
    from mtrack.regions import source_growth_trust

    qc = {"trust": deepcopy(LEGACY_TRUST), "trust_rules_revision": 2}
    state, block, problem = read_trust_block(qc)
    assert (state, problem) == ("present", "")
    assert block["growth_rate"]["status"] == "usable_with_caveats"
    result, _movie, _labels = _fixture()
    result.qc.update(deepcopy(qc))
    assert source_growth_trust(result) == {
        "status": "usable_with_caveats", "line": LEGACY_TRUST["growth_rate"]["line"],
        "calibration_blocked": False, "path_speed_shown": True,
    }
    # At the current revision a block without next_step is still not current:
    # it is reassessed, so the CLI can print the stored instruction unguarded.
    current = {"trust": deepcopy(LEGACY_TRUST), "trust_rules_revision": trust.TRUST_RULES_REVISION}
    assert trust.current_trust_block(current) is None


def test_a_next_step_that_is_not_text_is_refused():
    from mtrack import trust
    from mtrack.gallery import read_trust_block

    for value in (None, 3, ["re-run"], {"text": "re-run"}):
        block = deepcopy(LEGACY_TRUST)
        block["event_rates"]["next_step"] = value
        assert not trust.is_trust_block(block), value
        assert read_trust_block({"trust": block})[0] == "unreadable", value
    block = deepcopy(LEGACY_TRUST)
    for quantity in trust.QUANTITIES:
        block[quantity]["next_step"] = "re-run with --correct-drift."
    assert trust.is_trust_block(block)
    assert trust.current_trust_block(
        {"trust": block, "trust_rules_revision": trust.TRUST_RULES_REVISION}) == block


def test_path_speed_is_hidden_beside_a_rate_withheld_for_more_than_calibration():
    """The region page printed "Path speed 14.6 µm/min" beside a source growth
    rate withheld for crowding; the tracking page and the gallery hide it.
    A rate withheld only for its calibration keeps its px/frame speeds."""
    from mtrack.regions import source_growth_trust

    result, _movie, _labels = _fixture()
    crowding = {"code": "linking_too_permissive", "source": "flag", "reason": "Crowded."}
    for blocking, shown in (([REASON], True), ([crowding], False), ([REASON, crowding], False)):
        trust = _trust("withheld", LINE)
        trust["growth_rate"]["blocking"] = blocking
        result.qc["trust"] = trust
        assert source_growth_trust(result)["path_speed_shown"] is shown, blocking
    result.qc["trust"] = _trust("usable", "Growth rate usable.")
    assert source_growth_trust(result)["path_speed_shown"] is True
    result.qc["trust"] = "usable"
    assert source_growth_trust(result)["path_speed_shown"] is False

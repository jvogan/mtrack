"""After a geometry edit the QC sentences say dynamics were withheld.

Rates stay withheld when the result lacks a recorded fitting setting.
``segments_from_comets`` and the verdict must not give the reason as
"no segments were produced", which describes a run whose segmentation found
nothing. They name the real cause: the geometry edit.
"""

from __future__ import annotations

import copy

import pytest

import mtrack
from mtrack import curation, synth

AT = "2026-11-12T09:00:00Z"
PERSON = {"kind": "human", "name": "Reviewer"}


@pytest.fixture(scope="module")
def tracked() -> mtrack.Result:
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    result = mtrack.track(movie, compute_hash=False)
    assert result.segments is not None and len(result.segments) > 0
    return result


def _curated(result: mtrack.Result, ops: list[dict]) -> mtrack.Result:
    log = curation.new_curation(result, curator="Reviewer", created_at=AT)
    edited = curation.add_operations(result, log, ops, author=PERSON, at=AT)
    return curation.apply_curation(result, edited.document)


def _message(result: mtrack.Result, code: str) -> str:
    return next(f.message for f in result.flags if f.code == code)


def test_geometry_edit_sentences_name_the_edit(tracked: mtrack.Result) -> None:
    tracked = copy.deepcopy(tracked)
    del tracked.params["dynamics"]["penalty_scale"]
    tracked.segments.attrs = {}
    points = tracked.points.sort_values(["track_id", "frame"])
    track_id = int(points["track_id"].iloc[0])
    row = points[points["track_id"] == track_id].iloc[2]
    cur = _curated(tracked, [{
        "op": "move_point", "track_id": track_id, "frame": int(row["frame"]),
        "y_px": round(float(row["y_px"]) + 0.3, 4), "x_px": float(row["x_px"]),
    }])
    assert cur.summary["dynamics"]["status"] == "stale_after_geometry_curation"
    assert cur.summary["growth_rate_um_min"] is None
    comets = _message(cur, "segments_from_comets")
    assert "produced no segments" not in comets
    assert "Geometry edits withheld dynamics, not zero" in comets
    # The message names the edit in words, not by its status code.
    assert "stale_after_geometry_curation" not in comets
    assert "status=" not in comets
    verdict = cur.qc["verdict"]
    assert "no segments were produced" not in verdict
    assert "the growth rate was withheld, not measured" in verdict


def test_status_only_curation_keeps_measured_wording(tracked: mtrack.Result) -> None:
    other = int(tracked.track_stats["track_id"].iloc[1])
    cur = _curated(tracked, [{"op": "reject_track", "track_id": other}])
    assert (cur.summary.get("dynamics") or {}).get("status") != "stale_after_geometry_curation"
    comets = _message(cur, "segments_from_comets")
    # After the plain opening sentence, the measured wording.
    assert comets.split(". ", 1)[1].startswith("Measured ")
    # The verdict opens with the trust lines, which may withhold a rate for
    # their own reasons; what must not appear is the geometry-edit wording.
    assert "the growth rate was withheld, not measured" not in cur.qc["verdict"]
    assert "stale_after_geometry_curation" not in cur.qc["verdict"]

"""Biology rows after a review, at the movie's ends, and with no comets.

Known-truth tracks: straight comets with every detection found, so each row
has an exact expected value.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mtrack import biology, curation, dynamics
from mtrack.link import track_statistics
from mtrack.types import Calibration, Result, SourceMeta

SHAPE = (256, 1024)


def _result(spans, *, n_frames=40, dt=1.0, px=0.1, max_gap=2, drop=()):
    """One straight comet per span ``(first, last, y, x0, vx px/frame)``.

    ``drop`` lists frames whose detections were missed (no point, no detection).
    """
    points, segs = [], []
    for tid, (a, b, y, x, vx) in enumerate(spans):
        for k in range(a, b + 1):
            if k in drop:
                continue
            points.append(dict(track_id=tid, frame=k, y_px=float(y), x_px=float(x + vx * (k - a)),
                               gap=False, det_id=len(points)))
        last = max(k for k in range(a, b + 1) if k not in drop)
        speed = abs(vx) * px / dt * 60
        segs.append(dict(track_id=tid, segment_index=0, kind="growth", start_frame=a, end_frame=last,
                         duration_s=(last - a) * dt, length_um=speed * (last - a) * dt / 60,
                         speed_um_min=speed, r2=1.0, backward=False))
    pts, seg = pd.DataFrame(points), pd.DataFrame(segs)
    cal = Calibration(pixel_size_um=px, frame_interval_s=dt, source="user")
    dynamics.attach_dynamics_metadata(seg, dict(
        comet_mode=True, min_track_frames=5, min_segment_frames=3, min_phase_intervals=2,
        n_backward_gaps=0, orientation_source="net_displacement", max_internal_gap_frames=max_gap))
    stats = track_statistics(pts, cal)
    summary = dynamics.compute_summary(pts, stats, seg, cal, comet_mode=True, n_frames=n_frames,
                                       shape_yx=SHAPE, min_track_length_frames=5,
                                       max_gap_frames=max_gap, n_detections=len(pts))
    result = Result(
        source=SourceMeta(filename="known-truth.tif", n_frames=n_frames,
                          height_px=SHAPE[0], width_px=SHAPE[1]),
        calib=cal, points=pts, segments=seg, detections=pts[["frame", "y_px", "x_px", "det_id"]].copy(),
        track_stats=stats, summary=summary,
        params={"measurement_contract": {"marker_mode": "comet", "dynamics_status": "measured"},
                "dynamics": dict(seg.attrs["mtrack_dynamics"])})
    return result


def _rows(result):
    return biology.measure(result, cell_mask=np.ones(SHAPE, bool), n_boot=20)["measurements"]


def _reviewed(result, operations, **kwargs):
    log = curation.new_curation(result, curator="Reviewer")
    document = curation.add_operations(result, log, operations).document
    return curation.apply_curation(result, document, **kwargs)


# B1 ------------------------------------------------------------------------ #

def _kept_and_rejected():
    # 30 comets at 6 µm/min kept; 60 at 12 µm/min that the review rejects.
    # Both start after the 2-frame censoring window and end before it.
    spans = [(4, 14, 20.0 + i * 4, 40.0, 1.0) for i in range(30)]
    spans += [(5, 25, 20.0 + i * 2, 140.0, 2.0) for i in range(60)]
    return _result(spans)


def test_tracks_rejected_in_review_are_not_new_comets():
    base = _kept_and_rejected()
    rejects = [{"op": "reject_track", "track_id": i} for i in range(30, 90)]
    kept = _rows(_reviewed(base, rejects))
    dropped = _rows(_reviewed(base, rejects, drop_rejected=True))
    assert kept["appearance_rate"]["n"]["new_tracks"] == 30
    assert kept["appearance_rate"]["value"] == pytest.approx(dropped["appearance_rate"]["value"])
    for key in ("growth_speed", "growth_lifetime", "growth_length", "orientation"):
        assert kept[key]["n"]["tracks"] == 30, key
        assert kept[key]["value"] == pytest.approx(dropped[key]["value"]), key
    assert kept["growth_speed"]["value"] == pytest.approx(6.0)


def test_rows_say_so_when_an_edit_left_the_growth_unmeasured():
    # The split cannot be re-fitted here (the result has no fitting settings),
    # so curation withholds every growth number; new comets must not read 0.
    base = _kept_and_rejected()
    split = [{"op": "split_track", "track_id": i, "at_frame": 9, "new_track_id": 100 + i} for i in range(30)]
    rows = _rows(_reviewed(base, split))
    for key in ("appearance_rate", "growth_speed", "growth_lifetime", "growth_length"):
        assert rows[key]["value"] is None, key
        assert rows[key]["not_measurable"] == biology.NOT_REMEASURED, key


# B2 ------------------------------------------------------------------------ #

def test_lifetimes_censor_comets_alive_at_the_end_as_the_disappearance_rate_does():
    # 30 comets grow from frame 10 to the end of a 61-frame movie; frames 59 and
    # 60 are missed, so each is last seen at 58, inside the linker's 2-frame gap.
    result = _result([(10, 60, 20.0 + i, 50.0, 2.0) for i in range(30)], n_frames=61, drop={59, 60})
    assert result.summary["dynamics"]["catastrophe"]["terminations"]["movie_end"] == 30
    rows = _rows(result)
    for key in ("growth_lifetime", "growth_length"):
        assert rows[key]["value"] is None, key
        assert rows[key]["n"]["censored"] == 30, key
    assert rows["growth_lifetime"]["censoring_window_frames"] == 2


def test_the_censoring_window_applies_at_both_ends_and_nowhere_else():
    # First seen at frame 2 (inside the window) or last seen at 57 (inside it):
    # censored. First seen at 3 and last seen at 56: seen from start to end.
    spans = [(2, 20, 20.0, 50.0, 1.0), (40, 57, 30.0, 50.0, 1.0), (3, 13, 40.0, 50.0, 1.0),
             (30, 56, 50.0, 50.0, 1.0)]
    rows = _rows(_result(spans, n_frames=60))
    life = rows["growth_lifetime"]
    assert life["n"] == {"segments": 2, "tracks": 2, "censored": 2}
    assert sorted(life["values"]) == [10.0, 26.0]
    table = biology.format_table({"measurements": rows, "source": {}})
    assert "2 segments seen start to end" in table


# B3 ------------------------------------------------------------------------ #

def _empty(detections_present):
    from mtrack.types import DETECTION_COLUMNS, POINT_COLUMNS

    return Result(
        source=SourceMeta(filename="noise.tif", n_frames=12, height_px=48, width_px=48),
        calib=Calibration(pixel_size_um=0.2, frame_interval_s=1.0, source="user"),
        points=pd.DataFrame(columns=list(POINT_COLUMNS)),
        detections=pd.DataFrame(columns=list(DETECTION_COLUMNS)),
        detections_present=detections_present,
        summary={"min_track_length_frames": 5, "dynamics": {"comet_mode": True}})


def test_a_movie_with_no_detections_has_a_density_of_zero_and_says_why():
    m = biology.measure(_empty(True), cell_mask=np.ones((48, 48), bool), n_boot=20)["measurements"]
    density = m["comet_density"]
    assert density["value"] == 0.0
    assert density["caveats"] == [biology.NONE_DETECTED]
    assert "track again" not in str(density)
    assert m["appearance_rate"]["value"] == 0.0


def test_a_result_stored_without_detections_still_asks_for_them():
    m = biology.measure(_empty(False), cell_mask=np.ones((48, 48), bool), n_boot=20)["measurements"]
    assert m["comet_density"]["value"] is None
    assert "stored without its detections" in m["comet_density"]["not_measurable"]


# B4 ------------------------------------------------------------------------ #

def test_the_disappearance_caption_allows_a_low_reading_when_the_ending_rate_falls():
    # Gamma(0.5) lifetimes, mean 15 s: the ending rate falls with comet age and
    # the long-run rate is 4 per min. The estimate reads low (2.80 at 3,000 comets).
    rng = np.random.default_rng(117)
    births = rng.uniform(-75.0, 240.0, 3000)
    lives = rng.gamma(0.5, 30.0, 3000)
    spans = []
    for birth, life in zip(births, lives):
        a = max(0, int(np.ceil(birth / 2.0)))
        b = min(120, int(np.ceil((birth + life) / 2.0)) - 1)
        if b - a + 1 >= 5:
            spans.append((a, b, 64.0, 50.0, 2.0))
    result = _result(spans, n_frames=121, dt=2.0)
    entry = _rows(result)["comet_disappearance"]
    assert entry["value"] < 0.8 * 4.0
    assert "low if it falls" in entry["definition"]
    assert "20-80% high when lifetimes are not exponential" not in entry["definition"]


# B6 ------------------------------------------------------------------------ #

def test_spots_outside_the_cell_from_another_detector_are_named_not_the_outline():
    # 30 comets (330 spots) inside an outline drawn round them; 40 spots far outside it.
    spans = [(4, 14, 20.0 + i * 4, 40.0, 1.0) for i in range(30)]
    result = _result(spans)
    outside = pd.DataFrame({"frame": [5] * 40, "y_px": [5.0 + 6 * i for i in range(40)],
                            "x_px": [900.0] * 40, "det_id": range(10_000, 10_040)})
    result.detections = pd.concat([result.detections, outside], ignore_index=True)
    mask = np.zeros(SHAPE, bool)
    mask[15:142, 32:59] = True
    own = biology.measure(result, cell_mask=mask, n_boot=20)["cell_outline"]["check"]
    assert own["reason"] == "11% of comets lie outside it, so it misses cell"
    result.params["detect"] = {"source": "external", "detector": {"name": "nn-spots", "version": "2"}}
    supplied = biology.measure(result, cell_mask=mask, n_boot=20)["cell_outline"]["check"]
    assert supplied["reason"] == ("11% of the spots from nn-spots lie outside it, so they are false "
                                  "or it misses cell")


def test_the_density_leaves_out_the_spots_of_rejected_tracks():
    base = _kept_and_rejected()
    rejects = [{"op": "reject_track", "track_id": i} for i in range(30, 90)]
    kept = _rows(_reviewed(base, rejects))["comet_density"]
    # 30 kept comets in frames 4-14 (11 frames x 30 = 330 spots), so the median
    # over 40 frames is 0; the 60 rejected comets in frames 5-25 would make it positive.
    assert kept["n"]["comets_counted"] == 330
    assert kept["value"] == 0.0
    assert kept["rejected_spots_left_out"] == 60 * 21
    doc = biology.measure(_reviewed(base, rejects), cell_mask=np.ones(SHAPE, bool), n_boot=20)
    assert "spots of rejected tracks left out" in biology.format_table(doc)


def test_comets_that_leave_the_field_are_censored_for_lifetime_and_length():
    # 20 comets end inside the field after 10 frames; 20 run out of its right
    # edge after 10 frames, so their growth went on outside and is censored.
    w = SHAPE[1]
    spans = [(5, 15, 20.0 + 4 * i, 40.0, 1.0) for i in range(20)]
    spans += [(5, 15, 22.0 + 4 * i, w - 21.0, 2.0) for i in range(20)]
    m = _rows(_result(spans))
    for key in ("growth_lifetime", "growth_length"):
        assert m[key]["n"]["segments"] == 20, key
        assert m[key]["n"]["censored"] == 20, key
    assert m["growth_lifetime"]["value"] == pytest.approx(10.0)
    assert m["growth_length"]["value"] == pytest.approx(1.0)
    assert "20 entering or leaving the field at its edge" in m["growth_lifetime"]["note"]

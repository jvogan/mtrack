"""The growth-rate and comet event-rate estimators on hand-computed tables.

docs/SCIENCE.md §2.1 and §2.4 define them: the growth rate counts growth
segments with at least the track minimum of real detections, and the comet
termination rate is the left-truncated discrete hazard over the intervals a
counted ending was possible in.
"""

from __future__ import annotations

import math

import pandas as pd
import pytest

from mtrack import dynamics
from mtrack.types import Calibration

CAL = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
ATTRS = {
    "comet_mode": True,
    "min_segment_frames": 3,
    "min_track_frames": 4,
    "min_phase_intervals": 2,
    "max_internal_gap_frames": 0,
    "n_backward_gaps": 0,
    "n_forward_gaps": 0,
}


def _points(tracks: dict[int, list[tuple[int, float, float, bool]]]) -> pd.DataFrame:
    rows = [
        {"track_id": tid, "frame": f, "y_px": y, "x_px": x, "gap": gap}
        for tid, pts in tracks.items()
        for f, y, x, gap in pts
    ]
    return pd.DataFrame(rows)


def _segments(rows: list[tuple[int, int, str, int, int, float]], cal=CAL) -> pd.DataFrame:
    out = []
    for tid, idx, kind, a, b, speed in rows:
        dur = (b - a) * cal.frame_interval_s
        out.append(
            {
                "track_id": tid, "segment_index": idx, "kind": kind,
                "start_frame": a, "end_frame": b, "duration_s": dur,
                "length_um": speed * dur / 60.0, "speed_um_min": speed,
                "r2": 1.0, "backward": False,
            }
        )
    seg = pd.DataFrame(out)
    seg.attrs["mtrack_dynamics"] = dict(ATTRS)
    return seg


def test_short_growth_pieces_leave_the_rate_and_are_reported_beside_it():
    # Track 0: a 3-point growth piece at 30, a pause, then 11 points at 12.
    # Track 1: 10 points at 18. Track 2: frames 0..4 with frame 2 gap-filled,
    # so its 5-frame growth segment has only 4 real detections.
    pts = _points(
        {
            0: [(f, 50.0, 50.0 + f, False) for f in range(21)],
            1: [(f, 80.0, 50.0 + f, False) for f in range(10)],
            2: [(f, 20.0, 50.0 + f, f == 2) for f in range(5)],
        }
    )
    seg = _segments(
        [
            (0, 0, "growth", 0, 2, 30.0),
            (0, 1, "pause", 2, 10, 0.2),
            (0, 2, "growth", 10, 20, 12.0),
            (1, 0, "growth", 0, 9, 18.0),
            (2, 0, "growth", 0, 4, 40.0),
        ]
    )
    s = dynamics.compute_summary(
        pts, None, seg, CAL, comet_mode=True, n_frames=60, min_track_length_frames=5
    )
    g = s["growth_rate_um_min"]
    assert g["n"] == 2
    assert g["median"] == pytest.approx(15.0)
    assert g["n_tracks_contributing"] == 2
    d = s["dynamics"]["growth_rate"]
    assert d["min_observations"] == 5
    assert d["min_observations_source"] == "linker_min_track_length_frames"
    assert d["n_short_segments_excluded"] == 2
    assert d["short_segments_median_um_min"] == pytest.approx(35.0)
    assert d["all_segments_median_um_min"] == pytest.approx(24.0)  # 12 18 30 40
    # Durations 20 s at 12 and 18 s at 18: half of the 38 s is reached at 12.
    assert d["time_weighted_median_um_min"] == pytest.approx(12.0)
    # (4.0 + 5.4) µm over 38 s.
    assert d["pooled_um_min"] == pytest.approx(9.4 / (38.0 / 60.0))
    # Without the linker's minimum the segmentation's own (4) applies, and the
    # gap-filled point still does not count: track 2's piece has 4 real points.
    s4 = dynamics.compute_summary(pts, None, seg, CAL, comet_mode=True, n_frames=60)
    assert s4["dynamics"]["growth_rate"]["min_observations"] == 4
    assert s4["growth_rate_um_min"]["n"] == 3
    assert s4["growth_rate_um_min"]["median"] == pytest.approx(18.0)


def test_weighted_median_takes_the_value_where_half_the_weight_is_reached():
    wm = dynamics._weighted_median
    assert wm([10.0, 20.0, 30.0], [1.0, 1.0, 4.0]) == 30.0
    assert wm([10.0, 20.0, 30.0], [3.0, 1.0, 2.0]) == 15.0  # exactly half at 10
    assert wm([5.0], [2.0]) == 5.0
    assert wm([], []) is None


def test_bridging_stops_at_a_backward_comet_interval():
    assert dynamics._bridge(["growth", "pause", "shrink"]) == ["growth", "growth", "shrink"]
    assert dynamics._bridge(["growth", "backward", "pause"]) == [
        "growth", "backward", "pause"
    ]
    assert dynamics._bridge(["pause", "growth", "pause"]) == ["pause", "growth", "growth"]


def test_field_edge_band_is_judged_at_the_start_of_each_interval():
    """Two comets moving 2 px per frame toward the left edge (border 5 px).

    A: x = 14, 12, 10, 8, 6, 4 (frames 0..5); its last point is in the band,
    so it is a field-edge ending. B: x = 14 .. 6 (frames 0..4), an interior
    ending. Both qualify at their 5th detection (frame 4, x = 6). Interval
    (4, 5) starts at x = 6, outside the band, so it is at risk in both
    estimates even though it ends inside the band.

    excluding_border: B ends (1), A's crossing survives (1): h = 1/2.
    upper: both end (2), plus A's surviving interval (1): h = 2/3.
    """
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")
    pts = _points(
        {
            0: [(f, 50.0, 14.0 - 2 * f, False) for f in range(6)],
            1: [(f, 60.0, 14.0 - 2 * f, False) for f in range(5)],
        }
    )
    seg = _segments(
        [(0, 0, "growth", 0, 5, 12.0), (1, 0, "growth", 0, 4, 12.0)], cal=cal
    )
    s = dynamics.compute_summary(
        pts, None, seg, cal, comet_mode=True, n_frames=40, shape_yx=(100, 100),
        min_track_length_frames=5, max_gap_frames=0,
    )
    risk = s["dynamics"]["catastrophe"]["risk_set"]
    assert risk["qualifying_detections"] == 5
    assert risk["n_events_upper"] == 2
    assert risk["n_events_excluding_border"] == 1
    assert risk["intervals_at_risk_upper"] == 3
    assert risk["intervals_at_risk_excluding_border"] == 2
    fc = s["catastrophe_freq_per_min"]
    assert fc["excluding_border_terminations"] == pytest.approx(-math.log(0.5) * 60.0)
    assert fc["upper"] == pytest.approx(-math.log(1.0 / 3.0) * 60.0)
    assert fc["unexplained_termination_rate"] == fc["upper"]


def test_an_ending_before_any_surviving_interval_gives_no_rate():
    # One track of exactly 5 detections that ends: its only trial ends it,
    # h = 1, and the constant-hazard estimate is infinite, so none is given.
    pts = _points({0: [(f, 50.0, 50.0 + 2 * f, False) for f in range(5)]})
    seg = _segments([(0, 0, "growth", 0, 4, 6.0)])
    s = dynamics.compute_summary(
        pts, None, seg, CAL, comet_mode=True, n_frames=40, shape_yx=(256, 256),
        min_track_length_frames=5, max_gap_frames=0,
    )
    assert s["dynamics"]["catastrophe"]["risk_set"]["intervals_at_risk_upper"] == 1
    assert s["catastrophe_freq_per_min"]["upper"] is None
    legacy = s["dynamics"]["catastrophe"]["events_over_all_growth_time"]
    assert legacy["upper_per_min"] == pytest.approx(1 / (8.0 / 60.0))


def test_a_constant_hazard_is_recovered_at_4_s_frames():
    """Exponential comet lifetimes at 1.2/min, sampled every 4 s for 150 frames.

    Births are uniform in time, a track is kept with 5 detections, and tracks
    seen in the last frame are censored. The left-truncated estimate must
    recover the hazard (about 1,000 endings, so a 3-SE band is about 9%); the
    old events-over-all-growth-time figure reads about 24% low here.
    """
    import numpy as np

    rng = np.random.default_rng(20261116)
    dt, n_frames, f = 4.0, 150, 1.2
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=dt, source="user")
    rows, segs = [], []
    tid = 0
    for _ in range(2500):
        t0 = rng.uniform(-120.0, n_frames * dt)
        t1 = t0 + rng.exponential(60.0 / f)
        ks = np.arange(
            math.ceil(max(t0, 0.0) / dt),
            math.floor(min(t1, (n_frames - 1) * dt) / dt) + 1,
        )
        if ks.size < 5:
            continue
        for k in ks:
            rows.append((tid, int(k), 500.0, 500.0 + 0.5 * float(k), False))
        segs.append((tid, 0, "growth", int(ks[0]), int(ks[-1]), 6.0))
        tid += 1
    pts = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px", "gap"])
    seg = _segments(segs, cal=cal)
    s = dynamics.compute_summary(
        pts, None, seg, cal, comet_mode=True, n_frames=n_frames,
        shape_yx=(4000, 4000), min_track_length_frames=5, max_gap_frames=0,
    )
    new = s["catastrophe_freq_per_min"]["upper"]
    old = s["dynamics"]["catastrophe"]["events_over_all_growth_time"]["upper_per_min"]
    assert s["dynamics"]["catastrophe"]["risk_set"]["n_events_upper"] > 800
    assert abs(new / f - 1.0) < 0.09, new
    assert old / f - 1.0 < -0.15, old

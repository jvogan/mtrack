"""A track's sole phase must meet min_segment_frames, like any other phase.

Four observations at frames 0-3, x = 0, 10, 20, 30 px, at 0.1 um/px and 2 s per
frame fit one 30 um/min growth phase. With min_segment_frames=10 that phase has
four real observations, fewer than the ten the caller required, so no phase is
admissible and the dynamics rates stay null. Before the minimum applied to a
lone segment, a five-frame movie reported an unexplained-termination rate of
10 per minute of growth from this one 0.1 min phase.
"""

from __future__ import annotations

import pandas as pd

from mtrack import dynamics as D
from mtrack.link import track_statistics
from mtrack.types import Calibration

CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def _points() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "track_id": [0, 0, 0, 0],
            "frame": [0, 1, 2, 3],
            "y_px": [50.0] * 4,
            "x_px": [0.0, 10.0, 20.0, 30.0],
            "det_id": [0, 1, 2, 3],
            "gap": [False] * 4,
        }
    )


def test_short_lone_phase_is_withheld_and_counted():
    seg = D.segment_tracks(_points(), CALIB, min_segment_frames=10)
    assert seg.empty
    meta = seg.attrs["mtrack_dynamics"]
    assert meta["n_tracks_segmented"] == 0
    assert meta["n_tracks_excluded_below_min_segment_frames"] == 1


def test_withheld_lone_phase_reports_no_rate():
    pts = _points()
    seg = D.segment_tracks(pts, CALIB, min_segment_frames=10, comet_mode=True)
    summary = D.compute_summary(
        pts,
        track_statistics(pts, CALIB),
        seg,
        CALIB,
        comet_mode=True,
        n_frames=5,
        shape_yx=(100, 100),
    )
    assert summary["growth_rate_um_min"] is None
    assert summary["catastrophe_freq_per_min"] is None


def test_default_minimum_still_fits_four_points():
    seg = D.segment_tracks(_points(), CALIB)
    assert len(seg) == 1
    assert seg["kind"].iloc[0] == "growth"
    assert seg.attrs["mtrack_dynamics"][
        "n_tracks_excluded_below_min_segment_frames"
    ] == 0

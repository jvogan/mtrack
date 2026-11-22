"""A gap counts as backward only when the comet reappears behind its last position.

With ``min_displacement_um=0`` the floor alone admitted a zero displacement: a
track seen at 1 um in frame 0 and again at 1 um in frame 2 counted one backward
gap. The reappearance is level with the vanishing point, not behind it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from mtrack import dynamics as D
from mtrack.types import Calibration

CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def test_stationary_gap_is_not_backward_at_zero_floor():
    frames = np.array([0.0, 2.0])
    sig_um = np.array([1.0, 1.0])
    real = np.array([True, True])
    assert D._count_backward_gaps(frames, sig_um, real, 0.0) == (0, 1)


def test_negative_gap_is_backward_at_zero_floor():
    frames = np.array([0.0, 2.0])
    real = np.array([True, True])
    assert D._count_backward_gaps(frames, np.array([1.0, 0.9]), real, 0.0) == (1, 0)


def test_floor_still_applies_to_negative_gaps():
    frames = np.array([0.0, 2.0, 4.0])
    real = np.array([True, True, True])
    # -0.3 um is below a 0.5 um floor; -0.6 um passes it.
    counts = D._count_backward_gaps(frames, np.array([1.0, 0.7, 0.1]), real, 0.5)
    assert counts == (1, 1)


def test_segment_tracks_records_no_backward_gap_for_a_level_reappearance():
    # Growth at 10 px/frame, a one-frame gap, then growth resumes from the
    # same position: zero displacement across the gap.
    x = [0.0, 10.0, 20.0, 30.0, 30.0, 40.0, 50.0, 60.0]
    frames = [0, 1, 2, 3, 5, 6, 7, 8]
    points = pd.DataFrame(
        {
            "track_id": [0] * len(x),
            "frame": frames,
            "y_px": [50.0] * len(x),
            "x_px": x,
            "det_id": list(range(len(x))),
            "gap": [False] * len(x),
        }
    )
    seg = D.segment_tracks(points, CALIB, min_displacement_um=0.0, comet_mode=True)
    meta = seg.attrs["mtrack_dynamics"]
    assert meta["n_backward_gaps"] == 0
    assert meta["n_forward_gaps"] == 1

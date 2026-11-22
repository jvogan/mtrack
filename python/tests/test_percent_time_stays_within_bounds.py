"""``percent_time`` shares stay within 0 and 100, and a whole is exactly 100.

Comet pause time is pause time minus backward time, and the two are summed in
different orders, so the difference of equal totals can come out a few ulps
below zero. The growth share then reads a few ulps above 100.
"""

from __future__ import annotations

import pandas as pd

from mtrack.dynamics import compute_summary
from mtrack.types import Calibration

_CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")
_COLUMNS = [
    "track_id", "segment_index", "kind", "start_frame", "end_frame",
    "duration_s", "length_um", "speed_um_min", "r2", "backward",
]

# Twelve comets, each one growth phase then one backward interval (seconds).
# Found by search: on these the old arithmetic gave growth 100.00000000000003
# and pause -1.46e-14.
_DURATIONS = [
    (5.3, 24.8), (20.8, 23.8), (6.6, 24.3), (6.5, 3.4), (25.8, 26.0), (26.4, 14.7),
    (8.9, 1.2), (19.7, 21.9), (25.2, 9.2), (7.2, 19.5), (24.3, 28.9), (5.4, 15.0),
]


def _segments(rows, comet_mode):
    seg = pd.DataFrame(rows, columns=_COLUMNS)
    seg.attrs["mtrack_dynamics"] = {"comet_mode": comet_mode}
    return seg


def test_comet_shares_with_only_backward_pauses_are_exactly_100_and_0() -> None:
    rows = []
    for track, (growth_s, backward_s) in enumerate(_DURATIONS):
        rows.append((track, 0, "growth", 0, 5, growth_s, 1.0, 12.0, 0.99, False))
        rows.append((track, 1, "pause", 5, 10, backward_s, -0.5, -6.0, 0.99, True))
    out = compute_summary(None, pd.DataFrame(), _segments(rows, True), _CALIB, comet_mode=True)
    assert out["dynamics"]["time_backward_comet_min"] > 0
    assert out["percent_time"]["growth"] == 100.0
    assert out["percent_time"]["pause"] == 0.0


def test_a_single_phase_is_exactly_100_percent() -> None:
    # 100 * t / t in that order gives 99.99999999999999 for t = 10 s.
    rows = [(1, 0, "growth", 0, 10, 10.0, 2.0, 12.0, 0.99, False)]
    out = compute_summary(None, pd.DataFrame(), _segments(rows, False), _CALIB)
    assert out["percent_time"]["growth"] == 100.0
    assert out["percent_time"]["pause"] == 0.0
    assert out["percent_time"]["shrink"] == 0.0

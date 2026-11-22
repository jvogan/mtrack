"""The all-pause gate judges the pauses that comet percent time reports.

In comet mode a fitted backward interval is stored as ``kind="pause"`` with
``backward=True``. Its motion was resolved, and ``percent_time`` leaves it out
as a likely mislink. The gate that decides whether an all-pause result is
observable must leave it out too, or it withholds ``percent_time`` and names
sub-threshold motion as the cause.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from mtrack.dynamics import compute_summary
from mtrack.types import Calibration

_CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")
_COLUMNS = [
    "track_id", "segment_index", "kind", "start_frame", "end_frame",
    "duration_s", "length_um", "speed_um_min", "r2", "backward",
]
_ATTRS = {
    "comet_mode": True,
    "noise_sigma_um": 0.01,
    "n_sigma_pause": 2.0,
    "min_displacement_um": 0.5,
}


def _summary(segment_rows, point_rows):
    seg = pd.DataFrame(segment_rows, columns=_COLUMNS)
    seg.attrs["mtrack_dynamics"] = dict(_ATTRS)
    pts = pd.DataFrame(point_rows, columns=["track_id", "frame", "y_px", "x_px", "gap"])
    return compute_summary(pts, pd.DataFrame(), seg, _CALIB, comet_mode=True)


def _still(track_id, frames, y, x, seed):
    rng = np.random.default_rng(seed)
    return [
        (track_id, f, y + rng.normal(0, 0.05), x + rng.normal(0, 0.05), False)
        for f in frames
    ]


def test_a_backward_interval_does_not_make_a_still_comet_unobservable() -> None:
    # Track 1 sits still for 10 s. Track 2 is one backward interval, 2 µm in 10 s.
    segments = [
        (1, 0, "pause", 0, 10, 10.0, 0.01, 0.06, 0.1, False),
        (2, 0, "pause", 0, 10, 10.0, -2.0, -12.0, 0.99, True),
    ]
    points = _still(1, range(11), 50.0, 50.0, seed=0) + [
        (2, f, 100.0, 100.0 - 2.0 * f, False) for f in range(11)
    ]
    out = _summary(segments, points)
    obs = out["dynamics"]["phase_observability"]
    assert obs["status"] == "stationary_within_measurement_floor"
    assert obs["max_pause_fitted_displacement_um"] == 0.01
    assert obs["max_raw_axis_excursion_um"] < obs["raw_excursion_floor_um"]
    assert out["percent_time"]["growth"] == 0.0
    assert out["percent_time"]["pause"] == 100.0


def test_motion_beside_a_backward_interval_is_measured_on_each_side() -> None:
    # One track: still at x=100 for 5 s, one backward jump of 2 µm, then still
    # at x=80. Each forward stretch is still, so the track's excursion must not
    # include the jump it made during the backward interval.
    segments = [
        (1, 0, "pause", 0, 5, 5.0, 0.01, 0.12, 0.1, False),
        (1, 1, "pause", 5, 10, 5.0, -2.0, -24.0, 0.99, True),
        (1, 2, "pause", 10, 15, 5.0, 0.01, 0.12, 0.1, False),
    ]
    points = (
        _still(1, range(0, 6), 50.0, 100.0, seed=1)
        + [(1, f, 50.0, 100.0 - 4.0 * (f - 5), False) for f in range(6, 10)]
        + _still(1, range(10, 16), 50.0, 80.0, seed=2)
    )
    out = _summary(segments, points)
    obs = out["dynamics"]["phase_observability"]
    assert obs["status"] == "stationary_within_measurement_floor"
    assert obs["max_raw_axis_excursion_um"] < 0.1
    assert out["percent_time"]["pause"] == 100.0


def test_with_no_forward_pause_the_gate_reads_every_pause_as_before() -> None:
    # Nothing is left for percent_time to report (its denominator is 0), and
    # no reason names that, so the gate keeps today's conservative reading.
    segments = [(2, 0, "pause", 0, 10, 10.0, -2.0, -12.0, 0.99, True)]
    points = [(2, f, 100.0, 100.0 - 2.0 * f, False) for f in range(11)]
    out = _summary(segments, points)
    obs = out["dynamics"]["phase_observability"]
    assert obs["status"] == "unresolved_motion_below_phase_resolution"
    assert obs["max_pause_fitted_displacement_um"] == 2.0
    assert out["percent_time"] is None


def test_slow_forward_motion_still_withholds_percent_time() -> None:
    # The gate keeps its power: a forward pause that drifts 1 µm (above the
    # 0.5 µm displacement floor) is unresolved motion, backward interval or not.
    segments = [
        (1, 0, "pause", 0, 10, 10.0, 0.01, 0.06, 0.1, False),
        (2, 0, "pause", 0, 10, 10.0, -2.0, -12.0, 0.99, True),
    ]
    points = [(1, f, 50.0, 50.0 + 1.0 * f, False) for f in range(11)] + [
        (2, f, 100.0, 100.0 - 2.0 * f, False) for f in range(11)
    ]
    out = _summary(segments, points)
    obs = out["dynamics"]["phase_observability"]
    assert obs["status"] == "unresolved_motion_below_phase_resolution"
    assert obs["reason"] == "raw_excursion_exceeds_phase_displacement_floor"
    assert out["percent_time"] is None

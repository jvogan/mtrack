"""``percent_time`` keeps its original arithmetic and shows impossible input.

The rounding guard snaps a share only when it comes out within 1e-9
percentage points of 0 or 100. Every other share is ``100 * part / whole``,
bit for bit, as before the guard was added. A share far outside the range, or
NaN, comes from
impossible durations (a negative or infinite ``duration_s`` in a hand-edited
segment table) and must stay in the output for the reader to see.
"""

from __future__ import annotations

import math

import pandas as pd
import pytest

from mtrack import cli, synth
from mtrack.dynamics import compute_summary
from mtrack.types import Calibration

_CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")
_COLUMNS = [
    "track_id", "segment_index", "kind", "start_frame", "end_frame",
    "duration_s", "length_um", "speed_um_min", "r2", "backward",
]


def _segments(rows, comet_mode):
    seg = pd.DataFrame(rows, columns=_COLUMNS)
    seg.attrs["mtrack_dynamics"] = {"comet_mode": comet_mode}
    return seg


def _segmented(growth_s, pause_s, shrink_s):
    rows = [
        (1, 0, "growth", 0, 10, growth_s, 2.0, 12.0, 0.99, False),
        (1, 1, "pause", 10, 20, pause_s, 0.0, 0.0, 0.99, False),
        (1, 2, "shrink", 20, 30, shrink_s, -2.0, -12.0, 0.99, False),
    ]
    return compute_summary(None, pd.DataFrame(), _segments(rows, False), _CALIB)


def _comet(growth_s, pause_s, backward_s):
    rows = [
        (1, 0, "growth", 0, 10, growth_s, 2.0, 12.0, 0.99, False),
        (1, 1, "pause", 10, 20, pause_s, 0.0, 0.0, 0.99, False),
        (2, 0, "growth", 0, 10, growth_s, 2.0, 12.0, 0.99, False),
        (2, 1, "pause", 10, 20, backward_s, -0.5, -6.0, 0.99, True),
    ]
    return compute_summary(
        None, pd.DataFrame(), _segments(rows, True), _CALIB, comet_mode=True
    )


@pytest.mark.parametrize(
    "durations_s", [(20.0, 7.0, 3.0), (13.7, 2.9, 0.4), (61.0, 30.5, 11.3), (10.0, 10.0, 10.0)]
)
def test_segmented_shares_are_the_original_formula_bit_for_bit(durations_s) -> None:
    out = _segmented(*durations_s)
    dyn, pt = out["dynamics"], out["percent_time"]
    total = dyn["time_total_min"]
    assert pt["growth"] == 100.0 * dyn["time_growth_min"] / total
    assert pt["pause"] == 100.0 * dyn["time_pause_min"] / total
    assert pt["shrink"] == 100.0 * dyn["time_shrink_min"] / total


@pytest.mark.parametrize("durations_s", [(20.0, 7.0, 3.0), (13.7, 2.9, 0.4), (33.3, 4.1, 2.2)])
def test_comet_shares_are_the_original_formula_bit_for_bit(durations_s) -> None:
    out = _comet(*durations_s)
    dyn, pt = out["dynamics"], out["percent_time"]
    t_back = dyn["time_backward_comet_min"]
    visible = dyn["time_total_min"] - t_back
    assert pt["growth"] == 100.0 * dyn["time_growth_min"] / visible
    assert pt["pause"] == 100.0 * (dyn["time_pause_min"] - t_back) / visible


def test_easy_preset_shares_are_unchanged() -> None:
    # The values the pipeline gave before the rounding guard existed.
    movie, _truth = synth.simulate_preset("easy", n_frames=40)
    pt = cli.track(movie).summary["percent_time"]
    assert pt["growth"] == 98.06451612903226
    assert pt["pause"] == 1.9354838709677422


def test_a_negative_duration_stays_visible() -> None:
    rows = [
        (1, 0, "growth", 0, 10, 20.0, 2.0, 12.0, 0.99, False),
        (1, 1, "pause", 10, 20, -10.0, 0.0, 0.0, 0.99, False),
    ]
    for comet_mode in (False, True):
        out = compute_summary(
            None, pd.DataFrame(), _segments(rows, comet_mode), _CALIB, comet_mode=comet_mode
        )
        pt = out["percent_time"]
        assert pt["growth"] == 199.99999999999997
        assert pt["pause"] == -99.99999999999999


def test_an_infinite_duration_gives_nan_not_zero() -> None:
    rows = [
        (1, 0, "growth", 0, 10, 20.0, 2.0, 12.0, 0.99, False),
        (1, 1, "pause", 10, 20, math.inf, 0.0, 0.0, 0.99, False),
    ]
    out = compute_summary(
        None, pd.DataFrame(), _segments(rows, True), _CALIB, comet_mode=True
    )
    pt = out["percent_time"]
    assert pt["growth"] == 0.0
    assert math.isnan(pt["pause"])

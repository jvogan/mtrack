"""A caller's max_speed_um_min bounds gap-closing links as well as single steps.

At 0.1 um/px and 2 s/frame, 6 um/min is 2 px/frame. Detections at frames
0, 1, 3 and 4 with x = 10, 12, 18, 20 px move 2 px per observed frame, but the
two-frame gap from x = 12 to x = 18 implies 3 px/frame, which is 9 um/min.
"""

from __future__ import annotations

import pandas as pd
import pytest

from mtrack.link import link
from mtrack.types import Calibration

CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def _detections() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "frame": [0, 1, 3, 4],
            "det_id": [0, 1, 2, 3],
            "y_px": [50.0] * 4,
            "x_px": [10.0, 12.0, 18.0, 20.0],
        }
    )


def test_gap_link_faster_than_max_speed_is_refused():
    points, params = link(
        _detections(), CALIB, max_speed_um_min=6.0, return_params=True
    )
    assert params["n_gaps_closed"] == 0
    assert points["track_id"].nunique() == 2
    assert params["gap_speed_cap_um_min"] == pytest.approx(6.0)
    assert params["gap_speed_cap_px_per_frame"] == pytest.approx(2.0)
    assert params["gap_speed_cap_source"] == "max_speed_um_min"
    # The gap-specific argument is still recorded as given.
    assert params["gap_max_speed_um_min"] == pytest.approx(60.0)


def test_gap_link_within_max_speed_is_kept():
    points, params = link(
        _detections(), CALIB, max_speed_um_min=9.5, return_params=True
    )
    assert params["n_gaps_closed"] == 1
    assert points["track_id"].nunique() == 1


def test_max_speed_applies_when_the_gap_cap_is_disabled():
    _, params = link(
        _detections(),
        CALIB,
        max_speed_um_min=6.0,
        gap_max_speed_um_min=0.0,
        return_params=True,
    )
    assert params["n_gaps_closed"] == 0
    assert params["gap_speed_cap_source"] == "max_speed_um_min"


def test_tighter_gap_cap_still_wins():
    _, params = link(
        _detections(),
        CALIB,
        max_speed_um_min=12.0,
        gap_max_speed_um_min=8.0,
        return_params=True,
    )
    assert params["n_gaps_closed"] == 0
    assert params["gap_speed_cap_source"] == "gap_max_speed_um_min"
    assert params["gap_speed_cap_um_min"] == pytest.approx(8.0)


def test_without_max_speed_the_gap_cap_is_the_applied_cap():
    _, params = link(
        _detections(), CALIB, max_distance_px=2.0, return_params=True
    )
    assert params["n_gaps_closed"] == 1
    assert params["gap_speed_cap_source"] == "gap_max_speed_um_min"
    assert params["gap_speed_cap_um_min"] == pytest.approx(60.0)
    assert params["gap_speed_cap_px_per_frame"] == pytest.approx(
        params["gap_max_speed_px_per_frame"]
    )


def test_qc_reports_the_applied_gap_cap():
    from mtrack import qc as qcmod

    from test_qc import make_points, make_result  # noqa: E402

    result = make_result(
        make_points(30, 12, step_px=2.0),
        linking_distance_px=5.0,
        link_method="lap_motion",
        gap_max_speed_px_per_frame=18.0,
    )
    result.params["link"]["gap_speed_cap_px_per_frame"] = 4.0
    qc = qcmod.assess(result)
    assert qc["gap_closing_max_speed_px_per_frame"] == pytest.approx(4.0)

    older = make_result(
        make_points(30, 12, step_px=2.0),
        linking_distance_px=5.0,
        link_method="lap_motion",
        gap_max_speed_px_per_frame=18.0,
    )
    assert qcmod.assess(older)["gap_closing_max_speed_px_per_frame"] == (
        pytest.approx(18.0)
    )

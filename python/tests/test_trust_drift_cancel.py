"""Drift that could not be measured always qualifies the growth rate.

16 comets at +1 and 8 at -5 px/frame on a stage drifting +1 px/frame read +2
and -4: their mean is zero, so the old rule called the drift ruled out and the
growth rate 12.0 µm/min for a true 6.0 "usable". Comets of equal speed in
balanced directions hide a drift from any measure of the tracks' own motion.
"""

from __future__ import annotations

import math

import pandas as pd

from mtrack import qc as qcmod, trust
from mtrack.types import Flag

from test_trust_expected_error import _qc, _summary

UNCHECKED = Flag("warn", "drift_not_estimable", "Drift could not be estimated: no fixed features. Detail.")


def _points(velocities, drift=(0.0, 0.0), frames=10) -> pd.DataFrame:
    rows = []
    for track, (vy, vx) in enumerate(velocities):
        for frame in range(frames):
            rows.append({"track_id": track, "frame": frame, "y_px": 200.0 + (vy + drift[0]) * frame,
                         "x_px": 200.0 + (vx + drift[1]) * frame})
    return pd.DataFrame(rows)


def _measured(points) -> dict:
    return _qc(2.0, common_track_motion_fraction=qcmod.common_track_motion_fraction(points, 5),
               direction_speed_drift_fraction=qcmod.direction_speed_drift_fraction(points, 5))


def _isotropic(speed=2.0, n=24):
    return [(speed * math.sin(2 * math.pi * k / n), speed * math.cos(2 * math.pi * k / n)) for k in range(n)]


def test_a_drift_cancelled_by_growth_keeps_the_caveat() -> None:
    points = _points([(0.0, 1.0)] * 16 + [(0.0, -5.0)] * 8, drift=(0.0, 1.0))
    growth = trust.assess_trust(_measured(points), _summary(), [UNCHECKED])["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "drift could not be checked" in growth["line"]


def test_comets_growing_in_many_directions_keep_the_caveat() -> None:
    block = trust.assess_trust(_measured(_points(_isotropic())), _summary(), [UNCHECKED])
    assert block["growth_rate"]["status"] == "usable_with_caveats"
    assert "drift could not be checked" in block["growth_rate"]["line"]
    assert "drift_not_estimable" not in block["routine_notes"]

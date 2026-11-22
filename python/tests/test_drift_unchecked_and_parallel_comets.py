"""Drift that cannot be checked qualifies the rate; comets moving together are not proof of drift.

(a) 36 parallel comets on a featureless field drifting 1.5 px/frame: the drift
could not be measured and the rate printed "usable ±7%" at 75% above truth.
(b) The same comets with no drift: the frames' shift was their own motion, the
correct 5.46 µm/min was withheld as drift and the advised correction would
erase all growth.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))

from test_cli_prints_each_number_once import _result  # noqa: E402

from mtrack import qc as qcmod  # noqa: E402
from mtrack import trust  # noqa: E402
from mtrack.types import Flag  # noqa: E402

UNMEASURED = Flag("warn", "drift_not_estimable",
                  "Stage drift could not be measured reliably; leave drift correction off. More.")
DRIFTS = Flag("warn", "drift_uncorrected",
              "The image drifts, adding false motion; re-run with drift correction on. More.")


def _codes(entry, kind):
    return [r["code"] for r in entry[kind]]


def test_unmeasured_drift_is_always_a_caveat() -> None:
    parallel = trust.trust_for_result(_result([UNMEASURED], common_track_motion_fraction=1.0))["growth_rate"]
    assert parallel["status"] == "usable_with_caveats"
    assert "drift could not be checked: no fixed features" in parallel["line"]
    spread = trust.trust_for_result(_result([UNMEASURED], common_track_motion_fraction=0.05,
                                            direction_speed_drift_fraction=0.05))["growth_rate"]
    assert "drift_not_estimable" in _codes(spread, "caveats")


def test_comets_moving_together_are_not_called_drift_or_corrected() -> None:
    block = trust.trust_for_result(_result(
        [DRIFTS], fraction_tracks_moving_with_drift=1.0, drift_magnitude_px_per_frame=1.7,
        n_tracks_analysed=36))
    growth = block["growth_rate"]
    assert growth["status"] == "withheld"
    assert _codes(growth, "blocking") == ["motion_explained_by_drift"]
    assert "stage drift or comets growing in parallel" in growth["line"]
    assert "re-run with drift correction" not in growth["line"]
    assert growth["next_step"] == trust.DRIFT_OR_PARALLEL_NEXT_STEP


def test_the_common_motion_fraction_separates_parallel_from_spread_tracks() -> None:
    rows = []
    for track, angle in enumerate(np.linspace(0, 2 * np.pi, 12, endpoint=False)):
        for frame in range(6):
            rows.append(dict(track_id=track, frame=frame, y_px=50 + 2 * frame * np.sin(angle),
                             x_px=50 + 2 * frame * np.cos(angle)))
    spread = pd.DataFrame(rows)
    assert qcmod.common_track_motion_fraction(spread, 5) < 0.05
    parallel = spread.assign(y_px=50.0 + spread["track_id"], x_px=50 + 2.0 * spread["frame"])
    assert qcmod.common_track_motion_fraction(parallel, 5) > 0.99

"""The MSD table reports the spread of squared displacements, not a standard error.

Two 101-point tracks with constant steps of 1 and 3 um give 100 lag-one squared
displacements of 1 um^2 and 100 of 9 um^2. The pair-weighted MSD is 5 um^2.
Dividing the pair s.d. by sqrt(200) gave 0.283 um^2, a figure that shrinks as
the same two tracks get longer although no independent track is added. The
table now reports the pair s.d. itself and no standard error.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mtrack import dynamics as dyn
from mtrack.types import Calibration

UNIT = Calibration(pixel_size_um=1.0, frame_interval_s=1.0, source="user")


def _two_tracks(n_points: int) -> pd.DataFrame:
    frames = np.arange(n_points, dtype=np.int64)
    parts = []
    for track_id, step in ((0, 1.0), (1, 3.0)):
        parts.append(
            pd.DataFrame(
                {
                    "track_id": np.full(n_points, track_id, dtype=np.int64),
                    "frame": frames,
                    "y_px": np.full(n_points, 1000.0 * track_id),
                    "x_px": step * frames.astype(float),
                    "det_id": frames + track_id * n_points,
                    "gap": np.zeros(n_points, dtype=bool),
                }
            )
        )
    return pd.concat(parts, ignore_index=True)


def test_no_standard_error_column():
    ens = dyn.msd(_two_tracks(101), UNIT, max_lag_frames=1)["ensemble"]
    assert "sem_um2" not in ens.columns
    row = ens.iloc[0]
    assert int(row["n_pairs"]) == 200
    assert int(row["n_tracks"]) == 2
    assert float(row["msd_um2"]) == pytest.approx(5.0)
    sq = np.r_[np.full(100, 1.0), np.full(100, 9.0)]
    assert float(row["pair_sd_um2"]) == pytest.approx(float(sq.std(ddof=1)))


def test_pair_sd_does_not_shrink_with_track_length():
    short = dyn.msd(_two_tracks(101), UNIT, max_lag_frames=1)["ensemble"]
    long = dyn.msd(_two_tracks(1001), UNIT, max_lag_frames=1)["ensemble"]
    assert float(long["pair_sd_um2"].iloc[0]) == pytest.approx(
        float(short["pair_sd_um2"].iloc[0]), rel=0.01
    )


def test_single_pair_has_no_spread():
    pts = _two_tracks(2).query("track_id == 0")
    ens = dyn.msd(pts, UNIT, max_lag_frames=1)["ensemble"]
    assert int(ens["n_pairs"].iloc[0]) == 1
    assert math.isnan(float(ens["pair_sd_um2"].iloc[0]))

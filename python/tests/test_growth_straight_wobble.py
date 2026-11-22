"""A straight movie whose rate is right keeps its stated error.

Comets grow at 19.8 µm/min along straight lines, but each centroid wobbles
sideways by up to 0.37 µm with a 10 s period, as correlated localisation error
can. Measured along the wobbling path the rate reads about 10% high, so a
check that compares a path measure with the straight-axis fit calls the right
answer "about 9% low" and drops its ±4%. The straight-axis fit is right here
and the line must say so.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from mtrack.cli import track
from mtrack.trust import stated_error_percent, trust_for_result

PX = 0.147
DT = 1.0
SPEED = 19.8
FRAMES = 12


def _wobbling_straight_movie() -> np.ndarray:
    rng = np.random.default_rng(130)
    heading = -3 * math.pi / 4
    forward = np.array([math.sin(heading), math.cos(heading)])
    normal = np.array([math.cos(heading), -math.sin(heading)])
    t = (np.arange(FRAMES) - (FRAMES - 1) / 2) * DT
    spots = []
    for track_id in range(32):
        along = SPEED / 60 * t
        across = (-1) ** track_id * 0.37 * np.cos(2 * np.pi * t / 10)
        yx = along[:, None] * forward + across[:, None] * normal
        yx += rng.normal(0, 0.025, size=yx.shape)
        yx /= PX
        yx[:, 0] += 22 + 24 * (track_id // 8)
        yx[:, 1] += 25 + 22 * (track_id % 8)
        spots.extend((frame, y, x) for frame, (y, x) in enumerate(yx))
    noise = np.random.default_rng(824)
    movie = 25 + noise.normal(0, 0.8, (FRAMES, 145, 200)).astype(np.float32)
    yy, xx = np.ogrid[:145, :200]
    for x in (20, 65, 100, 160):
        movie += (1300 * np.exp(-((yy - 125) ** 2 + (xx - x) ** 2) / 50.0)).astype(np.float32)
    for frame, y, x in spots:
        iy, ix = int(y), int(x)
        dy, dx = np.ogrid[iy - 5:iy + 6, ix - 5:ix + 6]
        movie[frame, iy - 5:iy + 6, ix - 5:ix + 6] += 70 * np.exp(
            -((dy - y) ** 2 + (dx - x) ** 2) / (2 * 1.15**2))
    return movie


@pytest.mark.filterwarnings("ignore")
def test_straight_comets_with_sideways_centroid_error_keep_their_error() -> None:
    result = track(
        _wobbling_straight_movie(), axes="TYX", pixel_size_um=PX, frame_interval_s=DT,
        method="dog", sigma_px=1.15, max_distance_px=5.5, threshold_snr=8.0,
        background="none", _settings_search=False, auto_params=False,
    )
    growth = trust_for_result(result)["growth_rate"]
    median = result.summary["growth_rate_um_min"]["median"]
    assert abs(median / SPEED - 1) < 0.01
    assert growth["status"] == "usable"
    assert stated_error_percent(result.qc, result.summary, growth["caveats"]) == 4
    assert not [c for c in growth["caveats"] if c["code"] == "curved_paths"]

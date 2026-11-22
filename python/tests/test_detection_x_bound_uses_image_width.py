"""Supplied ``x_px`` is bounded by the image width, not its height.

The refusal table runs on a square movie, so a bound taken from the wrong axis
passes it. On a tall movie an x beyond the width must be refused, and on a wide
movie the same x must be accepted.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import mtrack


def _movie(height: int, width: int) -> np.ndarray:
    rng = np.random.default_rng(1)
    return rng.normal(100.0, 3.0, size=(3, height, width)).astype(np.float32)


TABLE = pd.DataFrame({"frame": [0, 1, 2], "y_px": [20.0, 20.5, 21.0],
                      "x_px": [100.0, 101.0, 102.0]})


def test_x_beyond_the_width_of_a_tall_movie_is_refused() -> None:
    with pytest.raises(ValueError, match=r"row 0 has x_px outside this 200 x 40 px movie"):
        mtrack.track(_movie(200, 40), axes="TYX", detections=TABLE,
                     detector={"name": "test"}, run_dynamics=False, compute_hash=False)


def test_the_same_x_inside_a_wide_movie_is_accepted() -> None:
    result = mtrack.track(_movie(40, 200), axes="TYX", detections=TABLE,
                          detector={"name": "test"}, run_dynamics=False,
                          compute_hash=False, min_track_length_frames=2)
    assert len(result.detections) == 3
    assert result.detections["x_px"].max() == 102.0

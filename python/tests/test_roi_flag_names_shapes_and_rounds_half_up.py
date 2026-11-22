"""``roi_restricted`` names each shape and rounds its percentage half up.

The flag called every shape a polygon and printed 56.25% as 56.2 with Python's
``:.1f``, while the connector's ``toFixed(1)`` printed 56.3 for the same value.
"""

from __future__ import annotations

import pytest

import mtrack
from mtrack import synth


@pytest.fixture(scope="module")
def movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    return movie


def _flag(result: mtrack.Result) -> str:
    return next(f.message for f in result.flags if f.code == "roi_restricted")


def test_a_rectangle_is_called_a_rectangle_and_56_25_prints_as_56_3(movie) -> None:
    result = mtrack.track(movie, roi=(-0.5, -0.5, 119.5, 119.5), run_dynamics=False,
                          compute_hash=False)
    assert result.summary["analysis_region"]["fraction_of_field"] == pytest.approx(0.5625)
    message = _flag(result)
    assert "1 rectangle, covering 56.3% of the field" in message


def test_mixed_shapes_are_counted_by_kind(movie) -> None:
    result = mtrack.track(
        movie,
        roi=[(20, 20, 60, 60), [(100, 100), (100, 140), (140, 120)]],
        run_dynamics=False,
        compute_hash=False,
    )
    assert result.params["roi"]["shapes"] == ["rectangle", "polygon"]
    assert "1 rectangle and 1 polygon, covering" in _flag(result)

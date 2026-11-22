"""``params.detect.threshold_snr_source`` says who chose the threshold.

A user-set threshold and an automatically chosen one merge in ``track()``, so
the connector printed its "selected threshold" caveat for both. Comparing the
two numbers cannot tell a user-set 5 from an automatic 5, so the source must be
recorded when the value is set, and it must survive a write and read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import mtrack
from mtrack import synth


@pytest.fixture(scope="module")
def movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=8)
    return movie


def _source(result: mtrack.Result, tmp_path: Path) -> str:
    path = mtrack.write_result(result, tmp_path / "r.result.json")
    return mtrack.read_result(path).params["detect"]["threshold_snr_source"]


def test_an_automatic_threshold_is_recorded_as_suggested(movie, tmp_path: Path) -> None:
    result = mtrack.track(movie, run_dynamics=False, compute_hash=False)
    assert result.params["detect"]["threshold_snr"] == \
        result.params["detect_suggestion"]["threshold_snr"]
    assert _source(result, tmp_path) == "suggested"


def test_a_user_threshold_equal_to_the_suggestion_is_still_recorded_as_user(
    movie, tmp_path: Path
) -> None:
    suggested = mtrack.track(movie, run_dynamics=False, compute_hash=False).params[
        "detect_suggestion"]["threshold_snr"]
    result = mtrack.track(movie, threshold_snr=suggested, run_dynamics=False,
                          compute_hash=False)
    assert result.params["detect"]["threshold_snr"] == suggested
    assert _source(result, tmp_path) == "user"


def test_no_auto_params_and_no_threshold_is_the_detector_default(movie, tmp_path: Path) -> None:
    result = mtrack.track(movie, auto_params=False, run_dynamics=False, compute_hash=False)
    assert _source(result, tmp_path) == "detector_default"

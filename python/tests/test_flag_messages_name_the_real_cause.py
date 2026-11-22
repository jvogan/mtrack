"""Flag messages name the real cause.

- A region emptied under a supplied threshold does not say "The detector is
  not what to change"; it names the supplied and the measured threshold.
- ``detection_quality_unassessed`` does not say "SNR unavailable: no snr column"
  when the table has one whose values are all empty.
- The unresolved no-plateau source does not get the sentence that says the
  static-background proxy picked the threshold.
"""

from __future__ import annotations

import copy

import numpy as np
import pytest

import mtrack
from mtrack import qc, synth

from test_qc import connector_visible_flag_chars  # noqa: E402 - same directory


@pytest.fixture(scope="module")
def movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    return movie


def _no_detections(result: mtrack.Result) -> str:
    messages = [f.message for f in result.flags if f.code == "no_detections"]
    assert len(messages) == 1, [f.code for f in result.flags]
    return messages[0]


def test_region_emptied_under_a_supplied_threshold_names_the_threshold(movie) -> None:
    result = mtrack.track(movie, roi=(0, 0, 4, 4), threshold_snr=7.0,
                          run_dynamics=False, compute_hash=False)
    assert result.params["roi"]["n_detections_before_roi"] > 0
    assert result.summary["n_detections"] == 0
    suggested = result.params["detect_suggestion"]["threshold_snr"]
    assert suggested != 7.0
    message = _no_detections(result)
    assert "The detector is not what to change" not in message
    assert f"The supplied threshold_snr=7 is not the measured {suggested:g}" in message
    assert f"re-run at {suggested:g} or omit threshold_snr" in message
    # The plain opening carries the remedy, and the remedy in full has to
    # arrive inside the connector's budget.
    assert "use the measured threshold" in message.split(". ", 1)[0]
    assert message.index("or omit threshold_snr") < connector_visible_flag_chars()


def test_region_emptied_at_the_measured_threshold_keeps_the_region_advice(movie) -> None:
    result = mtrack.track(movie, roi=(0, 0, 4, 4), run_dynamics=False,
                          compute_hash=False)
    assert result.params["roi"]["n_detections_before_roi"] > 0
    message = _no_detections(result)
    assert "The detector is not what to change" in message
    assert "supplied threshold_snr" not in message


def _external(movie, **columns) -> mtrack.Result:
    base = mtrack.track(movie, run_dynamics=False, compute_hash=False)
    table = base.detections[["frame", "y_px", "x_px"]].copy()
    for name, value in columns.items():
        table[name] = value
    return mtrack.track(movie, detections=table, detector={"name": "spotiflow"},
                        run_dynamics=False, compute_hash=False)


def _quality(result: mtrack.Result) -> str:
    return next(f.message for f in result.flags if f.code == "detection_quality_unassessed")


def test_an_empty_snr_column_is_not_reported_as_missing(movie) -> None:
    result = _external(movie, snr=np.nan)
    assert "snr" in result.params["detect"]["columns_used"]
    assert result.qc["detection_checks"]["mean_snr"] == "no_finite_values"
    message = _quality(result)
    assert "no snr column" not in message
    assert "no finite analysed snr values" in message


def test_a_table_without_an_snr_column_still_says_so(movie) -> None:
    result = _external(movie)
    assert result.qc["detection_checks"]["mean_snr"] == "not_assessable"
    assert "SNR unavailable: no snr column" in _quality(result)


def _threshold_message(base: mtrack.Result, source: str) -> str:
    result = copy.deepcopy(base)
    result.params["detect_suggestion"]["threshold_source"] = source
    result.qc = qc.assess(result)
    return next(
        f.message for f in result.flags if f.code == "detection_count_threshold_dependent"
    )


def test_unresolved_no_plateau_says_the_threshold_is_the_top_of_the_sweep(movie) -> None:
    base = mtrack.track(movie, run_dynamics=False, compute_hash=False)
    unresolved = _threshold_message(base, "static_background_unresolved")
    assert "static-background proxy chose" not in unresolved
    assert "Static background persisted up to the sweep maximum" in unresolved
    resolved = _threshold_message(base, "static_background")
    assert "static-background proxy chose" in resolved
    assert "sweep maximum" not in resolved

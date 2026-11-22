"""On a region run the threshold flag says its counts are whole-field.

``suggest_params`` sweeps the whole processed field before the region filter
runs, so the per-frame counts that ``detection_count_threshold_dependent``
quotes describe the field. ``roi_restricted`` on the same result says every
count describes the region, so the threshold flag has to name its own scope.
"""

from __future__ import annotations

import copy

import pytest

import mtrack
from mtrack import qc, synth

SCOPE = "across the whole field"


@pytest.fixture(scope="module")
def runs() -> dict[str, mtrack.Result]:
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    return {
        "region": mtrack.track(movie, roi=(20, 20, 140, 140), run_dynamics=False,
                               compute_hash=False),
        "field": mtrack.track(movie, run_dynamics=False, compute_hash=False),
    }


def _threshold_message(base: mtrack.Result, **suggestion: object) -> str:
    result = copy.deepcopy(base)
    assert result.params["detect_suggestion"]["threshold_snr"] is not None
    result.params["detect_suggestion"].update(suggestion)
    result.qc = qc.assess(result)
    messages = [
        f.message for f in result.flags if f.code == "detection_count_threshold_dependent"
    ]
    assert len(messages) == 1
    return messages[0]


NO_PLATEAU = {"threshold_source": "static_background"}
STEEP = {
    "detection_count_log_slope": 3.4,
    "detection_count_log_slope_bracket_snr": [4.0, 5.0],
    "detection_count_log_slope_bracket_detections_per_frame": [40.0, 18.0],
}


@pytest.mark.parametrize("suggestion", [NO_PLATEAU, STEEP], ids=["no_plateau", "steep"])
def test_region_run_names_the_whole_field_scope(
    runs: dict[str, mtrack.Result], suggestion: dict
) -> None:
    region = runs["region"]
    assert region.params["roi"]["n_detections_outside_roi"] > 0
    message = _threshold_message(region, **suggestion)
    assert SCOPE in message
    # roi_restricted on the same assessment excepts the sweep's counts.
    result = copy.deepcopy(region)
    result.params["detect_suggestion"].update(suggestion)
    result.qc = qc.assess(result)
    roi_message = next(f.message for f in result.flags if f.code == "roi_restricted")
    assert "Threshold-sweep counts cover the whole field." in roi_message


def test_no_plateau_sentence_puts_the_scope_on_the_quoted_count(
    runs: dict[str, mtrack.Result],
) -> None:
    message = _threshold_message(runs["region"], **NO_PLATEAU)
    assert f"detections per frame {SCOPE})." in message


def test_region_sentence_is_not_narrowed_without_a_threshold_flag(
    runs: dict[str, mtrack.Result],
) -> None:
    region = runs["region"]
    assert not any(f.code == "detection_count_threshold_dependent" for f in region.flags)
    roi_message = next(f.message for f in region.flags if f.code == "roi_restricted")
    assert "divide per-area values by its area." in roi_message


@pytest.mark.parametrize("suggestion", [NO_PLATEAU, STEEP], ids=["no_plateau", "steep"])
def test_whole_field_run_carries_no_region_wording(
    runs: dict[str, mtrack.Result], suggestion: dict
) -> None:
    message = _threshold_message(runs["field"], **suggestion)
    assert "region" not in message

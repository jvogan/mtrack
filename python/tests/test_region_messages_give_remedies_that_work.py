"""Messages on a region run give a cause and a remedy that apply to that run.

- A region emptied under a threshold nothing measured on this movie (the
  person's ``threshold_snr`` with ``auto_params`` off, or the detector's
  default) cannot rule the threshold out, so the message must not say "The
  detector is not what to change". ``params.detect.threshold_snr_source``
  records which case it is.
- ``roi_restricted`` prints the percentage the connector prints for the same
  fraction (``Math.round(v * 10) / 10``). 0.1235 of the field is 12.35%, whose
  double lies below 12.35: the connector prints 12.4, the exact decimal 12.3.
- ``drift_uncorrected`` must not advise ``correct_drift=True`` alone on a
  region run, because that pair is refused.
"""

from __future__ import annotations

from mtrack import cli, synth
from mtrack import qc as Q

from test_qc import connector_visible_flag_chars, make_points, make_result  # noqa: E402

_REGION = {
    "n_polygons": 1,
    "area_px2": 6400.0,
    "n_tracks_ending_at_region_boundary": 0,
    "boundary_px": 5.0,
    "exit_extrapolation_frames": 1,
}


def _message(result, code):
    return next(f.message for f in result.flags if f.code == code)


def test_a_region_emptied_under_an_unmeasured_threshold_keeps_the_threshold_in_doubt():
    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    person = cli.track(movie, roi=(0, 0, 4, 4), threshold_snr=7.0, auto_params=False)
    default = cli.track(movie, roi=(0, 0, 4, 4), auto_params=False)
    assert person.params["detect"]["threshold_snr_source"] == "user"
    assert default.params["detect"]["threshold_snr_source"] == "detector_default"
    for result, opening in (
        (person, "The supplied threshold_snr=7"),
        (default, "The detector's default threshold"),
    ):
        assert result.summary["n_detections"] == 0
        message = _message(result, "no_detections")
        first, explanation = message.split(". ", 1)
        # The plain opening keeps the threshold in doubt as well.
        assert "measure the threshold" in first
        assert explanation.startswith("None of the")
        assert "The detector is not what to change" not in message
        assert (
            f"{opening} was not measured on this movie: run `mtrack suggest` and "
            "re-run at its value, or turn auto_params on without threshold_snr."
        ) in message
        assert len(message.split("run `mtrack suggest`")[0]) < connector_visible_flag_chars()


def test_a_suggested_threshold_still_rules_the_detector_out():
    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    result = cli.track(movie, roi=(0, 0, 2, 2))
    assert result.params["detect"]["threshold_snr_source"] == "suggested"
    assert "The detector is not what to change" in _message(result, "no_detections")


def test_the_percentage_rounds_as_the_connector_rounds():
    for fraction, printed in ((0.1235, "12.4%"), (0.0015, "0.2%"), (0.5625, "56.3%"), (0.25, "25.0%")):
        region = dict(_REGION, fraction_of_field=fraction)
        message = Q._roi_restricted_flag(region, comet_mode=False, n_segments=0).message
        assert f"covering {printed} of the field" in message, (fraction, message)


def test_drift_advice_on_a_region_run_is_a_whole_field_rerun():
    pts = make_points(40, 12)
    whole = make_result(pts, drift=[0.5, -0.4], drift_applied=False)
    region = make_result(pts, drift=[0.5, -0.4], drift_applied=False)
    region.params["roi"] = {"n_detections_before_roi": 600, "n_detections_outside_roi": 120}
    region.summary["analysis_region"] = dict(_REGION, fraction_of_field=0.25)
    region_message = next(
        f["message"] for f in Q.assess(region)["flags"] if f["code"] == "drift_uncorrected"
    )
    whole_message = next(
        f["message"] for f in Q.assess(whole)["flags"] if f["code"] == "drift_uncorrected"
    )
    assert (
        "Re-run the whole field, without roi, with correct_drift=True (drift "
        "correction is refused together with a region of interest)."
    ) in region_message
    assert whole_message.endswith("Re-run with correct_drift=True.")

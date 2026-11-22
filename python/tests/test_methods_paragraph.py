"""The Methods paragraph reads as plain prose built only from recorded fields."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mtrack.methods import methods_paragraph

SHA = "8f94b0ae399133f9f630bbb4d3c54c791a30a0bc58732677f18b82ff9fdf6509"


def _comet_result() -> dict:
    """The fields a real 0.1.1 comet result records, trimmed to what Methods reads."""
    return {
        "schema": "mtrack.result.v1",
        "mtrack_version": "0.1.1",
        "source": {
            "n_frames": 61, "channel": 0, "z_reduction": "max", "raw_axes": "TYX",
            "pixel_size_um": 0.147, "frame_interval_s": 1.0,
            "calibration_source": "metadata",
            "pixel_size_calibration_source": "metadata",
            "frame_interval_calibration_source": "metadata",
        },
        "params": {
            "measurement_contract": {"marker_mode": "comet", "detector_method": "dog",
                                     "projection": "pca", "orientation_source": "first_phase"},
            "load": {"source_n_frames": 61, "source_frame_indices": list(range(61)),
                     "z_reduction": "max"},
            "detect": {"method": "dog", "threshold_snr": 5.3, "threshold_snr_source": "suggested"},
            "link": {"method": "lap_motion", "max_gap_frames": 2},
            "dynamics": {"method": "changepoint", "projection": "pca"},
            "preprocess": {"drift": {"applied": False, "estimable": True}},
            "execution": {"source_revision": None, "source_tree_sha256": SHA},
        },
        "summary": {
            "min_track_length_frames": 5, "n_tracks": 2483,
            "growth_rate_um_min": {"median": 20.330674, "n": 1540, "n_tracks_contributing": 1353},
        },
        "qc": {
            "linking_distance_px": 5.937246,
            "trust": {"growth_rate": {"status": "usable_with_caveats", "blocking": [],
                                      "line": "Growth rate usable with caveats: median 20.33"}},
        },
    }


def _recorded_settings(result: dict) -> dict:
    """Add the settings a real 0.1.1 comet run records beside the trimmed fields."""
    params = result["params"]
    params["detect"].update(sigma_px=1.338, min_separation_px=2.7, edge_margin_px=2.7,
                            elongation=3.0, n_orientations=12)
    params["link"].update(min_track_length_frames=5, min_displacement_px=0.0)
    params["preprocess"].update(
        background={"method": "gaussian", "radius_px": 15.0, "clip_negative": False},
        bleach={"method": "none", "reference": "first"},
        denoise={"method": "none", "sigma_px": 1.0})
    params["measurement_contract"]["orientation_source"] = "net_displacement"
    params["dynamics"].update(
        coordinate_source_used="centroid", orientation_source="net_displacement",
        pause_speed_um_min=0.5, n_sigma_pause=2.0, min_displacement_um=0.5,
        min_segment_frames=3, max_internal_gap_frames=2, penalty_scale=2.0, comet_mode=True)
    return result


def _assert_plain(paragraph: str) -> None:
    assert not re.search(r"\b[a-z]+_[a-z]+", paragraph), paragraph
    assert not re.search(r"\d\.\d{4,}", paragraph), paragraph
    assert not re.search(r"[0-9a-f]{64}", paragraph), paragraph
    assert "{" not in paragraph and "None" not in paragraph, paragraph


def test_comet_paragraph_names_each_step_in_plain_words():
    paragraph = methods_paragraph(_comet_result())
    _assert_plain(paragraph)
    assert paragraph.startswith("EB comets were tracked with mtrack 0.1.1 (source tree 8f94b0ae3991).")
    assert "difference-of-Gaussians filter" in paragraph
    assert "signal-to-noise threshold of 5.3 (set from the movie)" in paragraph
    assert "maximum step of 5.94 px (0.873 µm)" in paragraph
    assert "bridging gaps of up to 2 frames" in paragraph
    assert "fewer than 5 detections were discarded" in paragraph
    assert "0.147 µm/px and 1 s per frame (file metadata)" in paragraph
    assert "All 61 frames of channel 0 were analysed." in paragraph
    assert "median fitted speed of growth phases (1,540 phases, 1,353 tracks)" in paragraph
    assert paragraph.endswith("mtrack rated the growth rate usable with caveats.")
    assert paragraph.count("8f94b0ae3991") == 1
    assert "20.3" not in paragraph  # Methods, not Results.
    # No z axis in the source, so no projection clause and no hand-editing claim.
    assert "projection in z" not in paragraph
    assert "by hand" not in paragraph


def test_detector_preparation_and_phase_settings_are_named():
    result = _recorded_settings(_comet_result())
    result["params"]["detect"]["sigma_px"] = 1.3
    result["params"]["dynamics"]["penalty_scale"] = 3.7
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert ("with a difference-of-Gaussians filter (sigma 1.3 px, minimum separation 2.7 px, "
            "edge margin 2.7 px) at a signal-to-noise threshold of 5.3") in paragraph
    assert "Before detection, the background was subtracted with a Gaussian filter of sigma 15 px." in paragraph
    assert ("Centroid positions were projected onto each track's principal axis and split into phases "
            "by changepoint fitting (penalty scale 3.7, at least 3 observations per phase); "
            "growth phases moved at least 0.5 µm at a speed of at least 0.5 µm/min and at least "
            "2 standard errors from zero; the growth rate is the median fitted speed") in paragraph
    assert "The growth direction was taken from each track's net displacement." in paragraph
    # Recorded off or at nothing: no clause for a step that did not run.
    for absent in ("photobleaching", "smoothed", "displacement under", "missing frames"):
        assert absent not in paragraph
    # A paragraph to paste into a paper: at most 190 words for a run that records every setting.
    assert len(paragraph.split()) <= 190


def test_each_value_is_the_recorded_one_not_a_default():
    result = _recorded_settings(_comet_result())
    detect, dynamics = result["params"]["detect"], result["params"]["dynamics"]
    detect.update(sigma_px=2.25, min_separation_px=4.0, edge_margin_px=6.5)
    dynamics.update(penalty_scale=0.75, pause_speed_um_min=1.5, n_sigma_pause=3.0,
                    min_displacement_um=0.9, min_segment_frames=4)
    result["params"]["preprocess"]["background"].update(radius_px=40.0)
    paragraph = methods_paragraph(result)
    assert "sigma 2.25 px, minimum separation 4 px, edge margin 6.5 px" in paragraph
    assert "Gaussian filter of sigma 40 px" in paragraph
    assert "penalty scale 0.75, at least 4 observations per phase" in paragraph
    assert ("growth phases moved at least 0.9 µm at a speed of at least 1.5 µm/min and at least "
            "3 standard errors from zero") in paragraph


def test_a_setting_the_result_does_not_record_is_left_out():
    result = _recorded_settings(_comet_result())
    result["params"]["detect"].pop("sigma_px")
    result["params"]["dynamics"].pop("penalty_scale")
    result["params"]["preprocess"].pop("background")
    paragraph = methods_paragraph(result)
    assert "sigma" not in paragraph and "penalty" not in paragraph and "background" not in paragraph
    assert "minimum separation 2.7 px, edge margin 2.7 px" in paragraph
    bare = methods_paragraph(_comet_result())
    for clause in ("minimum separation", "penalty scale", "standard errors", "Centroid positions",
                   "Before detection"):
        assert clause not in bare
    for place in (result["params"]["dynamics"], result["params"]["measurement_contract"]):
        place.pop("orientation_source", None)
    assert "growth direction" not in methods_paragraph(result)


def _bleach_record(method, frame_means):
    """What ``correct_bleach`` records for a movie whose frames have these mean intensities."""
    import numpy as np  # noqa: PLC0415

    import mtrack  # noqa: PLC0415
    from mtrack.preprocess import correct_bleach  # noqa: PLC0415

    frames = np.stack([np.full((16, 16), m, np.float32) for m in frame_means])
    movie = mtrack.load_movie(frames, axes="TYX", pixel_size_um=0.1, frame_interval_s=1.0)
    return correct_bleach(movie, method=method)[1]


def _background_record(method, radius_px):
    """What ``subtract_background`` records for this method and radius."""
    import numpy as np  # noqa: PLC0415

    import mtrack  # noqa: PLC0415
    from mtrack.preprocess import subtract_background  # noqa: PLC0415

    movie = mtrack.load_movie(np.ones((3, 16, 16), np.float32), axes="TYX",
                              pixel_size_um=0.1, frame_interval_s=1.0)
    return subtract_background(movie, method=method, radius_px=radius_px)[1]


DECAY = [100 * 0.9 ** t + 10 for t in range(12)]


def test_corrections_that_ran_before_detection_are_named_and_those_that_did_not_are_not():
    result = _recorded_settings(_comet_result())
    preprocess = result["params"]["preprocess"]
    preprocess["bleach"] = _bleach_record("ratio", DECAY)
    preprocess["denoise"] = {"method": "gaussian", "sigma_px": 1.5}
    paragraph = methods_paragraph(result)
    assert ("Before detection, photobleaching was corrected by scaling each frame to the first "
            "frame's mean intensity, the background was subtracted with a Gaussian filter of sigma "
            "15 px and the movie was smoothed with a Gaussian filter of sigma 1.5 px.") in paragraph
    preprocess["bleach"] = _bleach_record("exponential", DECAY)
    assert preprocess["bleach"]["method_used"] == "exponential"
    preprocess["background"] = {"method": "none", "radius_px": 15.0}
    preprocess["denoise"] = {"method": "none", "sigma_px": 1.0}
    paragraph = methods_paragraph(result)
    assert ("Before detection, photobleaching was corrected with an exponential fit to the "
            "frames' mean intensities.") in paragraph
    assert "background" not in paragraph
    preprocess["bleach"] = {"method": "none"}
    assert "Before detection" not in methods_paragraph(result)
    preprocess["background"] = {"method": "temporal_median"}
    assert ("Before detection, the median image over time was subtracted as the background."
            in methods_paragraph(result))
    preprocess["background"] = {"method": "wavelet_v2", "radius_px": 3.0}
    assert 'the background was removed with "wavelet_v2".' in methods_paragraph(result)


def test_bleach_correction_is_named_as_it_ran_or_as_a_request():
    result = _recorded_settings(_comet_result())
    preprocess = result["params"]["preprocess"]
    # Identical frames give no exponential to fit: the frames were scaled instead.
    preprocess["bleach"] = _bleach_record("exponential", [20.0] * 6)
    assert preprocess["bleach"]["method_used"] == "ratio"
    paragraph = methods_paragraph(result)
    assert ("photobleaching was corrected by scaling each frame to the first frame's mean "
            "intensity (the requested exponential fit could not be used)") in paragraph
    assert "corrected with an exponential fit" not in paragraph
    # Frames of zero mean intensity: nothing was corrected.
    preprocess["bleach"] = _bleach_record("exponential", [0.0] * 6)
    assert preprocess["bleach"]["applied"] is False
    paragraph = methods_paragraph(result)
    assert "Photobleaching correction was requested but not applied." in paragraph
    assert "photobleaching was corrected" not in paragraph
    # A record of the request alone says what was asked for, not that it ran.
    preprocess["bleach"] = {"method": "exponential"}
    paragraph = methods_paragraph(result)
    assert "Photobleaching correction with an exponential fit was requested." in paragraph
    assert "photobleaching was corrected" not in paragraph


def test_a_non_zero_setting_never_prints_as_zero():
    result = _recorded_settings(_comet_result())
    result["params"]["dynamics"].update(penalty_scale=0.001, min_displacement_um=0.0123)
    result["params"]["link"]["min_displacement_px"] = 0.001
    paragraph = methods_paragraph(result)
    assert "penalty scale 0.001," in paragraph
    assert "moved at least 0.012 µm" in paragraph
    assert "a start-to-end displacement under 0.001 px were discarded" in paragraph
    assert not re.search(r"(?<![.\d])0 (?:px|µm)|scale 0(?![.\d])|e-0", paragraph), paragraph


def test_settings_print_at_most_two_decimals():
    result = _recorded_settings(_comet_result())
    result["params"]["detect"].update(sigma_px=0.887, min_separation_px=1.75, edge_margin_px=2.0)
    result["params"]["dynamics"].update(penalty_scale=0.126, min_displacement_um=0.333)
    paragraph = methods_paragraph(result)
    assert "(sigma 0.89 px, minimum separation 1.75 px, edge margin 2 px)" in paragraph
    assert "penalty scale 0.13" in paragraph and "moved at least 0.33 µm" in paragraph
    # The maximum step's micrometre conversion is the paragraph's own; the settings add none.
    settings = re.sub(r"\(\d+\.\d+ µm\)", "", paragraph)
    assert not re.search(r"\b\d+\.\d{3,}\b(?! µm/px)", settings), paragraph


def test_background_sizes_are_a_sigma_a_radius_or_the_window_the_filter_used():
    result = _recorded_settings(_comet_result())
    preprocess = result["params"]["preprocess"]
    for method, radius, words in (
            ("gaussian", 15.0, "subtracted with a Gaussian filter of sigma 15 px"),
            ("rolling_ball", 15.0, "subtracted with a rolling ball of 15 px radius"),
            # A top-hat runs on a square window the record names, not on the radius.
            ("tophat", 1.25, "removed with a top-hat filter over a 4 × 4 px square window"),
            ("tophat", 15.0, "removed with a top-hat filter over a 31 × 31 px square window")):
        preprocess["background"] = _background_record(method, radius)
        paragraph = methods_paragraph(result)
        assert f"the background was {words}." in paragraph, paragraph
        assert "1.25" not in paragraph
    # Without the window in the record there is no size to give.
    preprocess["background"] = {"method": "tophat", "radius_px": 1.25}
    assert "the background was removed with a top-hat filter." in methods_paragraph(result)


def test_a_result_of_another_shape_is_read_without_error():
    # A hand-written record: blocks that hold a name or a range where mtrack writes a mapping.
    result = _comet_result()
    result["params"]["preprocess"] = {"background": "rolling_ball", "radius_px": 12,
                                      "bleach_correction": "ratio", "drift_correction": False}
    result["params"]["detect"].update(sigma_px=[1.2, 2.4], merge_spots="no")
    result["params"]["dynamics"] = {"segmenter": "l1_trend", "min_segment_frames": 3,
                                    "pause_speed_um_min": 1.0}
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert "Before detection" not in paragraph and "sigma" not in paragraph
    assert ("and split into phases (at least 3 observations per phase); growth phases "
            "ran at a speed of at least 1 µm/min; the growth rate is the median fitted speed") in paragraph
    assert "  " not in paragraph


def test_supplied_detections_carry_no_image_preparation_or_detector_settings():
    result = _recorded_settings(_comet_result())
    result["params"]["detect"] = {"source": "external", "method": "TrackMate",
                                  "detector": {"name": "TrackMate", "version": "7.11"},
                                  "sigma_px": 1.338}
    paragraph = methods_paragraph(result)
    assert "Before detection" not in paragraph and "sigma 1.34" not in paragraph
    assert "Centroid positions" not in paragraph and "Supplied spot positions were projected" in paragraph


def test_merged_supplied_spots_are_named():
    result = _comet_result()
    result["params"]["detect"] = {"source": "external", "method": "TrackMate",
                                  "detector": {"name": "TrackMate", "version": "7.11"},
                                  "n_detections": 12345,
                                  "merge_spots": {"within_px": 1.5, "n_supplied": 12400, "n_merged": 55}}
    assert ("Detections were supplied by TrackMate 7.11 (12,345 detections, after merging spots "
            "within 1.5 px in one frame) and linked") in methods_paragraph(result)
    result["params"]["detect"].pop("n_detections")
    assert ("supplied by TrackMate 7.11 (after merging spots within 1.5 px in one frame) and linked"
            in methods_paragraph(result))
    result["params"]["detect"].pop("merge_spots")
    assert "merging" not in methods_paragraph(result)


def test_a_minimum_displacement_filter_is_named_only_when_it_is_on():
    result = _recorded_settings(_comet_result())
    assert "displacement under" not in methods_paragraph(result)
    result["params"]["link"]["min_displacement_px"] = 3.0
    assert ("tracks with fewer than 5 detections or a start-to-end displacement under 3 px "
            "were discarded") in methods_paragraph(result)
    result["params"]["link"].pop("min_track_length_frames")
    result["summary"].pop("min_track_length_frames")
    assert ("; tracks with a start-to-end displacement under 3 px were discarded"
            in methods_paragraph(result))


def test_a_phase_gap_bound_is_named_only_when_it_is_shorter_than_the_linking_gap():
    result = _recorded_settings(_comet_result())
    assert "missing frame" not in methods_paragraph(result)
    # Linking bridged at most 2 missing frames, so a bound of 4 left no track out.
    result["params"]["dynamics"]["max_internal_gap_frames"] = 4
    assert "missing frame" not in methods_paragraph(result)
    result["params"]["dynamics"]["max_internal_gap_frames"] = 1
    assert ("2 standard errors from zero; tracks with more than 1 missing frame in a row "
            "were left out; the growth rate") in methods_paragraph(result)


def test_supplied_spots_name_the_coordinate_fitted_and_a_vector_names_the_direction(tmp_path):
    import warnings  # noqa: PLC0415

    import mtrack  # noqa: PLC0415
    from mtrack import synth  # noqa: PLC0415

    def recorded(**options):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            out = tmp_path / "r.json"
            mtrack.write_result(mtrack.track(movie, compute_hash=False, **options), out)
        return __import__("json").loads(out.read_text())

    movie = synth.simulate_preset("easy", n_frames=30, seed=1)[0]
    spots = mtrack.track(movie, method="steerable", compute_hash=False).detections
    table = tmp_path / "spots.csv"
    spots[["frame", "y_px", "x_px", "tip_y_px", "tip_x_px"]].dropna().to_csv(table, index=False)
    for source, words in (("centroid", "Supplied spot positions were projected"),
                          ("tip", "Supplied plus-end tip positions were projected")):
        result = recorded(detections=table, detector={"name": "spots"}, coordinate_source=source)
        assert result["params"]["dynamics"]["coordinate_source_used"] == source
        assert words in methods_paragraph(result)
    # An explicit vector sets the direction whatever orientation rule is also recorded.
    result = recorded(orientation_source="first_phase", growth_direction_yx=(0, -1))
    paragraph = methods_paragraph(result)
    assert "The growth direction was set by the supplied vector (0, -1), given as (y, x)." in paragraph
    assert "first phase" not in paragraph


def test_the_growth_rate_names_the_phases_it_counts(tmp_path):
    result = _recorded_settings(_comet_result())
    result["summary"]["dynamics"] = {"growth_rate": {
        "min_observations": 5, "n_segments_counted": 1540, "n_short_segments_excluded": 31}}
    paragraph = methods_paragraph(result)
    assert ("the growth rate is the median fitted speed of the growth phases with at least 5 "
            "detections (1,540 of 1,571 phases, 1,353 tracks).") in paragraph
    # A real run: the paragraph's rule and counts are the summary's.
    import json  # noqa: PLC0415
    import warnings  # noqa: PLC0415

    import mtrack  # noqa: PLC0415
    from mtrack import synth  # noqa: PLC0415

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        run = mtrack.track(synth.simulate_preset("realistic_tirf")[0], compute_hash=False)
    mtrack.write_result(run, tmp_path / "r.json")
    record = json.loads((tmp_path / "r.json").read_text())
    rule = record["summary"]["dynamics"]["growth_rate"]
    counted, short = rule["n_segments_counted"], rule["n_short_segments_excluded"]
    assert short > 0
    assert (f"with at least {rule['min_observations']} detections ({counted:,} of "
            f"{counted + short:,} phases") in methods_paragraph(record)


def test_tips_name_growth_and_shrinkage_and_the_direction_rule():
    result = _recorded_settings(_comet_result())
    result["params"]["measurement_contract"]["marker_mode"] = "labelled_tip"
    result["params"]["dynamics"].update(comet_mode=False, orientation_source="explicit_vector",
                                        coordinate_source_used="tip")
    paragraph = methods_paragraph(result)
    assert "Plus-end tip positions were projected" in paragraph
    assert "growth and shrinkage phases moved at least 0.5 µm" in paragraph
    assert "The growth direction was taken from a direction set by the user." in paragraph
    result["params"]["dynamics"]["orientation_source"] = "first_phase"
    assert "taken from each track's first phase." in methods_paragraph(result)
    result["params"]["dynamics"]["orientation_source"] = "unresolved"
    assert "growth direction" not in methods_paragraph(result)


def test_steerable_settings_and_the_velocity_method_are_named():
    result = _recorded_settings(_comet_result())
    result["params"]["detect"]["method"] = "steerable"
    result["params"]["dynamics"]["method"] = "velocity"
    paragraph = methods_paragraph(result)
    assert "(sigma 1.34 px, minimum separation 2.7 px, edge margin 2.7 px, elongation 3, 12 orientations)" in paragraph
    assert "split into phases by thresholding the smoothed velocity (at least 3 observations per phase)" in paragraph
    assert "penalty" not in paragraph
    result["params"]["dynamics"]["method"] = "wavelet_v2"
    assert 'split into phases by the "wavelet_v2" method' in methods_paragraph(result)


def test_withheld_result_gives_the_reason_and_no_rate():
    result = _comet_result()
    result["qc"]["trust"]["growth_rate"] = {
        "status": "withheld",
        "blocking": [{"code": "linking_gate_truncates_growth",
                      "reason": "Steps pile up at the 4.45 px linking distance; re-run with ≥ 6.7 px."}],
        "line": "Growth rate withheld: steps pile up.",
    }
    result["summary"]["growth_rate_um_min"] = None
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert "mtrack withheld the growth rate: Steps pile up at the 4.45 px linking distance" in paragraph
    assert "µm/min" not in paragraph and "20.3" not in paragraph
    assert " phases, " not in paragraph


def test_not_measured_result_falls_back_to_the_trust_line():
    result = _comet_result()
    result["qc"]["trust"]["growth_rate"] = {
        "status": "not_measured", "blocking": [],
        "line": "Growth rate not measured: no track had a growth phase.",
    }
    paragraph = methods_paragraph(result)
    assert "mtrack did not measure a growth rate: no track had a growth phase." in paragraph
    assert "median fitted speed" not in paragraph


def test_curated_result_states_its_counts():
    result = _comet_result()
    result["qc"]["curation"] = {"n_operations": 9, "n_rejected": 12, "n_verified": 1530,
                                "n_splits": 2, "n_merges": 1, "n_tracks_created": 0}
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert ("A person removed 12 tracks from the analysis, split 2 tracks, merged 1 pair of tracks "
            "and verified 1,530 tracks.") in paragraph


def test_assistant_edits_are_not_called_by_hand():
    result = _comet_result()
    result["qc"]["curation"] = {"n_operations": 3, "n_operations_human": 1,
                                "n_operations_assistant": 2, "n_rejected": 2, "n_verified": 1}
    paragraph = methods_paragraph(result)
    assert ("A person and an AI assistant removed 2 tracks from the analysis and verified 1 track."
            in paragraph)
    assert "by hand" not in paragraph


def test_recorded_empty_curation_says_not_edited():
    result = _comet_result()
    result["qc"]["curation"] = {"n_operations": 0, "n_rejected": 0, "n_verified": 0}
    assert "No track was edited after tracking." in methods_paragraph(result)


def test_single_plane_frame_window_roi_drift_and_user_calibration():
    result = _comet_result()
    result["source"].update(raw_axes="TZYX", z_reduction=3,
                            pixel_size_calibration_source="user",
                            frame_interval_calibration_source="metadata")
    result["params"]["load"].update(source_n_frames=200, source_frame_indices=list(range(10, 71)))
    result["params"]["roi"] = {"shapes": ["polygon"], "n_detections_before_roi": 20000,
                               "n_detections_outside_roi": 847}
    result["params"]["preprocess"]["drift"] = {"applied": True}
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert "The analysis used 61 frames of channel 0: source frames 10 to 70 (numbered from 0) of 200" in paragraph
    assert "at z plane 3 (numbered from 0)" in paragraph
    assert "inside a polygonal region of interest" in paragraph
    assert "847 of 20,000 detections" in paragraph
    assert "Stage drift was corrected before detection." in paragraph
    assert ("0.147 µm/px and 1 s per frame; the pixel size was supplied by the user and "
            "the frame interval came from file metadata.") in paragraph


def test_projection_named_only_when_the_source_had_a_z_axis():
    result = _comet_result()
    result["source"].update(raw_axes="TZYX", z_reduction="mean")
    assert "as a mean-intensity projection in z" in methods_paragraph(result)
    result["source"]["z_reduction"] = "middle"
    assert "at the middle z plane" in methods_paragraph(result)


def test_assumed_calibration_is_marked():
    result = _comet_result()
    result["source"]["pixel_size_calibration_source"] = "assumed"
    paragraph = methods_paragraph(result)
    assert "calibrated at an assumed 0.147 µm/px and 1 s per frame" in paragraph


def test_missing_calibration_is_stated():
    result = _comet_result()
    for key in ("pixel_size_um", "frame_interval_s"):
        result["source"][key] = None
    paragraph = methods_paragraph(result)
    assert "calibration were not recorded" in paragraph
    assert "µm)" not in paragraph  # no µm conversion without a pixel size
    result["source"]["frame_interval_s"] = 2.0
    assert ("calibrated at 2 s per frame (file metadata); the pixel size was not recorded."
            in methods_paragraph(result))


def test_unknown_enum_values_are_quoted_not_guessed():
    result = _comet_result()
    result["params"]["detect"]["method"] = "wavelet_v2"
    result["params"]["link"]["method"] = "hungarian_plus"
    result["qc"]["trust"]["growth_rate"]["status"] = "provisional"
    paragraph = methods_paragraph(result)
    assert 'with "wavelet_v2"' in paragraph
    assert '"hungarian_plus"' in paragraph
    assert 'usable with caveats' not in paragraph
    assert 'rated the growth rate "provisional"' in paragraph


def test_labelled_tip_and_external_detections():
    result = _comet_result()
    result["params"]["measurement_contract"]["marker_mode"] = "labelled_tip"
    result["params"]["detect"] = {"method": "TrackMate", "source": "external",
                                  "detector": {"name": "TrackMate", "version": "7.11"},
                                  "n_detections": 12345}
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert paragraph.startswith("Labelled microtubule tips were tracked with mtrack")
    assert "Detections were supplied by TrackMate 7.11 (12,345 detections)" in paragraph
    assert "difference-of-Gaussians" not in paragraph


def test_revision_is_named_with_the_hash():
    result = _comet_result()
    revision = "f" * 40
    result["params"]["execution"]["source_revision"] = revision
    paragraph = methods_paragraph(result)
    assert paragraph.startswith(
        f"EB comets were tracked with mtrack 0.1.1 (revision {revision}, source tree 8f94b0ae3991).")
    assert paragraph.count("8f94b0ae3991") == 1


def _run(factor, px, median):
    return {"factor": factor, "linking_distance_px": px,
            "growth_rate": {"median_um_min": median, "status": "usable_with_caveats"
                            if median is not None else "withheld",
                            "line": "Growth rate withheld: steps pile up." if median is None
                            else "Growth rate usable with caveats."}}


def test_check_with_every_run_rated_states_the_spread():
    result = _comet_result()
    report = {"runs": [_run(0.75, 4.45, 19.8), _run(1.0, 5.937246, 20.33), _run(1.5, 8.91, 21.0)],
              "spread": {"percent_of_reference": 5.93}}
    paragraph = methods_paragraph(result, check=report)
    _assert_plain(paragraph)
    assert ("Linking was repeated with maximum steps of 4.45, 5.94 and 8.91 px; the median "
            "growth rate varied by 5.9% across these runs.") in paragraph


def test_mixed_check_names_the_runs_that_gave_a_rate():
    """The numbers of a real five-run check: three runs withheld."""
    result = _comet_result()
    report = {
        "runs": [_run(0.75, 4.45, None), _run(0.9, 5.34, 20.230493), _run(1.0, 5.937246, 20.330674),
                 _run(1.1, 6.53, None), _run(1.5, 8.91, None)],
        "spread": {"n_runs": 5, "n_runs_with_rate": 2, "percent_of_reference": 0.49},
        # The conclusion string is not read; a forged one changes nothing.
        "conclusion": "Every run gave a rate; quote anything.",
    }
    paragraph = methods_paragraph(result, check=report)
    _assert_plain(paragraph)
    assert ("Linking was repeated at five maximum steps from 4.45 to 8.91 px; the two runs "
            "that gave a growth rate (5.34 and 5.94 px) differed by 0.5%.") in paragraph
    assert "quote anything" not in paragraph
    assert "across these runs" not in paragraph
    # Status, not the median field, decides which runs gave a rate.
    report["runs"][1]["growth_rate"]["status"] = "withheld"
    assert "only the 5.94 px run gave a growth rate" in methods_paragraph(result, check=report)


def test_one_rated_run_gives_no_percentage():
    result = _comet_result()
    report = {"runs": [_run(0.75, 4.45, None), _run(1.0, 5.937246, 20.33), _run(1.5, 8.91, None)],
              "spread": {"percent_of_reference": None}}
    paragraph = methods_paragraph(result, check=report)
    _assert_plain(paragraph)
    assert ("Linking was repeated at three maximum steps from 4.45 to 8.91 px; only the 5.94 px "
            "run gave a growth rate, so the rate's dependence on the linking distance could "
            "not be measured.") in paragraph
    assert "%" not in paragraph


def test_check_where_no_run_gave_a_rate():
    report = {"runs": [_run(0.75, 4.45, None), _run(1.0, 5.937246, None), _run(1.5, 8.91, None)],
              "spread": {"percent_of_reference": None}}
    assert methods_paragraph({}, check=report).endswith(
        "Linking was repeated at three maximum steps from 4.45 to 8.91 px; none of the runs "
        "gave a growth rate.")



def _threshold_check(statuses, percent=12.5):
    return {"sweeps": ["threshold"], "runs": [],
            "threshold_runs": [{"threshold_snr": t, "growth_rate": {
                                   "status": status,
                                   "median_um_min": 20.0 if status in ("usable", "usable_with_caveats") else None}}
                               for t, status in zip((4.4, 5.5, 8.2), statuses)],
            "threshold_sweep": {"linking_distance_px": 5.937246},
            "threshold_spread": {"percent_of_reference": percent},
            "threshold_conclusion": "Forged: every run gave a rate."}


def test_threshold_methods_all_rated_and_ignores_conclusion():
    report = _threshold_check(["usable", "usable_with_caveats", "usable"])
    paragraph = methods_paragraph({}, check=report)
    assert "Detection was repeated at signal-to-noise thresholds of 4.4, 5.5 and 8.2 with the linking distance held at 5.94 px; the median growth rate varied by 12.5% across these runs." in paragraph
    assert "Linking was" not in paragraph and "Forged" not in paragraph


def test_threshold_methods_some_rated_names_the_rated_thresholds():
    report = _threshold_check(["withheld", "usable", "usable_with_caveats"])
    text = methods_paragraph({}, check=report)
    assert "the two runs that gave a growth rate (5.5 and 8.2) differed by 12.5%" in text
    assert "across these runs" not in text


def test_threshold_methods_one_and_none_rated_print_no_percentage():
    for statuses, tail in [(["withheld", "usable", "not_measured"], "only the 5.5 run gave a growth rate"),
                           (["withheld", "withheld", "not_measured"], "none of the runs gave a growth rate")]:
        text = methods_paragraph({}, check=_threshold_check(statuses))
        assert tail in text
        assert "%" not in text


def test_threshold_methods_forged_numeric_values_cannot_inject_text():
    check = _threshold_check(["usable"] * 3, percent="99; INJECT")
    check["threshold_runs"][0]["threshold_snr"] = "4; INJECT"
    check["threshold_sweep"]["linking_distance_px"] = "5; INJECT"
    text = methods_paragraph({}, check=check)
    assert "INJECT" not in text and "%" not in text


def test_old_linking_check_sentence_is_unchanged_with_new_sweeps_key():
    report = {"runs": [_run(0.75, 4.45, 19.8), _run(1, 5.94, 20.33), _run(1.5, 8.91, 21)],
              "spread": {"percent_of_reference": 5.93}}
    assert methods_paragraph({}, check=report) == methods_paragraph({}, check={**report, "sweeps": ["linking"]})



def test_methods_refuses_each_changed_check_identity_in_plain_words(tmp_path):
    import numpy as np
    import pytest
    import mtrack
    from mtrack import app_tools, synth
    from mtrack.io import write_result

    movie, _ = synth.simulate_preset("easy", n_frames=12)
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, movie.frames)
    options = {"axes": "TYX", "threshold_snr": 5.5, "sigma_px": 1.2, "max_distance_px": 9,
               "pixel_size_um": 0.107, "frame_interval_s": 2}
    result = mtrack.track(movie_path, **options)
    result_path = tmp_path / "result.json"
    write_result(result, result_path)
    report = app_tools.check({"movie_path": str(movie_path), **options})
    request = {"result_path": str(result_path), "linking_check": report}
    assert "Detection was repeated" in app_tools.methods(request)["paragraph"]
    changes = [
        (("source_sha256",), "0" * 64, "movie"),
        (("movie", "n_frames"), 999, "frame window"),
        (("movie", "frame_range"), [1, 3], "frame window"),
        (("selection", "axes_override"), "ZYX", "analysis settings"),
        (("selection", "z_reduction"), 7, "z plane"),
        (("movie", "channel"), 7, "channel"),
        (("movie", "pixel_size_um"), 0.99, "pixel size"),
        (("movie", "frame_interval_s"), 8, "frame interval"),
        (("detection", "method"), "log", "detector settings"),
        (("detection", "threshold_snr"), 7, "detection threshold"),
        (("source_tree_sha256",), "0" * 64, "software version"),
        (("analysis_options", "background"), "none", "analysis settings"),
        (("analysis_options", "link_method"), "lap_brownian", "linking settings"),
        (("analysis_options", "max_gap_frames"), 9, "linking settings"),
        (("analysis_options", "min_track_length_frames"), 9, "linking settings"),
        (("analysis_options", "sigma_px"), 9, "detector settings"),
        (("detector_settings", "sigma_px"), 9, "detector settings"),
        (("detector_settings", "min_separation_px"), 9, "detector settings"),
        (("analysis_options", "comet_mode"), False, "analysis settings"),
        (("analysis_options", "coordinate_source"), "tip", "analysis settings"),
        (("analysis_options", "projection"), "path", "analysis settings"),
        (("analysis_options", "orientation_source"), "net", "analysis settings"),
        (("analysis_options", "growth_direction_yx"), [1, 0], "analysis settings"),
        *[(("analysis_options", key), 9, "analysis settings") for key in
          ("pause_speed_um_min", "n_sigma_pause", "min_displacement_um", "min_segment_frames", "max_internal_gap_frames", "penalty_scale")],
        (("analysis_options", "assay"), "in_cell_comet", "analysis settings"),
        (("reference", "linking_distance_px"), 7, "linking settings"),
    ]
    assert sorted(report["identities"]) == ["linking", "threshold"]
    for path, value, label in changes:
        changed = copy.deepcopy(report)
        # Each sweep carries the identity it ran on, so change every one of them.
        for target in (changed, *changed["identities"].values()):
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
        with pytest.raises(ValueError) as error:
            app_tools.methods({**request, "linking_check": changed})
        message = str(error.value)
        assert f"different {label}" in message, (path, message)
        assert not re.search(r"\b[a-z]+_[a-z]+", message.replace("mt_check", "")), message
        assert not re.search(r"[0-9a-f]{64}", message), message
    # One sweep run on other settings is left out and named; the other is quoted.
    partial = copy.deepcopy(report)
    partial["identities"]["threshold"]["detection"]["threshold_snr"] = 7
    answer = app_tools.methods({**request, "linking_check": partial})
    assert answer["check_sweeps"] == ["linking"] and answer["check_left_out"] == ["threshold"]
    assert "Linking was repeated" in answer["paragraph"] and "Detection was repeated" not in answer["paragraph"]
    # A report without per-sweep identities (made before they were recorded) is matched on its top-level fields.
    legacy = {key: value for key, value in report.items() if key != "identities"}
    assert "check_left_out" in app_tools.methods({**request, "linking_check": legacy})
    assert "7 against 5.5" in app_tools._check_mismatch_sentence(
        __import__("json").loads(result_path.read_text()), {**report, "detection": {**report["detection"], "threshold_snr": 7}})



def test_sweeps_select_methods_sentences_and_missing_sweeps_means_old_report():
    check = _threshold_check(["usable"] * 3)
    check["runs"] = [_run(1, 5.94, 20.33)]
    check["spread"] = {"percent_of_reference": None}
    text = methods_paragraph({}, check=check)
    assert "Linking was" not in text and "Detection was repeated" in text
    del check["sweeps"]
    text = methods_paragraph({}, check=check)
    assert "Linking was run" in text and "Detection was repeated" not in text


def test_threshold_sentence_claims_no_spread_over_runs_without_a_median():
    # Reader finding R2: status says usable, but no median exists, so no rate was given.
    runs = [{"threshold_snr": t, "growth_rate": {"status": "usable", "median_um_min": None}} for t in (4, 5, 8)]
    text = methods_paragraph({}, check={"sweeps": ["threshold"], "threshold_runs": runs,
                                        "threshold_spread": {"percent_of_reference": 999}})
    assert "999" not in text and "varied by" not in text
    assert "none of the runs gave a growth rate" in text
    runs[1]["growth_rate"]["median_um_min"] = 20.0
    one = methods_paragraph({}, check={"sweeps": ["threshold"], "threshold_runs": runs,
                                       "threshold_spread": {"percent_of_reference": 999}})
    assert "999" not in one and "only the 5 run gave a growth rate" in one


def test_unconfirmed_assistant_edits_are_named_and_not_called_a_review():
    # Two rejections an assistant made and no person confirmed.
    result = _comet_result()
    result["qc"]["curation"] = {"n_operations": 2, "n_operations_human": 0, "n_operations_assistant": 2,
                                "n_rejected": 2, "n_tracks_before": 1373, "n_needs_human_review": 2}
    paragraph = methods_paragraph(result)
    _assert_plain(paragraph)
    assert ("An AI assistant removed 2 of 1,373 tracks from the analysis. "
            "No person reviewed these edits.") in paragraph
    assert "reviewed (" not in paragraph and "Tracks were reviewed" not in paragraph


def test_assistant_edits_a_person_has_not_yet_reviewed_are_counted():
    result = _comet_result()
    result["qc"]["curation"] = {"n_operations": 5, "n_operations_human": 2, "n_operations_assistant": 3,
                                "n_rejected": 3, "n_tracks_before": 400, "n_needs_human_review": 1}
    paragraph = methods_paragraph(result)
    assert ("A person and an AI assistant removed 3 of 400 tracks from the analysis. "
            "No person has reviewed the assistant's edits to 1 track.") in paragraph


def test_a_check_on_a_reviewed_result_is_quoted_as_run_before_review():
    result = _comet_result()
    result["qc"]["curation"] = {"n_operations": 2, "n_operations_human": 0, "n_operations_assistant": 2,
                                "n_rejected": 2, "n_tracks_before": 1373}
    report = {"runs": [_run(0.75, 4.45, 19.8), _run(1.0, 5.94, 20.3), _run(1.5, 8.91, 21.0)],
              "spread": {"percent_of_reference": 2.5}}
    paragraph = methods_paragraph(result, check=report)
    _assert_plain(paragraph)
    assert paragraph.endswith("Before review, linking was repeated with maximum steps of 4.45, 5.94 and "
                              "8.91 px; the median growth rate varied by 2.5% across these runs.")


# Real runs: each paragraph is read from a result written to disk and read back,
# as the Methods tool reads it.


def _small_movie(seed=1):
    from mtrack import synth  # noqa: PLC0415

    return synth.simulate_preset("easy", n_frames=24, height_px=96, width_px=96, seed=seed)[0]


def _saved_paragraph(result, path) -> tuple[str, dict]:
    import mtrack  # noqa: PLC0415
    from mtrack.io import _load_json_file  # noqa: PLC0415

    document = _load_json_file(mtrack.write_result(result, path), label="result")
    paragraph = methods_paragraph(document)
    _assert_plain(paragraph)
    return paragraph, document


@pytest.fixture(scope="module")
def movie_file(tmp_path_factory):
    from mtrack import synth  # noqa: PLC0415

    return synth.write_movie(_small_movie(), tmp_path_factory.mktemp("movie") / "easy.tif")


def test_imported_tracks_are_named_as_imported_not_as_tracked_or_linked(tmp_path, movie_file):
    import mtrack  # noqa: PLC0415
    from mtrack import interop  # noqa: PLC0415

    own = mtrack.track(str(movie_file))
    written = interop.export_tracks(own, "tracks-csv", tmp_path / "t.csv")
    table = pd.read_csv(written, comment="#")[["track_id", "frame", "x_px", "y_px"]]
    table.to_csv(tmp_path / "mine.csv", index=False)
    result = mtrack.track(str(movie_file), tracks=str(tmp_path / "mine.csv"),
                          tracker={"name": "othertracker", "version": "3"}, max_gap_frames=7)
    paragraph, document = _saved_paragraph(result, tmp_path / "imported.json")
    read = document["params"]["link"]["tracks_read"]
    assert paragraph.startswith(
        f"Tracks of EB comets made with othertracker 3 were imported from a CSV table "
        f"({read['n_tracks_supplied']} tracks, {read['n_points']} points) and analysed with mtrack")
    for claim in ("were tracked with", "linked", "maximum step", "bridging", '"external"',
                  "missing frame", "Before detection"):
        assert claim not in paragraph
    assert "Tracks with fewer than 5 detections were discarded." in paragraph


def test_an_uncalibrated_run_claims_no_phase_fit_and_no_micrometres(tmp_path):
    import mtrack  # noqa: PLC0415
    from mtrack.types import Calibration, Movie  # noqa: PLC0415

    for name, movie in (("array", _small_movie().frames), ("movie", Movie(_small_movie().frames, Calibration()))):
        result = mtrack.track(movie, axes="TYX") if name == "array" else mtrack.track(movie)
        paragraph, document = _saved_paragraph(result, tmp_path / f"{name}.json")
        assert document["params"]["dynamics"]["status"] == "skipped"
        for claim in ("projected", "split into phases", "growth direction", "µm)", "source \""):
            assert claim not in paragraph
        assert "calibrated at an assumed 0.1 µm/px and an assumed 1 s per frame" in paragraph
        assert "mtrack withheld the growth rate" in paragraph


def test_the_z_clause_follows_the_axes_the_movie_was_read_with(tmp_path):
    import tifffile  # noqa: PLC0415

    import mtrack  # noqa: PLC0415

    frames = _small_movie().frames
    calib = {"pixel_size_um": 0.107, "frame_interval_s": 2.0}
    slices = tmp_path / "slices.tif"
    tifffile.imwrite(slices, frames.astype(np.uint16), imagej=True, resolution=(1 / 0.107, 1 / 0.107),
                     metadata={"axes": "ZYX", "finterval": 2.0, "unit": "um"})
    stack, one = tmp_path / "stack.npy", tmp_path / "one.npy"
    np.save(stack, np.stack([frames * 0.5, frames, frames * 0.7], axis=1))
    np.save(one, frames[:, None])
    cases = [
        (mtrack.track(str(slices), axes="TYX"), None),
        (mtrack.track(str(stack), axes="TZYX", z=1, **calib), "at z plane 1 (numbered from 0)."),
        (mtrack.track(str(stack), axes="TZYX", z="middle", **calib),
         "at the middle z plane (plane 1, numbered from 0)."),
        (mtrack.track(str(stack), axes="TZYX", z="max", **calib), "as a maximum-intensity projection in z."),
        (mtrack.track(str(one), axes="TZYX", z="max", **calib), None),
    ]
    for k, (result, clause) in enumerate(cases):
        paragraph, _ = _saved_paragraph(result, tmp_path / f"z{k}.json")
        frames_sentence = next(s for s in paragraph.split(". ") if "frames of channel 0" in s)
        if clause is None:
            assert " z" not in frames_sentence, frames_sentence
        else:
            assert f"All 24 frames of channel 0 were analysed {clause}" in paragraph


def test_the_region_of_interest_is_named_by_its_recorded_shapes(tmp_path, movie_file):
    import mtrack  # noqa: PLC0415

    square = [(10, 10), (10, 80), (80, 80), (80, 10)]
    for roi, words in ((square, "a polygonal region of interest"),
                       ((5, 5, 70, 70), "a rectangular region of interest"),
                       ([(5, 5, 40, 40), [(50, 50), (50, 90), (90, 90), (90, 50)]],
                        "a region of interest made of a rectangle and a polygon")):
        paragraph, document = _saved_paragraph(mtrack.track(str(movie_file), roi=roi), tmp_path / "roi.json")
        outside = document["params"]["roi"]["n_detections_outside_roi"]
        before = document["params"]["roi"]["n_detections_before_roi"]
        assert f"Only detections inside {words} were analysed ({outside} of {before} detections" in paragraph


def test_the_threshold_is_the_one_applied_and_unmeasured_frames_are_counted(tmp_path, movie_file):
    import mtrack  # noqa: PLC0415

    for method, value in (("dog", 5), ("steerable", 8)):
        paragraph, _ = _saved_paragraph(mtrack.track(str(movie_file), auto_params=False, method=method),
                                        tmp_path / f"{method}.json")
        assert f"at a signal-to-noise threshold of {value} (the detector default)" in paragraph
        assert "could not be applied" not in paragraph
    blank = np.zeros((10, 40, 40), np.float32)
    blank[:, 20, 20] = 1000.0
    result = mtrack.track(blank, axes="TYX", background="none", threshold_snr=12,
                          pixel_size_um=0.1, frame_interval_s=1.0)
    paragraph, _ = _saved_paragraph(result, tmp_path / "blank.json")
    assert ("threshold of 12 (set by the user) and linked" in paragraph and
            "The threshold could not be applied on any of the 10 frames, because the filter response "
            "noise could not be measured on them." in paragraph)
    part = _small_movie().frames.copy()
    part[:4] = 100.0
    result = mtrack.track(part, axes="TYX", background="none", pixel_size_um=0.107, frame_interval_s=2.0)
    paragraph, _ = _saved_paragraph(result, tmp_path / "part.json")
    assert "The threshold could not be applied on 4 of the 24 frames" in paragraph


def test_only_the_tracks_split_into_phases_are_called_split():
    fixture = Path(__file__).resolve().parents[2] / "connector" / "fixtures" / "minimal-result.v1.json"
    document = json.loads(fixture.read_text())
    assert [bool(t.get("segments")) for t in document["tracks"]] == [True, True, False]
    paragraph = methods_paragraph(document)
    assert "Of the 3 tracks, 2 were split into phases" in paragraph
    assert "Each track" not in paragraph


def test_tracks_without_a_phase_are_counted_out_of_the_split_on_a_real_run(tmp_path, movie_file):
    import mtrack  # noqa: PLC0415

    result = mtrack.track(str(movie_file), min_track_length_frames=2, min_segment_frames=8)
    paragraph, document = _saved_paragraph(result, tmp_path / "short.json")
    segmented = document["params"]["dynamics"]["n_tracks_segmented"]
    analysed = len(document["tracks"])
    assert 0 < segmented < analysed == document["summary"]["n_tracks_analysed"]
    assert (f"Centroid positions of {segmented} of the {analysed} tracks were projected onto each "
            "track's principal axis and split into phases") in paragraph


def test_a_direction_vector_too_short_to_save_is_named_without_components(tmp_path, movie_file):
    import mtrack  # noqa: PLC0415

    result = mtrack.track(str(movie_file), comet_mode=False, growth_direction_yx=(1e-8, 2e-8))
    paragraph, document = _saved_paragraph(result, tmp_path / "tiny.json")
    assert document["params"]["dynamics"]["growth_direction_yx"] == [0.0, 0.0]
    assert "The growth direction was set by a supplied vector." in paragraph
    assert "(0, 0)" not in paragraph


def test_the_image_of_a_file_that_holds_several_is_named(tmp_path):
    import tifffile  # noqa: PLC0415

    import mtrack  # noqa: PLC0415

    path = tmp_path / "twins.ome.tif"
    with tifffile.TiffWriter(path, ome=True) as writer:
        for name, seed in (("left", 1), ("right", 2)):
            writer.write(_small_movie(seed).frames.astype(np.uint16), photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": 0.107,
                                   "PhysicalSizeY": 0.107, "TimeIncrement": 2.0})
    paragraph, _ = _saved_paragraph(mtrack.track(str(path), series=1), tmp_path / "image1.json")
    assert ("All 24 frames of channel 0 were analysed. The analysis used image 1 (numbered from 0) "
            'of the 2 in the file, named "right".') in paragraph
    # A name that is not short plain text is left out; the index stays.
    from mtrack.methods import _image  # noqa: PLC0415

    for name in ("a\u202eb", "x" * 41, 'say "hi"'):
        assert _image({"series": {"index": 1, "name": name, "count": 2}}) == (
            " The analysis used image 1 (numbered from 0) of the 2 in the file.")

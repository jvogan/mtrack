"""Tests for truth-known signal injection into real microscopy backgrounds."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mtrack import hybrid, synth, validate
from mtrack.types import Calibration, Movie, SourceMeta


def _background(*, value: float = 100.0, dtype: str = "uint16") -> Movie:
    yy, xx = np.mgrid[:48, :52]
    base = value + 0.12 * yy + 0.07 * xx
    frames = np.stack([base + (frame % 3) for frame in range(14)]).astype(
        np.float32
    )
    return Movie(
        frames=frames,
        calib=Calibration(
            pixel_size_um=0.107,
            frame_interval_s=2.0,
            source="metadata",
        ),
        meta=SourceMeta(
            filename="real-background.tif",
            sha256="abc123",
            dtype=dtype,
            channel=0,
            axes_override="TYX",
        ),
    )


def _params(seed: int = 41) -> synth.SimParams:
    return synth.SimParams(
        n_microtubules=4,
        seed_margin_px=5.0,
        initial_length_um=(0.2, 1.0),
        max_length_um=3.0,
        burn_in_s=0.0,
        catastrophe_freq_per_min=0.0,
        pause_freq_per_min=0.0,
        boundary_catastrophe=False,
        snr=6.0,
        psf_sigma_px=0.9,
        seed=seed,
    )


def test_injection_is_pixel_and_groundtruth_byte_deterministic(tmp_path):
    source = _background()
    before = source.frames.copy()
    first = hybrid.inject_comets(source, _params(), peak_signal_adu=240.0)
    second = hybrid.inject_comets(source, _params(), peak_signal_adu=240.0)

    assert np.array_equal(source.frames, before)
    assert np.array_equal(first.movie.frames, second.movie.frames)
    assert np.array_equal(first.signal_frames, second.signal_frames)
    assert first.groundtruth.params == second.groundtruth.params
    path_a = synth.write_groundtruth(first.groundtruth, tmp_path / "a.json")
    path_b = synth.write_groundtruth(second.groundtruth, tmp_path / "b.json")
    assert path_a.read_bytes() == path_b.read_bytes()
    roundtrip = synth.read_groundtruth(path_a)
    assert roundtrip.params["hybrid"] == first.groundtruth.params["hybrid"]
    assert roundtrip.params["coverage"] == first.groundtruth.params["coverage"]
    assert math.isnan(validate.score(roundtrip.points, roundtrip)["precision"])


def test_truth_identities_and_coordinates_align_with_injected_signal():
    audited = hybrid.record_background_leakage_audit(
        _background(),
        method="mtrack.detect_spots",
        criterion="zero detections at the exact scoring parameters",
        evidence_points=pd.DataFrame(columns=["frame", "y_px", "x_px"]),
        parameters={"method": "dog", "threshold_snr": 14.5},
    )
    run = hybrid.inject_comets(
        audited,
        _params(),
        peak_signal_adu=240.0,
    )
    points = run.groundtruth.points
    assert not points.empty
    assert not points.duplicated(["track_id", "frame"]).any()
    assert set(points["track_id"]) == set(range(run.groundtruth.n_tracks))
    for row in points.itertuples():
        y = int(np.clip(round(row.y_px), 0, run.signal_frames.shape[1] - 1))
        x = int(np.clip(round(row.x_px), 0, run.signal_frames.shape[2] - 1))
        assert run.signal_frames[row.frame, y, x] > 0.0

    ceiling = validate.score(points, run.groundtruth)
    assert ceiling["recall"] == 1.0
    assert ceiling["precision"] == 1.0
    assert ceiling["idf1"] == 1.0


def test_shape_dtype_and_calibration_are_taken_from_background():
    source = _background(dtype="uint16")
    run = hybrid.inject_comets(source, _params(), peak_signal_adu=200.0)

    assert run.movie.frames.shape == source.frames.shape
    assert run.movie.frames.dtype == np.float32
    assert run.movie.meta.dtype == "uint16"
    assert run.groundtruth.source.n_frames == source.n_frames
    assert run.groundtruth.source.height_px == source.shape_yx[0]
    assert run.groundtruth.source.width_px == source.shape_yx[1]
    assert run.movie.calib == source.calib
    assert run.groundtruth.calib == source.calib
    effective = run.groundtruth.params["hybrid"]["effective_sim_params"]
    assert effective["n_frames"] == source.n_frames
    assert effective["height_px"] == source.shape_yx[0]
    assert effective["width_px"] == source.shape_yx[1]
    assert effective["pixel_size_um"] == source.calib.pixel_size_um
    assert effective["frame_interval_s"] == source.calib.frame_interval_s
    provenance = run.groundtruth.params["hybrid"]
    assert provenance["signal_noise_model"] == "deterministic_mean_signal_only"
    assert provenance["photon_shot_noise_added"] is False
    assert "camera gain" in provenance["photon_shot_noise_note"]


def test_possible_residual_objects_make_precision_and_f1_unavailable():
    run = hybrid.inject_comets(_background(), _params(), peak_signal_adu=200.0)
    score = validate.score(run.groundtruth.points, run.groundtruth)

    assert score["detection"]["precision_scope"] == "no_fully_reviewed_frames"
    assert math.isnan(score["precision"])
    assert math.isnan(score["f1"])
    provenance = run.groundtruth.params["hybrid"]
    assert provenance["schema"] == "mtrack.hybrid.v2"
    assert "precision" in provenance["withheld_metrics"]
    assert provenance["residual_object_policy"] == "possible"
    assert provenance["background_leakage_audit"]["status"] == "not_run"
    assert provenance["valid_metrics"] == []
    assert provenance["metric_interpretation"] == (
        "composite_background_assisted_upper_bounds"
    )
    assert provenance["composite_upper_bound_metrics"] == [
        "recall",
        "matched_localisation",
        "truth_denominator_identity_coverage",
    ]
    assert "native-background predictions" in provenance["metric_interpretation_note"]
    assert "chance matches" in provenance["metric_interpretation_note"]
    assert run.groundtruth.params["coverage"]["scope"] == (
        "composite_background_assisted_upper_bounds"
    )


def test_only_a_full_pixel_bound_zero_candidate_audit_enables_precision():
    source = _background()
    passed = hybrid.record_background_leakage_audit(
        source,
        method="mtrack.detect_spots",
        criterion="zero detections at the exact scoring parameters",
        evidence_points=pd.DataFrame(columns=["frame", "y_px", "x_px"]),
        parameters={"method": "dog", "threshold_snr": 14.5},
    )
    run = hybrid.inject_comets(passed, _params(), peak_signal_adu=200.0)
    assert run.groundtruth.params["coverage"]["complete"] is True
    assert (
        run.groundtruth.params["hybrid"]["residual_object_policy"]
        == "audit_passed"
    )
    audited_provenance = run.groundtruth.params["hybrid"]
    assert audited_provenance["valid_metrics"] == ["all_groundtruth_metrics"]
    assert audited_provenance["composite_upper_bound_metrics"] == []
    assert audited_provenance["metric_interpretation"] == (
        "audited_groundtruth_metrics"
    )

    detections = pd.DataFrame(
        [{"frame": 0, "y_px": 2.0, "x_px": 3.0, "det_id": 0}]
    )
    failed = hybrid.record_background_leakage_audit(
        source,
        method="mtrack.detect_spots",
        criterion="zero detections at the exact scoring parameters",
        evidence_points=detections,
        parameters={"method": "dog", "threshold_snr": 14.5},
    )
    failed_run = hybrid.inject_comets(failed, _params(), peak_signal_adu=200.0)
    assert failed_run.groundtruth.params["coverage"]["complete"] is False
    failed_provenance = failed_run.groundtruth.params["hybrid"]
    assert failed_provenance["valid_metrics"] == []
    assert failed_provenance["metric_interpretation"] == (
        "composite_background_assisted_upper_bounds"
    )
    assert "chance matches" in failed_provenance["metric_interpretation_note"]
    assert "all_population_growth_estimates" in failed_provenance["withheld_metrics"]
    assert failed.leakage_audit.status == "failed"
    assert failed.leakage_audit.background_pixels_sha256 is not None
    assert failed.leakage_audit.scoring_params_sha256 is not None
    assert failed.leakage_audit.evidence_sha256 is not None


def test_zero_count_without_concrete_detector_evidence_cannot_pass():
    with pytest.raises(ValueError, match="concrete pandas DataFrame"):
        hybrid.record_background_leakage_audit(
            _background(),
            method="mtrack.detect_spots",
            criterion="zero detections",
            residual_candidates=0,
        )
    with pytest.raises(ValueError, match="schema columns"):
        hybrid.record_background_leakage_audit(
            _background(),
            method="mtrack.detect_spots",
            criterion="zero detections",
            evidence_points=pd.DataFrame(),
        )


def test_temporal_background_is_deterministic_and_records_derivation():
    source = _background()
    first = hybrid.derive_temporal_background(source, quantile=0.25)
    second = hybrid.derive_temporal_background(source, quantile=0.25)

    assert np.array_equal(first.movie.frames, second.movie.frames)
    assert np.array_equal(first.movie.frames[0], first.movie.frames[-1])
    assert first.movie.calib == source.calib
    assert first.provenance == second.provenance
    assert first.provenance["mode"] == "derived_temporal_quantile"
    assert first.provenance["residual_objects"] == "possible"


def test_integer_clipping_is_rejected_or_explicitly_recorded():
    source = _background(value=250.0, dtype="uint8")
    with pytest.raises(ValueError, match="would clip"):
        hybrid.inject_comets(
            source,
            _params(),
            peak_signal_adu=120.0,
            output_dtype="uint8",
        )

    run = hybrid.inject_comets(
        source,
        _params(),
        peak_signal_adu=120.0,
        output_dtype="uint8",
        clipping_policy="record",
    )
    provenance = run.groundtruth.params["hybrid"]
    assert provenance["clipped_high_pixels"] > 0
    assert run.movie.frames.min() >= 0
    assert run.movie.frames.max() <= 255


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (
            lambda: hybrid.inject_comets(
                Movie(
                    np.ones((3, 8, 8), np.float32),
                    calib=Calibration(source="assumed"),
                )
            ),
            "trusted background calibration",
        ),
        (
            lambda: hybrid.inject_comets(
                _background(), _params(), peak_signal_adu=float("nan")
            ),
            "finite number",
        ),
        (
            lambda: hybrid.record_background_leakage_audit(
                _background(),
                method="",
                criterion="zero detections",
                residual_candidates=0,
            ),
            "method",
        ),
        (
            lambda: hybrid.derive_temporal_background(_background(), quantile=1.1),
            "quantile",
        ),
        (
            lambda: hybrid.inject_comets(_background(), _params(), output_dtype="float64"),
            "float32",
        ),
    ],
)
def test_invalid_inputs_fail_closed(call, message):
    with pytest.raises(ValueError, match=message):
        call()

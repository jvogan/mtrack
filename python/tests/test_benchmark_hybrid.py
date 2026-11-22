"""Tests for the real-background hybrid benchmark protocol and truth policy."""

from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mtrack.types import Calibration, Movie, POINT_COLUMNS, SourceMeta


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "benchmark_hybrid", ROOT / "scripts" / "benchmark_hybrid.py"
)
assert SPEC is not None and SPEC.loader is not None
benchmark_hybrid = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = benchmark_hybrid
SPEC.loader.exec_module(benchmark_hybrid)


def _fixture_background_receipts() -> dict[str, dict[str, object]]:
    """Receipts with the real shape and dataset ids, but no real bytes behind them."""
    return {
        phase: {
            "dataset": str(source["dataset"]),
            "filename": f"{phase}-fixture.tif",
            "bytes": 1,
            "sha256": "0" * 64,
            "registry_sha256": "0" * 64,
        }
        for phase, source in benchmark_hybrid.PHASE_SOURCES.items()
    }


@pytest.fixture
def fixture_background_receipts(monkeypatch):
    """Freeze and validate the protocol without the git-ignored background movies.

    The freeze tests prove the comparison logic: a changed definition, runtime,
    receipt layout or freeze meaning is refused. None of that depends on the
    movie bytes, and a clone without ``data/`` has no movie to hash, so the
    receipt is a fixed stand-in here. Hashing a real file is covered separately
    by the missing-file test and, when the data is present, by the registry
    match test.
    """
    receipts = _fixture_background_receipts()
    monkeypatch.setattr(
        benchmark_hybrid,
        "background_data_receipts",
        lambda: _fixture_background_receipts(),
    )
    return receipts


def _movie(n_frames: int = 167, shape_yx: tuple[int, int] = (12, 13)) -> Movie:
    values = np.arange(n_frames * shape_yx[0] * shape_yx[1], dtype=np.float32)
    return Movie(
        values.reshape((n_frames, *shape_yx)) % 251,
        calib=Calibration(0.2, 3.0, source="metadata"),
        meta=SourceMeta(filename="negative-control.tif", dtype="uint8"),
    )


def test_protocol_keeps_development_and_holdout_disjoint():
    windows = benchmark_hybrid.PHASE_WINDOWS
    dev_frames = set(range(*windows["development"]))
    holdout_frames = set(range(*windows["holdout"]))
    assert dev_frames
    assert holdout_frames
    assert benchmark_hybrid.PHASE_SOURCES["development"]["dataset"] != (
        benchmark_hybrid.PHASE_SOURCES["holdout"]["dataset"]
    )
    assert set(benchmark_hybrid.PHASE_SEEDS["development"]).isdisjoint(
        benchmark_hybrid.PHASE_SEEDS["holdout"]
    )
    assert benchmark_hybrid.protocol_fingerprint() == (
        benchmark_hybrid.protocol_fingerprint()
    )
    assert benchmark_hybrid.CONTROLLED_THRESHOLDS_SNR == (10.0, 14.5)
    for kwargs in benchmark_hybrid.CONTROLLED_TRACK_KWARGS.values():
        assert kwargs["min_separation_px"] == 2.0
        assert kwargs["edge_margin_px"] == 2.0
    strata = {s.name: s.target_dog_peak_snr for s in benchmark_hybrid.SCENARIOS}
    assert strata["clean"] > 14.5
    assert strata["realistic"] > 14.5
    assert strata["low_snr"] == 10.0
    assert "local maximum within match_radius_px" in (
        benchmark_hybrid.protocol_definition()["scenario_axis"]
    )
    protocol = benchmark_hybrid.protocol_definition()
    assert protocol["correction_of_protocol"] == (
        "27a178d7d83aca931c86f248153686f018bd7511403afbd6d882e419ee5bd543"
    )
    assert "four low_snr/fixed_snr_14.5 rows" in protocol["correction_reason"]
    assert "zero tracker-output points" in protocol["correction_reason"]
    assert "cell line" not in benchmark_hybrid.__doc__.lower()
    assert protocol["scorer"]["prediction_input"] == "result.points"
    assert protocol["background_modes"]["raw"]["metric_scope"] == (
        "qualitative_composite_background_assisted_upper_bounds"
    )
    assert "fail closed" in protocol["background_audit"]["row_authorization"]
    assert protocol["clipping_policy"]["strata"]["material"].startswith(
        "one or more"
    )
    assert "do not reject" in protocol["clipping_policy"]["acceptance"]
    assert protocol["freeze_receipt_schema"] == {
        "frozen_after": "controlled_v2_development_complete_before_healthy_holdout",
        "source_receipts": [
            "source_sha256",
            "runtime_versions",
            "background_data",
        ],
        "meaning": (
            "the complete controlled-v2 development matrix finished before "
            "the fresh healthy holdout was scored"
        ),
    }


def test_background_selection_is_deterministic_and_phase_bounded(monkeypatch):
    monkeypatch.setattr(benchmark_hybrid, "CROP_SHAPE", (8, 9))
    source = _movie()
    first, first_info = benchmark_hybrid.select_background(
        source, "development", 11
    )
    second, second_info = benchmark_hybrid.select_background(
        source, "development", 11
    )
    holdout, holdout_info = benchmark_hybrid.select_background(
        source, "holdout", 11
    )

    assert np.array_equal(first.frames, second.frames)
    assert first_info == second_info
    assert first.frames.shape == (36, 8, 9)
    assert first.calib == source.calib
    assert first_info["source_dataset"] == "zenodo-4501412-eb3-timelapse"
    assert holdout_info["source_dataset"] == "zenodo-6850280-llcpk1-live"
    assert first_info["source_frame_range"] == [91, 127]
    assert holdout_info["source_frame_range"] == [65, 101]
    assert not np.array_equal(first.frames, holdout.frames)
    assert first_info["selected_pixels_sha256"] != holdout_info[
        "selected_pixels_sha256"
    ]
    assert first_info["truth_seed"] == 11
    assert first_info["crop_selection_seed"] == 11 + 1_009_003
    assert first_info["phase_randomisation_seed"] == 11 + 8_675_309
    assert "not independent" in first_info["seed_coupling"]


def test_failed_audit_withholds_prediction_denominator_and_growth_metrics():
    scored = {
        "detection": {
            "recall": 0.8,
            "rmse_px": 0.5,
            "rmse_nm": 100.0,
            "rmse_debiased_nm": 90.0,
            "along_axis_median_nm": -75.0,
            "across_axis_median_nm": 12.0,
            "precision": 0.1,
            "f1": 0.2,
            "fp": 90,
        },
        "tracking": {
            "idr": 0.7,
            "gt_coverage_mean": 0.75,
            "idf1": 0.15,
            "mota": -3.0,
            "track_purity": 0.2,
        },
        "biology": {
            "growth_rate_est": {"mean": 13.5, "median": 13.0, "n": 7},
            "growth_rate_true": {"mean": 15.0, "median": 15.0, "n": 8},
            # Discriminating traps: these flat keys do not exist in real scorer
            # output and must not override the authoritative nested records.
            "growth_rate_est_mean": 999.0,
            "growth_rate_true_mean": 998.0,
            "growth_rate_mean_rel_err": 0.04,
            "growth_rate_ks_stat": 0.1,
        },
    }
    partial = benchmark_hybrid.extract_metrics(scored, audit_passed=False)
    assert partial["detection_recall"] == 0.8
    assert partial["detection_rmse_px"] == 0.5
    assert partial["detection_rmse_nm"] == 100.0
    assert partial["detection_rmse_debiased_nm"] == 90.0
    assert partial["detection_along_axis_median_nm"] == -75.0
    assert partial["detection_across_axis_median_nm"] == 12.0
    assert partial["identity_idr"] == 0.7
    assert partial["identity_gt_coverage_mean"] == 0.75
    assert partial["detection_precision"] is None
    assert partial["detection_f1"] is None
    assert partial["identity_idf1"] is None
    assert partial["identity_mota"] is None
    assert partial["identity_track_purity"] is None
    assert partial["growth_growth_rate_mean_rel_err"] is None
    assert partial["growth_growth_rate_est_mean"] is None
    assert partial["growth_growth_rate_true_mean"] is None
    assert partial["catastrophe_metrics"] is None
    assert partial["catastrophe_metrics_status"] == "unsupported_for_eb_comets"

    complete = benchmark_hybrid.extract_metrics(scored, audit_passed=True)
    assert complete["detection_precision"] == 0.1
    assert complete["identity_idf1"] == 0.15
    assert complete["growth_growth_rate_est_mean"] == 13.5
    assert complete["growth_growth_rate_true_mean"] == 15.0
    assert complete["growth_growth_rate_mean_rel_err"] == 0.04


def test_multisensitivity_audit_is_parameter_bound_and_fails_on_any_detection(
    monkeypatch,
):
    background = _movie(n_frames=7)

    def fake_track(_movie, **kwargs):
        threshold = kwargs["threshold_snr"]
        detections = pd.DataFrame(
            columns=("frame", "y_px", "x_px")
        )
        if threshold == 10.0:
            detections = pd.DataFrame(
                [{"frame": 3, "y_px": 4.0, "x_px": 5.0}]
            )
        return SimpleNamespace(detections=detections, n_tracks=int(not detections.empty))

    monkeypatch.setattr(benchmark_hybrid.cli, "track", fake_track)
    audited, parameters, _elapsed = benchmark_hybrid.audit_background(background)

    assert audited.leakage_audit.status == "failed"
    assert audited.leakage_audit.residual_candidates == 1
    assert audited.leakage_audit.n_frames_evaluated == background.n_frames
    assert audited.leakage_audit.background_pixels_sha256
    assert audited.leakage_audit.scoring_params_sha256
    assert audited.leakage_audit.evidence_sha256
    assert parameters["thresholds_snr"] == [5.0, 10.0, 14.5]
    assert parameters["detected_points_by_threshold"] == {
        "snr_5": 0,
        "snr_10": 1,
        "snr_14.5": 0,
    }
    assert "may duplicate" in parameters["candidate_table"]
    assert parameters["relationship_to_benchmark_pipeline"] == (
        "diagnostic_fixed_points_not_exact_auto_resolved_parameters"
    )


def test_phase_scrambled_audit_reports_lower_sensitivity_without_minting_failure(
    monkeypatch,
):
    background = _movie(n_frames=7)
    calls = []

    def fake_track(_movie, **kwargs):
        calls.append(dict(kwargs))
        threshold = kwargs["threshold_snr"]
        detections = pd.DataFrame(columns=("frame", "y_px", "x_px"))
        if threshold == 5.0:
            detections = pd.DataFrame(
                [{"frame": 2, "y_px": 3.0, "x_px": 4.0}]
            )
        return SimpleNamespace(detections=detections, n_tracks=int(not detections.empty))

    monkeypatch.setattr(benchmark_hybrid.cli, "track", fake_track)
    audited, parameters, _elapsed = benchmark_hybrid.audit_background(
        background, background_mode="phase_scrambled"
    )

    assert audited.leakage_audit.status == "passed"
    assert audited.leakage_audit.residual_candidates == 0
    assert parameters["detected_points_by_threshold"]["snr_5"] == 1
    assert parameters["primary_thresholds_snr"] == [10.0, 14.5]
    assert parameters["sensitivity_only_thresholds_snr"] == [5.0]
    by_threshold = {call["threshold_snr"]: call for call in calls}
    for threshold in benchmark_hybrid.CONTROLLED_THRESHOLDS_SNR:
        requested = benchmark_hybrid.CONTROLLED_TRACK_KWARGS[threshold]
        for key, value in requested.items():
            assert by_threshold[threshold][key] == value
        assert by_threshold[threshold]["min_separation_px"] == 2.0
        assert by_threshold[threshold]["edge_margin_px"] == 2.0
        assert parameters["track_kwargs_by_threshold"][
            f"snr_{threshold:g}"
        ] == requested


def test_phase_scrambling_is_deterministic_and_destroys_exact_pixels(monkeypatch):
    monkeypatch.setattr(benchmark_hybrid, "CROP_SHAPE", (8, 9))
    source = _movie()
    cropped, selection = benchmark_hybrid.select_background(
        source, "development", 11
    )
    first = benchmark_hybrid.phase_scramble_background(
        cropped, seed=11, selection=selection
    )
    second = benchmark_hybrid.phase_scramble_background(
        cropped, seed=11, selection=selection
    )

    assert np.array_equal(first.movie.frames, second.movie.frames)
    assert not np.array_equal(first.movie.frames, cropped.frames)
    assert first.provenance == second.provenance
    assert first.provenance["source_pixels_sha256"] == selection[
        "selected_pixels_sha256"
    ]
    assert first.provenance["background_pixels_sha256"]
    assert "no calibrated photon shot noise" in first.provenance["limitation"]
    ratios = np.asarray(
        first.provenance["output_over_source_dog_response_mad_per_frame"],
        dtype=float,
    )
    assert 0.9 <= float(np.nanmedian(ratios)) <= 1.1
    assert float(np.mean((ratios >= 0.8) & (ratios <= 1.2))) >= 0.8


def test_frozen_protocol_detects_source_or_definition_drift(
    tmp_path, monkeypatch, fixture_background_receipts
):
    path = tmp_path / "protocol.json"
    benchmark_hybrid.write_frozen_protocol(path)
    frozen = benchmark_hybrid.validate_frozen_protocol(path)
    assert frozen["protocol_fingerprint"] == benchmark_hybrid.protocol_fingerprint()
    assert frozen["frozen_after"] == (
        "controlled_v2_development_complete_before_healthy_holdout"
    )
    assert frozen["source_receipts"] == {
        "source_sha256": frozen["source_sha256"],
        "runtime_versions": frozen["runtime_versions"],
        "background_data": frozen["background_data"],
    }

    monkeypatch.setattr(benchmark_hybrid, "MATCH_RADIUS_PX", 4.0)
    try:
        benchmark_hybrid.validate_frozen_protocol(path)
    except ValueError as exc:
        assert "protocol definition differs" in str(exc)
    else:  # pragma: no cover - failure path is the assertion
        raise AssertionError("holdout accepted a changed protocol")


def test_source_hashes_cover_every_module_and_packaged_registry(tmp_path):
    package = tmp_path / "mtrack"
    (package / "nested").mkdir(parents=True)
    (package / "_data").mkdir()
    (package / "__init__.py").write_text("VERSION = 1\n")
    (package / "nested" / "worker.py").write_text("VALUE = 2\n")
    (package / "_data" / "registry.json").write_text("{}\n")
    runner = tmp_path / "runner.py"
    runner.write_text("pass\n")

    hashes = benchmark_hybrid.source_hashes(
        package_root=package, runner_path=runner
    )
    assert set(hashes) == {
        "scripts/benchmark_hybrid.py",
        "python/src/mtrack/__init__.py",
        "python/src/mtrack/nested/worker.py",
        "python/src/mtrack/_data/registry.json",
    }
    original = hashes["python/src/mtrack/nested/worker.py"]
    (package / "nested" / "worker.py").write_text("VALUE = 3\n")
    assert benchmark_hybrid.source_hashes(
        package_root=package, runner_path=runner
    )["python/src/mtrack/nested/worker.py"] != original


def test_frozen_protocol_rejects_runtime_dependency_drift(
    tmp_path, monkeypatch, fixture_background_receipts
):
    path = tmp_path / "protocol.json"
    benchmark_hybrid.write_frozen_protocol(path)
    recorded = benchmark_hybrid.runtime_versions()
    document = json.loads(path.read_text())
    assert document["source_receipts"]["runtime_versions"] == recorded
    assert document["runtime_versions"] == recorded
    monkeypatch.setattr(
        benchmark_hybrid,
        "runtime_versions",
        lambda: {**recorded, "numpy": "changed-after-freeze"},
    )
    with pytest.raises(ValueError, match="runtime dependency versions changed"):
        benchmark_hybrid.validate_frozen_protocol(path)


def test_frozen_protocol_requires_canonical_source_receipts(
    tmp_path, fixture_background_receipts
):
    path = tmp_path / "protocol.json"
    benchmark_hybrid.write_frozen_protocol(path)
    document = json.loads(path.read_text())
    document.pop("source_receipts")
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="missing canonical source_receipts"):
        benchmark_hybrid.validate_frozen_protocol(path)


def test_frozen_protocol_rejects_stale_freeze_semantics(
    tmp_path, fixture_background_receipts
):
    path = tmp_path / "protocol.json"
    benchmark_hybrid.write_frozen_protocol(path)
    document = json.loads(path.read_text())
    document["frozen_after"] = "v1_artifact_audit_before_any_v2_rerun"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="controlled-v2 development completion"):
        benchmark_hybrid.validate_frozen_protocol(path)


def test_frozen_protocol_rejects_background_data_drift(
    tmp_path, monkeypatch, fixture_background_receipts
):
    path = tmp_path / "protocol.json"
    benchmark_hybrid.write_frozen_protocol(path)
    assert json.loads(path.read_text())["background_data"] == (
        fixture_background_receipts
    )
    changed = _fixture_background_receipts()
    changed["development"]["sha256"] = "1" * 64
    monkeypatch.setattr(benchmark_hybrid, "background_data_receipts", lambda: changed)
    with pytest.raises(ValueError, match="registered background data changed"):
        benchmark_hybrid.validate_frozen_protocol(path)


def test_background_receipt_refuses_a_missing_registered_file(tmp_path, monkeypatch):
    absent = tmp_path / "absent.tif"
    monkeypatch.setattr(
        benchmark_hybrid.datasets, "local_path", lambda _dataset_id: absent
    )
    with pytest.raises(ValueError, match="registered background file is unavailable"):
        benchmark_hybrid.background_data_receipt(
            benchmark_hybrid.PHASE_SOURCES["development"]["dataset"]
        )


@pytest.mark.parametrize("phase", sorted(benchmark_hybrid.PHASE_SOURCES))
def test_background_receipt_matches_the_registry_when_the_movie_is_present(phase):
    dataset_id = str(benchmark_hybrid.PHASE_SOURCES[phase]["dataset"])
    if not benchmark_hybrid.datasets.local_path(dataset_id).is_file():
        pytest.skip(
            f"{dataset_id} is local data (git-ignored data/); fetch it with "
            f"`python -m mtrack.datasets fetch {dataset_id}` to run this check"
        )
    receipt = benchmark_hybrid.background_data_receipt(dataset_id)
    assert receipt["dataset"] == dataset_id
    assert receipt["sha256"] == receipt["registry_sha256"]
    assert receipt["bytes"] > 0


def test_csv_nonfinite_cells_are_blank_like_json_null(tmp_path):
    path = tmp_path / "rows.csv"
    row = {
        "finite": 1.25,
        "nan": float("nan"),
        "positive_infinity": float("inf"),
        "numpy_nan": np.float64("nan"),
        "none": None,
    }
    benchmark_hybrid._write_csv(path, [row])
    with path.open(newline="") as handle:
        written = next(csv.DictReader(handle))
    assert written == {
        "finite": "1.25",
        "nan": "",
        "positive_infinity": "",
        "numpy_nan": "",
        "none": "",
    }
    assert benchmark_hybrid._json_safe(row)["nan"] is None
    assert benchmark_hybrid._json_safe(row)["positive_infinity"] is None


def _run_scenario_with_empty_tracker_points(
    monkeypatch, *, background_mode: str, audited_threshold_snr: float = 10.0
):
    movie = _movie(n_frames=3, shape_yx=(4, 5))
    audit = benchmark_hybrid.hybrid.BackgroundLeakageAudit(
        status="passed",
        method="test",
        criterion="test",
        n_frames_evaluated=movie.n_frames,
        background_pixels_sha256="sha256:" + "0" * 64,
        scoring_params_sha256="sha256:" + "a" * 64,
        residual_candidates=0,
        evidence_sha256="sha256:" + "b" * 64,
    )
    background = benchmark_hybrid.hybrid.HybridBackground(
        movie=movie,
        provenance={
            "mode": "test",
            "clipped_low_pixels": 3,
            "clipped_high_pixels": 1,
        },
        leakage_audit=audit,
    )
    points = pd.DataFrame(columns=POINT_COLUMNS)
    detections = pd.DataFrame(
        [{"frame": 0, "y_px": 1.0, "x_px": 2.0}]
    )
    result = SimpleNamespace(
        points=points,
        detections=detections,
        n_tracks=0,
        params={
            "detect": {
                "method": "dog",
                "elongation": 3.0,
                "n_orientations": 12,
                "sigma_px": benchmark_hybrid.AUDIT_SIGMA_PX,
                "threshold_snr": 10.0,
                "min_separation_px": 2.0,
                "edge_margin_px": 2.0,
            },
            "preprocess": {
                "bleach": {"method": "ratio"},
                "drift": {"applied": False},
                "background": {
                    "method": "gaussian",
                    "radius_px": 15.0,
                    "clip_negative": False,
                },
                "denoise": {"method": "none", "sigma_px": 1.0},
            },
        },
    )
    truth = SimpleNamespace(
        points=pd.DataFrame([{"frame": 0, "y_px": 1.0, "x_px": 2.0}]),
        n_tracks=1,
        params={
            "psf_sigma_px_resolved": 1.25,
            "hybrid": {
                "clipped_low_pixels": 2,
                "clipped_high_pixels": 4,
                "effective_sim_params": {"comet_length_um": 0.8},
            },
        },
    )
    injected = SimpleNamespace(movie=movie, groundtruth=truth)
    seen = {}

    monkeypatch.setattr(
        benchmark_hybrid,
        "calibrated_peak_signal_adu",
        lambda *_args, **_kwargs: (50.0, 0.25),
    )
    monkeypatch.setattr(
        benchmark_hybrid, "achieved_signal_dog_peak_snr", lambda *_a, **_k: 18.0
    )
    monkeypatch.setattr(
        benchmark_hybrid.hybrid, "inject_comets", lambda *_a, **_k: injected
    )
    monkeypatch.setattr(benchmark_hybrid.cli, "track", lambda *_a, **_k: result)

    def fake_score(prediction, _truth, **_kwargs):
        seen["prediction"] = prediction
        return {
            "config": {"prediction_source": "dataframe"},
            "counts": {"n_pred_points": len(prediction)},
            "detection": {
                "prediction_scope": "provided_points",
                "recall": 0.0,
                "precision": float("nan"),
                "f1": 0.0,
                "tp": 0,
                "fp": 0,
                "fn": 1,
            },
            "tracking": {},
            "biology": {},
        }

    monkeypatch.setattr(benchmark_hybrid.validate, "score", fake_score)
    info = {
        "source_frame_range": [91, 94],
        "crop_yx": [2, 3],
        "source_file_sha256": "c" * 64,
        "selected_pixels_sha256": "d" * 64,
        "truth_seed": 11,
        "crop_selection_seed": 11 + 1_009_003,
        "phase_randomisation_seed": 11 + 8_675_309,
        "seed_coupling": "test coupling; not independent",
    }
    resolved = benchmark_hybrid.resolved_pipeline_parameters(result)
    audited_resolved = {**resolved, "threshold_snr": audited_threshold_snr}
    counts = {
        "detected_points_by_threshold": {"snr_10": 0},
        "linked_tracks_by_threshold": {"snr_10": 0},
        "resolved_pipeline_parameters_by_threshold": {
            "snr_10": audited_resolved
        },
        "relationship_to_benchmark_pipeline": (
            "diagnostic_fixed_points_not_exact_auto_resolved_parameters"
            if background_mode == "raw"
            else "parameter_bound_to_controlled_pipeline_thresholds_10_and_14.5"
        ),
    }
    row = benchmark_hybrid.run_scenario(
        background,
        counts,
        info,
        phase="development",
        seed=11,
        scenario=benchmark_hybrid.SCENARIOS[1],
        dog_noise=2.0,
        background_mode=background_mode,
        pipeline_label="auto" if background_mode == "raw" else "fixed_snr_10",
        track_kwargs=(
            benchmark_hybrid.TRACK_KWARGS
            if background_mode == "raw"
            else benchmark_hybrid.CONTROLLED_TRACK_KWARGS[10.0]
        ),
    )
    return row, result, seen


def test_run_scenario_scores_empty_tracker_points_without_detection_fallback(
    monkeypatch,
):
    row, result, seen = _run_scenario_with_empty_tracker_points(
        monkeypatch, background_mode="phase_scrambled"
    )
    assert seen["prediction"] is result.points
    assert row["n_tracker_output_points"] == 0
    assert row["scorer_n_pred_points"] == 0
    assert row["scorer_prediction_source"] == "dataframe"
    assert row["scorer_prediction_scope"] == "provided_points"
    assert row["detection_recall"] == 0.0
    assert row["resolved_sigma_px"] == benchmark_hybrid.AUDIT_SIGMA_PX
    assert row["resolved_threshold_snr"] == 10.0
    assert row["resolved_background_method"] == "gaussian"
    resolved = json.loads(row["resolved_pipeline_parameters"])
    audited = json.loads(row["audited_resolved_pipeline_parameters"])
    assert resolved["min_separation_px"] == 2.0
    assert resolved["edge_margin_px"] == 2.0
    assert audited == resolved
    assert row["pipeline_parameters_covered_by_audit"] is True
    assert row["whole_movie_metrics_supported"] is True
    assert row["pixel_size_um"] == 0.2
    assert row["frame_interval_s"] == 3.0
    assert row["pixel_size_calibration_source"] == "metadata"
    assert row["frame_interval_calibration_source"] == "metadata"
    assert row["injected_psf_sigma_px"] == 1.25
    assert row["injected_comet_length_um"] == 0.8
    assert row["transformed_background_clipped_low_pixels"] == 3
    assert row["transformed_background_clipped_high_pixels"] == 1
    assert row["transformed_background_clipped_low_fraction"] == 3 / 60
    assert row["transformed_background_clipping_stratum"] == "material"
    assert row["final_composite_clipped_low_pixels"] == 2
    assert row["final_composite_clipped_high_pixels"] == 4
    assert row["final_composite_clipped_high_fraction"] == 4 / 60
    assert row["final_composite_clipping_stratum"] == "material"
    assert "primary thresholds SNR 10 and 14.5 only" in (
        row["background_audit_detection_rows_note"]
    )
    assert "SNR 5 detections" in row["background_audit_detection_rows_note"]


def test_passed_audit_with_resolved_parameter_mismatch_withholds_metrics(
    monkeypatch,
):
    row, _result, _seen = _run_scenario_with_empty_tracker_points(
        monkeypatch,
        background_mode="phase_scrambled",
        audited_threshold_snr=14.5,
    )
    assert row["background_audit_status"] == "passed"
    assert row["pipeline_parameters_covered_by_audit"] is False
    assert row["pipeline_audit_parameter_match_note"] == (
        "resolved_pipeline_parameters_differ_from_audit"
    )
    assert row["background_audit_authorizes_metrics"] is False
    assert row["whole_movie_metrics_supported"] is False
    assert row["detection_precision"] is None


def test_raw_row_remains_qualitative_even_when_diagnostic_audit_is_zero(
    monkeypatch,
):
    row, _result, _seen = _run_scenario_with_empty_tracker_points(
        monkeypatch, background_mode="raw"
    )
    assert row["background_audit_status"] == "passed"
    assert row["background_audit_authorizes_metrics"] is False
    assert row["whole_movie_metrics_supported"] is False
    assert row["detection_precision"] is None
    assert row["metric_interpretation"] == (
        "qualitative_composite_background_assisted_upper_bounds"
    )
    assert row["background_audit_relationship_to_pipeline"] == (
        "diagnostic_fixed_points_not_exact_auto_resolved_parameters"
    )
    assert "SNR 5, 10, and 14.5" in row["background_audit_detection_rows_note"]
    assert "may appear" in row["background_audit_detection_rows_note"]
    assert row["truth_seed"] == 11
    assert row["crop_selection_seed"] == 11 + 1_009_003
    assert row["phase_randomisation_seed"] is None

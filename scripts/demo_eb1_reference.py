#!/usr/bin/env python
"""Score mtrack against published TrackMate output on the registered EB1 movie.

The movie is Movie 2 of Mimori-Kiyosue et al., Curr Biol 2000, under the
publisher's non-commercial terms. Fetch it once for local use, then run:

    PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch zenodo-14043236-eb1-test --allow-noncommercial
    PYTHONPATH=python/src .venv/bin/python scripts/demo_eb1_reference.py

The script writes numbers only, to examples/demo/eb1-reference/manifest.json.
It detects at threshold_snr 5.0, the threshold the benchmark row for this split
records in examples/benchmark_real.csv.
It measures agreement with TrackMate output, not accuracy against human
annotation. The raw detector is scored separately from the tracked points so
that "mtrack detections" means detector output rather than filtered and
gap-interpolated track points.
"""

from __future__ import annotations

import copy
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "python" / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "python" / "src"))

from mtrack import cli, datasets, validate  # noqa: E402


DATASET_ID = "zenodo-14043236-eb1-test"
DOI = "10.5281/zenodo.14043236"
SOURCE_SHA256 = "1392e1bba3d81638fa98b70aaf7e067c682f98c6f795e9b86cf5a2ba9677c970"
MATCH_RADIUS_PX = 3.0
SEED = 0
#: The detection threshold the eb1-test row of examples/benchmark_real.csv
#: records, so this receipt and that row measure the same run.
THRESHOLD_SNR = 5.0
OUTPUT_DIR = REPO_ROOT / "examples" / "demo" / "eb1-reference"
LICENCE = "CC-BY-4.0 (Zenodo) / Elsevier user licence (Curr Biol upstream)"
MANIFEST_NAME = "manifest.json"


class DemoInvariantError(RuntimeError):
    """A source or generated-artifact claim no longer matches reality."""


def _verify_registry_entry(entry: dict[str, Any]) -> None:
    """Refuse to render if the registered scientific premises have changed."""
    expected = {
        "doi": DOI,
        "licence": LICENCE,
        "licence_tier": "noncommercial",
        "sha256": SOURCE_SHA256,
        "n_frames": 34,
        "shape_yx": [352, 288],
        "dtype": "uint8",
        "ground_truth": "trackmate-xml",
        "ground_truth_counts": {"tracks": 399, "detections": 1477},
    }
    failures = [
        f"{key}: expected {want!r}, got {entry.get(key)!r}"
        for key, want in expected.items()
        if entry.get(key) != want
    ]
    movie = entry.get("movie") or {}
    calibration = entry.get("calibration") or {}
    if movie != {
        "kind": "frame-directory",
        "path": "real_unz/REAL/EB1/test",
        "glob": "frame*.tif",
    }:
        failures.append(f"movie: unexpected registry block {movie!r}")
    if (
        calibration.get("pixel_size_um") is not None
        or calibration.get("frame_interval_s") is not None
        or calibration.get("source") != "none-in-file"
    ):
        failures.append(
            "calibration: expected unknown pixel size and frame interval with "
            f"source='none-in-file', got {calibration!r}"
        )
    note = str(entry.get("ground_truth_note") or "")
    for phrase in ("TrackMate v7.12.2 OUTPUT", "not a hand annotation"):
        if phrase not in note:
            failures.append(f"ground_truth_note: missing {phrase!r}")
    if failures:
        raise DemoInvariantError(
            "registered EB1 source no longer matches the demo's claims:\n  - "
            + "\n  - ".join(failures)
        )


def _verify_loaded_source(movie: Any, ground_truth: Any) -> None:
    failures: list[str] = []
    if tuple(movie.frames.shape) != (34, 352, 288):
        failures.append(f"movie shape: expected (34, 352, 288), got {movie.frames.shape}")
    if movie.meta.dtype != "uint8":
        failures.append(f"source dtype: expected uint8, got {movie.meta.dtype!r}")
    if str(movie.frames.dtype) != "float32":
        failures.append(
            f"loaded frame dtype: expected normalized float32, got {movie.frames.dtype}"
        )
    if movie.calib.source != "assumed":
        failures.append(
            "runtime calibration: expected source='assumed' for an uncalibrated "
            f"movie, got {movie.calib.source!r}"
        )
    if ground_truth.params.get("reference_kind") != "tool-output":
        failures.append(
            "reference kind: expected 'tool-output', got "
            f"{ground_truth.params.get('reference_kind')!r}"
        )
    if ground_truth.n_tracks != 399 or len(ground_truth.points) != 1477:
        failures.append(
            "reference counts: expected 399 tracks / 1477 detections, got "
            f"{ground_truth.n_tracks} / {len(ground_truth.points)}"
        )
    if failures:
        raise DemoInvariantError(
            "loaded EB1 source no longer matches the demo's claims:\n  - "
            + "\n  - ".join(failures)
        )


def _verify_measurements(
    detector_score: dict[str, Any],
    track_score: dict[str, Any],
    n_detections: int,
) -> None:
    """Check the arithmetic and that the two scores used the intended surfaces."""
    det = detector_score["detection"]
    counts = detector_score["counts"]
    trk_counts = track_score["counts"]
    failures: list[str] = []
    if detector_score["config"].get("prediction_source") != "dataframe":
        failures.append(
            "detector score did not use the raw detection DataFrame: "
            f"{detector_score['config'].get('prediction_source')!r}"
        )
    if track_score["config"].get("prediction_source") != "result.points":
        failures.append(
            "track score did not use filtered/gap-closed Result.points: "
            f"{track_score['config'].get('prediction_source')!r}"
        )
    if counts["n_pred_points"] != n_detections:
        failures.append(
            f"raw detection count: score saw {counts['n_pred_points']}, "
            f"pipeline emitted {n_detections}"
        )
    if det["tp"] + det["fn"] != counts["n_gt_points"]:
        failures.append("reference detection arithmetic does not close")
    if det["tp"] + det["fp"] != counts["n_pred_points"]:
        failures.append("mtrack detection arithmetic does not close")
    if not (0.0 <= float(det["recall"]) <= 1.0):
        failures.append(f"detection recall is outside [0, 1]: {det['recall']!r}")
    idf1 = track_score.get("tracking", {}).get("idf1")
    if idf1 is None or not (0.0 <= float(idf1) <= 1.0):
        failures.append(f"track agreement IDF1 is invalid: {idf1!r}")
    if trk_counts["n_gt_tracks"] != 399:
        failures.append(
            f"track score saw {trk_counts['n_gt_tracks']} reference tracks, expected 399"
        )
    if failures:
        raise DemoInvariantError(
            "agreement measurement checks failed:\n  - " + "\n  - ".join(failures)
        )


def _pixel_only_link_parameters(params: dict[str, Any]) -> dict[str, Any]:
    """Keep the reproducible pixel-space settings and omit placeholder units."""
    scalar_keys = (
        "method",
        "max_gap_frames",
        "velocity_alpha",
        "angle_penalty",
        "alt_cost_factor",
        "gate_source",
        "max_distance_px",
        "linking_distance_px",
        "n_segments_before_gap_closing",
        "gap_max_speed_px_per_frame",
        "gap_max_angle_rad",
        "gap_cost_power",
        "n_gaps_closed",
        "n_tracks",
        "n_gap_points",
        "min_track_length_frames",
        "min_displacement_px",
        "n_tracks_before_filter",
    )
    out = {key: copy.deepcopy(params[key]) for key in scalar_keys if key in params}
    diagnostics = params.get("gate_diagnostics") or {}
    diagnostic_keys = (
        "source",
        "percentile",
        "safety",
        "nn_displacement_p50_px",
        "nn_displacement_p95_px",
        "median_within_frame_spacing_px",
        "unclamped_px",
        "physical_limit_px",
        "value_px",
        "n_samples",
    )
    out["gate_diagnostics_px"] = {
        key: copy.deepcopy(diagnostics[key])
        for key in diagnostic_keys
        if key in diagnostics
    }
    out["calibration_note"] = (
        "Unit-converted diagnostics are deliberately omitted because pixel size "
        "and frame interval are unknown. Pixel-space gates are authoritative."
    )
    return out


def _manifest(
    entry: dict[str, Any],
    result: Any,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    detector = metrics["detector"]
    tracking = metrics["tracking"]
    return {
        "note": (
            "Agreement of mtrack with published TrackMate output on a real live-cell "
            "EB1-GFP movie, as numbers only. The reference is TrackMate v7.12.2 OUTPUT "
            "at its authors' settings, not a hand annotation. Recall says how much of "
            "that output mtrack recovers. Unmatched mtrack detections cannot be "
            "classified as errors from this reference."
        ),
        "what_it_shows": (
            "Raw mtrack detections and filtered/gap-closed mtrack tracks scored "
            "against TrackMate detections and tracks on all 34 frames. This is "
            "tracker agreement, not correctness."
        ),
        "measured": {
            "detector_agreement": detector,
            "track_level_agreement": tracking,
            "speed_reporting": (
                "No speed is reported. With unknown pixel size and frame interval, "
                "only px/frame would be defensible."
            ),
        },
        "source": {
            "dataset_id": DATASET_ID,
            "name": entry["name"],
            "doi": entry["doi"],
            "licence": entry["licence"],
            "licence_tier": entry["licence_tier"],
            "creators": [
                "Mimori-Kiyosue, Yuko",
                "Shiina, Nobuyuki",
                "Tsukita, Shoichiro",
                "Zhang, Zixian",
            ],
            "source_record": f"https://doi.org/{entry['doi']}",
            "attribution": entry["attribution"],
            "modifications": (
                "None to the movie. mtrack tracked the frames and scored its "
                "detections and tracks against the supplied TrackMate output; this "
                "record holds the resulting numbers and no pixels. The source "
                "creators do not endorse it."
            ),
            "sha256": entry["sha256"],
            "archive_bytes": entry["bytes"],
            "movie": copy.deepcopy(entry["movie"]),
            "frames": entry["n_frames"],
            "shape_yx": entry["shape_yx"],
            "dtype": entry["dtype"],
            "reference": {
                "format": entry["ground_truth"],
                "path": entry["ground_truth_path"],
                "tracks": entry["ground_truth_counts"]["tracks"],
                "detections": entry["ground_truth_counts"]["detections"],
                "kind": "tool-output",
                "note": entry["ground_truth_note"],
            },
            "calibration": {
                "pixel_size_um": None,
                "frame_interval_s": None,
                "source": entry["calibration"]["source"],
                "runtime_source": "assumed",
                "note": entry["calibration"]["note"],
            },
        },
        "reproduce": (
            "PYTHONPATH=python/src .venv/bin/python "
            "scripts/demo_eb1_reference.py"
        ),
        "tool": "scripts/demo_eb1_reference.py",
        "method": {
            "seed": SEED,
            "match_radius_px": MATCH_RADIUS_PX,
            "matching": (
                "mtrack.validate.score: per-frame Hungarian assignment on Euclidean "
                "distance, gated at 3 px"
            ),
            "detector_surface": "raw Result.detections; no track filter or gap points",
            "track_surface": (
                "Result.points after linking, min-length filtering, and gap closing; "
                "IDF1 is reported as similarity to TrackMate identities"
            ),
            "pipeline_defaults": (
                f"Detection threshold {THRESHOLD_SNR:.1f}, the threshold the eb1-test row of "
                "examples/benchmark_real.csv records; spot size and link distance are "
                "auto-chosen."
            ),
            "non_default_parameters": {
                "threshold_snr": {
                    "value": THRESHOLD_SNR,
                    "package_default": "automatic",
                    "why": (
                        "The registered-reference benchmark row for this split records "
                        "this threshold; this receipt measures the same run."
                    ),
                },
                "min_track_length_frames": {
                    "value": 2,
                    "package_default": 5,
                    "why": (
                        "Same registered-reference method as benchmark_real.py. The "
                        "TrackMate reference has median length 3 frames, so the package "
                        "default would make this mostly a test of the length cutoff."
                    ),
                },
                "run_dynamics": {
                    "value": False,
                    "package_default": True,
                    "why": (
                        "Pixel size and frame interval are unknown, so physical dynamics "
                        "would be fabricated."
                    ),
                },
            },
            "actual_detector_parameters": copy.deepcopy(result.params["detect"]),
            "actual_link_parameters_px_only": _pixel_only_link_parameters(
                result.params["link"]
            ),
        },
        "runtime": {
            "network": (
                "Dataset access is through mtrack.datasets. The archive is fetched "
                "only with the non-commercial opt-in and is hash-verified there; "
                "movie bytes are never written under examples/demo."
            ),
            "external_requests_during_cached_run": [],
        },
        "files": {},
        "file_sha256": {},
    }


def _verify_manifest(doc: dict[str, Any]) -> None:
    failures: list[str] = []
    source = doc.get("source") or {}
    calibration = source.get("calibration") or {}
    detector = (doc.get("measured") or {}).get("detector_agreement") or {}
    if source.get("doi") != DOI or source.get("licence") != LICENCE:
        failures.append("source DOI/licence is missing or changed")
    if source.get("sha256") != SOURCE_SHA256:
        failures.append("source archive sha256 is missing or changed")
    if calibration.get("pixel_size_um") is not None:
        failures.append("manifest fabricates a pixel size")
    if calibration.get("frame_interval_s") is not None:
        failures.append("manifest fabricates a frame interval")
    if "unmatched_mtrack_detections" not in detector:
        failures.append("detector count is not labelled unmatched")
    if "false_positive_detections" in detector:
        failures.append("detector count is incorrectly labelled false-positive")
    if doc.get("files") or doc.get("file_sha256"):
        failures.append("manifest lists a derived file; this record holds numbers only")
    manifest_text = json.dumps(doc, sort_keys=True).lower()
    if any(token in manifest_text for token in ("µm/min", "um/min", "_um_min")):
        failures.append("manifest contains a physical-speed unit")
    if failures:
        raise DemoInvariantError(
            "generated manifest checks failed:\n  - " + "\n  - ".join(failures)
        )


def main() -> int:
    random.seed(SEED)
    np.random.seed(SEED)

    print("REAL EB1 / TRACKMATE AGREEMENT DEMO")
    print("Methodology:")
    print("  Reference: TrackMate v7.12.2 output, NOT a hand annotation.")
    print("  Interpretation: recall is agreement; unmatched detections are not an error rate.")
    print("  Detection score: raw mtrack detections, 3 px per-frame Hungarian gate.")
    print("  Track score: filtered/gap-closed track points; IDF1 measures identity agreement.")
    print("  Calibration: pixel size and frame interval are unknown; no physical speed is used.")
    print(
        f"  Threshold: threshold_snr={THRESHOLD_SNR:.1f}, as the eb1-test row of "
        "examples/benchmark_real.csv records."
    )
    print("  Defaults: spot size and link distance are auto-chosen.")
    print("  Non-default: min_track_length_frames=2 (package default 5; reference median 3).")
    print("  Non-default: run_dynamics=False (physical calibration is unavailable).")

    entry = datasets.get_dataset(DATASET_ID)
    _verify_registry_entry(entry)

    if not datasets.is_available(DATASET_ID):
        print(
            f"{DATASET_ID} is not in the data folder. {entry['licence_source']}\n"
            "Fetch it for local, non-commercial use with:\n"
            "  PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch "
            f"{DATASET_ID} --allow-noncommercial",
            file=sys.stderr,
        )
        return 2
    print(f"  Cache: {DATASET_ID} available; no download needed.")
    movie = datasets.load(DATASET_ID, fetch_if_missing=False)
    ground_truth = datasets.load_ground_truth(DATASET_ID)
    if ground_truth is None:
        raise DemoInvariantError("registered dataset unexpectedly has no reference")
    _verify_loaded_source(movie, ground_truth)

    load1, load5, load15 = os.getloadavg()
    print(
        "Load average at timed pipeline start: "
        f"{load1:.2f} {load5:.2f} {load15:.2f}"
    )
    started = time.perf_counter()
    result = cli.track(
        movie,
        compute_hash=False,
        threshold_snr=THRESHOLD_SNR,
        min_track_length_frames=2,
        run_dynamics=False,
        run_qc=True,
    )
    track_seconds = time.perf_counter() - started

    detector_score = validate.score(
        result.detections, ground_truth, match_radius_px=MATCH_RADIUS_PX
    )
    track_score = validate.score(result, ground_truth, match_radius_px=MATCH_RADIUS_PX)
    _verify_measurements(
        detector_score, track_score, n_detections=int(len(result.detections))
    )

    det = detector_score["detection"]
    tracking_score = track_score["tracking"]
    non_gap_points = int((~result.points["gap"]).sum()) if not result.points.empty else 0
    metrics = {
        "detector": {
            "reference_detections": int(detector_score["counts"]["n_gt_points"]),
            "mtrack_raw_detections": int(detector_score["counts"]["n_pred_points"]),
            "matched": int(det["tp"]),
            "reference_detections_unmatched": int(det["fn"]),
            "unmatched_mtrack_detections": int(det["fp"]),
            "recall": round(float(det["recall"]), 6),
            "localisation_rmse_px": round(float(det["rmse_px"]), 6),
            "caveat": (
                "The unmatched count is disagreement with TrackMate, not an error "
                "count: this tool-derived reference cannot adjudicate the extra detections."
            ),
        },
        "tracking": {
            "metric": "IDF1",
            "idf1": round(float(tracking_score["idf1"]), 6),
            "reference_tracks": int(track_score["counts"]["n_gt_tracks"]),
            "mtrack_tracks": int(track_score["counts"]["n_pred_tracks"]),
            "identity_switches": int(tracking_score["id_switches"]),
            "track_purity": round(float(tracking_score["track_purity"]), 6),
            "target_effectiveness": round(
                float(tracking_score["target_effectiveness"]), 6
            ),
            "mtrack_scored_points": int(track_score["counts"]["n_pred_points"]),
            "mtrack_measured_points_after_filter": non_gap_points,
            "mtrack_gap_interpolated_points": int(result.points["gap"].sum()),
            "mtrack_raw_detections_not_in_scored_tracks": int(
                len(result.detections) - non_gap_points
            ),
            "caveat": (
                "IDF1 is identity similarity to TrackMate output, not accuracy "
                "against biological truth."
            ),
        },
    }

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(entry, result, metrics)
    _verify_manifest(manifest)
    manifest_path = OUTPUT_DIR / MANIFEST_NAME
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=False, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(f"Timed pipeline: {track_seconds:.3f} s")
    print(
        "Measured raw detection agreement: "
        f"recall={det['recall']:.6f} "
        f"({int(det['tp'])}/{detector_score['counts']['n_gt_points']}), "
        f"unmatched_mtrack_detections={int(det['fp'])}"
    )
    print(
        "Measured track-identity agreement: "
        f"IDF1={tracking_score['idf1']:.6f}, "
        f"mtrack_tracks={track_score['counts']['n_pred_tracks']}, "
        f"reference_tracks={track_score['counts']['n_gt_tracks']}"
    )
    print(
        f"Wrote {manifest_path.relative_to(REPO_ROOT)} "
        f"({manifest_path.stat().st_size} bytes)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

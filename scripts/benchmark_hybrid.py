#!/usr/bin/env python
"""Benchmark truth-known comets injected into a real EB3 background.

This is deliberately complementary to ``scripts/benchmark.py``.  The ordinary
synthetic benchmark has exact camera physics but an invented cell background;
this benchmark preserves real microscopy pixels and adds only a truth-known
signal layer.  It therefore tests whether real cell texture changes recovery of
injected comets without pretending that unlabelled objects in the source movie
are false positives.

Background sources and frame ranges are fixed *before* any scoring.  Holdout is
an independent acquisition, not the adjacent half of development:

* development: Zenodo EB3/nocodazole late frames 91:127, seeds 11, 29, 47
* holdout:     healthy LLC-PK1 EB3 frames 65:101, seeds 101, 131, 167

Holdout execution requires a protocol frozen by a development run.  The frozen
document hashes this script and the exact hybrid/synth/scoring/tracking sources;
editing any of them after looking at development results makes holdout refuse to
run.  This is a paper trail, not cryptographic prevention of misconduct, but it
stops accidental tune-and-retry use of the final split.

Residual-object honesty
-----------------------
The development post-nocodazole frames are a biological negative control, not
an exhaustive annotation; the healthy-cell holdout is unannotated real EB3 and
is not a negative control. Before injection the shipped pipeline is run on each
background crop at three fixed diagnostic sensitivities. The counts are detection-table
rows and may count the same physical object at more than one threshold.  Raw
background rows are qualitative composite upper bounds only: native-background
predictions or chance matches can receive credit against injected truth, and
the fixed diagnostic audit does not exactly match the automatically resolved
pipeline.  Only the phase-scrambled mode can support whole-movie metrics, and
only at its parameter-bound controlled operating points after a zero-candidate
audit.  The output makes that scope structural beside every row.

No catastrophe or rescue result is exported.  A disappearing injected EB comet
is still not evidence that the microtubule catastrophised, and a real background
does not change that observability limit.

Generated CSV/JSON lives below gitignored ``out/`` unless an explicit path is
given.  No microscopy pixels are written by this script.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass
import hashlib
from importlib import metadata
import json
import math
from pathlib import Path
import platform
import sys
import time
from typing import Any, Iterable, Optional, Sequence

import numpy as np
from scipy import ndimage


def _import_mtrack():
    root = Path(__file__).resolve().parents[1]
    src = root / "python" / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from mtrack import cli, datasets, hybrid, synth, validate  # noqa: PLC0415
    from mtrack.types import Movie, SourceMeta  # noqa: PLC0415

    return cli, datasets, hybrid, synth, validate, Movie, SourceMeta, root


cli, datasets, hybrid, synth, validate, Movie, SourceMeta, REPO_ROOT = (
    _import_mtrack()
)

PROTOCOL_SCHEMA = "mtrack.hybrid-benchmark-protocol.v2"
RESULT_SCHEMA = "mtrack.hybrid-benchmark-results.v2"
FROZEN_AFTER = "controlled_v2_development_complete_before_healthy_holdout"
CORRECTION_OF_PROTOCOL = (
    "27a178d7d83aca931c86f248153686f018bd7511403afbd6d882e419ee5bd543"
)
CORRECTION_REASON = (
    "v1 passed a Result to validate.score. When Result.points was empty, the "
    "scorer's documented general-purpose fallback scored Result.detections, so "
    "four low_snr/fixed_snr_14.5 rows (development seed 47 and holdout seeds "
    "101, 131, and 167) reported nonzero recall despite zero tracker-output "
    "points. v2 always passes result.points and records the scorer scope/count."
)
CORRECTION_REASONS = (
    CORRECTION_REASON,
    "Record scorer prediction scope and scored point count beside the tracker output.",
    "Classify raw-background scores as qualitative composite/background-assisted "
    "upper bounds because unknown native objects and chance matches confound them, "
    "and classify its fixed-threshold audit as diagnostic rather than parameter-bound "
    "to the automatically resolved pipeline.",
    "Add calibrated localisation units, normalize non-finite CSV cells to blank, "
    "freeze all mtrack Python sources and exact runtime dependency versions, and "
    "correct the acquisition wording, audit-row label, and coupled-seed provenance.",
    "Replace the viewed apoptotic v1 holdout with the previously unscored healthy "
    "LLC-PK1 acquisition so the corrected v2 runner retains a fresh data holdout.",
    "Require an exact, fail-closed match between each controlled row's resolved "
    "detection/preprocessing parameters and the passed background audit; record "
    "per-axis calibration and clipping counts/fractions beside physical metrics.",
    "After the v2 development run showed that automatic min-separation and edge "
    "margin were input-dependent and blocked 40 of 42 controlled rows, freeze both "
    "at 2.0 px (ceil of sigma_px=1.466 and the value resolved for 40 of 42 injected "
    "development rows) and run each phase audit with the exact controlled kwargs. "
    "This revision was made before any score on the fresh healthy holdout.",
    "For future runs, read absolute growth-rate means from the scorer's nested "
    "growth_rate_est/growth_rate_true records rather than nonexistent flat keys, "
    "and state that the phase audit evidence count excludes the separate SNR-5 "
    "sensitivity diagnostic. Viewed receipted artifacts remain unchanged.",
)
RUNTIME_DISTRIBUTIONS = (
    "numpy",
    "scipy",
    "pandas",
    "scikit-image",
    "tifffile",
    "imageio",
    "Pillow",
)
PHASE_SOURCES: dict[str, dict[str, Any]] = {
    "development": {
        "dataset": "zenodo-4501412-eb3-timelapse",
        "frame_range": (91, 127),
    },
    "holdout": {
        "dataset": "zenodo-6850280-llcpk1-live",
        "frame_range": (65, 101),
    },
}
PHASE_WINDOWS: dict[str, tuple[int, int]] = {
    phase: source["frame_range"] for phase, source in PHASE_SOURCES.items()
}
PHASE_SEEDS: dict[str, tuple[int, ...]] = {
    "development": (11, 29, 47),
    "holdout": (101, 131, 167),
}
CROP_SHAPE = (256, 256)
MATCH_RADIUS_PX = 3.0
AUDIT_SIGMA_PX = 1.466
AUDIT_THRESHOLDS_SNR = (5.0, 10.0, 14.5)
CONTROLLED_THRESHOLDS_SNR = (10.0, 14.5)
PHASE_SCRAMBLE_LOWPASS_SIGMA_PX = 6.0
CONTROLLED_MIN_SEPARATION_PX = 2.0
CONTROLLED_EDGE_MARGIN_PX = 2.0


@dataclass(frozen=True)
class Scenario:
    """One predeclared difficulty stratum; no value is fit to holdout."""

    name: str
    target_dog_peak_snr: float
    n_microtubules: int
    curvature_rad_per_um: float = 0.03
    bleach_tau_frames: Optional[float] = None
    drift_px_per_frame: tuple[float, float] = (0.0, 0.0)
    drift_random_walk_px: float = 0.0
    note: str = ""


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "clean",
        target_dog_peak_snr=24.0,
        n_microtubules=8,
        note="Sparse, high-contrast injected comets on real cell texture.",
    ),
    Scenario(
        "realistic",
        target_dog_peak_snr=18.0,
        n_microtubules=20,
        note="Moderate contrast/density at the source movie's real calibration.",
    ),
    Scenario(
        "crowded",
        target_dog_peak_snr=18.0,
        n_microtubules=55,
        note="Dense field; tests merge and identity failure separately from recall.",
    ),
    Scenario(
        "low_snr",
        target_dog_peak_snr=10.0,
        n_microtubules=20,
        note=(
            "Low apparent signal-to-background-noise contrast. The deterministic "
            "injected layer has no separately calibrated photon shot noise."
        ),
    ),
    Scenario(
        "bleaching",
        target_dog_peak_snr=24.0,
        n_microtubules=20,
        bleach_tau_frames=12.0,
        note="Strong signal loss through the acquisition.",
    ),
    Scenario(
        "defocus_proxy",
        target_dog_peak_snr=24.0,
        n_microtubules=20,
        bleach_tau_frames=7.0,
        note=(
            "Attenuation-only focal-loss proxy. This is not a 3-D PSF model and "
            "must not be described as defocus validation."
        ),
    ),
    Scenario(
        "relative_motion",
        target_dog_peak_snr=18.0,
        n_microtubules=20,
        drift_px_per_frame=(0.12, -0.16),
        drift_random_walk_px=0.03,
        note=(
            "Injected layer moves relative to the recorded background. This is a "
            "registration/motion stress, not literal global stage drift."
        ),
    ),
)

# Keep the product call explicit and frozen.  In particular, no threshold is
# selected from development or holdout scores by this runner.
TRACK_KWARGS: dict[str, Any] = {
    "auto_params": True,
    "background": "gaussian",
    "correct_drift": False,
    "min_track_length_frames": 5,
    "compute_hash": False,
}

CONTROLLED_TRACK_KWARGS: dict[float, dict[str, Any]] = {
    threshold: {
        **TRACK_KWARGS,
        "sigma_px": AUDIT_SIGMA_PX,
        "threshold_snr": threshold,
        "min_separation_px": CONTROLLED_MIN_SEPARATION_PX,
        "edge_margin_px": CONTROLLED_EDGE_MARGIN_PX,
    }
    for threshold in CONTROLLED_THRESHOLDS_SNR
}

SAFE_PARTIAL_DETECTION = (
    "recall",
    "rmse_px",
    "rmse_nm",
    "rmse_debiased_px",
    "rmse_debiased_nm",
    "mean_err_px",
    "median_err_px",
    "p95_err_px",
    "along_axis_median_px",
    "along_axis_median_nm",
    "across_axis_median_px",
    "across_axis_median_nm",
    "tp",
    "fn",
)

# These have a truth-only denominator or count interruptions of injected truth.
# Metrics with a prediction denominator (IDP/IDF1/purity/MOTA) are not safe when
# an unlabelled background object could legitimately generate a predicted track.
SAFE_PARTIAL_IDENTITY = (
    "idr",
    "target_effectiveness",
    "gt_coverage_mean",
    "mostly_tracked",
    "partially_tracked",
    "mostly_lost",
    "missed_gt_tracks",
    "fragmentations",
    "fragments_per_gt_track",
)

FULL_ONLY_DETECTION = ("precision", "f1", "fp")
FULL_ONLY_IDENTITY = (
    "mota",
    "idf1",
    "idp",
    "track_purity",
    "track_purity_median",
    "false_positive_tracks",
)
FULL_ONLY_GROWTH = (
    "growth_rate_est_mean",
    "growth_rate_true_mean",
    "growth_rate_mean_rel_err",
    "growth_rate_median_rel_err",
    "growth_rate_ks_stat",
    "path_length_inflation",
)


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256_array(value: np.ndarray) -> str:
    array = np.ascontiguousarray(np.asarray(value, dtype="<f4"))
    digest = hashlib.sha256()
    digest.update(_canonical_json({"dtype": "float32-le", "shape": array.shape}))
    digest.update(b"\0")
    digest.update(array.tobytes(order="C"))
    return digest.hexdigest()


def protocol_definition() -> dict[str, Any]:
    """The declared plan, intentionally independent of measured results."""
    return {
        "schema": PROTOCOL_SCHEMA,
        "correction_of_protocol": CORRECTION_OF_PROTOCOL,
        "correction_reason": CORRECTION_REASON,
        "correction_reasons": list(CORRECTION_REASONS),
        "phase_sources": {
            phase: {
                "dataset": source["dataset"],
                "frame_range": list(source["frame_range"]),
            }
            for phase, source in PHASE_SOURCES.items()
        },
        "phase_windows": {k: list(v) for k, v in PHASE_WINDOWS.items()},
        "phase_seeds": {k: list(v) for k, v in PHASE_SEEDS.items()},
        "crop_shape": list(CROP_SHAPE),
        "match_radius_px": MATCH_RADIUS_PX,
        "scenario_axis": (
            "median injected-signal-only local maximum within match_radius_px "
            "of each early truth position, divided by 1.4826*MAD of the "
            "background DoG response; both use sigma_px=1.466 and achieved "
            "value is remeasured after quantization"
        ),
        "background_audit": {
            "sigma_px": AUDIT_SIGMA_PX,
            "thresholds_snr": list(AUDIT_THRESHOLDS_SNR),
            "candidate_table": (
                "raw mode sums detection-table rows across thresholds 5, 10, and "
                "14.5; phase mode evidence counts only primary thresholds 10 and "
                "14.5, while threshold 5 is reported separately as a sensitivity "
                "diagnostic. The same physical object may contribute at multiple "
                "thresholds."
            ),
            "raw_interpretation": (
                "diagnostic only; fixed audit settings are not the automatically "
                "resolved raw pipeline parameters and cannot authorize metrics"
            ),
            "phase_scrambled_pass": (
                "zero detections at both exact controlled thresholds 10 and "
                "14.5, with sigma_px=1.466, min_separation_px=2.0, and "
                "edge_margin_px=2.0; threshold 5 uses the same geometry as a "
                "sensitivity diagnostic and remains reported"
            ),
            "row_authorization": (
                "fail closed unless the passed audit records a resolved parameter "
                "set exactly equal to the row's resolved detection and preprocessing "
                "parameters, including its requested controlled sigma and threshold"
            ),
        },
        "background_modes": {
            "raw": {
                "pixels": "unchanged cropped post-nocodazole frames",
                "pipeline": "product defaults with automatic parameters",
                "metric_scope": "qualitative_composite_background_assisted_upper_bounds",
                "limitation": (
                    "unknown native objects and chance matches can receive credit "
                    "against injected truth; fixed audit points are diagnostic and "
                    "not exact matches to the auto-resolved pipeline"
                ),
            },
            "phase_scrambled": {
                "pixels": (
                    "per-frame Gaussian lowpass plus independently Fourier-phase-"
                    "scrambled highpass, MAD matched and quantized to source dtype"
                ),
                "lowpass_sigma_px": PHASE_SCRAMBLE_LOWPASS_SIGMA_PX,
                "pipeline": "product with frozen sigma and threshold",
                "track_kwargs_by_threshold": CONTROLLED_TRACK_KWARGS,
                "limitation": (
                    "preserves measured texture spectrum, not residual object "
                    "morphology or calibrated photon shot noise"
                ),
            },
        },
        "scenarios": [asdict(s) for s in SCENARIOS],
        "track_kwargs": TRACK_KWARGS,
        "scorer": {
            "prediction_input": "result.points",
            "prediction_scope_and_count_recorded": True,
            "empty_points_policy": (
                "score the empty tracker point table; never fall back to detections"
            ),
        },
        "seed_coupling": {
            "protocol_seed": (
                "the same declared seed controls injected truth and, through fixed "
                "offsets, crop selection and phase randomisation"
            ),
            "truth_seed_offset": 0,
            "crop_selection_seed_offset": 1_009_003,
            "phase_randomisation_seed_offset": 8_675_309,
            "interpretation": (
                "crop, truth, and phase effects are deterministically coupled within "
                "a row and must not be interpreted as independent replicates"
            ),
        },
        "runtime_dependencies": list(RUNTIME_DISTRIBUTIONS),
        "freeze_receipt_schema": {
            "frozen_after": FROZEN_AFTER,
            "source_receipts": [
                "source_sha256",
                "runtime_versions",
                "background_data",
            ],
            "meaning": (
                "the complete controlled-v2 development matrix finished before "
                "the fresh healthy holdout was scored"
            ),
        },
        "physical_unit_provenance": (
            "Every result row records pixel_size_um, frame_interval_s, their "
            "independent calibration sources, and injected PSF/comet scale beside "
            "nanometre and rate metrics."
        ),
        "clipping_policy": {
            "denominator": "all pixels in the transformed or composite movie",
            "strata": {
                "none": "zero low- and high-clipped pixels",
                "material": "one or more low- or high-clipped pixels",
                "not_applicable": "no background transform was applied",
            },
            "acceptance": (
                "record and retain every stratum; do not reject or tune a run from "
                "clipping outcomes"
            ),
            "interpretation": (
                "High-end clipping can flatten or distort injected comet intensity "
                "and shape; background-transform clipping can alter the real-noise "
                "distribution. Read counts and fractions with every score."
            ),
        },
        "metric_policy": {
            "raw_qualitative_composite_detection": list(SAFE_PARTIAL_DETECTION),
            "raw_qualitative_composite_identity": list(SAFE_PARTIAL_IDENTITY),
            "full_only_detection": list(FULL_ONLY_DETECTION),
            "full_only_identity": list(FULL_ONLY_IDENTITY),
            "full_only_growth": list(FULL_ONLY_GROWTH),
            "catastrophe_rescue": "unsupported_and_not_exported",
        },
        "holdout_policy": (
            "This bounded v2 correction was defined after the preserved v1 holdout "
            "artifact was inspected. The v2 holdout therefore uses a separate, "
            "previously unscored healthy LLC-PK1 acquisition. Freeze source/runtime/"
            "data receipts before v2 scoring and do not change scientific parameters "
            "or seeds after development."
        ),
    }


def protocol_fingerprint() -> str:
    return hashlib.sha256(_canonical_json(protocol_definition())).hexdigest()


def _source_paths(
    *, package_root: Optional[Path] = None, runner_path: Optional[Path] = None
) -> dict[str, Path]:
    """Every executable mtrack module plus packaged registry, under stable keys."""
    package = package_root or REPO_ROOT / "python" / "src" / "mtrack"
    runner = runner_path or Path(__file__).resolve()
    paths = {"scripts/benchmark_hybrid.py": runner}
    paths.update(
        {
            f"python/src/mtrack/{path.relative_to(package).as_posix()}": path
            for path in sorted(package.rglob("*.py"))
        }
    )
    paths["python/src/mtrack/_data/registry.json"] = (
        package / "_data" / "registry.json"
    )
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise ValueError("protocol source is missing: " + ", ".join(missing))
    return dict(sorted(paths.items()))


def source_hashes(
    *, package_root: Optional[Path] = None, runner_path: Optional[Path] = None
) -> dict[str, str]:
    return {
        name: _sha256_file(path)
        for name, path in _source_paths(
            package_root=package_root, runner_path=runner_path
        ).items()
    }


def runtime_versions() -> dict[str, str]:
    """Exact interpreter and installed runtime distributions used by the run."""
    versions = {
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
    }
    for distribution in RUNTIME_DISTRIBUTIONS:
        try:
            versions[distribution] = metadata.version(distribution)
        except metadata.PackageNotFoundError as exc:
            raise ValueError(
                f"required runtime distribution is unavailable: {distribution}"
            ) from exc
    return versions


def background_data_receipt(dataset_id: str) -> dict[str, Any]:
    entry = datasets.get_dataset(dataset_id)
    path = datasets.local_path(dataset_id)
    if not path.is_file():
        raise ValueError(f"registered background file is unavailable: {path}")
    actual = _sha256_file(path)
    expected = str(entry.get("sha256") or "")
    if actual != expected:
        raise ValueError(
            f"{dataset_id} bytes do not match the registry: "
            f"expected {expected}, got {actual}"
        )
    return {
        "dataset": dataset_id,
        "filename": entry.get("filename"),
        "bytes": path.stat().st_size,
        "sha256": actual,
        "registry_sha256": expected,
    }


def background_data_receipts() -> dict[str, dict[str, Any]]:
    return {
        phase: background_data_receipt(str(source["dataset"]))
        for phase, source in PHASE_SOURCES.items()
    }


def current_source_receipts() -> dict[str, Any]:
    """Canonical code, runtime, and input receipts for a protocol freeze."""
    return {
        "source_sha256": source_hashes(),
        "runtime_versions": runtime_versions(),
        "background_data": background_data_receipts(),
    }


def write_frozen_protocol(path: Path) -> None:
    """Write the receipt created after a complete controlled-v2 development run.

    The CLI only reaches this function after all declared development seeds,
    modes, pipelines, and scenarios have been written successfully; partial and
    quick invocations are rejected before execution.
    """
    if path.exists():
        raise ValueError(
            f"refusing to overwrite frozen protocol {path}; choose a new path"
        )
    receipts = current_source_receipts()
    document = {
        **protocol_definition(),
        "protocol_fingerprint": protocol_fingerprint(),
        # Canonical integration surface. The three top-level aliases remain for
        # compatibility with v2 manifests that omit this field.
        "source_receipts": receipts,
        **receipts,
        "frozen_after": FROZEN_AFTER,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")


def validate_frozen_protocol(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read frozen protocol {path}: {exc}") from exc
    expected = protocol_fingerprint()
    if document.get("protocol_fingerprint") != expected:
        raise ValueError(
            "frozen protocol definition differs from this runner; refusing "
            "holdout after a protocol change"
        )
    current_receipts = current_source_receipts()
    if document.get("source_receipts") != current_receipts:
        recorded_receipts = document.get("source_receipts")
        if not isinstance(recorded_receipts, dict):
            raise ValueError(
                "frozen protocol is missing canonical source_receipts; "
                "refusing holdout"
            )
        if (
            recorded_receipts.get("runtime_versions")
            != current_receipts["runtime_versions"]
        ):
            raise ValueError(
                "runtime dependency versions changed after protocol freeze; "
                "refusing holdout"
            )
        if (
            recorded_receipts.get("background_data")
            != current_receipts["background_data"]
        ):
            raise ValueError(
                "registered background data changed after protocol freeze; "
                "refusing holdout"
            )
        current_sources = current_receipts["source_sha256"]
        recorded_sources = recorded_receipts.get("source_sha256") or {}
        changed = sorted(
            set(current_sources)
            | set(recorded_sources)
        )
        changed = [
            name
            for name in changed
            if recorded_sources.get(name) != current_sources.get(name)
        ]
        detail = f"; changed sources: {', '.join(changed)}" if changed else ""
        raise ValueError(
            "source receipts changed after protocol freeze"
            + detail
            + "; refusing holdout"
        )
    if document.get("source_sha256") != current_receipts["source_sha256"]:
        raise ValueError("top-level source_sha256 alias disagrees with source_receipts")
    if document.get("runtime_versions") != current_receipts["runtime_versions"]:
        raise ValueError(
            "top-level runtime_versions alias disagrees with source_receipts"
        )
    if document.get("background_data") != current_receipts["background_data"]:
        raise ValueError(
            "top-level background_data alias disagrees with source_receipts"
        )
    if document.get("frozen_after") != FROZEN_AFTER:
        raise ValueError(
            "protocol was not frozen after controlled-v2 development completion; "
            "refusing holdout"
        )
    return document


def _crop_origin(shape_yx: tuple[int, int], seed: int) -> tuple[int, int]:
    """Deterministic spatial sampling, declared before looking at scores."""
    h, w = shape_yx
    ch, cw = CROP_SHAPE
    if h < ch or w < cw:
        raise ValueError(
            f"background {shape_yx} is smaller than required crop {CROP_SHAPE}"
        )
    rng = np.random.default_rng(int(seed) + 1_009_003)
    y = int(rng.integers(0, h - ch + 1))
    x = int(rng.integers(0, w - cw + 1))
    return y, x


def select_background(source: Any, phase: str, seed: int) -> tuple[Any, dict[str, Any]]:
    start, stop = PHASE_WINDOWS[phase]
    dataset_id = str(PHASE_SOURCES[phase]["dataset"])
    if source.n_frames < stop:
        raise ValueError(
            f"{dataset_id} has {source.n_frames} frames; protocol needs {stop}"
        )
    y, x = _crop_origin(source.shape_yx, seed)
    ch, cw = CROP_SHAPE
    frames = source.frames[start:stop, y : y + ch, x : x + cw].copy()
    meta = SourceMeta(
        filename=source.meta.filename,
        path=None,
        sha256=source.meta.sha256,
        dtype=source.meta.dtype,
        channel=source.meta.channel,
        axes_override="TYX",
    )
    selected = Movie(frames=frames, calib=source.calib, meta=meta)
    return selected, {
        "source_dataset": dataset_id,
        "source_file_sha256": (
            source.meta.sha256
            or datasets.get_dataset(dataset_id).get("sha256")
        ),
        "phase": phase,
        "source_frame_range": [start, stop],
        "selected_pixels_sha256": _sha256_array(frames),
        "crop_yx": [y, x],
        "crop_shape": [ch, cw],
        "protocol_seed": int(seed),
        "truth_seed": int(seed),
        "crop_selection_seed": int(seed) + 1_009_003,
        "phase_randomisation_seed": int(seed) + 8_675_309,
        "seed_coupling": (
            "one protocol seed controls truth and, through fixed offsets, crop "
            "selection and phase randomisation; these effects are not independent"
        ),
    }


def phase_scramble_background(
    source: Any, *, seed: int, selection: dict[str, Any]
) -> Any:
    """Remove residual object morphology while retaining real texture spectra.

    Each frame is split into a real low-frequency layer and a high-frequency
    residual.  Only the Fourier phase of the residual is replaced.  Its
    amplitude spectrum and robust scale remain those of the measured frame,
    while the spatial arrangement that could contain an unknown comet is
    destroyed independently at every time point.  This is a transformed
    background, never described as raw microscopy.
    """
    from mtrack.detect import dog_response  # exact shipped detector convention

    def response_mad(frame: np.ndarray) -> float:
        response = dog_response(frame, AUDIT_SIGMA_PX).astype(np.float64)
        center = float(np.median(response))
        return float(np.median(np.abs(response - center)))

    rng = np.random.default_rng(int(seed) + 8_675_309)
    output = np.empty_like(source.frames, dtype=np.float64)
    per_frame_scale: list[float] = []
    source_response_mad: list[float] = []
    for frame_index, raw in enumerate(source.frames):
        frame = raw.astype(np.float64)
        low = ndimage.gaussian_filter(
            frame, PHASE_SCRAMBLE_LOWPASS_SIGMA_PX, mode="reflect"
        )
        high = frame - low
        spectrum = np.fft.rfft2(high)
        random_phase = rng.uniform(-math.pi, math.pi, spectrum.shape)
        surrogate = np.fft.irfft2(
            np.abs(spectrum) * np.exp(1j * random_phase), s=high.shape
        ).real
        surrogate -= float(np.mean(surrogate))
        target_mad = response_mad(frame)
        surrogate_response_mad = response_mad(surrogate)
        scale = target_mad / surrogate_response_mad if surrogate_response_mad > 0 else 0.0
        # The real lowpass has a small DoG response of its own. Refine the
        # highpass multiplier against the response of the *combined* frame,
        # which is the quantity threshold_snr actually divides by.
        for _ in range(4):
            combined_mad = response_mad(low + scale * surrogate)
            if combined_mad <= 0 or target_mad <= 0:
                break
            scale *= target_mad / combined_mad
        per_frame_scale.append(float(scale))
        source_response_mad.append(target_mad)
        output[frame_index] = low + scale * surrogate

    dtype = np.dtype(source.meta.dtype)
    clipped_low = clipped_high = 0
    if np.issubdtype(dtype, np.integer):
        limits = np.iinfo(dtype)
        clipped_low = int(np.count_nonzero(output < limits.min))
        clipped_high = int(np.count_nonzero(output > limits.max))
        output = np.clip(np.rint(output), limits.min, limits.max)
    transformed = Movie(
        frames=output.astype(np.float32),
        calib=source.calib,
        meta=SourceMeta(
            filename=None,
            path=None,
            sha256=None,
            dtype=str(dtype),
            channel=source.meta.channel,
            axes_override="TYX",
        ),
    )
    output_response_mad = [response_mad(frame) for frame in transformed.frames]
    response_mad_ratio = [
        out / src if src > 0 else float("nan")
        for src, out in zip(source_response_mad, output_response_mad)
    ]
    provenance = {
        "schema": "mtrack.hybrid-background.v1",
        "mode": "real_lowpass_plus_phase_scrambled_highpass",
        "source_dataset": selection["source_dataset"],
        "source_file_sha256": selection.get("source_file_sha256"),
        "source_frame_range": selection["source_frame_range"],
        "crop_yx": selection["crop_yx"],
        "crop_shape": selection["crop_shape"],
        "source_pixels_sha256": selection["selected_pixels_sha256"],
        "background_pixels_sha256": _sha256_array(transformed.frames),
        "lowpass_sigma_px": PHASE_SCRAMBLE_LOWPASS_SIGMA_PX,
        "phase_seed": int(seed) + 8_675_309,
        "phase_randomisation": "independent_per_frame",
        "highpass_amplitude_spectrum": "preserved_before_MAD_rescale",
        "highpass_scale_per_frame": per_frame_scale,
        "dog_response_sigma_px": AUDIT_SIGMA_PX,
        "source_dog_response_mad_per_frame": source_response_mad,
        "output_dog_response_mad_per_frame": output_response_mad,
        "output_over_source_dog_response_mad_per_frame": response_mad_ratio,
        "output_dtype": str(dtype),
        "clipped_low_pixels": clipped_low,
        "clipped_high_pixels": clipped_high,
        "unknown_residual_object_morphology": (
            "high-frequency residual phase destroyed; low-frequency source "
            "components remain and semantic absence is not asserted"
        ),
        "limitation": (
            "This transformation preserves low-frequency real pixels and the "
            "high-frequency power-spectrum shape, not exact object morphology. "
            "Only the parameter-bound leakage audit makes an operational blankness "
            "claim. Camera gain is unknown and no calibrated photon shot noise is "
            "added to the deterministic injection."
        ),
    }
    return hybrid.HybridBackground(movie=transformed, provenance=provenance)


def estimate_dog_response_noise(movie: Any) -> float:
    """Robust noise in the exact DoG response units the detector thresholds."""
    from mtrack.detect import dog_response

    estimates: list[float] = []
    for frame in movie.frames:
        response = dog_response(frame, AUDIT_SIGMA_PX).astype(np.float64)
        med = float(np.median(response))
        mad = float(np.median(np.abs(response - med)))
        if mad > 0 and math.isfinite(mad):
            estimates.append(1.4826 * mad)
    if not estimates:
        raise ValueError("could not estimate finite positive DoG-response noise")
    return float(np.median(estimates))


def calibrated_peak_signal_adu(
    background: Any,
    params: Any,
    *,
    target_dog_peak_snr: float,
    dog_noise: float,
) -> tuple[float, float]:
    """Map a requested detector-response SNR to hybrid ``peak_signal_adu``.

    ``peak_signal_adu`` names the renderer's centre-field reference-comet peak,
    while the product thresholds a DoG response.  They are not interchangeable.
    Render a unit signal layer, measure the DoG response at truth positions in
    the first third of the acquisition (before proxy bleaching dominates), and
    exploit renderer/filter linearity to solve the required ADU scale.
    """
    from mtrack.detect import dog_response

    probe = hybrid.inject_comets(
        background,
        params,
        peak_signal_adu=1.0,
        output_dtype="float32",
        clipping_policy="record",
    )
    truth = probe.groundtruth.points
    early_stop = max(3, probe.movie.n_frames // 3)
    early = truth[truth["frame"] < early_stop]
    if early.empty:
        early = truth
    responses = [
        dog_response(frame, AUDIT_SIGMA_PX)
        for frame in probe.signal_frames
    ]
    values: list[float] = []
    for point in early.itertuples():
        response = responses[int(point.frame)]
        value = _local_response_peak(
            response, float(point.y_px), float(point.x_px), MATCH_RADIUS_PX
        )
        if value > 0 and math.isfinite(value):
            values.append(value)
    if not values:
        raise ValueError("unit injected signal has no positive DoG response at truth")
    unit_response = float(np.median(values))
    peak_adu = float(target_dog_peak_snr) * float(dog_noise) / unit_response
    if not math.isfinite(peak_adu) or peak_adu <= 0:
        raise ValueError("could not calibrate a positive injected peak signal")
    return peak_adu, unit_response


def _local_response_peak(
    response: np.ndarray, y_px: float, x_px: float, radius_px: float
) -> float:
    """Maximum detector response inside the scorer's matching neighbourhood."""
    radius = int(math.ceil(float(radius_px)))
    y = int(round(float(y_px)))
    x = int(round(float(x_px)))
    y0, y1 = max(0, y - radius), min(response.shape[0], y + radius + 1)
    x0, x1 = max(0, x - radius), min(response.shape[1], x + radius + 1)
    if y0 >= y1 or x0 >= x1:
        return float("nan")
    return float(np.max(response[y0:y1, x0:x1]))


def achieved_signal_dog_peak_snr(
    injected: Any, background: Any, *, dog_noise: float
) -> float:
    """Remeasure the scenario axis after integer rounding and saturation."""
    from mtrack.detect import dog_response

    background_movie = (
        background.movie if isinstance(background, hybrid.HybridBackground) else background
    )
    realized_signal = (
        injected.movie.frames.astype(np.float64)
        - background_movie.frames.astype(np.float64)
    )
    truth = injected.groundtruth.points
    early_stop = max(3, injected.movie.n_frames // 3)
    early = truth[truth["frame"] < early_stop]
    if early.empty:
        early = truth
    responses = [dog_response(frame, AUDIT_SIGMA_PX) for frame in realized_signal]
    values: list[float] = []
    for point in early.itertuples():
        response = responses[int(point.frame)]
        value = _local_response_peak(
            response, float(point.y_px), float(point.x_px), MATCH_RADIUS_PX
        )
        if value > 0 and math.isfinite(value):
            values.append(value)
    return float(np.median(values) / dog_noise) if values else float("nan")


def scenario_params(scenario: Scenario, *, seed: int) -> Any:
    return synth.SimParams(
        n_microtubules=scenario.n_microtubules,
        curvature_rad_per_um=scenario.curvature_rad_per_um,
        initial_length_um=(0.5, 4.0),
        max_length_um=18.0,
        boundary_catastrophe=True,
        burn_in_s=60.0,
        growth_rate_um_min=15.0,
        growth_rate_sd_um_min=4.0,
        shrink_rate_um_min=30.0,
        shrink_rate_sd_um_min=8.0,
        catastrophe_freq_per_min=1.2,
        rescue_freq_per_min=0.5,
        pause_freq_per_min=0.3,
        resume_freq_per_min=2.0,
        gamma_catastrophe=True,
        gamma_catastrophe_shape=3.0,
        comet_length_um=0.8,
        lattice_frac=0.0,
        bleach_tau_frames=scenario.bleach_tau_frames,
        drift_px_per_frame=scenario.drift_px_per_frame,
        drift_random_walk_px=scenario.drift_random_walk_px,
        seed=int(seed),
    )


def audit_background(
    background: Any, *, background_mode: str = "raw"
) -> tuple[Any, dict[str, Any], float]:
    """Count background detection rows at three predeclared sensitivities.

    The phase-scrambled receipt is parameter-bound to its controlled thresholds.
    The raw-mode counts are diagnostic only: its benchmark pipeline resolves
    automatic parameters separately, so even zero rows here cannot authorize
    quantitative injected-object or whole-movie claims.  Counts are rows summed
    across thresholds and may duplicate the same physical object.
    """
    started = time.perf_counter()
    if background_mode not in {"raw", "phase_scrambled"}:
        raise ValueError("background_mode must be raw or phase_scrambled")
    evidence_tables = []
    counts: dict[str, int] = {}
    track_counts: dict[str, int] = {}
    resolved_by_threshold: dict[str, dict[str, Any]] = {}
    audit_movie = background.movie if isinstance(
        background, hybrid.HybridBackground
    ) else background
    for threshold in AUDIT_THRESHOLDS_SNR:
        if background_mode == "phase_scrambled":
            audit_track_kwargs = CONTROLLED_TRACK_KWARGS.get(
                threshold,
                {
                    **TRACK_KWARGS,
                    "sigma_px": AUDIT_SIGMA_PX,
                    "threshold_snr": threshold,
                    "min_separation_px": CONTROLLED_MIN_SEPARATION_PX,
                    "edge_margin_px": CONTROLLED_EDGE_MARGIN_PX,
                },
            )
        else:
            # Raw-mode points are deliberately a fixed diagnostic, not an exact
            # audit of the separate auto-resolved composite pipeline.
            audit_track_kwargs = {
                **TRACK_KWARGS,
                "sigma_px": AUDIT_SIGMA_PX,
                "threshold_snr": threshold,
            }
        result = cli.track(
            audit_movie,
            **audit_track_kwargs,
            run_dynamics=False,
            run_qc=False,
        )
        label = f"snr_{threshold:g}"
        counts[label] = int(len(result.detections))
        track_counts[label] = int(result.n_tracks)
        resolved_by_threshold[label] = resolved_pipeline_parameters(result)
        is_primary = (
            background_mode == "raw" or threshold in CONTROLLED_THRESHOLDS_SNR
        )
        if is_primary and not result.detections.empty:
            evidence = result.detections[["frame", "y_px", "x_px"]].copy()
            evidence.insert(0, "audit_threshold_snr", float(threshold))
            evidence_tables.append(evidence)
    elapsed = time.perf_counter() - started
    if evidence_tables:
        import pandas as pd  # local: runner output otherwise needs no pandas API

        evidence_points = pd.concat(evidence_tables, ignore_index=True)
    else:
        import pandas as pd

        evidence_points = pd.DataFrame(
            columns=("audit_threshold_snr", "frame", "y_px", "x_px")
        )
    audit_parameters = {
        "sigma_px": AUDIT_SIGMA_PX,
        "thresholds_snr": list(AUDIT_THRESHOLDS_SNR),
        "candidate_table": (
            "result.detections rows; summed counts may duplicate a physical "
            "object across thresholds"
        ),
        "background_mode": background_mode,
        "relationship_to_benchmark_pipeline": (
            "diagnostic_fixed_points_not_exact_auto_resolved_parameters"
            if background_mode == "raw"
            else "parameter_bound_to_controlled_pipeline_thresholds_10_and_14.5"
        ),
        "primary_thresholds_snr": (
            list(AUDIT_THRESHOLDS_SNR)
            if background_mode == "raw"
            else list(CONTROLLED_THRESHOLDS_SNR)
        ),
        "sensitivity_only_thresholds_snr": (
            []
            if background_mode == "raw"
            else [
                value
                for value in AUDIT_THRESHOLDS_SNR
                if value not in CONTROLLED_THRESHOLDS_SNR
            ]
        ),
        "detected_points_by_threshold": counts,
        "linked_tracks_by_threshold": track_counts,
        "resolved_pipeline_parameters_by_threshold": resolved_by_threshold,
        "track_kwargs_by_threshold": {
            f"snr_{threshold:g}": (
                CONTROLLED_TRACK_KWARGS.get(
                    threshold,
                    {
                        **TRACK_KWARGS,
                        "sigma_px": AUDIT_SIGMA_PX,
                        "threshold_snr": threshold,
                        "min_separation_px": CONTROLLED_MIN_SEPARATION_PX,
                        "edge_margin_px": CONTROLLED_EDGE_MARGIN_PX,
                    },
                )
                if background_mode == "phase_scrambled"
                else {
                    **TRACK_KWARGS,
                    "sigma_px": AUDIT_SIGMA_PX,
                    "threshold_snr": threshold,
                }
            )
            for threshold in AUDIT_THRESHOLDS_SNR
        },
    }
    audited = hybrid.record_background_leakage_audit(
        background,
        evidence_points=evidence_points,
        method=(
            "product_pipeline_multisensitivity_raw_background"
            if background_mode == "raw"
            else "controlled_product_operating_point_phase_scrambled_background"
        ),
        criterion=(
            "diagnostic count at fixed sigma_px=1.466 and threshold_snr 5, 10, "
            "and 14.5; zero rows does not authorize metrics because the raw "
            "benchmark pipeline resolves automatic parameters independently"
            if background_mode == "raw"
            else (
                "zero raw detections at sigma_px=1.466 and threshold_snr 10 and "
                "14.5 with min_separation_px=edge_margin_px=2.0, the exact "
                "controlled scenario operating points; "
                "threshold_snr 5 is a sensitivity diagnostic and does not mint "
                "the pass"
            )
        ),
        parameters=audit_parameters,
    )
    return audited, audit_parameters, elapsed


def _set_metric(row: dict[str, Any], prefix: str, block: dict[str, Any], key: str) -> None:
    value = block.get(key)
    if isinstance(value, np.generic):
        value = value.item()
    row[f"{prefix}_{key}"] = value


def _growth_metric_value(biology: dict[str, Any], key: str) -> Any:
    """Read the two distribution means from their authoritative nested records."""
    nested_mean_sources = {
        "growth_rate_est_mean": "growth_rate_est",
        "growth_rate_true_mean": "growth_rate_true",
    }
    nested_key = nested_mean_sources.get(key)
    if nested_key is None:
        return biology.get(key)
    distribution = biology.get(nested_key)
    return distribution.get("mean") if isinstance(distribution, dict) else None


def extract_metrics(
    score: dict[str, Any], *, audit_passed: bool
) -> dict[str, Any]:
    """Project the authoritative scorer onto metrics this truth supports."""
    row: dict[str, Any] = {}
    det = score.get("detection") or {}
    identity = score.get("tracking") or {}
    biology = score.get("biology") or {}
    for key in SAFE_PARTIAL_DETECTION:
        _set_metric(row, "detection", det, key)
    for key in SAFE_PARTIAL_IDENTITY:
        _set_metric(row, "identity", identity, key)
    for key in FULL_ONLY_DETECTION:
        row[f"detection_{key}"] = det.get(key) if audit_passed else None
    for key in FULL_ONLY_IDENTITY:
        row[f"identity_{key}"] = identity.get(key) if audit_passed else None
    for key in FULL_ONLY_GROWTH:
        row[f"growth_{key}"] = (
            _growth_metric_value(biology, key) if audit_passed else None
        )
    row["catastrophe_metrics"] = None
    row["catastrophe_metrics_status"] = "unsupported_for_eb_comets"
    return row


def resolved_pipeline_parameters(result: Any) -> dict[str, Any]:
    """Detection-affecting parameters the product actually used."""
    params = getattr(result, "params", None) or {}
    detect = params.get("detect") or {}
    preprocess = params.get("preprocess") or {}
    background = preprocess.get("background") or {}
    bleach = preprocess.get("bleach") or {}
    denoise = preprocess.get("denoise") or {}
    drift = preprocess.get("drift") or {}
    threshold_provenance = detect.get("threshold_provenance") or {}
    return {
        "detect_method": detect.get("method"),
        "detect_elongation": detect.get("elongation"),
        "detect_n_orientations": detect.get("n_orientations"),
        "sigma_px": detect.get("sigma_px"),
        "threshold_snr": detect.get("threshold_snr"),
        "threshold_snr_applied_to_all_frames": threshold_provenance.get(
            "threshold_snr_applied_to_all_frames"
        ),
        "min_separation_px": detect.get("min_separation_px"),
        "edge_margin_px": detect.get("edge_margin_px"),
        "bleach_method": bleach.get("method"),
        "drift_correction_applied": drift.get("applied"),
        "background_method": background.get("method"),
        "background_radius_px": background.get("radius_px"),
        "background_clip_negative": background.get("clip_negative"),
        "denoise_method": denoise.get("method"),
        "denoise_sigma_px": denoise.get("sigma_px"),
    }


def controlled_row_audit_match(
    *,
    background_mode: str,
    resolved: dict[str, Any],
    audit_parameters: dict[str, Any],
    requested_track_kwargs: dict[str, Any],
) -> tuple[bool, Optional[dict[str, Any]], str]:
    """Fail closed unless a controlled row exactly matches its audit receipt."""
    if background_mode != "phase_scrambled":
        return False, None, "raw_audit_is_diagnostic_not_parameter_bound"
    requested_sigma = requested_track_kwargs.get("sigma_px")
    requested_threshold = requested_track_kwargs.get("threshold_snr")
    if requested_sigma is None or requested_threshold is None:
        return False, None, "controlled_sigma_or_threshold_missing"
    requested_to_resolved = {
        "method": "detect_method",
        "elongation": "detect_elongation",
        "n_orientations": "detect_n_orientations",
        "sigma_px": "sigma_px",
        "threshold_snr": "threshold_snr",
        "min_separation_px": "min_separation_px",
        "edge_margin_px": "edge_margin_px",
        "bleach": "bleach_method",
        "correct_drift": "drift_correction_applied",
        "background": "background_method",
        "background_radius_px": "background_radius_px",
        "denoise": "denoise_method",
        "denoise_sigma": "denoise_sigma_px",
    }
    for requested_key, resolved_key in requested_to_resolved.items():
        if (
            requested_key in requested_track_kwargs
            and resolved.get(resolved_key) != requested_track_kwargs[requested_key]
        ):
            return (
                False,
                None,
                f"resolved_{resolved_key}_differs_from_controlled_request",
            )
    label = f"snr_{float(requested_threshold):g}"
    audited = (
        audit_parameters.get("resolved_pipeline_parameters_by_threshold") or {}
    ).get(label)
    if audited is None:
        return False, None, "no_resolved_audit_parameters_for_operating_point"
    if resolved != audited:
        return False, audited, "resolved_pipeline_parameters_differ_from_audit"
    return True, audited, "exact_resolved_pipeline_parameter_match"


def clipping_receipt(
    *, prefix: str, low: Optional[int], high: Optional[int], total: Optional[int]
) -> dict[str, Any]:
    """Normalize clipping counts, fractions, and non-rejecting strata."""
    if low is None or high is None or total is None:
        return {
            f"{prefix}_clipped_low_pixels": None,
            f"{prefix}_clipped_high_pixels": None,
            f"{prefix}_total_pixels": None,
            f"{prefix}_clipped_low_fraction": None,
            f"{prefix}_clipped_high_fraction": None,
            f"{prefix}_clipping_stratum": "not_applicable",
            f"{prefix}_clipping_acceptance": "recorded_not_rejected",
        }
    low, high, total = int(low), int(high), int(total)
    if low < 0 or high < 0 or total < 1 or low + high > total:
        raise ValueError(f"invalid {prefix} clipping receipt")
    return {
        f"{prefix}_clipped_low_pixels": low,
        f"{prefix}_clipped_high_pixels": high,
        f"{prefix}_total_pixels": total,
        f"{prefix}_clipped_low_fraction": low / total,
        f"{prefix}_clipped_high_fraction": high / total,
        f"{prefix}_clipping_stratum": (
            "none" if low == 0 and high == 0 else "material"
        ),
        f"{prefix}_clipping_acceptance": "recorded_not_rejected",
    }


def run_scenario(
    background: Any,
    background_audit_counts: dict[str, Any],
    background_info: dict[str, Any],
    *,
    phase: str,
    seed: int,
    scenario: Scenario,
    dog_noise: float,
    background_mode: str,
    pipeline_label: str,
    track_kwargs: dict[str, Any],
) -> dict[str, Any]:
    audit = background.leakage_audit
    params = scenario_params(scenario, seed=seed)
    peak_adu, unit_signal_dog_response = calibrated_peak_signal_adu(
        background,
        params,
        target_dog_peak_snr=scenario.target_dog_peak_snr,
        dog_noise=dog_noise,
    )
    started = time.perf_counter()
    injected = hybrid.inject_comets(
        background,
        params,
        peak_signal_adu=peak_adu,
        output_dtype=background.movie.meta.dtype,
        clipping_policy="record",
    )
    achieved_dog_snr = achieved_signal_dog_peak_snr(
        injected, background, dog_noise=dog_noise
    )
    result = cli.track(injected.movie, **track_kwargs)
    # Deliberately pass the point table, even when it is empty. validate.score's
    # general Result convenience fallback uses detections for an empty Result;
    # that is useful for detector evaluation but would inflate this end-to-end
    # tracker benchmark.
    scored = validate.score(
        result.points, injected.groundtruth, match_radius_px=MATCH_RADIUS_PX
    )
    elapsed = time.perf_counter() - started
    audit_passed = audit.status == "passed"
    resolved = resolved_pipeline_parameters(result)
    parameter_match, audited_resolved, parameter_match_note = (
        controlled_row_audit_match(
            background_mode=background_mode,
            resolved=resolved,
            audit_parameters=background_audit_counts,
            requested_track_kwargs=track_kwargs,
        )
    )
    metrics_supported = audit_passed and parameter_match
    scorer_detection = scored.get("detection") or {}
    scorer_counts = scored.get("counts") or {}
    background_provenance = (
        background.provenance
        if isinstance(background, hybrid.HybridBackground)
        else {
            "mode": "raw_registered_crop",
            "source_pixels_sha256": background_info["selected_pixels_sha256"],
        }
    )
    calibration = injected.movie.calib
    hybrid_params = injected.groundtruth.params.get("hybrid") or {}
    effective_sim_params = hybrid_params.get("effective_sim_params") or {}
    transformed_clipping = clipping_receipt(
        prefix="transformed_background",
        low=(
            background_provenance.get("clipped_low_pixels")
            if background_mode == "phase_scrambled"
            else None
        ),
        high=(
            background_provenance.get("clipped_high_pixels")
            if background_mode == "phase_scrambled"
            else None
        ),
        total=(
            int(background.movie.frames.size)
            if background_mode == "phase_scrambled"
            else None
        ),
    )
    composite_clipping = clipping_receipt(
        prefix="final_composite",
        low=hybrid_params.get("clipped_low_pixels", 0),
        high=hybrid_params.get("clipped_high_pixels", 0),
        total=int(injected.movie.frames.size),
    )
    row: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "protocol_fingerprint": protocol_fingerprint(),
        "phase": phase,
        "seed": int(seed),
        "truth_seed": int(seed),
        "crop_selection_seed": background_info["crop_selection_seed"],
        "phase_randomisation_seed": (
            background_info["phase_randomisation_seed"]
            if background_mode == "phase_scrambled"
            else None
        ),
        "seed_coupling": background_info["seed_coupling"],
        "scenario": scenario.name,
        "scenario_note": scenario.note,
        "background_mode": background_mode,
        "pipeline_label": pipeline_label,
        "pipeline_parameters": json.dumps(track_kwargs, sort_keys=True),
        "resolved_pipeline_parameters": json.dumps(
            _json_safe(resolved), sort_keys=True, allow_nan=False
        ),
        "resolved_sigma_px": resolved["sigma_px"],
        "resolved_threshold_snr": resolved["threshold_snr"],
        "resolved_background_method": resolved["background_method"],
        "resolved_background_radius_px": resolved["background_radius_px"],
        "pixel_size_um": calibration.pixel_size_um,
        "frame_interval_s": calibration.frame_interval_s,
        "calibration_source": calibration.source,
        "pixel_size_calibration_source": (
            calibration.pixel_size_source or calibration.source
        ),
        "frame_interval_calibration_source": (
            calibration.frame_interval_source or calibration.source
        ),
        "injected_psf_sigma_px": injected.groundtruth.params.get(
            "psf_sigma_px_resolved"
        ),
        "injected_comet_length_um": effective_sim_params.get(
            "comet_length_um", params.comet_length_um
        ),
        "source_frame_range": json.dumps(background_info["source_frame_range"]),
        "crop_yx": json.dumps(background_info["crop_yx"]),
        "source_file_sha256": background_info.get("source_file_sha256"),
        "selected_pixels_sha256": background_info["selected_pixels_sha256"],
        "background_pixels_sha256": _sha256_array(background.movie.frames),
        "n_frames": background.movie.n_frames,
        "n_injected_points": len(injected.groundtruth.points),
        "n_injected_tracks": injected.groundtruth.n_tracks,
        "n_tracker_output_points": len(result.points),
        "n_predicted_tracks": result.n_tracks,
        "scorer_prediction_source": (scored.get("config") or {}).get(
            "prediction_source"
        ),
        "scorer_prediction_scope": scorer_detection.get("prediction_scope"),
        "scorer_n_pred_points": scorer_counts.get("n_pred_points"),
        "background_dog_response_noise": dog_noise,
        "target_injected_signal_dog_peak_snr": scenario.target_dog_peak_snr,
        "achieved_injected_signal_dog_peak_snr": achieved_dog_snr,
        "unit_peak_adu_signal_dog_response": unit_signal_dog_response,
        "peak_signal_adu": peak_adu,
        "background_audit_status": audit.status,
        "background_audit_method": audit.method,
        "background_audit_criterion": audit.criterion,
        "background_audit_n_frames": audit.n_frames_evaluated,
        "background_scoring_params_sha256": audit.scoring_params_sha256,
        "background_audit_detection_rows": audit.residual_candidates,
        "background_audit_detection_rows_note": (
            "primary thresholds SNR 10 and 14.5 only; SNR 5 detections are "
            "reported separately as a sensitivity diagnostic. The same physical "
            "object may appear at more than one primary threshold."
            if background_mode == "phase_scrambled"
            else (
                "summed diagnostic detection-table rows at SNR 5, 10, and 14.5; "
                "the same physical object may appear at more than one threshold."
            )
        ),
        "background_evidence_sha256": audit.evidence_sha256,
        "background_transform_provenance": json.dumps(
            _json_safe(background_provenance), sort_keys=True, allow_nan=False
        ),
        "background_detections_by_threshold": json.dumps(
            background_audit_counts["detected_points_by_threshold"], sort_keys=True
        ),
        "background_tracks_by_threshold": json.dumps(
            background_audit_counts["linked_tracks_by_threshold"], sort_keys=True
        ),
        "background_audit_relationship_to_pipeline": background_audit_counts[
            "relationship_to_benchmark_pipeline"
        ],
        "pipeline_parameters_covered_by_audit": parameter_match,
        "pipeline_audit_parameter_match_note": parameter_match_note,
        "audited_resolved_pipeline_parameters": (
            json.dumps(_json_safe(audited_resolved), sort_keys=True, allow_nan=False)
            if audited_resolved is not None
            else None
        ),
        "background_audit_authorizes_metrics": metrics_supported,
        "metric_interpretation": (
            "quantitative_injected_and_whole_movie_under_parameter_bound_audit"
            if metrics_supported
            else "qualitative_composite_background_assisted_upper_bounds"
        ),
        "metric_interpretation_note": (
            "The transformed background passed the exact controlled operating-point "
            "audit; injected and whole-movie metrics are supported."
            if metrics_supported
            else (
                "Native-background predictions or chance matches can receive credit "
                "against injected truth. Raw scores are qualitative composite upper "
                "bounds, and the fixed raw audit is diagnostic rather than an exact "
                "audit of the auto-resolved pipeline."
                if background_mode == "raw"
                else (
                    "The controlled background audit either retained residual "
                    "candidates or did not exactly cover this row's resolved "
                    "detection/preprocessing parameters. Metrics are withheld "
                    "fail-closed."
                )
            )
        ),
        "whole_movie_metrics_supported": metrics_supported,
        "clipping_interpretation": (
            "High-end clipping can flatten or distort injected comet intensity "
            "and shape; transformed-background clipping can alter the measured "
            "noise distribution. Runs are recorded, not rejected or tuned, and "
            "counts/fractions must accompany scores."
        ),
        "injected_signal_noise_model": (
            "deterministic_mean_signal_no_extra_photon_shot_noise"
        ),
        "runtime_s": elapsed,
    }
    row.update(transformed_clipping)
    row.update(composite_clipping)
    row.update(extract_metrics(scored, audit_passed=metrics_supported))
    return row


def _write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields: list[str] = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="raise")
        writer.writeheader()
        writer.writerows(
            {
                key: (
                    ""
                    if isinstance(_json_safe(value), float)
                    and not math.isfinite(_json_safe(value))
                    else _json_safe(value)
                )
                for key, value in row.items()
            }
            for row in rows
        )


def _finite_values(rows: Iterable[dict[str, Any]], key: str) -> list[float]:
    out = []
    for row in rows:
        value = row.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = float(value)
            if math.isfinite(value):
                out.append(value)
    return out


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def print_summary(rows: Sequence[dict[str, Any]]) -> None:
    print("background/pipeline             scenario          n  recall  RMSE px  IDR    audit")
    print("-" * 94)
    for mode in ("raw", "phase_scrambled"):
        labels = sorted(
            {row["pipeline_label"] for row in rows if row["background_mode"] == mode}
        )
        for label in labels:
            for scenario in SCENARIOS:
                group = [
                    row
                    for row in rows
                    if row["scenario"] == scenario.name
                    and row["background_mode"] == mode
                    and row["pipeline_label"] == label
                ]
                if not group:
                    continue
                rec = _finite_values(group, "detection_recall")
                rmse = _finite_values(group, "detection_rmse_px")
                idr = _finite_values(group, "identity_idr")
                statuses = sorted(
                    {str(row["background_audit_status"]) for row in group}
                )
                print(
                    f"{(mode + '/' + label):<31} {scenario.name:<17} {len(group):>2}  "
                    f"{np.median(rec) if rec else float('nan'):>6.3f}  "
                    f"{np.median(rmse) if rmse else float('nan'):>7.3f}  "
                    f"{np.median(idr) if idr else float('nan'):>5.3f}  "
                    f"{','.join(statuses)}"
                )
    n_full = sum(bool(row["whole_movie_metrics_supported"]) for row in rows)
    print(
        f"\nwhole-movie precision/F1/IDF1/growth supported: {n_full}/{len(rows)} rows"
    )
    if n_full != len(rows):
        print(
            "Null whole-movie metrics are intentional. Raw-background recall, "
            "localisation, and truth-coverage are qualitative composite upper "
            "bounds because background predictions can receive truth-match credit."
        )
    print("catastrophe/rescue: unsupported and not exported")


def _selected_scenarios(names: Optional[Sequence[str]]) -> tuple[Scenario, ...]:
    if not names:
        return SCENARIOS
    wanted = set(names)
    known = {s.name for s in SCENARIOS}
    missing = wanted - known
    if missing:
        raise ValueError(f"unknown scenario(s): {', '.join(sorted(missing))}")
    return tuple(s for s in SCENARIOS if s.name in wanted)


def _selected_background_modes(names: Optional[Sequence[str]]) -> tuple[str, ...]:
    known = ("raw", "phase_scrambled")
    if not names:
        return known
    missing = set(names) - set(known)
    if missing:
        raise ValueError(f"unknown background mode(s): {', '.join(sorted(missing))}")
    return tuple(name for name in known if name in set(names))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase", choices=("development", "holdout"), default="development"
    )
    parser.add_argument("--protocol", type=Path, default=None)
    parser.add_argument("--freeze-protocol", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--scenario", action="append", dest="scenarios")
    parser.add_argument(
        "--background-mode",
        action="append",
        dest="background_modes",
        choices=("raw", "phase_scrambled"),
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="one seed only; diagnostic, cannot freeze a protocol",
    )
    args = parser.parse_args(argv)

    if args.phase == "holdout":
        if args.protocol is None:
            parser.error("--phase holdout requires --protocol frozen by development")
        try:
            validate_frozen_protocol(args.protocol)
        except ValueError as exc:
            parser.error(str(exc))
    elif args.protocol is not None:
        parser.error("--protocol is only read by --phase holdout")
    if args.quick and args.freeze_protocol is not None:
        parser.error("--quick cannot freeze the final protocol")
    if args.phase == "holdout" and args.freeze_protocol is not None:
        parser.error("holdout cannot rewrite its frozen protocol")
    if args.freeze_protocol is not None and (
        args.scenarios is not None or args.background_modes is not None
    ):
        parser.error("protocol freeze requires the complete declared development run")
    if args.phase == "holdout" and (
        args.quick or args.scenarios is not None or args.background_modes is not None
    ):
        parser.error("holdout must run the complete frozen protocol in one invocation")

    selected = _selected_scenarios(args.scenarios)
    selected_modes = _selected_background_modes(args.background_modes)
    seeds = PHASE_SEEDS[args.phase][:1] if args.quick else PHASE_SEEDS[args.phase]
    out = args.out or REPO_ROOT / "out" / f"hybrid_benchmark_v2_{args.phase}.csv"
    manifest = out.with_suffix(".json")
    if out.exists() or manifest.exists():
        parser.error(
            f"refusing to overwrite existing result artifact {out} or {manifest}"
        )

    dataset_id = str(PHASE_SOURCES[args.phase]["dataset"])
    entry = datasets.get_dataset(dataset_id)
    if "real-optics" not in (entry.get("tags") or []):
        raise SystemExit(f"{dataset_id} is no longer tagged real-optics")
    if not datasets.is_available(dataset_id):
        raise SystemExit(
            f"{dataset_id} is not available. Fetch it with: "
            f"PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets fetch "
            f"{dataset_id}"
        )
    all_data_receipts = background_data_receipts()
    data_receipt = all_data_receipts[args.phase]
    source = datasets.load(dataset_id, fetch_if_missing=False)

    rows: list[dict[str, Any]] = []
    for seed in seeds:
        selected_background, info = select_background(source, args.phase, seed)
        available_modes = {
            "raw": (selected_background, [("auto", TRACK_KWARGS)]),
            "phase_scrambled": (
                phase_scramble_background(
                    selected_background, seed=seed, selection=info
                ),
                [
                    (f"fixed_snr_{threshold:g}", kwargs)
                    for threshold, kwargs in CONTROLLED_TRACK_KWARGS.items()
                ],
            ),
        }
        for background_mode in selected_modes:
            background, pipelines = available_modes[background_mode]
            background_movie = (
                background.movie
                if isinstance(background, hybrid.HybridBackground)
                else background
            )
            dog_noise = estimate_dog_response_noise(background_movie)
            audited, background_audit_counts, audit_s = audit_background(
                background, background_mode=background_mode
            )
            print(
                f"{args.phase} seed {seed} {background_mode}: background audit "
                f"{audited.leakage_audit.status}, "
                f"{audited.leakage_audit.residual_candidates} primary detection "
                f"rows (may duplicate objects across thresholds), sensitivity="
                f"{background_audit_counts['detected_points_by_threshold']}, "
                f"{audit_s:.1f}s"
            )
            for pipeline_label, track_kwargs in pipelines:
                for scenario in selected:
                    row = run_scenario(
                        audited,
                        background_audit_counts,
                        info,
                        phase=args.phase,
                        seed=seed,
                        scenario=scenario,
                        dog_noise=dog_noise,
                        background_mode=background_mode,
                        pipeline_label=pipeline_label,
                        track_kwargs=track_kwargs,
                    )
                    rows.append(row)
                    print(
                        f"  {pipeline_label}/{scenario.name:<17} "
                        f"recall={row.get('detection_recall')} "
                        f"rmse={row.get('detection_rmse_px')} "
                        f"idr={row.get('identity_idr')} {row['runtime_s']:.1f}s"
                    )

    _write_csv(out, rows)
    manifest.write_text(
        json.dumps(
            _json_safe({
                "schema": RESULT_SCHEMA,
                "protocol": protocol_definition(),
                "protocol_fingerprint": protocol_fingerprint(),
                "source_receipts": current_source_receipts(),
                "source_sha256": source_hashes(),
                "runtime_versions": runtime_versions(),
                "background_data": data_receipt,
                "all_protocol_background_data": all_data_receipts,
                "phase": args.phase,
                "quick": bool(args.quick),
                "rows": rows,
            }),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )
    if args.freeze_protocol is not None:
        write_frozen_protocol(args.freeze_protocol)
        print(f"frozen protocol: {args.freeze_protocol}")
    print_summary(rows)
    print(f"CSV: {out}")
    print(f"manifest: {manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

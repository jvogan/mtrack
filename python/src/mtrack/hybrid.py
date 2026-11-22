"""Truth-known EB-comet injection into real microscopy backgrounds.

The ordinary :mod:`mtrack.synth` renderer is the right benchmark for exact
photon statistics and exact biological dynamics.  It cannot reproduce all of
the texture, fixed-pattern noise, organelles, and other structured clutter in a
real acquisition.  This module provides the complementary test: render the same
truth-known comets and add them to pixels supplied by a real movie.

The background is *not* silently declared empty.  By default it may contain
unlabelled real comets, so the returned ground truth carries partial coverage
with no fully reviewed frames.  :func:`mtrack.validate.score` consequently
withholds precision and F1 instead of counting unknown real objects as false
positives.  Whole-movie precision is enabled only when a recorded leakage audit
found zero residual candidates under a stated, hashed criterion.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import math
from typing import Any, Literal

import numpy as np
import pandas as pd

from . import synth
from .types import Calibration, GroundTruth, Movie, SourceMeta

__all__ = [
    "BackgroundLeakageAudit",
    "HybridBackground",
    "HybridSimulation",
    "derive_temporal_background",
    "inject_comets",
    "record_background_leakage_audit",
    "with_background_leakage_audit",
]

_HYBRID_SCHEMA = "mtrack.hybrid.v2"
ClippingPolicy = Literal["error", "record"]


@dataclass(frozen=True)
class BackgroundLeakageAudit:
    """Structured evidence about residual trackable background objects.

    A pass means only that the recorded criterion found zero candidates in all
    evaluated frames.  The criterion and evidence digest travel beside any
    precision number so the claim cannot outrun the audit sensitivity.
    """

    status: Literal["not_run", "passed", "failed"] = "not_run"
    method: str = "not_run"
    criterion: str = ""
    n_frames_evaluated: int = 0
    residual_candidates: int | None = None
    background_pixels_sha256: str | None = None
    scoring_params_sha256: str | None = None
    evidence_sha256: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    note: str = "No background leakage audit was run."

    def __post_init__(self) -> None:
        if self.status not in {"not_run", "passed", "failed"}:
            raise ValueError("leakage audit status must be not_run, passed, or failed")
        if not isinstance(self.parameters, dict):
            raise ValueError("leakage audit parameters must be a dictionary")
        if self.status == "not_run":
            if self.residual_candidates is not None:
                raise ValueError("a not-run leakage audit cannot have candidate evidence")
            return
        if (
            isinstance(self.residual_candidates, (bool, np.bool_))
            or not isinstance(self.residual_candidates, (int, np.integer))
            or isinstance(self.n_frames_evaluated, (bool, np.bool_))
            or not isinstance(self.n_frames_evaluated, (int, np.integer))
            or self.n_frames_evaluated < 1
        ):
            raise ValueError("a completed leakage audit requires frames and a count")
        if self.status == "passed" and self.residual_candidates != 0:
            raise ValueError("a passed leakage audit must have zero candidates")
        if self.status == "failed" and self.residual_candidates < 1:
            raise ValueError("a failed leakage audit must have at least one candidate")
        for value, name in (
            (self.background_pixels_sha256, "background pixel"),
            (self.scoring_params_sha256, "scoring parameter"),
            (self.evidence_sha256, "evidence"),
        ):
            if (
                not isinstance(value, str)
                or len(value) != 71
                or not value.startswith("sha256:")
                or any(char not in "0123456789abcdef" for char in value[7:])
            ):
                raise ValueError(f"completed leakage audit needs a valid {name} digest")


@dataclass(frozen=True)
class HybridBackground:
    """A movie plus deterministic provenance for how its background was made."""

    movie: Movie
    provenance: dict[str, Any]
    leakage_audit: BackgroundLeakageAudit = field(
        default_factory=BackgroundLeakageAudit
    )

    def __post_init__(self) -> None:
        if not isinstance(self.movie, Movie):
            raise ValueError("HybridBackground.movie must be an mtrack Movie")
        if not isinstance(self.provenance, dict):
            raise ValueError("HybridBackground.provenance must be a dictionary")
        if not isinstance(self.leakage_audit, BackgroundLeakageAudit):
            raise ValueError(
                "HybridBackground.leakage_audit must be a BackgroundLeakageAudit"
            )


@dataclass(frozen=True)
class HybridSimulation:
    """The hybrid pixels, their exact injected truth, and the signal layer."""

    movie: Movie
    groundtruth: GroundTruth
    signal_frames: np.ndarray


def _array_sha256(array: np.ndarray) -> str:
    """Hash array meaning, independent of host byte order and memory layout."""
    canonical = np.ascontiguousarray(np.asarray(array, dtype="<f4"))
    header = json.dumps(
        {"dtype": "float32-le", "shape": list(canonical.shape)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    digest = hashlib.sha256()
    digest.update(header)
    digest.update(b"\0")
    digest.update(canonical.tobytes(order="C"))
    return "sha256:" + digest.hexdigest()


def record_background_leakage_audit(
    background: Movie | HybridBackground,
    *,
    method: str,
    criterion: str,
    evidence_points: pd.DataFrame | None = None,
    residual_candidates: int | None = None,
    n_frames_evaluated: int | None = None,
    parameters: dict[str, Any] | None = None,
    note: str = "",
) -> HybridBackground:
    """Audit a background and return it with a pixel-bound pass/fail receipt.

    ``status`` is intentionally not an argument: zero candidates passes and any
    positive count fails. ``evidence_points`` is the required background-only
    detector output; even an empty result must carry explicit ``frame``,
    ``y_px``, and ``x_px`` columns. Its canonical table, scoring parameters,
    and exact background pixels are separately hashed. A receipt from another
    movie or a partial-frame audit cannot unlock whole-movie precision.
    """
    if isinstance(background, HybridBackground):
        wrapped = background
    elif isinstance(background, Movie):
        wrapped = with_background_leakage_audit(
            background, BackgroundLeakageAudit()
        )
    else:
        raise ValueError("background must be an mtrack Movie or HybridBackground")
    if not isinstance(method, str) or not method.strip():
        raise ValueError("leakage audit method must be a non-empty string")
    if not isinstance(criterion, str) or not criterion.strip():
        raise ValueError("leakage audit criterion must be a non-empty string")
    if not isinstance(evidence_points, pd.DataFrame):
        raise ValueError(
            "evidence_points must be a concrete pandas DataFrame; an empty audit "
            "must still carry frame, y_px, and x_px columns"
        )
    missing = {"frame", "y_px", "x_px"} - set(evidence_points.columns)
    if missing:
        raise ValueError(
            "evidence_points is missing its explicit detector schema columns: "
            + ", ".join(sorted(missing))
        )
    for row_index, row in evidence_points.iterrows():
        raw_frame = row["frame"]
        if (
            isinstance(raw_frame, (bool, np.bool_))
            or not isinstance(raw_frame, (int, float, np.integer, np.floating))
            or not math.isfinite(float(raw_frame))
            or not float(raw_frame).is_integer()
            or int(raw_frame) < 0
            or int(raw_frame) >= wrapped.movie.n_frames
        ):
            raise ValueError(
                f"evidence_points[{row_index}].frame is outside the background"
            )
        for coordinate, limit in zip(
            ("y_px", "x_px"), wrapped.movie.shape_yx, strict=True
        ):
            raw_coordinate = row[coordinate]
            if (
                isinstance(raw_coordinate, (bool, np.bool_))
                or not isinstance(
                    raw_coordinate, (int, float, np.integer, np.floating)
                )
                or not math.isfinite(float(raw_coordinate))
                or not 0.0 <= float(raw_coordinate) <= limit - 1
            ):
                raise ValueError(
                    f"evidence_points[{row_index}].{coordinate} is outside "
                    "the background"
                )
    observed = len(evidence_points)
    if residual_candidates is None:
        residual_candidates = observed
    elif int(residual_candidates) != observed:
        raise ValueError(
            "residual_candidates disagrees with the evidence_points row count"
        )
    if n_frames_evaluated is None:
        n_frames_evaluated = wrapped.movie.n_frames
    for value, name in (
        (n_frames_evaluated, "n_frames_evaluated"),
        (residual_candidates, "residual_candidates"),
    ):
        if isinstance(value, (bool, np.bool_)) or not isinstance(
            value, (int, np.integer)
        ):
            raise ValueError(f"{name} must be a non-negative integer")
        if int(value) < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if int(n_frames_evaluated) < 1:
        raise ValueError("n_frames_evaluated must be at least 1")
    if int(n_frames_evaluated) > wrapped.movie.n_frames:
        raise ValueError("n_frames_evaluated exceeds the background frame count")
    params = {} if parameters is None else dict(parameters)
    if not params:
        raise ValueError(
            "leakage audit parameters must record the exact detector settings"
        )
    try:
        params_encoded = json.dumps(
            params,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            default=_json_scalar,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "leakage audit parameters must be finite JSON data"
        ) from exc
    ordered = evidence_points.reindex(sorted(evidence_points.columns), axis=1)
    sort_keys = [
        key for key in ("frame", "track_id", "det_id", "y_px", "x_px")
        if key in ordered
    ]
    if sort_keys:
        ordered = ordered.sort_values(sort_keys, kind="stable")
    evidence_encoded = ordered.to_json(
        orient="split", index=False, double_precision=15
    ).encode("utf-8")
    count = int(residual_candidates)
    audit = BackgroundLeakageAudit(
        status="passed" if count == 0 else "failed",
        method=method.strip(),
        criterion=criterion.strip(),
        n_frames_evaluated=int(n_frames_evaluated),
        residual_candidates=count,
        background_pixels_sha256=_array_sha256(wrapped.movie.frames),
        scoring_params_sha256=(
            "sha256:" + hashlib.sha256(params_encoded).hexdigest()
        ),
        evidence_sha256=(
            "sha256:" + hashlib.sha256(evidence_encoded).hexdigest()
        ),
        parameters=params,
        note=note.strip()
        or (
            "No residual candidates met the recorded criterion."
            if count == 0
            else f"{count} residual candidate(s) met the recorded criterion."
        ),
    )
    return with_background_leakage_audit(wrapped, audit)


def with_background_leakage_audit(
    background: Movie | HybridBackground,
    audit: BackgroundLeakageAudit,
) -> HybridBackground:
    """Attach an immutable leakage receipt to supplied or derived pixels."""
    if not isinstance(audit, BackgroundLeakageAudit):
        raise ValueError("audit must be a BackgroundLeakageAudit")
    movie = background.movie if isinstance(background, HybridBackground) else background
    if not isinstance(movie, Movie):
        raise ValueError("background must be an mtrack Movie or HybridBackground")
    if (
        audit.status in {"passed", "failed"}
        and audit.background_pixels_sha256 != _array_sha256(movie.frames)
    ):
        raise ValueError("leakage audit is bound to different background pixels")
    if isinstance(background, HybridBackground):
        return replace(background, leakage_audit=audit)
    return HybridBackground(
        movie=background,
        provenance={
            "schema": _HYBRID_SCHEMA,
            "mode": "supplied_movie",
            "source_pixels_sha256": _array_sha256(background.frames),
            "source_file_sha256": background.meta.sha256,
            "source_filename": background.meta.filename,
            "residual_objects": "possible",
        },
        leakage_audit=audit,
    )


def _json_scalar(value: Any) -> Any:
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _copy_calibration(calib: Calibration) -> Calibration:
    return replace(calib)


def _copy_meta(meta: SourceMeta, *, dtype: str) -> SourceMeta:
    return replace(
        meta,
        filename=None,
        path=None,
        sha256=None,
        dtype=dtype,
    )


def _axis_is_known(calib: Calibration, name: str) -> bool:
    source = getattr(calib, name)
    return calib.source != "assumed" or source in {"metadata", "user"}


def _require_physical_calibration(movie: Movie) -> None:
    missing = []
    if not _axis_is_known(movie.calib, "pixel_size_source"):
        missing.append("pixel size")
    if not _axis_is_known(movie.calib, "frame_interval_source"):
        missing.append("frame interval")
    if missing:
        joined = " and ".join(missing)
        raise ValueError(
            "hybrid injection requires a trusted background calibration for "
            f"{joined}; physical synthetic rates must not be derived from "
            "assumed fallback values"
        )


def _real_number(value: Any, name: str, *, lower_open: float | None = None) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    if lower_open is not None and number <= lower_open:
        raise ValueError(f"{name} must be greater than {lower_open}")
    return number


def _output_dtype(movie: Movie, requested: str | np.dtype[Any] | None) -> np.dtype[Any]:
    raw = requested if requested is not None else movie.meta.dtype
    try:
        dtype = np.dtype(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"output_dtype must be a real integer dtype or float32; got {raw!r}") from exc
    if np.issubdtype(dtype, np.complexfloating) or not np.issubdtype(dtype, np.number):
        raise ValueError(f"output_dtype must be a real integer dtype or float32; got {raw!r}")
    if np.issubdtype(dtype, np.floating) and dtype != np.dtype("float32"):
        raise ValueError(
            "output_dtype must be an integer dtype or float32 because mtrack Movie "
            "stores float32 pixels"
        )
    return dtype


def _quantize(
    values: np.ndarray,
    dtype: np.dtype[Any],
    *,
    clipping_policy: ClippingPolicy,
) -> tuple[np.ndarray, int, int]:
    if clipping_policy not in {"error", "record"}:
        raise ValueError("clipping_policy must be 'error' or 'record'")
    if np.issubdtype(dtype, np.integer):
        info = np.iinfo(dtype)
        low = int(np.count_nonzero(values < info.min))
        high = int(np.count_nonzero(values > info.max))
        if (low or high) and clipping_policy == "error":
            raise ValueError(
                f"hybrid injection would clip {low + high} pixel(s) for {dtype}; "
                "lower peak_signal_adu or pass clipping_policy='record'"
            )
        values = np.clip(np.rint(values), info.min, info.max).astype(dtype)
    else:
        low = high = 0
        values = values.astype(np.float32)
    result = np.asarray(values, dtype=np.float32)
    if not np.isfinite(result).all():
        raise ValueError("hybrid output contains non-finite pixels")
    return result, low, high


def derive_temporal_background(
    movie: Movie,
    *,
    quantile: float = 0.2,
    output_dtype: str | np.dtype[Any] | None = None,
) -> HybridBackground:
    """Derive a static low-temporal-quantile background from a real movie.

    Moving bright comets usually occupy a pixel for only a small fraction of a
    movie, so a low temporal quantile reduces them without synthesising new
    camera statistics.  It does not prove their absence: immobile puncta and
    persistent structures remain possible and that limitation travels in the
    returned provenance.  The derived frame is repeated to preserve the source
    movie's timeline and calibration exactly.
    """
    if not isinstance(movie, Movie):
        raise ValueError("movie must be an mtrack Movie")
    q = _real_number(quantile, "quantile")
    if not 0.0 <= q <= 1.0:
        raise ValueError("quantile must lie in [0, 1]")
    dtype = _output_dtype(movie, output_dtype)
    background_frame = np.quantile(movie.frames, q, axis=0, method="linear")
    repeated = np.broadcast_to(background_frame, movie.frames.shape).copy()
    repeated, clipped_low, clipped_high = _quantize(
        repeated, dtype, clipping_policy="record"
    )
    derived = Movie(
        frames=repeated,
        calib=_copy_calibration(movie.calib),
        meta=_copy_meta(movie.meta, dtype=str(dtype)),
    )
    provenance = {
        "schema": _HYBRID_SCHEMA,
        "mode": "derived_temporal_quantile",
        "quantile": q,
        "source_pixels_sha256": _array_sha256(movie.frames),
        "background_pixels_sha256": _array_sha256(derived.frames),
        "source_file_sha256": movie.meta.sha256,
        "source_filename": movie.meta.filename,
        "output_dtype": str(dtype),
        "clipped_low_pixels": clipped_low,
        "clipped_high_pixels": clipped_high,
        "residual_objects": "possible",
        "limitation": (
            "A temporal quantile reduces transient bright comets but cannot prove "
            "that persistent real objects are absent."
        ),
    }
    return HybridBackground(movie=derived, provenance=provenance)


def inject_comets(
    background: Movie | HybridBackground,
    params: synth.SimParams | None = None,
    *,
    peak_signal_adu: float = 300.0,
    output_dtype: str | np.dtype[Any] | None = None,
    clipping_policy: ClippingPolicy = "error",
) -> HybridSimulation:
    """Inject deterministic truth-known EB comets into background pixels.

    Acquisition geometry and calibration always come from ``background``;
    corresponding values on ``params`` are replaced.  Kinetics, optics, seed,
    drift, bleaching, and comet geometry come from ``params``.  Synthetic
    camera background/noise and synthetic clutter are disabled because the real
    pixels already provide them and because adding unlabelled synthetic objects
    would make the truth incomplete for an avoidable reason.

    ``peak_signal_adu`` is the unbleached, centre-field reference-comet peak
    above the supplied background.  Integer outputs are rounded and range
    checked.  Clipping raises by default; ``clipping_policy='record'`` permits
    it while recording exact low/high counts in provenance.
    """
    if isinstance(background, HybridBackground):
        movie = background.movie
        background_provenance = dict(background.provenance)
        leakage_audit = background.leakage_audit
    elif isinstance(background, Movie):
        movie = background
        leakage_audit = BackgroundLeakageAudit()
        background_provenance = {
            "schema": _HYBRID_SCHEMA,
            "mode": "supplied_movie",
            "source_pixels_sha256": _array_sha256(background.frames),
            "source_file_sha256": background.meta.sha256,
            "source_filename": background.meta.filename,
            "residual_objects": "possible",
        }
    else:
        raise ValueError("background must be an mtrack Movie or HybridBackground")

    _require_physical_calibration(movie)
    peak = _real_number(peak_signal_adu, "peak_signal_adu", lower_open=0.0)
    dtype = _output_dtype(movie, output_dtype)

    source_params = params if params is not None else synth.SimParams()
    if not isinstance(source_params, synth.SimParams):
        raise ValueError("params must be an mtrack.synth.SimParams")
    effective = replace(
        source_params,
        n_frames=movie.n_frames,
        height_px=movie.shape_yx[0],
        width_px=movie.shape_yx[1],
        pixel_size_um=movie.calib.pixel_size_um,
        frame_interval_s=movie.calib.frame_interval_s,
        background_photons=0.0,
        read_noise_e=0.0,
        offset_adu=0.0,
        gain_adu_per_e=1.0,
        dtype="float32",
        n_static_puncta=0,
        background_texture=0.0,
    )
    _unused_movie, gt, clean = synth.simulate_with_clean(effective)
    reference_peak = float(gt.params["reference_comet_peak"]) * float(
        gt.params["photon_scale"]
    )
    if not math.isfinite(reference_peak) or reference_peak <= 0:
        raise RuntimeError("synthetic renderer did not produce a positive reference peak")
    signal = np.asarray(clean * (peak / reference_peak), dtype=np.float32)
    combined = movie.frames.astype(np.float64) + signal.astype(np.float64)
    frames, clipped_low, clipped_high = _quantize(
        combined, dtype, clipping_policy=clipping_policy
    )

    output_meta = _copy_meta(movie.meta, dtype=str(dtype))
    output_movie = Movie(
        frames=frames,
        calib=_copy_calibration(movie.calib),
        meta=output_meta,
    )

    coverage: dict[str, Any]
    background_digest = _array_sha256(movie.frames)
    audit_passed = (
        leakage_audit.status == "passed"
        and leakage_audit.n_frames_evaluated == movie.n_frames
        and leakage_audit.background_pixels_sha256 == background_digest
        and leakage_audit.residual_candidates == 0
        and leakage_audit.scoring_params_sha256 is not None
        and leakage_audit.evidence_sha256 is not None
    )
    if not audit_passed:
        coverage = {
            "complete": False,
            "movie_frame_range": [0, movie.n_frames - 1],
            "fully_reviewed_frames": [],
            "fully_reviewed_frame_count": 0,
            "scope": "composite_background_assisted_upper_bounds",
            "note": (
                "Only injected comets are labelled. Residual real objects may "
                "remain in every frame. A prediction from the native background, "
                "or a chance match to it, can receive credit against injected "
                "truth. Recall, matched localisation, and truth-denominator "
                "identity measures are therefore composite/background-assisted "
                "upper bounds, not valid injected-object performance."
            ),
        }
        valid_metrics: list[str] = []
        composite_upper_bound_metrics = [
            "recall",
            "matched_localisation",
            "truth_denominator_identity_coverage",
        ]
        metric_interpretation = "composite_background_assisted_upper_bounds"
        metric_interpretation_note = (
            "These values may include credit from native-background predictions "
            "or chance matches to injected truth. They must not be described as "
            "injected-object recall, localisation accuracy, or identity recovery."
        )
        withheld_metrics = [
            "precision",
            "f1",
            "false_positive_count",
            "mota",
            "idp",
            "idf1",
            "track_purity",
            "false_positive_tracks",
            "all_population_growth_estimates",
            "comet_disappearance_and_transition_metrics",
        ]
    else:
        coverage = {
            "complete": True,
            "movie_frame_range": [0, movie.n_frames - 1],
            "fully_reviewed_frames": [[0, movie.n_frames - 1]],
            "fully_reviewed_frame_count": movie.n_frames,
            "scope": "whole_movie_zero_candidates_under_recorded_audit",
            "note": (
                "The recorded background leakage audit found zero residual "
                "candidates under its stated criterion. Precision is scoped to "
                "that criterion and its sensitivity."
            ),
        }
        valid_metrics = ["all_groundtruth_metrics"]
        composite_upper_bound_metrics = []
        metric_interpretation = "audited_groundtruth_metrics"
        metric_interpretation_note = (
            "The full-frame, pixel-bound leakage audit passed at its recorded "
            "scoring settings."
        )
        withheld_metrics = []

    gt.source = _copy_meta(output_movie.meta, dtype=str(dtype))
    gt.calib = _copy_calibration(output_movie.calib)
    gt.params["coverage"] = coverage
    gt.params["hybrid"] = {
        "schema": _HYBRID_SCHEMA,
        "background": background_provenance,
        "background_pixels_sha256": background_digest,
        "signal_pixels_sha256": _array_sha256(signal),
        "signal_noise_model": "deterministic_mean_signal_only",
        "photon_shot_noise_added": False,
        "photon_shot_noise_note": (
            "No additional photon shot noise was added to the injected layer: "
            "the real background already contains acquisition noise, while its "
            "electron conversion and camera gain are not known."
        ),
        "output_pixels_sha256": _array_sha256(output_movie.frames),
        "peak_signal_adu": peak,
        "output_dtype": str(dtype),
        "clipping_policy": clipping_policy,
        "clipped_low_pixels": clipped_low,
        "clipped_high_pixels": clipped_high,
        "residual_object_policy": (
            "audit_passed" if audit_passed else "possible"
        ),
        "background_leakage_audit": asdict(leakage_audit),
        "valid_metrics": valid_metrics,
        "composite_upper_bound_metrics": composite_upper_bound_metrics,
        "metric_interpretation": metric_interpretation,
        "metric_interpretation_note": metric_interpretation_note,
        "withheld_metrics": withheld_metrics,
        "calibration_source": movie.calib.source,
        "pixel_size_calibration_source": movie.calib.pixel_size_source,
        "frame_interval_calibration_source": movie.calib.frame_interval_source,
        "effective_sim_params": effective.to_dict(),
    }
    return HybridSimulation(
        movie=output_movie,
        groundtruth=gt,
        signal_frames=signal,
    )

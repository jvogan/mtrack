#!/usr/bin/env python3
"""Reproduce the library/demo detection disagreement on the registered EB movies.

The comparison is deliberately offline: both registered movies must already be
cached and every load uses ``fetch_if_missing=False``.  For each movie this
script runs:

* the Python-library path, ``mtrack.track(movie)``, on the complete movie;
* the connector demo path, equivalent to
  ``mtrack.track(first_60_frames, method="steerable", keep_movie=True)``.

It writes a compact JSON evidence record plus full-frame and zoomed overlays for
frames common to both paths.  The cell-region metric is an independent,
low-frequency fluorescence mask; its cyan boundary is drawn on every overlay so
the segmentation is inspectable rather than hidden.

Run from the repository root with the repository interpreter:

    PYTHONPATH=python/src .venv/bin/python scripts/detect_consistency.py
"""

from __future__ import annotations

import argparse
import inspect
import json
import math
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import scipy.ndimage as ndi
from skimage.filters import threshold_triangle

import mtrack
from mtrack import datasets, detect, link, preprocess


DATASET_IDS = (
    "cil-40366-eb1",
    "zenodo-4501412-eb3-timelapse",
)
DEFAULT_OVERLAY_FRAMES = (0, 30, 59)
DEFAULT_DEMO_FRAMES = 60

# Rows [start, stop), columns [start, stop).  Both crops cross a visibly
# fluorescent cell edge, so false positives in dark extracellular background
# remain visible beside true intracellular candidates.
CROPS_YX = {
    "cil-40366-eb1": (150, 330, 385, 565),
    "zenodo-4501412-eb3-timelapse": (180, 360, 245, 425),
}


class ConsistencyError(RuntimeError):
    """A reproducibility invariant failed."""


def _check_equal(label: str, observed: Any, expected: Any) -> None:
    if observed != expected:
        raise ConsistencyError(
            f"CHECK FAILED [{label}]: observed {observed!r}, expected {expected!r}"
        )


def _check_mask_area(mask: np.ndarray) -> None:
    fraction = float(np.mean(mask))
    # Some late CIL frames are almost entirely occupied by cells, while the EB3
    # field has a large dark exterior.  Reject only degenerate masks; the exact
    # area fraction remains an output and the contour remains visible.
    if not 0.01 <= fraction <= 0.9995:
        raise ConsistencyError(
            "CHECK FAILED [cell-mask area]: "
            f"mask covers {fraction:.6f} of the image; expected 0.01..0.9995"
        )


def _jsonable(value: Any) -> Any:
    if value is inspect.Parameter.empty:
        return "<required>"
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, range):
        return {"start": value.start, "stop": value.stop, "step": value.step}
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return repr(value)


def _defaults(function: Callable[..., Any], omit: Iterable[str] = ()) -> dict[str, Any]:
    omitted = set(omit)
    return {
        name: _jsonable(parameter.default)
        for name, parameter in inspect.signature(function).parameters.items()
        if name not in omitted
    }


def _resolved_defaults(
    function: Callable[..., Any],
    overrides: Mapping[str, Any],
    omit: Iterable[str] = (),
) -> dict[str, Any]:
    values = _defaults(function, omit=omit)
    values.update({key: _jsonable(value) for key, value in overrides.items()})
    return values


def _preserve_demo_embedded_calibration(
    dataset_id: str, movie: Any, max_frames: int
) -> Any:
    """Mirror DEMO_TRACK_PYTHON's metadata-preserving reload, without fetching."""
    entry = datasets.get_dataset(dataset_id)
    calibration = entry.get("calibration") or {}
    if not (
        isinstance(calibration, dict)
        and calibration.get("source") == "metadata"
        and calibration.get("pixel_size_um") is not None
        and calibration.get("frame_interval_s") is not None
    ):
        return movie

    spec = entry.get("movie") or {}
    reread = mtrack.io.load_movie(
        movie.meta.path,
        frame_range=range(max_frames),
        channel=int(spec.get("channel") or 0),
        **({"axes": spec["axes"]} if spec.get("axes") else {}),
    )
    _check_equal(
        f"{dataset_id} demo metadata pixel size",
        float(reread.calib.pixel_size_um),
        float(calibration["pixel_size_um"]),
    )
    _check_equal(
        f"{dataset_id} demo metadata frame interval",
        float(reread.calib.frame_interval_s),
        float(calibration["frame_interval_s"]),
    )
    _check_equal(
        f"{dataset_id} demo calibration source",
        reread.calib.source,
        "metadata",
    )
    return reread


def _load_movies(dataset_id: str, demo_frames: int) -> tuple[Any, Any, Path]:
    entry = datasets.get_dataset(dataset_id)
    local_path = datasets.local_path(dataset_id)
    _check_cached_movie(dataset_id, local_path)
    datasets.verify_file(local_path, entry)

    full = datasets.load(dataset_id, fetch_if_missing=False, quiet=True)
    n_demo = min(int(demo_frames), int(full.n_frames))
    demo = datasets.load(
        dataset_id,
        fetch_if_missing=False,
        frame_range=range(n_demo),
        quiet=True,
    )
    demo = _preserve_demo_embedded_calibration(dataset_id, demo, n_demo)
    return full, demo, Path(local_path)


def _check_cached_movie(dataset_id: str, local_path: Path) -> None:
    if not local_path.exists():
        raise ConsistencyError(
            "CHECK FAILED [cached movie]: "
            f"registered movie is not cached: {dataset_id!r} -> {local_path}"
        )


def _check_overlay_frame(frame_number: int, common_frames: int) -> None:
    if not 0 <= int(frame_number) < int(common_frames):
        raise ConsistencyError(
            "CHECK FAILED [overlay frame range]: "
            f"frame {frame_number} is outside common range 0..{common_frames - 1}"
        )


def _check_positive_demo_frames(demo_frames: int) -> None:
    if int(demo_frames) <= 0:
        raise ConsistencyError(
            "CHECK FAILED [demo frame limit]: "
            f"demo_frames is {demo_frames}; expected a positive integer"
        )


def _track_one(label: str, movie: Any, method: str, keep_movie: bool) -> tuple[Any, list[str], float]:
    started = time.monotonic()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if label == "library":
            result = mtrack.track(movie)
        else:
            result = mtrack.track(movie, method=method, keep_movie=keep_movie)
    elapsed = time.monotonic() - started

    _check_equal(f"{label} frame count", int(result.source.n_frames), int(movie.n_frames))
    _check_equal(
        f"{label} detection count",
        int(len(result.detections)),
        int(result.summary["n_detections"]),
    )
    _check_equal(f"{label} detector method", result.params["detect"]["method"], method)
    _check_equal(
        f"{label} suggestion method",
        result.params["detect_suggestion"]["method"],
        method,
    )
    return result, [str(item.message) for item in caught], elapsed


def _cell_mask(frame: np.ndarray) -> tuple[np.ndarray, dict[str, float]]:
    """Segment fluorescent cell area from low spatial frequencies only.

    A 12 px Gaussian deliberately removes comet-scale puncta before triangle
    thresholding.  The triangle threshold is intentionally used instead of
    Otsu: on EB3, Otsu cut through a visibly fluorescent distal cell extension
    and mislabeled real intracellular comets as outside.  Components smaller
    than 0.5% of the image are discarded, holes are filled, and a 6 px dilation
    includes comets at the cell edge.
    """
    raw = np.asarray(frame, dtype=np.float32)
    smooth = ndi.gaussian_filter(raw, sigma=12.0, mode="nearest")
    threshold = float(threshold_triangle(smooth))
    mask = smooth > threshold
    mask = ndi.binary_closing(mask, iterations=3)
    mask = ndi.binary_fill_holes(mask)

    labels, n_labels = ndi.label(mask)
    if n_labels:
        sizes = np.bincount(labels.ravel())
        keep = sizes >= max(1, int(math.ceil(0.005 * mask.size)))
        keep[0] = False
        mask = keep[labels]
    mask = ndi.binary_dilation(mask, iterations=6)
    mask = np.asarray(mask, dtype=bool)
    _check_mask_area(mask)
    return mask, {
        "gaussian_sigma_px": 12.0,
        "triangle_threshold": threshold,
        "min_component_area_fraction": 0.005,
        "dilation_px": 6.0,
        "area_fraction": float(np.mean(mask)),
    }


def _detection_mask_stats(
    detections: Any,
    masks: Sequence[np.ndarray],
) -> dict[str, Any]:
    if len(detections) == 0:
        return {
            "n_detections": 0,
            "n_outside": 0,
            "outside_fraction": None,
            "uniform_expected_outside_fraction": None,
            "outside_to_inside_density_ratio": None,
        }

    frame = detections["frame"].to_numpy(dtype=int)
    yy = np.rint(detections["y_px"].to_numpy(dtype=float)).astype(int)
    xx = np.rint(detections["x_px"].to_numpy(dtype=float)).astype(int)
    outside = np.empty(frame.size, dtype=bool)
    expected_outside = np.empty(frame.size, dtype=float)
    for i, (t, y, x) in enumerate(zip(frame, yy, xx)):
        mask = masks[int(t)]
        y = int(np.clip(y, 0, mask.shape[0] - 1))
        x = int(np.clip(x, 0, mask.shape[1] - 1))
        outside[i] = not bool(mask[y, x])
        expected_outside[i] = 1.0 - float(np.mean(mask))

    outside_fraction = float(np.mean(outside))
    uniform_expected = float(np.mean(expected_outside))
    inside_fraction = 1.0 - outside_fraction
    expected_inside = 1.0 - uniform_expected
    if outside_fraction == 0 or uniform_expected == 0 or expected_inside == 0:
        density_ratio = 0.0 if outside_fraction == 0 else None
    else:
        density_ratio = (outside_fraction / uniform_expected) / (
            inside_fraction / expected_inside
        )
    return {
        "n_detections": int(frame.size),
        "n_outside": int(np.count_nonzero(outside)),
        "outside_fraction": outside_fraction,
        "uniform_expected_outside_fraction": uniform_expected,
        "outside_to_inside_density_ratio": density_ratio,
    }


def _display_limits(frame: np.ndarray) -> tuple[float, float]:
    lo, hi = np.percentile(np.asarray(frame), [1.0, 99.8])
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        lo, hi = float(np.nanmin(frame)), float(np.nanmax(frame))
    return float(lo), float(hi)


def _frame_detections(detections: Any, frame: int) -> Any:
    return detections.loc[detections["frame"].to_numpy(dtype=int) == int(frame)]


def _plot_overlay(
    raw: np.ndarray,
    mask: np.ndarray,
    detections_frame: Any,
    title: str,
    output_path: Path,
    crop_yx: tuple[int, int, int, int] | None,
) -> dict[str, Any]:
    height, width = raw.shape
    if crop_yx is None:
        y0, y1, x0, x1 = 0, height, 0, width
        figsize = (10.0, 8.0)
        marker_size = 22.0
        linewidth = 0.7
    else:
        y0, y1, x0, x1 = crop_yx
        if not (0 <= y0 < y1 <= height and 0 <= x0 < x1 <= width):
            raise ConsistencyError(
                "CHECK FAILED [overlay crop bounds]: "
                f"crop {(y0, y1, x0, x1)!r} does not fit image {(height, width)!r}"
            )
        figsize = (8.0, 8.0)
        marker_size = 70.0
        linewidth = 1.2

    block = detections_frame.loc[
        (detections_frame["y_px"] >= y0)
        & (detections_frame["y_px"] < y1)
        & (detections_frame["x_px"] >= x0)
        & (detections_frame["x_px"] < x1)
    ]
    yy = block["y_px"].to_numpy(dtype=float)
    xx = block["x_px"].to_numpy(dtype=float)
    iy = np.clip(np.rint(yy).astype(int), 0, height - 1)
    ix = np.clip(np.rint(xx).astype(int), 0, width - 1)
    inside = mask[iy, ix] if len(block) else np.zeros(0, dtype=bool)

    lo, hi = _display_limits(raw[y0:y1, x0:x1])
    fig, ax = plt.subplots(figsize=figsize, dpi=180)
    ax.imshow(raw, cmap="gray", vmin=lo, vmax=hi, interpolation="nearest")
    ax.contour(mask.astype(float), levels=[0.5], colors=["#00e5ff"], linewidths=0.9)
    if np.any(inside):
        ax.scatter(
            xx[inside],
            yy[inside],
            s=marker_size,
            facecolors="none",
            edgecolors="#ffe600",
            linewidths=linewidth,
            label="inside cell mask",
        )
    if np.any(~inside):
        ax.scatter(
            xx[~inside],
            yy[~inside],
            s=marker_size,
            marker="x",
            c="#ff3b9d",
            linewidths=max(linewidth, 0.9),
            label="outside cell mask",
        )
    ax.set_xlim(x0 - 0.5, x1 - 0.5)
    ax.set_ylim(y1 - 0.5, y0 - 0.5)
    ax.set_aspect("equal")
    ax.set_title(
        f"{title}\n{len(block)} detections in view; "
        f"{int(np.count_nonzero(~inside))} outside cyan cell mask",
        fontsize=10,
    )
    ax.set_xlabel("x (source pixels)")
    ax.set_ylabel("y (source pixels)")
    if len(block):
        ax.legend(loc="upper right", fontsize=7, framealpha=0.8)
    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)
    return {
        "path": str(output_path),
        "n_detections_in_view": int(len(block)),
        "n_outside_in_view": int(np.count_nonzero(~inside)),
        "crop_yx": [y0, y1, x0, x1],
    }


def _effective_parameters(
    result: Any,
    label: str,
    explicit_track_args: Mapping[str, Any],
) -> dict[str, Any]:
    detect_realized = result.params["detect"]
    link_realized = result.params["link"]
    preprocess_record = result.params["preprocess"]

    track_call = _resolved_defaults(
        mtrack.track,
        explicit_track_args,
        omit=("path_or_movie",),
    )
    preprocess_call = _resolved_defaults(
        preprocess.preprocess,
        {
            "background": track_call["background"],
            "background_radius_px": track_call["background_radius_px"],
            "bleach": track_call["bleach"],
            "correct_drift": track_call["correct_drift"],
            "denoise_method": track_call["denoise"],
            "denoise_sigma": track_call["denoise_sigma"],
        },
        omit=("movie",),
    )
    detect_call = _resolved_defaults(
        detect.detect_spots,
        {
            "method": detect_realized["method"],
            "sigma_px": detect_realized["sigma_px"],
            "threshold_snr": detect_realized["threshold_snr"],
            "min_separation_px": detect_realized["min_separation_px"],
            "edge_margin_px": detect_realized["edge_margin_px"],
            "elongation": detect_realized["elongation"],
            "n_orientations": detect_realized["n_orientations"],
        },
        omit=("movie",),
    )
    link_call = _resolved_defaults(
        link.link,
        {
            "calib": {
                "pixel_size_um": result.calib.pixel_size_um,
                "frame_interval_s": result.calib.frame_interval_s,
                "source": result.calib.source,
            },
            "max_distance_px": track_call["max_distance_px"],
            "max_speed_um_min": track_call["max_speed_um_min"],
            "max_gap_frames": track_call["max_gap_frames"],
            "method": track_call["link_method"],
        },
        omit=("detections",),
    )
    return {
        "path": label,
        "track_call": track_call,
        "preprocess_call": preprocess_call,
        "preprocess_realized": _jsonable(preprocess_record),
        "auto_detection_suggestion": _jsonable(result.params["detect_suggestion"]),
        "detect_call_realized": detect_call,
        "detect_derived_behavior": {
            "estimate_tip_effective": detect_realized["method"] == "steerable",
            "threshold_abs_effective": None,
            "auto_parameters_were_used": True,
        },
        "link_call": link_call,
        "link_realized": _jsonable(link_realized),
        "filter_realized": {
            "min_track_length_frames": int(link_realized["min_track_length_frames"]),
            "min_displacement_px": float(link_realized["min_displacement_px"]),
            "n_tracks_before_filter": int(link_realized["n_tracks_before_filter"]),
        },
        "optional_stages": {
            "comet_mode": bool(track_call["comet_mode"]),
            "run_dynamics": bool(track_call["run_dynamics"]),
            "run_qc": bool(track_call["run_qc"]),
            "keep_movie": bool(track_call["keep_movie"]),
        },
    }


def _count_summary(result: Any, elapsed_s: float) -> dict[str, Any]:
    return {
        "frames": int(result.source.n_frames),
        "detections": int(len(result.detections)),
        "detections_per_frame": float(len(result.detections) / result.source.n_frames),
        "tracks_linked": int(result.summary["n_tracks"]),
        "tracks_analysed": int(result.summary["n_tracks_analysed"]),
        "elapsed_s": float(elapsed_s),
    }


def _threshold_cross_over(
    movie: Any,
    library_result: Any,
    demo_result: Any,
) -> dict[str, Any]:
    """Measure method x selected-threshold on identical preprocessed pixels."""
    processed, record = preprocess.preprocess(movie)
    library_params = library_result.params["detect"]
    demo_params = demo_result.params["detect"]
    library_threshold = float(library_params["threshold_snr"])
    demo_threshold = float(demo_params["threshold_snr"])

    matrix: dict[str, dict[str, int]] = {"dog": {}, "steerable": {}}
    # The diagonal cells are taken from the exact path results, restricted to
    # the common frames.  Only the two cross-over cells require extra detection.
    common_frames = int(movie.n_frames)
    lib_common = library_result.detections.loc[
        library_result.detections["frame"].to_numpy(dtype=int) < common_frames
    ]
    matrix["dog"][f"{library_threshold:g}"] = int(len(lib_common))
    matrix["steerable"][f"{demo_threshold:g}"] = int(len(demo_result.detections))

    dog_low = detect.detect_spots(
        processed,
        method="dog",
        sigma_px=float(library_params["sigma_px"]),
        threshold_snr=demo_threshold,
        min_separation_px=float(library_params["min_separation_px"]),
        edge_margin_px=float(library_params["edge_margin_px"]),
        elongation=float(library_params["elongation"]),
        n_orientations=int(library_params["n_orientations"]),
    )
    steerable_high = detect.detect_spots(
        processed,
        method="steerable",
        sigma_px=float(demo_params["sigma_px"]),
        threshold_snr=library_threshold,
        min_separation_px=float(demo_params["min_separation_px"]),
        edge_margin_px=float(demo_params["edge_margin_px"]),
        elongation=float(demo_params["elongation"]),
        n_orientations=int(demo_params["n_orientations"]),
    )
    matrix["dog"][f"{demo_threshold:g}"] = int(len(dog_low))
    matrix["steerable"][f"{library_threshold:g}"] = int(len(steerable_high))

    ordered = {
        method: {
            f"{library_threshold:g}": matrix[method][f"{library_threshold:g}"],
            f"{demo_threshold:g}": matrix[method][f"{demo_threshold:g}"],
        }
        for method in ("dog", "steerable")
    }
    return {
        "frames": common_frames,
        "preprocess_record": _jsonable(record),
        "library_selected_threshold_snr": library_threshold,
        "demo_selected_threshold_snr": demo_threshold,
        "counts_method_by_threshold_snr": ordered,
        "note": (
            "Response-sigma thresholds are method-specific and are not scientifically "
            "transferable. This cross-over is a causal count diagnostic, not a "
            "recommended parameter combination."
        ),
    }


def _analyse_dataset(
    dataset_id: str,
    output_dir: Path,
    demo_frames: int,
    overlay_frames: Sequence[int],
) -> dict[str, Any]:
    full_movie, demo_movie, local_path = _load_movies(dataset_id, demo_frames)
    print(
        f"{dataset_id}: library defaults on {full_movie.n_frames} frames",
        flush=True,
    )
    library_result, library_warnings, library_elapsed = _track_one(
        "library", full_movie, method="dog", keep_movie=False
    )
    print(
        f"  library: {len(library_result.detections)} detections, "
        f"{library_result.summary['n_tracks']} linked, "
        f"{library_result.summary['n_tracks_analysed']} analysed",
        flush=True,
    )

    print(
        f"{dataset_id}: mt_demo path on {demo_movie.n_frames} frames",
        flush=True,
    )
    demo_result, demo_warnings, demo_elapsed = _track_one(
        "demo", demo_movie, method="steerable", keep_movie=True
    )
    print(
        f"  demo: {len(demo_result.detections)} detections, "
        f"{demo_result.summary['n_tracks']} linked, "
        f"{demo_result.summary['n_tracks_analysed']} analysed",
        flush=True,
    )

    masks: list[np.ndarray] = []
    mask_records: list[dict[str, float]] = []
    for frame in full_movie.frames:
        mask, record = _cell_mask(frame)
        masks.append(mask)
        mask_records.append(record)

    common_frames = int(demo_movie.n_frames)
    library_common = library_result.detections.loc[
        library_result.detections["frame"].to_numpy(dtype=int) < common_frames
    ]
    common_metrics = {
        "frames": common_frames,
        "library": _detection_mask_stats(library_common, masks[:common_frames]),
        "demo": _detection_mask_stats(demo_result.detections, masks[:common_frames]),
    }
    all_metrics = {
        "library": _detection_mask_stats(library_result.detections, masks),
        "demo": _detection_mask_stats(demo_result.detections, masks[:common_frames]),
    }

    overlays: list[dict[str, Any]] = []
    crop = CROPS_YX[dataset_id]
    for frame_number in overlay_frames:
        _check_overlay_frame(frame_number, common_frames)
        raw = full_movie.frames[frame_number]
        mask = masks[frame_number]
        for label, result in (("library", library_result), ("demo", demo_result)):
            block = _frame_detections(result.detections, frame_number)
            stem = f"{dataset_id}-frame-{frame_number:03d}-{label}"
            full_record = _plot_overlay(
                raw,
                mask,
                block,
                f"{dataset_id} frame {frame_number}: {label} path (full frame)",
                output_dir / "overlays" / f"{stem}-full.png",
                crop_yx=None,
            )
            zoom_record = _plot_overlay(
                raw,
                mask,
                block,
                f"{dataset_id} frame {frame_number}: {label} path (zoom)",
                output_dir / "overlays" / f"{stem}-zoom.png",
                crop_yx=crop,
            )
            overlays.append(
                {
                    "frame": int(frame_number),
                    "path": label,
                    "full": full_record,
                    "zoom": zoom_record,
                }
            )

    library_explicit: dict[str, Any] = {}
    demo_explicit = {"method": "steerable", "keep_movie": True}
    cross_over = _threshold_cross_over(demo_movie, library_result, demo_result)
    return {
        "dataset_id": dataset_id,
        "movie_path": str(local_path.resolve()),
        "movie_shape_full": list(full_movie.frames.shape),
        "movie_shape_demo": list(demo_movie.frames.shape),
        "counts": {
            "library": _count_summary(library_result, library_elapsed),
            "demo": _count_summary(demo_result, demo_elapsed),
        },
        "effective_parameters": {
            "library": _effective_parameters(
                library_result, "mtrack.track(movie)", library_explicit
            ),
            "demo": _effective_parameters(
                demo_result,
                'mtrack.track(movie, method="steerable", keep_movie=True)',
                demo_explicit,
            ),
        },
        "warnings": {
            "library_python_warnings": library_warnings,
            "demo_python_warnings": demo_warnings,
            "library_result_flags": [
                {"level": flag.level, "code": flag.code, "message": flag.message}
                for flag in library_result.flags
            ],
            "demo_result_flags": [
                {"level": flag.level, "code": flag.code, "message": flag.message}
                for flag in demo_result.flags
            ],
        },
        "cell_mask": {
            "method": (
                "Per-frame Gaussian sigma=12 px, triangle threshold, 0.5%-area "
                "component filter, hole fill, 6 px dilation."
            ),
            "area_fraction_min": float(min(r["area_fraction"] for r in mask_records)),
            "area_fraction_median": float(
                np.median([r["area_fraction"] for r in mask_records])
            ),
            "area_fraction_max": float(max(r["area_fraction"] for r in mask_records)),
            "metrics_all_path_frames": all_metrics,
            "metrics_common_first_frames": common_metrics,
        },
        "threshold_cross_over": cross_over,
        "overlays": overlays,
    }


def _run_falsification_probe(name: str) -> None:
    if name == "frame-count":
        _check_equal("demo frame count", 59, 60)
    elif name == "detection-count":
        _check_equal("demo detection count", 16029, 16030)
    elif name == "detector-method":
        _check_equal("demo detector method", "dog", "steerable")
    elif name == "suggestion-method":
        _check_equal("demo suggestion method", "dog", "steerable")
    elif name == "cell-mask-area":
        _check_mask_area(np.zeros((20, 20), dtype=bool))
    elif name == "metadata-pixel-size":
        _check_equal("EB3 demo metadata pixel size", 0.25, 0.26666673777779676)
    elif name == "metadata-frame-interval":
        _check_equal("EB3 demo metadata frame interval", 10.0, 10.000061988830566)
    elif name == "metadata-source":
        _check_equal("EB3 demo calibration source", "user", "metadata")
    elif name == "cached-movie":
        _check_cached_movie(
            "deliberately-missing",
            Path("/private/tmp/detect-consistency-deliberately-missing.tif"),
        )
    elif name == "overlay-frame-range":
        _check_overlay_frame(60, 60)
    elif name == "demo-frame-limit":
        _check_positive_demo_frames(0)
    elif name == "crop-bounds":
        raw = np.zeros((20, 20), dtype=float)
        mask = np.ones_like(raw, dtype=bool)
        import pandas as pd

        empty = pd.DataFrame(columns=["frame", "y_px", "x_px"])
        _plot_overlay(
            raw,
            mask,
            empty,
            "deliberately invalid crop",
            Path("/private/tmp/detect-consistency-invalid-crop.png"),
            crop_yx=(0, 21, 0, 20),
        )
    else:
        raise ConsistencyError(f"unknown falsification probe {name!r}")


def _parse_frames(value: str) -> tuple[int, ...]:
    try:
        frames = tuple(int(part.strip()) for part in value.split(",") if part.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("overlay frames must be comma-separated integers") from exc
    if not frames or any(frame < 0 for frame in frames):
        raise argparse.ArgumentTypeError("provide one or more non-negative overlay frames")
    return frames


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("out/detect-consistency"),
        help="artifact directory (default: out/detect-consistency)",
    )
    parser.add_argument(
        "--datasets",
        nargs="+",
        choices=DATASET_IDS,
        default=list(DATASET_IDS),
        help="registered cached movies to compare (default: both)",
    )
    parser.add_argument(
        "--demo-frames",
        type=int,
        default=DEFAULT_DEMO_FRAMES,
        help="first N frames used by the connector demo path (default: 60)",
    )
    parser.add_argument(
        "--overlay-frames",
        type=_parse_frames,
        default=DEFAULT_OVERLAY_FRAMES,
        metavar="F0,F1,...",
        help="common frames to render (default: 0,30,59)",
    )
    parser.add_argument(
        "--falsify-check",
        choices=(
            "frame-count",
            "detection-count",
            "detector-method",
            "suggestion-method",
            "cell-mask-area",
            "metadata-pixel-size",
            "metadata-frame-interval",
            "metadata-source",
            "cached-movie",
            "overlay-frame-range",
            "demo-frame-limit",
            "crop-bounds",
        ),
        help="maintainer probe: deliberately violate one named guard and exit red",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        _check_positive_demo_frames(args.demo_frames)
        if args.falsify_check:
            _run_falsification_probe(args.falsify_check)
            raise ConsistencyError(
                f"falsification probe {args.falsify_check!r} unexpectedly passed"
            )

        output_dir = args.output_dir.resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        evidence = {
            "script": str(Path(__file__).resolve()),
            "offline": True,
            "fetch_if_missing": False,
            "connector_source_trace": {
                "file": "connector/src/server.ts",
                "demo_track_call": 'mtrack.track(movie, method="steerable", keep_movie=True)',
                "demo_default_max_frames": DEFAULT_DEMO_FRAMES,
                "note": (
                    "The connector spawns static inline Python through an isolated "
                    "-c bootstrap with explicit source roots; "
                    "it does not invoke the public mtrack track CLI for mt_demo."
                ),
            },
            "datasets": [],
        }
        for dataset_id in args.datasets:
            evidence["datasets"].append(
                _analyse_dataset(
                    dataset_id,
                    output_dir,
                    int(args.demo_frames),
                    args.overlay_frames,
                )
            )

        evidence_path = output_dir / "comparison.json"
        evidence_path.write_text(
            json.dumps(evidence, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {evidence_path}", flush=True)
        print(
            f"wrote {sum(len(item['overlays']) * 2 for item in evidence['datasets'])} overlays "
            f"under {output_dir / 'overlays'}",
            flush=True,
        )
        return 0
    except ConsistencyError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

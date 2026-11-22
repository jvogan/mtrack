#!/usr/bin/env python
"""Adversarial temporal-sampling checks for the headline EB3 demo.

The experiment is deliberately offline.  It loads the cached movie, realizes
the pipeline's automatic detection settings on the complete acquisition, then
holds those settings fixed while manipulating only the pre-treatment frame
order or the detected positions.  The automatically realized baseline linker
gate is held fixed for the negative controls; letting the gate retune after
destroying time order would introduce a second manipulated variable.

The synthetic ladder detects once at the full frame rate and thins those
detections before re-linking.  Detection is frame-local, so this is exactly the
set of detections a fixed detector would return on the decimated pixels and
isolates temporal sampling from detector retuning.

Examples
--------
Run every experiment and save the machine-readable result::

    PYTHONPATH=python/src .venv/bin/python scripts/sampling_check.py \
        --output out/sampling/results.json

Run only the known-truth unit/conversion check::

    PYTHONPATH=python/src .venv/bin/python scripts/sampling_check.py \
        --self-test-only

Mutation-test the two self-test assertions (both commands must fail)::

    PYTHONPATH=python/src .venv/bin/python scripts/sampling_check.py \
        --self-test-only --fault scale_positions
    PYTHONPATH=python/src .venv/bin/python scripts/sampling_check.py \
        --self-test-only --fault ignore_mislabeled_interval
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

DEFAULT_MOVIE = REPO / "data" / "eb3_timelapse.tif"
DEFAULT_OUTPUT = REPO / "out" / "sampling" / "results.json"
DEFAULT_SEEDS = (101, 202, 303, 404, 505)
DEFAULT_GATES = (5.0, 7.0, 9.1, 12.0, 15.0, 20.0, 25.0, 30.0)
DEFAULT_DECIMATION = (1, 2, 3, 5, 10)

# Values read from the TIFF metadata and independently recorded in
# data/registry.json.  They are printed as evidence, not silently substituted.
REGISTERED_PIXEL_SIZE_UM = 0.26666673777779676
REGISTERED_FRAME_INTERVAL_S = 10.000061988830566


class SelfTestFailure(RuntimeError):
    """A deliberately concise failure for the mutation-test commands."""


@dataclass(frozen=True)
class Distribution:
    n: int
    q1: float | None
    median: float | None
    q3: float | None
    mean: float | None


def distribution(values: Iterable[float]) -> Distribution:
    """Finite-value count, quartiles and mean, with JSON-safe empty values."""
    a = np.asarray(list(values), dtype=float)
    a = a[np.isfinite(a)]
    if not a.size:
        return Distribution(0, None, None, None, None)
    q1, median, q3 = np.quantile(a, (0.25, 0.5, 0.75))
    return Distribution(
        int(a.size),
        float(q1),
        float(median),
        float(q3),
        float(np.mean(a)),
    )


def quantiles(values: Iterable[float]) -> dict[str, float | int | None]:
    """Detailed distribution used for spacing and step diagnostics."""
    a = np.asarray(list(values), dtype=float)
    a = a[np.isfinite(a)]
    out: dict[str, float | int | None] = {"n": int(a.size)}
    for name, q in (
        ("min", 0.0),
        ("p01", 0.01),
        ("p05", 0.05),
        ("q1", 0.25),
        ("median", 0.5),
        ("q3", 0.75),
        ("p95", 0.95),
        ("p99", 0.99),
        ("max", 1.0),
    ):
        out[name] = float(np.quantile(a, q)) if a.size else None
    return out


def parse_ints(text: str) -> tuple[int, ...]:
    values = tuple(int(v.strip()) for v in text.split(",") if v.strip())
    if not values:
        raise argparse.ArgumentTypeError("provide at least one integer")
    return values


def parse_floats(text: str) -> tuple[float, ...]:
    values = tuple(float(v.strip()) for v in text.split(",") if v.strip())
    if not values:
        raise argparse.ArgumentTypeError("provide at least one number")
    return values


def _calibration(pixel_size_um: float, frame_interval_s: float):
    from mtrack.types import Calibration

    return Calibration(
        pixel_size_um=float(pixel_size_um),
        frame_interval_s=float(frame_interval_s),
        source="metadata",
    )


def _movie(frames: np.ndarray, calib: Any, name: str):
    from mtrack.types import Movie, SourceMeta

    return Movie(
        frames=np.asarray(frames, dtype=np.float32),
        calib=_calibration(calib.pixel_size_um, calib.frame_interval_s),
        meta=SourceMeta(
            filename=name,
            path=None,
            dtype=str(np.asarray(frames).dtype),
            channel=0,
        ),
    )


def known_truth_self_test(
    fault: str = "none",
) -> dict[str, float | str]:
    """Recover a constant synthetic speed and test interval scaling.

    With exact simulator tip positions and a constant 15 µm/min growth speed,
    the median consecutive-frame speed must be 15.  Declaring an interval twice
    the true value must halve the reported speed to 7.5.
    """
    from mtrack import synth

    expected = 15.0
    actual_dt = 1.0
    mislabeled_dt = 2.0
    gt = synth.simulate_tracks_only(
        n_frames=40,
        n_microtubules=30,
        frame_interval_s=actual_dt,
        growth_rate_um_min=expected,
        growth_rate_sd_um_min=0.0,
        catastrophe_freq_per_min=0.0,
        pause_freq_per_min=0.0,
        boundary_catastrophe=False,
        max_length_um=1e6,
        burn_in_s=0.0,
        initial_length_um=(5.0, 6.0),
        seed=771,
    )

    steps: list[float] = []
    for _, group in gt.points.groupby("track_id", sort=True):
        group = group.sort_values("frame")
        frame = group["frame"].to_numpy(dtype=int)
        y = group["tip_y_px"].to_numpy(dtype=float)
        x = group["tip_x_px"].to_numpy(dtype=float)
        adjacent = np.diff(frame) == 1
        distance = np.hypot(np.diff(y), np.diff(x))[adjacent]
        steps.extend(distance.tolist())
    distance_px = np.asarray(steps, dtype=float)
    if fault == "scale_positions":
        distance_px = distance_px * 2.0

    correct = float(
        np.median(distance_px)
        * gt.calib.pixel_size_um
        * 60.0
        / actual_dt
    )
    interval_used = actual_dt if fault == "ignore_mislabeled_interval" else mislabeled_dt
    mislabeled = float(
        np.median(distance_px)
        * gt.calib.pixel_size_um
        * 60.0
        / interval_used
    )
    predicted_mislabeled = expected * actual_dt / mislabeled_dt

    print("SELF-TEST — exact synthetic tip positions")
    print(
        f"  known={expected:.6f} um/min  recovered={correct:.6f} um/min  "
        f"n_steps={distance_px.size}"
    )
    print(
        f"  declared_dt={mislabeled_dt:.6f} s (actual {actual_dt:.6f})  "
        f"recovered={mislabeled:.6f} um/min  "
        f"predicted={predicted_mislabeled:.6f} um/min"
    )

    tolerance = 1e-8
    if not math.isclose(correct, expected, rel_tol=0.0, abs_tol=tolerance):
        raise SelfTestFailure(
            "known-truth recovery: "
            f"observed {correct:.6f} um/min, expected {expected:.6f} um/min"
        )
    if not math.isclose(
        mislabeled, predicted_mislabeled, rel_tol=0.0, abs_tol=tolerance
    ):
        raise SelfTestFailure(
            "mislabeled-interval response: "
            f"observed {mislabeled:.6f} um/min, "
            f"expected {predicted_mislabeled:.6f} um/min"
        )
    print("  SELF-TEST PASS")
    return {
        "known_um_min": expected,
        "recovered_um_min": correct,
        "actual_interval_s": actual_dt,
        "mislabeled_interval_s": mislabeled_dt,
        "mislabeled_recovered_um_min": mislabeled,
        "mislabeled_predicted_um_min": predicted_mislabeled,
        "bias_fraction": mislabeled / expected - 1.0,
        "fault": fault,
    }


def link_summary(
    detections: pd.DataFrame,
    calib: Any,
    *,
    max_distance_px: float | None,
    max_gap_frames: int = 2,
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Run default linking/filtering/dynamics and return auditable metrics."""
    from mtrack import dynamics, link, qc

    points_all, params = link.link(
        detections,
        calib=calib,
        max_distance_px=max_distance_px,
        max_gap_frames=int(max_gap_frames),
        return_params=True,
    )
    points = link.filter_tracks(points_all)
    segments = dynamics.segment_tracks(points, calib, comet_mode=True)
    growth = segments.loc[
        segments["kind"].astype(str) == "growth", "speed_um_min"
    ].to_numpy(dtype=float)
    lengths = (
        points.groupby("track_id", sort=True).size().to_numpy(dtype=float)
        if not points.empty
        else np.zeros(0)
    )
    steps = qc.step_lengths_px(points, exclude_gaps=True)
    gate = float(params["max_distance_px"])
    result = {
        "n_detections": int(len(detections)),
        "max_gap_frames": int(max_gap_frames),
        "gate_px": gate,
        "gate_source": params.get("gate_source"),
        "implied_gate_speed_um_min": (
            gate * calib.pixel_size_um * 60.0 / calib.frame_interval_s
        ),
        "n_tracks_before_filter": (
            int(points_all["track_id"].nunique()) if not points_all.empty else 0
        ),
        "n_tracks_retained": (
            int(points["track_id"].nunique()) if not points.empty else 0
        ),
        "track_length_frames": asdict(distribution(lengths)),
        "track_duration_s": asdict(
            distribution(
                (lengths - 1.0) * float(calib.frame_interval_s)
                if lengths.size
                else np.zeros(0)
            )
        ),
        "growth_um_min": asdict(distribution(growth)),
        "gap_fraction": (
            float(points["gap"].to_numpy(dtype=bool).mean())
            if not points.empty
            else None
        ),
        "n_gap_points": (
            int(points["gap"].to_numpy(dtype=bool).sum())
            if not points.empty
            else 0
        ),
        "n_points_retained": int(len(points)),
        "real_detection_steps_px": quantiles(steps),
        "fraction_real_detection_steps_over_gate": (
            float(np.mean(steps > gate * 1.001)) if steps.size else None
        ),
        "n_growth_segments": int(growth.size),
    }
    return result, points


def print_link_summary(label: str, row: dict[str, Any]) -> None:
    length = row["track_length_frames"]
    growth = row["growth_um_min"]
    print(
        f"  {label}: det={row['n_detections']} "
        f"tracks={row['n_tracks_retained']}/{row['n_tracks_before_filter']} "
        f"gate={row['gate_px']:.3f}px "
        f"length={_fmt(length['median'])}fr "
        f"growth={_fmt(growth['median'])} "
        f"[{_fmt(growth['q1'])},{_fmt(growth['q3'])}]um/min "
        f"gaps={_pct(row['gap_fraction'])}"
    )


def _fmt(value: float | None, digits: int = 3) -> str:
    return "NA" if value is None else f"{value:.{digits}f}"


def _pct(value: float | None) -> str:
    return "NA" if value is None else f"{100.0 * value:.2f}%"


def nearest_neighbour_spacing(detections: pd.DataFrame) -> np.ndarray:
    """Pooled within-frame nearest-neighbour distances."""
    from scipy.spatial import cKDTree

    values: list[np.ndarray] = []
    for _, group in detections.groupby("frame", sort=True):
        positions = group[["y_px", "x_px"]].to_numpy(dtype=float)
        if len(positions) < 2:
            continue
        distance, _ = cKDTree(positions).query(positions, k=2)
        values.append(distance[:, 1])
    return np.concatenate(values) if values else np.zeros(0)


def shuffle_frames(
    processed_pre: Any,
    detect_kwargs: dict[str, Any],
    seed: int,
) -> tuple[pd.DataFrame, np.ndarray]:
    """Actually re-run detection after permuting the pixel-frame order."""
    from mtrack import detect

    order = np.random.default_rng(seed).permutation(processed_pre.n_frames)
    shuffled = _movie(
        processed_pre.frames[order].copy(),
        processed_pre.calib,
        f"frame_shuffle_seed_{seed}",
    )
    detections = detect.detect_spots(shuffled, **detect_kwargs)
    return detections, order


def randomize_positions(
    detections: pd.DataFrame,
    shape_yx: tuple[int, int],
    seed: int,
) -> pd.DataFrame:
    """Preserve frame counts and detection attributes; replace only positions."""
    rng = np.random.default_rng(seed)
    randomized = detections.copy()
    randomized["y_px"] = rng.uniform(0.0, float(shape_yx[0]), len(randomized))
    randomized["x_px"] = rng.uniform(0.0, float(shape_yx[1]), len(randomized))
    return randomized


def _remap_detection_frames(
    detections: pd.DataFrame,
    factor: int,
) -> pd.DataFrame:
    keep = detections["frame"].to_numpy(dtype=int) % int(factor) == 0
    out = detections.loc[keep].copy()
    out["frame"] = out["frame"].to_numpy(dtype=int) // int(factor)
    out["det_id"] = np.arange(len(out), dtype=np.int64)
    return out.reset_index(drop=True)


def _decimate_truth(gt: Any, factor: int):
    from mtrack.types import GroundTruth, SourceMeta

    points = gt.points.loc[
        gt.points["frame"].to_numpy(dtype=int) % int(factor) == 0
    ].copy()
    points["frame"] = points["frame"].to_numpy(dtype=int) // int(factor)
    return GroundTruth(
        source=SourceMeta(
            filename=f"synthetic_decimated_{factor}x",
            n_frames=int(math.ceil(gt.source.n_frames / factor)),
            height_px=gt.source.height_px,
            width_px=gt.source.width_px,
            dtype=gt.source.dtype,
            channel=0,
        ),
        calib=_calibration(
            gt.calib.pixel_size_um,
            gt.calib.frame_interval_s * factor,
        ),
        seed=gt.seed,
        points=points,
        segments=gt.segments.copy(),
        params=dict(gt.params),
    )


def synthetic_decimation(
    factors: Sequence[int],
    seed: int,
) -> dict[str, Any]:
    """Known-truth rendered movie, detected once and re-linked after thinning."""
    from mtrack import detect, preprocess, synth, validate

    print("\nSYNTHETIC DECIMATION — constant 15 um/min ground truth")
    movie, gt = synth.simulate(
        n_frames=80,
        height_px=384,
        width_px=384,
        n_microtubules=50,
        frame_interval_s=1.0,
        growth_rate_um_min=15.0,
        growth_rate_sd_um_min=0.0,
        catastrophe_freq_per_min=0.0,
        pause_freq_per_min=0.0,
        boundary_catastrophe=False,
        max_length_um=1e6,
        burn_in_s=0.0,
        initial_length_um=(0.5, 4.0),
        snr=15.0,
        background_photons=80.0,
        seed=int(seed),
    )
    processed, _ = preprocess.preprocess(movie)
    suggested = detect.suggest_params(processed)
    detect_kwargs = {
        "method": "dog",
        "sigma_px": float(suggested["sigma_px"]),
        "threshold_snr": float(suggested["threshold_snr"]),
        "min_separation_px": float(suggested["min_separation_px"]),
        "edge_margin_px": float(suggested["edge_margin_px"]),
        "elongation": 3.0,
        "n_orientations": 12,
    }
    detections = detect.detect_spots(processed, **detect_kwargs)
    rows: list[dict[str, Any]] = []
    for factor in factors:
        factor = int(factor)
        decimated = _remap_detection_frames(detections, factor)
        calib = _calibration(
            movie.calib.pixel_size_um,
            movie.calib.frame_interval_s * factor,
        )
        summary, points = link_summary(
            decimated,
            calib,
            max_distance_px=None,
        )
        truth = _decimate_truth(gt, factor)
        score = validate.score(points, truth)
        summary.update(
            {
                "factor": factor,
                "frame_interval_s": calib.frame_interval_s,
                "known_growth_um_min": 15.0,
                "growth_bias_fraction": (
                    None
                    if summary["growth_um_min"]["median"] is None
                    else summary["growth_um_min"]["median"] / 15.0 - 1.0
                ),
                "detection_recall": score.get("recall"),
                "detection_precision": score.get("precision"),
                "idf1": score.get("idf1"),
                "track_purity": score.get("track_purity"),
            }
        )
        rows.append(summary)
        print(
            f"  {factor:>2}x dt={calib.frame_interval_s:>4.1f}s "
            f"growth={_fmt(summary['growth_um_min']['median'])}um/min "
            f"bias={_pct(summary['growth_bias_fraction'])} "
            f"tracks={summary['n_tracks_retained']} "
            f"gate={summary['gate_px']:.3f}px "
            f"IDF1={_fmt(summary['idf1'])}"
        )
    return {
        "seed": int(seed),
        "known_growth_um_min": 15.0,
        "simulation": {
            "n_frames": 80,
            "shape_yx": [384, 384],
            "n_microtubules": 50,
            "frame_interval_s": 1.0,
            "snr": 15.0,
            "growth_rate_sd_um_min": 0.0,
            "catastrophe_freq_per_min": 0.0,
            "pause_freq_per_min": 0.0,
            "boundary_catastrophe": False,
        },
        "detection_suggestion": suggested,
        "n_full_rate_detections": int(len(detections)),
        "rows": rows,
    }


def movie_experiments(
    path: Path,
    n_pre_frames: int,
    seeds: Sequence[int],
    gates: Sequence[float],
) -> dict[str, Any]:
    """Baseline, negative controls, spacing, step audit and gate sweep."""
    from mtrack import detect, io, preprocess

    print("\nREAL MOVIE — realize defaults on full acquisition")
    raw = io.load_movie(path)
    if raw.n_frames < n_pre_frames:
        raise ValueError(
            f"requested {n_pre_frames} frames but movie has {raw.n_frames}"
        )
    processed, preprocess_record = preprocess.preprocess(raw)
    suggested = detect.suggest_params(processed)
    detect_kwargs = {
        "method": "dog",
        "sigma_px": float(suggested["sigma_px"]),
        "threshold_snr": float(suggested["threshold_snr"]),
        "min_separation_px": float(suggested["min_separation_px"]),
        "edge_margin_px": float(suggested["edge_margin_px"]),
        "elongation": 3.0,
        "n_orientations": 12,
    }
    processed_pre = _movie(
        processed.frames[:n_pre_frames].copy(),
        raw.calib,
        f"{path.name}_frames_0_{n_pre_frames - 1}",
    )
    baseline_detections = detect.detect_spots(processed_pre, **detect_kwargs)
    baseline, baseline_points = link_summary(
        baseline_detections,
        processed_pre.calib,
        max_distance_px=None,
    )
    baseline_gate = float(baseline["gate_px"])

    print(
        f"  movie={path.name} shape={raw.frames.shape} "
        f"pixel={raw.calib.pixel_size_um:.16g}um "
        f"dt={raw.calib.frame_interval_s:.16g}s"
    )
    print(
        f"  defaults sigma={suggested['sigma_px']:.3f}px "
        f"threshold={suggested['threshold_snr']:.3f} "
        f"min_sep={suggested['min_separation_px']:.3f}px "
        f"source={suggested['threshold_source']}"
    )
    print_link_summary("baseline", baseline)

    spacing = nearest_neighbour_spacing(baseline_detections)
    spacing_stats = quantiles(spacing)
    spacing_stats["fraction_le_gate"] = (
        float(np.mean(spacing <= baseline_gate)) if spacing.size else None
    )
    print(
        "  within-frame nearest neighbour: "
        f"q1={_fmt(spacing_stats['q1'])} "
        f"median={_fmt(spacing_stats['median'])} "
        f"q3={_fmt(spacing_stats['q3'])} "
        f"p95={_fmt(spacing_stats['p95'])}px; "
        f"<=gate={_pct(spacing_stats['fraction_le_gate'])}"
    )
    step_stats = baseline["real_detection_steps_px"]
    print(
        "  consecutive real-detection steps: "
        f"n={step_stats['n']} p95={_fmt(step_stats['p95'])} "
        f"p99={_fmt(step_stats['p99'])} max={_fmt(step_stats['max'])}px; "
        f">gate={_pct(baseline['fraction_real_detection_steps_over_gate'])}"
    )

    shuffled: list[dict[str, Any]] = []
    print("\nFRAME-SHUFFLE CONTROL")
    for seed in seeds:
        detections, order = shuffle_frames(processed_pre, detect_kwargs, int(seed))
        locked, _ = link_summary(
            detections,
            processed_pre.calib,
            max_distance_px=baseline_gate,
        )
        row = {
            "seed": int(seed),
            "order": order.tolist(),
            "locked_gate": locked,
        }
        shuffled.append(row)
        print_link_summary(f"seed={seed} locked", locked)

    randomized: list[dict[str, Any]] = []
    print("\nUNIFORM-POSITION CONTROL")
    for seed in seeds:
        detections = randomize_positions(
            baseline_detections, processed_pre.shape_yx, int(seed)
        )
        locked, _ = link_summary(
            detections,
            processed_pre.calib,
            max_distance_px=baseline_gate,
            max_gap_frames=0,
        )
        row = {
            "seed": int(seed),
            "deviation_from_pipeline_defaults": (
                "max_gap_frames=0; the full default max_gap_frames=2 control "
                "was non-terminal because gap closing is quadratic in the "
                "randomized first-pass segment count"
            ),
            "locked_gate": locked,
        }
        randomized.append(row)
        print_link_summary(f"seed={seed} locked", locked)

    gate_rows: list[dict[str, Any]] = []
    print("\nMAX-DISTANCE SWEEP — identical baseline detections")
    requested_gates = sorted({float(v) for v in gates} | {baseline_gate})
    for gate in requested_gates:
        summary, _ = link_summary(
            baseline_detections,
            processed_pre.calib,
            max_distance_px=float(gate),
        )
        summary["requested_gate_px"] = float(gate)
        gate_rows.append(summary)
        print_link_summary(f"gate={gate:.3f}", summary)

    # Independent reconstruction of the step audit, intentionally not read from
    # result.qc.  It should agree with link_summary's call to qc.step_lengths_px.
    from mtrack.qc import step_lengths_px

    independent_steps = step_lengths_px(baseline_points, exclude_gaps=True)
    independent_fraction = (
        float(np.mean(independent_steps > baseline_gate * 1.001))
        if independent_steps.size
        else None
    )

    return {
        "path": str(path.resolve()),
        "n_pre_frames": int(n_pre_frames),
        "pre_frame_range": [0, int(n_pre_frames - 1)],
        "calibration": {
            "pixel_size_um": float(raw.calib.pixel_size_um),
            "frame_interval_s": float(raw.calib.frame_interval_s),
            "source": raw.calib.source,
            "registered_pixel_size_um": REGISTERED_PIXEL_SIZE_UM,
            "registered_frame_interval_s": REGISTERED_FRAME_INTERVAL_S,
        },
        "preprocess": preprocess_record,
        "detection_suggestion": suggested,
        "detect_kwargs": detect_kwargs,
        "baseline": baseline,
        "nearest_neighbour_spacing_px": spacing_stats,
        "independent_step_check": {
            "n_steps": int(independent_steps.size),
            "fraction_over_gate": independent_fraction,
        },
        "frame_shuffle": shuffled,
        "position_randomization": randomized,
        "gate_sweep": gate_rows,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Reproduce temporal-sampling negative controls for the headline "
            "EB3 movie without network access."
        )
    )
    parser.add_argument(
        "--movie",
        type=Path,
        default=DEFAULT_MOVIE,
        help=f"cached input TIFF (default: {DEFAULT_MOVIE})",
    )
    parser.add_argument(
        "--pre-frames",
        type=int,
        default=59,
        help="number of pre-treatment frames, starting at frame 0 (default: 59)",
    )
    parser.add_argument(
        "--seeds",
        type=parse_ints,
        default=DEFAULT_SEEDS,
        help="comma-separated shuffle/randomization seeds (default: 101,202,303,404,505)",
    )
    parser.add_argument(
        "--gate-sweep",
        type=parse_floats,
        default=DEFAULT_GATES,
        help="comma-separated max_distance_px values",
    )
    parser.add_argument(
        "--decimation",
        type=parse_ints,
        default=DEFAULT_DECIMATION,
        help="comma-separated synthetic decimation factors (default: 1,2,3,5,10)",
    )
    parser.add_argument(
        "--synthetic-seed",
        type=int,
        default=4242,
        help="seed for the rendered known-truth movie (default: 4242)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"JSON output path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--self-test-only",
        action="store_true",
        help="run only the exact known-truth and interval-scaling checks",
    )
    parser.add_argument(
        "--fault",
        choices=("none", "scale_positions", "ignore_mislabeled_interval"),
        default="none",
        help=(
            "intentional self-test mutation; non-'none' values are expected to "
            "fail and exist only to prove the checks turn red"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    try:
        self_test = known_truth_self_test(args.fault)
    except SelfTestFailure as exc:
        print(f"SELF-TEST FAIL: {exc}", file=sys.stderr)
        return 2
    if args.self_test_only:
        return 0
    if args.fault != "none":
        print("--fault is only valid with --self-test-only", file=sys.stderr)
        return 2
    if not args.movie.is_file():
        print(f"Movie not found: {args.movie}", file=sys.stderr)
        return 1
    if args.pre_frames < 2:
        print("--pre-frames must be at least 2", file=sys.stderr)
        return 2

    real = movie_experiments(
        args.movie,
        int(args.pre_frames),
        tuple(args.seeds),
        tuple(args.gate_sweep),
    )
    synthetic = synthetic_decimation(
        tuple(args.decimation),
        int(args.synthetic_seed),
    )
    payload = {
        "schema": "mtrack.sampling-check.v1",
        "command_defaults": {
            "movie": str(args.movie),
            "pre_frames": int(args.pre_frames),
            "seeds": list(args.seeds),
            "gate_sweep": list(args.gate_sweep),
            "decimation": list(args.decimation),
            "synthetic_seed": int(args.synthetic_seed),
        },
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
        "self_test": self_test,
        "real_movie": real,
        "synthetic_decimation": synthetic,
        "elapsed_s": float(time.monotonic() - started),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"\nWROTE {args.output} "
        f"({payload['elapsed_s']:.3f} s, no network access)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

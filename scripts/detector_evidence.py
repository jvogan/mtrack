#!/usr/bin/env python3
"""Measure the default detector against the steerable alternative.

Two committed snapshots back what ``docs/VALIDATION.md`` says about detector
choice and growth-rate recovery. Both run the shipped one-call pipeline,
``mtrack.track``, on ``mtrack.synth`` movies and score the result with
``mtrack.validate.score`` at its default 3 px match radius.

``examples/detector_comparison.csv``
    Every preset at its canonical length, at seeds 1, 7 and 20260724, under
    four configurations:

    ==============  ==========================  ==========  ==========
    config          ``track`` arguments         truth       predicted
    ==============  ==========================  ==========  ==========
    dog             ``method="dog"`` (default)  as_recorded centroid
    dog_vs_tip      same run as ``dog``         tip         centroid
    steerable       ``method="steerable"``      as_recorded centroid
    steerable_tip   ``method="steerable"``,     tip         tip
                    ``coordinate_source="tip"``
    ==============  ==========================  ==========  ==========

    ``dog`` is what a default CLI, connector or Python call runs.
    ``steerable_tip`` is the steerable detector scored on the quantity it
    estimates, the plus end, with dynamics fitted to the same coordinate.
    ``dog_vs_tip`` shows how far behind the plus end the DoG centroid sits.
    One row per run, then one ``mean`` row per preset and configuration.

``examples/growth_rate_bias.csv``
    The default detector on ``easy`` and ``realistic_tirf`` at 30, 60 and 120
    frames, seeds 1, 7 and 20260724: the recovered and true median growth
    rates, their relative error, and how many tracks the rate rests on. One
    ``mean`` row per preset and length.

Floats are written to six decimal places, the precision at which macOS arm64
and Linux x86_64 agree (see ``scripts/method_snapshots.py``).

Run from the repository root:

    PYTHONPATH=python/src .venv/bin/python scripts/detector_evidence.py
    PYTHONPATH=python/src .venv/bin/python scripts/detector_evidence.py --check
    PYTHONPATH=python/src .venv/bin/python scripts/detector_evidence.py --out DIR

The full run takes about 15 minutes on one core of an unloaded laptop.
``--only comparison`` or ``--only growth`` runs one snapshot.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import io
import math
import pathlib
import statistics
import sys
import time
import warnings
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
PYTHON_SRC = ROOT / "python" / "src"
if str(PYTHON_SRC) not in sys.path:
    sys.path.insert(0, str(PYTHON_SRC))

from mtrack import cli, synth, validate  # noqa: E402

SEEDS: tuple[int, ...] = (1, 7, 20260724)
PRESETS: tuple[str, ...] = (
    "easy",
    "realistic_tirf",
    "bleaching",
    "drifting",
    "crowded",
    "low_snr",
)
GROWTH_PRESETS: tuple[str, ...] = ("easy", "realistic_tirf")
GROWTH_FRAME_COUNTS: tuple[int, ...] = (30, 60, 120)

COMPARISON_PATH = ROOT / "examples" / "detector_comparison.csv"
GROWTH_PATH = ROOT / "examples" / "growth_rate_bias.csv"

#: (config, track() keyword arguments, truth position, predicted position).
#: ``dog_vs_tip`` rescored the ``dog`` run, so it carries no arguments of its
#: own; ``_run_configs`` reuses that result rather than tracking twice.
CONFIGS: tuple[tuple[str, dict[str, Any], str, str], ...] = (
    ("dog", {"method": "dog"}, "as_recorded", "centroid"),
    ("dog_vs_tip", {"method": "dog"}, "tip", "centroid"),
    ("steerable", {"method": "steerable"}, "as_recorded", "centroid"),
    (
        "steerable_tip",
        {"method": "steerable", "coordinate_source": "tip"},
        "tip",
        "tip",
    ),
)

COMPARISON_FIELDS = [
    "scope",
    "preset",
    "seed",
    "n_frames",
    "config",
    "method",
    "coordinate_source",
    "truth_position",
    "predicted_position",
    "n_gt_points",
    "n_pred_points",
    "precision",
    "recall",
    "f1",
    "rmse_px",
    "along_axis_median_px",
    "mota",
    "idf1",
    "track_purity",
    "id_switches",
    "n_tracks_analysed",
    "growth_rate_true_median_um_min",
    "growth_rate_est_median_um_min",
    "growth_rate_median_rel_err",
    "growth_rate_mean_rel_err",
]

GROWTH_FIELDS = [
    "scope",
    "preset",
    "n_frames",
    "seed",
    "method",
    "n_tracks_analysed",
    "n_growth_segments_est",
    "n_growth_segments_true",
    "growth_rate_true_median_um_min",
    "growth_rate_est_median_um_min",
    "growth_rate_median_rel_err",
    "growth_rate_mean_rel_err",
    "n_runs_low",
]

#: Columns that are identifiers, copied rather than averaged into a mean row.
_KEY_FIELDS = {
    "scope",
    "preset",
    "seed",
    "n_frames",
    "config",
    "method",
    "coordinate_source",
    "truth_position",
    "predicted_position",
}


def _fmt(value: Any) -> str:
    """Six decimal places for floats, plain text for everything else."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return "nan"
        text = f"{value:.6f}"
        # Rounding a small negative number to zero would otherwise print
        # "-0.000000", which reads as a sign that is not there.
        return "0.000000" if text == "-0.000000" else text
    return str(value)


def _csv_text(fieldnames: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> str:
    handle = io.StringIO(newline="")
    writer = csv.DictWriter(handle, fieldnames=list(fieldnames), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _fmt(row.get(key, "")) for key in fieldnames})
    return handle.getvalue()


def _movie(preset: str, seed: int, n_frames: int | None = None):
    params = synth.preset_params(preset)
    params.seed = int(seed)
    if n_frames is not None:
        params.n_frames = int(n_frames)
    return synth.simulate(params)


def _track(movie: Any, **kwargs: Any) -> Any:
    # The pipeline warns about expected synthetic-data conditions (few tracks on
    # a short movie, for example). They are recorded in the result's flags; the
    # snapshot reports the scores, so the console stays readable.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return cli.track(movie, compute_hash=False, **kwargs)


def _comparison_row(
    preset: str,
    seed: int,
    config: str,
    kwargs: Mapping[str, Any],
    truth_position: str,
    predicted_position: str,
    result: Any,
    truth: Any,
) -> dict[str, Any]:
    scores = validate.score(
        result,
        truth,
        position=truth_position,
        pred_position=predicted_position,
    )
    detection = scores["detection"]
    tracking = scores["tracking"]
    biology = scores["biology"]
    est = biology.get("growth_rate_est") or {}
    true = biology.get("growth_rate_true") or {}
    return {
        "scope": "seed",
        "preset": preset,
        "seed": int(seed),
        "n_frames": int(truth.source.n_frames),
        "config": config,
        "method": kwargs["method"],
        "coordinate_source": kwargs.get("coordinate_source", "centroid"),
        "truth_position": truth_position,
        "predicted_position": predicted_position,
        "n_gt_points": int(scores["counts"]["n_gt_points"]),
        "n_pred_points": int(scores["counts"]["n_pred_points"]),
        "precision": float(detection["precision"]),
        "recall": float(detection["recall"]),
        "f1": float(detection["f1"]),
        "rmse_px": float(detection["rmse_px"]),
        "along_axis_median_px": float(
            detection.get("along_axis_median_px", float("nan"))
        ),
        "mota": float(tracking["mota"]),
        "idf1": float(tracking["idf1"]),
        "track_purity": float(tracking["track_purity"]),
        "id_switches": int(tracking["id_switches"]),
        "n_tracks_analysed": int(result.summary.get("n_tracks_analysed") or 0),
        "growth_rate_true_median_um_min": float(true.get("median", float("nan"))),
        "growth_rate_est_median_um_min": float(est.get("median", float("nan"))),
        "growth_rate_median_rel_err": float(
            biology.get("growth_rate_median_rel_err", float("nan"))
        ),
        "growth_rate_mean_rel_err": float(
            biology.get("growth_rate_mean_rel_err", float("nan"))
        ),
    }


def _mean_rows(
    rows: Sequence[Mapping[str, Any]],
    group_keys: Sequence[str],
    fields: Sequence[str],
) -> list[dict[str, Any]]:
    """One ``scope=mean`` row per group, averaging every numeric column."""
    groups: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault(tuple(row[key] for key in group_keys), []).append(row)
    out: list[dict[str, Any]] = []
    for members in groups.values():
        first = members[0]
        mean: dict[str, Any] = {
            key: first[key] for key in fields if key in _KEY_FIELDS
        }
        mean["scope"] = "mean"
        mean["seed"] = ";".join(str(row["seed"]) for row in members)
        for key in fields:
            if key in _KEY_FIELDS or key == "n_runs_low":
                continue
            values = [float(row[key]) for row in members]
            finite = [value for value in values if math.isfinite(value)]
            mean[key] = statistics.fmean(finite) if finite else float("nan")
        out.append(mean)
    return out


def comparison_snapshot(
    presets: Sequence[str] = PRESETS,
    seeds: Sequence[int] = SEEDS,
    *,
    progress: bool = True,
) -> str:
    """Return the four-configuration detector comparison as CSV text."""
    rows: list[dict[str, Any]] = []
    for preset in presets:
        for seed in seeds:
            movie, truth = _movie(preset, seed)
            results: dict[tuple[tuple[str, Any], ...], Any] = {}
            for config, kwargs, truth_position, predicted_position in CONFIGS:
                key = tuple(sorted(kwargs.items()))
                started = time.perf_counter()
                if key not in results:
                    results[key] = _track(movie, **kwargs)
                row = _comparison_row(
                    preset,
                    seed,
                    config,
                    kwargs,
                    truth_position,
                    predicted_position,
                    results[key],
                    truth,
                )
                rows.append(row)
                if progress:
                    print(
                        f"  {preset:<15s} seed {seed:<9d} {config:<14s} "
                        f"P {row['precision']:.3f}  R {row['recall']:.3f}  "
                        f"F1 {row['f1']:.3f}  RMSE {row['rmse_px']:.3f} px  "
                        f"IDF1 {row['idf1']:.3f}  growth "
                        f"{row['growth_rate_median_rel_err']:+.3f}  "
                        f"({time.perf_counter() - started:.1f}s)",
                        flush=True,
                    )
    means = _mean_rows(rows, ("preset", "config"), COMPARISON_FIELDS)
    return _csv_text(COMPARISON_FIELDS, [*rows, *means])


def growth_snapshot(
    presets: Sequence[str] = GROWTH_PRESETS,
    frame_counts: Sequence[int] = GROWTH_FRAME_COUNTS,
    seeds: Sequence[int] = SEEDS,
    *,
    progress: bool = True,
) -> str:
    """Return the default detector's growth-rate recovery sweep as CSV text."""
    rows: list[dict[str, Any]] = []
    for preset in presets:
        for n_frames in frame_counts:
            for seed in seeds:
                started = time.perf_counter()
                movie, truth = _movie(preset, seed, n_frames)
                result = _track(movie, method=cli.DEFAULT_METHOD)
                biology = validate.score(result, truth)["biology"]
                est = biology.get("growth_rate_est") or {}
                true = biology.get("growth_rate_true") or {}
                row = {
                    "scope": "seed",
                    "preset": preset,
                    "n_frames": int(n_frames),
                    "seed": int(seed),
                    "method": cli.DEFAULT_METHOD,
                    "n_tracks_analysed": int(
                        result.summary.get("n_tracks_analysed") or 0
                    ),
                    "n_growth_segments_est": int(est.get("n", 0)),
                    "n_growth_segments_true": int(true.get("n", 0)),
                    "growth_rate_true_median_um_min": float(
                        true.get("median", float("nan"))
                    ),
                    "growth_rate_est_median_um_min": float(
                        est.get("median", float("nan"))
                    ),
                    "growth_rate_median_rel_err": float(
                        biology.get("growth_rate_median_rel_err", float("nan"))
                    ),
                    "growth_rate_mean_rel_err": float(
                        biology.get("growth_rate_mean_rel_err", float("nan"))
                    ),
                }
                row["n_runs_low"] = int(row["growth_rate_median_rel_err"] < 0)
                rows.append(row)
                if progress:
                    print(
                        f"  {preset:<15s} {n_frames:>4d} frames  seed "
                        f"{seed:<9d} tracks {row['n_tracks_analysed']:>4d}  "
                        f"median {row['growth_rate_est_median_um_min']:.2f} vs "
                        f"{row['growth_rate_true_median_um_min']:.2f} um/min  "
                        f"({row['growth_rate_median_rel_err']:+.3f})  "
                        f"({time.perf_counter() - started:.1f}s)",
                        flush=True,
                    )
    means = _mean_rows(rows, ("preset", "n_frames"), GROWTH_FIELDS)
    for mean in means:
        members = [
            row
            for row in rows
            if row["preset"] == mean["preset"]
            and row["n_frames"] == mean["n_frames"]
        ]
        mean["n_runs_low"] = sum(int(row["n_runs_low"]) for row in members)
    return _csv_text(GROWTH_FIELDS, [*rows, *means])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if the committed snapshots differ from a fresh run",
    )
    parser.add_argument(
        "--out",
        type=pathlib.Path,
        default=None,
        help="write the snapshots into this directory instead of examples/",
    )
    parser.add_argument(
        "--only",
        choices=("comparison", "growth"),
        default=None,
        help="run one snapshot instead of both",
    )
    args = parser.parse_args(argv)
    if args.check and args.out is not None:
        parser.error("--check compares against examples/; it cannot take --out")

    jobs = {
        "comparison": (COMPARISON_PATH, comparison_snapshot),
        "growth": (GROWTH_PATH, growth_snapshot),
    }
    selected = [args.only] if args.only else list(jobs)

    changed: list[pathlib.Path] = []
    for name in selected:
        canonical, build = jobs[name]
        print(f"{name}: {canonical.relative_to(ROOT)}", flush=True)
        expected = build()
        if args.check:
            actual = canonical.read_text(encoding="utf-8") if canonical.is_file() else ""
            if actual != expected:
                changed.append(canonical)
                sys.stderr.writelines(
                    difflib.unified_diff(
                        actual.splitlines(keepends=True),
                        expected.splitlines(keepends=True),
                        fromfile=f"committed/{canonical.relative_to(ROOT)}",
                        tofile=f"recomputed/{canonical.relative_to(ROOT)}",
                    )
                )
            continue
        destination = (
            canonical if args.out is None else pathlib.Path(args.out) / canonical.name
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(expected, encoding="utf-8")
        print(f"wrote {destination}", flush=True)

    if changed:
        for path in changed:
            print(
                f"{path.relative_to(ROOT)} is stale; run scripts/detector_evidence.py",
                file=sys.stderr,
            )
        return 1
    if args.check:
        print(f"verified {len(selected)} detector evidence snapshot(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

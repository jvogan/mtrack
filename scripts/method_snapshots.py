#!/usr/bin/env python3
"""Regenerate small method-specific benchmark snapshots.

These measurements support public documentation but do not belong in the main
six-preset product benchmark:

* ``examples/gap_closing_sweep.csv`` records the 2-seed, 40-frame sweep used to
  explain the ``max_gap_frames`` trade-off.
* ``examples/steerable_tip_scores.csv`` scores the steerable detector's centroid
  and tip coordinates against the matching ground-truth conventions.

Run from the repository root:

    PYTHONPATH=python/src .venv/bin/python scripts/method_snapshots.py
    PYTHONPATH=python/src .venv/bin/python scripts/method_snapshots.py --check
"""

from __future__ import annotations

import argparse
import csv
import difflib
import io
import pathlib
import statistics
import sys
from collections.abc import Iterable, Mapping
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
PYTHON_SRC = ROOT / "python" / "src"
if str(PYTHON_SRC) not in sys.path:
    sys.path.insert(0, str(PYTHON_SRC))

from mtrack import detect, link, synth, validate  # noqa: E402


def _csv_text(fieldnames: list[str], rows: Iterable[Mapping[str, Any]]) -> str:
    handle = io.StringIO(newline="")
    writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return handle.getvalue()


def gap_closing_snapshot() -> str:
    """Return the deterministic gap-closing sweep as CSV."""
    detail: list[dict[str, Any]] = []
    for preset in ("realistic_tirf", "low_snr"):
        for seed in (0, 1):
            params = synth.preset_params(preset)
            params.n_frames = 40
            params.seed = seed
            movie, truth = synth.simulate(params)
            detections = detect.detect_spots(movie)
            for max_gap_frames in (0, 2, 3):
                points = link.link(
                    detections,
                    max_gap_frames=max_gap_frames,
                )
                tracking = validate.score(points, truth)["tracking"]
                detail.append(
                    {
                        "scope": "seed",
                        "preset": preset,
                        "seed": seed,
                        "n_frames": 40,
                        "max_gap_frames": max_gap_frames,
                        "idf1": f"{tracking['idf1']:.9f}",
                        "track_purity": f"{tracking['track_purity']:.9f}",
                    }
                )

    summary: list[dict[str, Any]] = []
    for preset in ("realistic_tirf", "low_snr"):
        for max_gap_frames in (0, 2, 3):
            selected = [
                row
                for row in detail
                if row["preset"] == preset
                and row["max_gap_frames"] == max_gap_frames
            ]
            summary.append(
                {
                    "scope": "mean",
                    "preset": preset,
                    "seed": "0;1",
                    "n_frames": 40,
                    "max_gap_frames": max_gap_frames,
                    "idf1": (
                        f"{statistics.fmean(float(row['idf1']) for row in selected):.9f}"
                    ),
                    "track_purity": (
                        f"{statistics.fmean(float(row['track_purity']) for row in selected):.9f}"
                    ),
                }
            )

    fields = [
        "scope",
        "preset",
        "seed",
        "n_frames",
        "max_gap_frames",
        "idf1",
        "track_purity",
    ]
    return _csv_text(fields, [*detail, *summary])


def steerable_tip_snapshot() -> str:
    """Return convention-paired steerable localisation scores as CSV."""
    movie, truth = synth.simulate_preset("realistic_tirf")
    detections = detect.detect_spots(
        movie,
        method="steerable",
        threshold_snr=8.0,
    )
    rows: list[dict[str, Any]] = []
    for truth_position, predicted_position in (
        ("as_recorded", "centroid"),
        ("tip", "centroid"),
        ("tip", "tip"),
    ):
        detection = validate.score(
            detections,
            truth,
            position=truth_position,
            pred_position=predicted_position,
        )["detection"]
        rows.append(
            {
                "preset": "realistic_tirf",
                "n_frames": movie.n_frames,
                "n_ground_truth_points": len(truth.points),
                "n_predicted_points": len(detections),
                "method": "steerable",
                "threshold_snr": "8.0",
                "truth_position": truth_position,
                "predicted_position": predicted_position,
                "recall": f"{detection['recall']:.12f}",
                "precision": f"{detection['precision']:.12f}",
                # Linux x86_64 and macOS arm64 agree on every match, count,
                # recall and precision but differ in the last ~1.4e-8 px of
                # these floating reductions (SIMD/FMA order). Six decimal
                # places is the narrowest cross-runner canonical boundary (one
                # value straddles the seventh-place rounding boundary) and
                # remains far below any physically meaningful localisation.
                "rmse_px": f"{detection['rmse_px']:.6f}",
                "along_axis_median_px": (
                    f"{detection['along_axis_median_px']:.6f}"
                ),
                "across_axis_median_px": (
                    f"{detection['across_axis_median_px']:.6f}"
                ),
            }
        )
    fields = list(rows[0])
    return _csv_text(fields, rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if the committed snapshots differ from a fresh run",
    )
    args = parser.parse_args()

    snapshots = {
        ROOT / "examples" / "gap_closing_sweep.csv": gap_closing_snapshot(),
        ROOT / "examples" / "steerable_tip_scores.csv": steerable_tip_snapshot(),
    }
    changed: list[pathlib.Path] = []
    for path, expected in snapshots.items():
        if args.check:
            actual = path.read_text(encoding="utf-8") if path.is_file() else ""
            if actual != expected:
                changed.append(path)
                sys.stderr.writelines(
                    difflib.unified_diff(
                        actual.splitlines(keepends=True),
                        expected.splitlines(keepends=True),
                        fromfile=f"committed/{path.relative_to(ROOT)}",
                        tofile=f"recomputed/{path.relative_to(ROOT)}",
                    )
                )
        else:
            path.write_text(expected, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")

    if changed:
        for path in changed:
            print(
                f"{path.relative_to(ROOT)} is stale; run scripts/method_snapshots.py",
                file=sys.stderr,
            )
        return 1
    if args.check:
        print(f"verified {len(snapshots)} method snapshots")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

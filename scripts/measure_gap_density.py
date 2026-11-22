#!/usr/bin/env python3
"""Measure gap-closing edge density on the documented 60-frame demo run.

Run from the repository root:

    PYTHONPATH=python/src .venv/bin/python scripts/measure_gap_density.py

The tracking call and movie loader are the ones used by ``profile_demo.py``.
This script temporarily wraps the gap-edge builder to count temporally eligible
end-to-start pairs, then returns the builder's output unchanged.
"""

from __future__ import annotations

import functools
import inspect
import json
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

from mtrack import cli, datasets, io

import profile_demo


DATASET_ID = profile_demo.DATASET_ID
FRAMES = 60
EXPECTED_COUNTS = {
    "detections": 19_002,
    "segments_before_gap_closing": 4_748,
    "tracks_after_filtering": 1_498,
}


def _git_head(root: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _temporal_pair_count(segments: list[Any], max_gap_frames: int) -> int:
    """Directed end->start pairs passing only the missing-frame window."""
    ends = Counter(int(segment.frames[-1]) for segment in segments)
    starts = Counter(int(segment.frames[0]) for segment in segments)
    return sum(
        n_ends * starts[end_frame + elapsed]
        for end_frame, n_ends in ends.items()
        for elapsed in range(2, max_gap_frames + 2)
    )


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    profile_demo.validate_interpreter(
        profile_demo.sys.executable,
        profile_demo.expected_interpreter(root),
    )

    entry = datasets.get_dataset(DATASET_ID)
    data_root = root / "data"
    artefact = datasets.local_path(DATASET_ID, data_root)
    datasets.verify_file(artefact, entry)
    movie = profile_demo.load_registered_movie(
        datasets, io, entry, data_root, FRAMES
    )

    link_module = __import__("mtrack.link", fromlist=["_gap_closing_edges"])
    original = link_module._gap_closing_edges
    signature = inspect.signature(original)
    measurements: list[dict[str, Any]] = []

    @functools.wraps(original)
    def measured_edges(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        segments = bound.arguments["segments"]
        max_gap_frames = int(bound.arguments["max_gap_frames"])
        output = original(*args, **kwargs)
        rows, cols, costs, _alt_cost = output
        measurements.append(
            {
                "segments": len(segments),
                "max_gap_frames": max_gap_frames,
                "max_distance_px": float(bound.arguments["max_distance_px"]),
                "use_motion": bool(bound.arguments["use_motion"]),
                "gap_max_angle_rad": float(bound.arguments["max_angle_rad"]),
                "gap_max_speed_px_per_frame": float(
                    bound.arguments["max_speed_px_per_frame"]
                ),
                "gap_cost_power": float(bound.arguments["cost_power"]),
                "temporal_window_pairs": _temporal_pair_count(
                    segments, max_gap_frames
                ),
                "fully_gated_edges": len(costs),
                "edge_arrays_equal_length": len(rows) == len(cols) == len(costs),
            }
        )
        return output

    link_module._gap_closing_edges = measured_edges
    try:
        result = cli.track(movie, method="steerable", keep_movie=True)
    finally:
        link_module._gap_closing_edges = original

    if len(measurements) != 1:
        raise RuntimeError(
            f"expected one gap-edge-builder call; observed {len(measurements)}"
        )

    measurement = measurements[0]
    observed = {
        "detections": int(len(result.detections)),
        "segments_before_gap_closing": int(
            result.params["link"]["n_segments_before_gap_closing"]
        ),
        "tracks_after_filtering": int(result.n_tracks),
    }
    if observed != EXPECTED_COUNTS:
        raise RuntimeError(
            "the 60-frame profile did not match the expected detection, segment and track counts: "
            f"expected {EXPECTED_COUNTS}, observed {observed}"
        )
    if not measurement["edge_arrays_equal_length"]:
        raise RuntimeError("gap-edge builder returned unequal edge-array lengths")

    n = measurement["segments"]
    denominators = {
        "ordered_with_diagonal_n_squared": n * n,
        "ordered_without_diagonal_n_times_n_minus_1": n * (n - 1),
        "unordered_without_diagonal_n_choose_2": n * (n - 1) // 2,
        "unordered_with_diagonal_n_choose_2_plus_n": n * (n + 1) // 2,
    }
    numerators = {
        "temporal_window_only": measurement["temporal_window_pairs"],
        "all_spatial_direction_speed_gates": measurement["fully_gated_edges"],
    }
    percentages = {
        numerator_name: {
            denominator_name: 100.0 * numerator / denominator
            for denominator_name, denominator in denominators.items()
        }
        for numerator_name, numerator in numerators.items()
    }

    record = {
        "dataset": {
            "id": DATASET_ID,
            "path": str(artefact.resolve()),
            "sha256": entry["sha256"],
            "frames": FRAMES,
        },
        "run": {
            "command": (
                "PYTHONPATH=python/src .venv/bin/python "
                "scripts/measure_gap_density.py"
            ),
            "pipeline": 'cli.track(movie, method="steerable", keep_movie=True)',
            "git_head": _git_head(root),
            "profile_source_fingerprint": profile_demo.source_fingerprint(root),
            "observed_counts": observed,
        },
        "gap_closing": {
            **measurement,
            "numerators": numerators,
            "denominators": denominators,
            "percentages": percentages,
        },
    }
    print(json.dumps(record, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Calibrate the growth-rate trust status against simulated truth.

For each condition (one knob of the ``realistic_tirf`` preset changed, as in
the a4-bias sweep) and each seed, simulate a movie, run :func:`mtrack.track`
(which settles its linking distance and measures the rate's sensitivity in the
same call), and record the growth-rate status, the printed median, the
movie's own true growth-episode median, the error, the median step in pixels
per frame and the stated expected error. The summary gives, per status and per
step range, the count and the 95th percentile of |error|, and the share of
printed runs inside their stated error.

The figures in ``mtrack.trust.GROWTH_EXPECTED_ERROR_PERCENT`` were chosen on
seeds 1000-1019 (the a4-bias sweep); run this on other seeds to check them::

    OMP_NUM_THREADS=2 python scripts/trust_calibration.py --seed0 3000 --seeds 10 --out runs.jsonl
    python scripts/trust_calibration.py --summarise runs.jsonl

Each run takes 10-30 s on one core.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import replace
from typing import Any

#: name: preset overrides. The neuron conditions mimic the demo neuron movies
#: (0.147 µm/px, 1 s frames).
CONDITIONS: dict[str, dict[str, Any]] = {
    "base_v15_snr6_mt20_dt2": {},
    "speed_v25": {"growth_rate_um_min": 25.0, "growth_rate_sd_um_min": 6.7},
    "speed_v8": {"growth_rate_um_min": 8.0, "growth_rate_sd_um_min": 2.1},
    "snr3": {"snr": 3.0},
    "dense_mt60": {"n_microtubules": 60},
    "dt4": {"frame_interval_s": 4.0},
    "neuron_v21": {"pixel_size_um": 0.147, "frame_interval_s": 1.0, "n_microtubules": 40,
                   "growth_rate_um_min": 21.0, "growth_rate_sd_um_min": 5.0},
    "neuron_v18": {"pixel_size_um": 0.147, "frame_interval_s": 1.0, "n_microtubules": 40,
                   "growth_rate_um_min": 18.0, "growth_rate_sd_um_min": 5.0},
    # Measured from the demo movies. Neurons: 0.147 µm/px, 1 s, about
    # 2.3 px per frame, 80-310 detections per frame in a 512 px field, so about
    # 110 comets in this 256 px field. HeLa planes 15-32: 0.1 µm/px, 1 s, 40
    # frames of 273 x 247 px, 60-100 detections per frame at about 3.3 px per frame.
    "neuron_dense": {"pixel_size_um": 0.147, "frame_interval_s": 1.0, "n_microtubules": 160,
                     "growth_rate_um_min": 20.0, "growth_rate_sd_um_min": 5.0},
    # Taxol neurons run at 15-17 µm/min, 1.8-1.9 px per frame.
    "neuron_v15": {"pixel_size_um": 0.147, "frame_interval_s": 1.0, "n_microtubules": 60,
                   "growth_rate_um_min": 15.0, "growth_rate_sd_um_min": 4.0},
    "hela_like": {"pixel_size_um": 0.1, "frame_interval_s": 1.0, "n_microtubules": 140,
                  "n_frames": 40, "height_px": 273, "width_px": 247, "snr": 5.0,
                  "growth_rate_um_min": 20.0, "growth_rate_sd_um_min": 5.0},
}

#: Conditions built to fail: a frame interval that lets a comet move about 23
#: px between frames, and a field too dense to keep identities. Withholding
#: is checked on these.
ADVERSE_CONDITIONS: dict[str, dict[str, Any]] = {
    "dt10": {"frame_interval_s": 10.0},
    "dense_mt150": {"n_microtubules": 150},
}
CONDITIONS.update(ADVERSE_CONDITIONS)

#: Denser HeLa-like planes, to see whether the crowding the real planes show
#: (gate-radius competitor fraction 0.30-0.45) costs accuracy. Not part of the
#: error table.
_HELA = CONDITIONS["hela_like"]
PROBE_CONDITIONS: dict[str, dict[str, Any]] = {
    "hela_mt200": {**_HELA, "n_microtubules": 200},
    "hela_mt260": {**_HELA, "n_microtubules": 260},
    "hela_mt340": {**_HELA, "n_microtubules": 340},
    # Wobblier and dimmer comets, to push the linker's prediction miss toward
    # the real planes' 5-6 px.
    "hela_curved": {**_HELA, "curvature_rad_per_um": 0.4},
    "hela_curved_snr3": {**_HELA, "curvature_rad_per_um": 0.4, "snr": 3.0},
    "hela_curved_snr3_mt260": {**_HELA, "curvature_rad_per_um": 0.4, "snr": 3.0,
                               "n_microtubules": 260},
}
CONDITIONS.update(PROBE_CONDITIONS)

STEP_BINS = ((0.0, 3.0), (3.0, 6.0), (6.0, math.inf))


def one(condition: str, seed: int) -> dict[str, Any]:
    """Simulate, track and score one movie."""
    import numpy as np

    from mtrack import synth
    from mtrack.cli import track
    from mtrack.trust import expected_error_percent, median_step_px, trust_for_result

    params = replace(synth.preset_params("realistic_tirf"), seed=seed, **CONDITIONS[condition])
    movie, truth = synth.simulate(params)[:2]
    started = time.perf_counter()
    result = track(movie)
    elapsed = time.perf_counter() - started
    growth = trust_for_result(result)["growth_rate"]
    summary = result.summary or {}
    value = summary.get("growth_rate_um_min") or {}
    median = value.get("median")
    episodes = np.asarray(
        (truth.params.get("truth_dynamics") or {}).get("growth_rates_um_min", []), float
    )
    true_median = float(np.median(episodes)) if episodes.size else None
    visible = None
    if not truth.segments.empty and "start_frame" in truth.segments.columns:
        g = truth.segments[truth.segments["kind"] == "growth"]
        span = (g["end_frame"] - g["start_frame"] + 1).to_numpy()
        v = g["speed_um_min"].to_numpy(dtype=float)[span >= 5]
        visible = float(np.median(v)) if v.size else None
    error = (
        (median - true_median) / true_median * 100.0
        if median is not None and true_median
        else None
    )
    search = result.qc.get("linking_search") or {}
    return {
        "condition": condition,
        "seed": seed,
        "status": growth.get("status"),
        "blocking": [r.get("code") for r in growth.get("blocking") or []],
        "caveats": [r.get("code") for r in growth.get("caveats") or []],
        "line": growth.get("line"),
        "median_um_min": median,
        "true_episode_median_um_min": true_median,
        "true_visible_median_um_min": visible,
        "detections_per_frame": round(len(result.detections) / max(1, movie.n_frames), 1),
        "error_percent": error,
        "median_step_px": median_step_px(result.qc, summary),
        "expected_error_percent": expected_error_percent(result.qc, summary),
        "linking_tried_px": search.get("tried_px"),
        "linking_outcome": search.get("outcome"),
        "sensitivity": result.qc.get("growth_sensitivity"),
        "crowding_fraction": result.qc.get(
            "fraction_detections_with_competitor_inside_crowding_radius"
        ),
        "crowding_fraction_gate": result.qc.get(
            "fraction_detections_with_same_frame_neighbour_inside_gate"
        ),
        "crowding_radius_source": result.qc.get("crowding_radius_source"),
        "crowding_radius_px": result.qc.get("crowding_radius_px"),
        "prediction_residual_p95_px": result.qc.get("prediction_residual_p95_px"),
        "linking_distance_px": (result.params.get("link") or {}).get("max_distance_px"),
        "elapsed_s": round(elapsed, 2),
    }


def _p95(values: list[float]) -> float:
    ordered = sorted(abs(value) for value in values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def summarise(rows: list[dict[str, Any]]) -> str:
    """Per status and step range: n, p95 |error|, and coverage of the stated error."""
    lines = ["status               step px/frame   n   p95|err|%  max|err|%  inside stated error"]
    for status in ("usable", "usable_with_caveats", "withheld", "not_measured"):
        chosen = [row for row in rows if row["status"] == status]
        for low, high in STEP_BINS + ((0.0, math.inf),):
            subset = [
                row for row in chosen
                if row["error_percent"] is not None and row["median_step_px"] is not None
                and low < row["median_step_px"] <= high
            ]
            if not subset:
                continue
            errors = [row["error_percent"] for row in subset]
            stated = [row for row in subset if row["expected_error_percent"] is not None]
            inside = sum(abs(row["error_percent"]) <= row["expected_error_percent"] for row in stated)
            label = "all" if (low, high) == (0.0, math.inf) else f"{low:g}-{high:g}"
            lines.append(
                f"{status:<20} {label:<15} {len(subset):>3}   {_p95(errors):>7.1f}   "
                f"{max(abs(e) for e in errors):>7.1f}    {inside}/{len(stated)}"
            )
        missing = [row for row in chosen if row["error_percent"] is None]
        if missing:
            lines.append(f"{status:<20} {'no value':<15} {len(missing):>3}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed0", type=int, default=3000)
    parser.add_argument("--seeds", type=int, default=10)
    parser.add_argument("--conditions", nargs="*", default=list(CONDITIONS))
    parser.add_argument("--out", default="trust_calibration.jsonl")
    parser.add_argument("--summarise", metavar="JSONL")
    args = parser.parse_args(argv)
    if args.summarise:
        with open(args.summarise, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        print(summarise(rows))
        return 0
    with open(args.out, "a", encoding="utf-8") as handle:
        for condition in args.conditions:
            for seed in range(args.seed0, args.seed0 + args.seeds):
                row = one(condition, seed)
                handle.write(json.dumps(row) + "\n")
                handle.flush()
                print(condition, seed, row["status"], row["error_percent"], file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

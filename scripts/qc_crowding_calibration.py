#!/usr/bin/env python
"""Calibrate same-frame crowding QC against synthetic ground-truth linking.

The preset panel uses the product ``mtrack.cli.track`` workflow.  The gate
sweep reuses one detected ``realistic_tirf`` movie and changes only the linker
gate, so detector quality cannot explain the relationship.  The density sweep
holds the detector and linker settings from that canonical run fixed while
changing only ``n_microtubules``.

Examples
--------
    PYTHONPATH=python/src .venv/bin/python scripts/qc_crowding_calibration.py
    PYTHONPATH=python/src .venv/bin/python scripts/qc_crowding_calibration.py \
        --sections presets gate bootstrap --out /tmp/qc-crowding
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from mtrack import cli, link, qc, synth, validate
from mtrack.types import Result

PRESETS = ("easy", "realistic_tirf", "bleaching", "drifting", "crowded", "low_snr")
GATES_PX = (4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 11.625784363224533,
            12.0, 13.0, 14.0, 16.0, 20.0)
DENSITIES = (5, 10, 15, 20, 30, 45, 60, 75, 90, 120)
BOUNDARY = float(qc.DEFAULT_THRESHOLDS["max_in_gate_competitor_fraction"])


def _row(label: str, result: Result, truth: Any) -> dict[str, Any]:
    metrics = validate.score(result, truth)
    block = result.qc or qc.assess(result, append_flags=False)
    tracking = metrics["tracking"]
    fraction = block[
        "fraction_detections_with_same_frame_neighbour_inside_gate"
    ]
    return {
        "label": label,
        "n_detections": int(len(result.detections)),
        "linking_distance_px": float(block["linking_distance_px"]),
        "competitor_fraction": float(fraction),
        "crowding_warn": bool(fraction >= BOUNDARY),
        "precision": float(metrics["precision"]),
        "recall": float(metrics["recall"]),
        "mota": float(tracking["mota"]),
        "idf1": float(tracking["idf1"]),
        "identity_switches": int(tracking["id_switches"]),
        "track_purity": float(tracking["track_purity"]),
        "target_effectiveness": float(tracking["target_effectiveness"]),
        "fragments_per_gt_track": float(tracking["fragments_per_gt_track"]),
        "fragmentations": int(tracking["fragmentations"]),
    }


def preset_panel() -> pd.DataFrame:
    rows = []
    for name in PRESETS:
        movie, truth = synth.simulate_preset(name)
        result = cli.track(movie, run_dynamics=False, run_qc=True)
        rows.append({"preset": name, **_row(name, result, truth)})
    return pd.DataFrame(rows)


def _relink(
    detections: pd.DataFrame,
    movie: Any,
    truth: Any,
    gate_px: float,
) -> Result:
    raw, link_params = link.link(
        detections,
        calib=movie.calib,
        max_distance_px=float(gate_px),
        return_params=True,
    )
    points = link.filter_tracks(
        raw, min_length_frames=5, min_displacement_px=0.0
    )
    link_params.update(
        min_track_length_frames=5,
        min_displacement_px=0.0,
        n_tracks_before_filter=(
            int(raw["track_id"].nunique()) if not raw.empty else 0
        ),
    )
    result = Result(
        source=movie.meta,
        calib=movie.calib,
        params={"link": link_params},
        detections=detections,
        points=points,
    )
    result.qc = qc.assess(result, append_flags=False)
    return result


def canonical_detection() -> tuple[Any, Any, Result]:
    movie, truth = synth.simulate_preset("realistic_tirf")
    result = cli.track(movie, run_dynamics=False, run_qc=True)
    return movie, truth, result


def gate_sweep() -> tuple[pd.DataFrame, Result]:
    movie, truth, canonical = canonical_detection()
    rows = []
    for gate_px in GATES_PX:
        result = _relink(canonical.detections, movie, truth, gate_px)
        rows.append(
            {"gate_px": gate_px, **_row(f"gate_{gate_px:g}", result, truth)}
        )
    return pd.DataFrame(rows), canonical


def density_sweep(canonical: Result) -> pd.DataFrame:
    detect_params = canonical.params["detect"]
    gate_px = float(canonical.qc["linking_distance_px"])
    fixed = {
        "auto_params": False,
        "sigma_px": float(detect_params["sigma_px"]),
        "threshold_snr": float(detect_params["threshold_snr"]),
        "min_separation_px": float(detect_params["min_separation_px"]),
        "edge_margin_px": float(detect_params["edge_margin_px"]),
        "max_distance_px": gate_px,
        "run_dynamics": False,
        "run_qc": True,
    }
    rows = []
    for density in DENSITIES:
        movie, truth = synth.simulate_preset(
            "realistic_tirf", n_microtubules=density, seed=2
        )
        result = cli.track(movie, **fixed)
        rows.append(
            {
                "n_microtubules": density,
                **_row(f"density_{density}", result, truth),
            }
        )
    return pd.DataFrame(rows)


def frame_resampling(canonical: Result, draws: int = 10_000) -> pd.DataFrame:
    rows = canonical.qc["within_frame_nn_spacing_by_frame"]
    n = np.asarray([row["n_detections"] for row in rows], dtype=np.int64)
    fractions = np.asarray(
        [
            row["fraction_detections_with_in_gate_competitor"]
            for row in rows
        ],
        dtype=float,
    )
    crowded = np.rint(n * fractions).astype(np.int64)
    rng = np.random.default_rng(20260726)
    indices = rng.integers(0, len(rows), size=(draws, len(rows)))
    bootstrap = crowded[indices].sum(axis=1) / n[indices].sum(axis=1)
    out = [
        {
            "kind": "frame_bootstrap",
            "n": draws,
            "below_boundary": int(np.sum(bootstrap < BOUNDARY)),
            "fraction_below_boundary": float(np.mean(bootstrap < BOUNDARY)),
            "q025": float(np.quantile(bootstrap, 0.025)),
            "median": float(np.median(bootstrap)),
            "q975": float(np.quantile(bootstrap, 0.975)),
        }
    ]
    for width in (30, 60):
        windows = np.asarray(
            [
                crowded[start:start + width].sum()
                / n[start:start + width].sum()
                for start in range(len(rows) - width + 1)
            ]
        )
        out.append(
            {
                "kind": f"contiguous_{width}_frame_windows",
                "n": int(len(windows)),
                "below_boundary": int(np.sum(windows < BOUNDARY)),
                "fraction_below_boundary": float(np.mean(windows < BOUNDARY)),
                "q025": float(np.quantile(windows, 0.025)),
                "median": float(np.median(windows)),
                "q975": float(np.quantile(windows, 0.975)),
            }
        )
    return pd.DataFrame(out)


def relationship(df: pd.DataFrame, subset: str) -> pd.DataFrame:
    rows = []
    for metric in (
        "idf1",
        "track_purity",
        "target_effectiveness",
        "identity_switches",
    ):
        rho, pvalue = spearmanr(df["competitor_fraction"], df[metric])
        rows.append(
            {
                "subset": subset,
                "metric": metric,
                "spearman_rho": float(rho),
                "two_sided_pvalue": float(pvalue),
                "n": int(len(df)),
            }
        )
    return pd.DataFrame(rows)


def _emit(name: str, frame: pd.DataFrame, out: Path | None) -> None:
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        frame.to_csv(out / f"{name}.csv", index=False)
    print(json.dumps({"table": name, "rows": frame.to_dict(orient="records")}))


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sections",
        nargs="+",
        choices=("presets", "gate", "density", "bootstrap"),
        default=("presets", "gate", "density", "bootstrap"),
    )
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    canonical = None
    if "presets" in args.sections:
        presets = preset_panel()
        _emit("presets", presets, args.out)
        _emit("presets_relationship", relationship(presets, "six_presets"), args.out)
    if any(name in args.sections for name in ("gate", "density", "bootstrap")):
        gate, canonical = gate_sweep()
        if "gate" in args.sections:
            _emit("gate_sweep", gate, args.out)
            lax = gate[gate["gate_px"] >= 9.0]
            _emit("gate_relationship_lax", relationship(lax, "gate_px>=9"), args.out)
    if "density" in args.sections:
        density = density_sweep(canonical)
        _emit("density_sweep", density, args.out)
        _emit("density_relationship", relationship(density, "fixed_density"), args.out)
    if "bootstrap" in args.sections:
        _emit("frame_resampling", frame_resampling(canonical), args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

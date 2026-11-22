#!/usr/bin/env python3
"""Validate the automatic detection threshold (docs/SCIENCE.md §5.5).

Three parts, each printing one table and, with ``--out``, writing JSON lines.

``synth``: simulated movies with known comets across comet brightness (SNR),
density (microtubules per field) and two structured backgrounds (static
puncta, background texture). For each movie: the automatic threshold and its
source, detection precision and recall of ``mtrack.track``'s detections
against the true comet positions (3 px gate, per frame), and the growth-rate
error against the movie's own true growth episodes.

``real``: movies on disk (``name=path``, ``name=path@z`` for one z plane,
``name=path%TYX`` to name the axes): the threshold,
its source, detections per frame, the growth rate, its status and segment
count.

``background``: single-frame detections per frame in the empty background
of real movies, where every detection is noise, at a few thresholds beside
the floor.

Run the same command with ``PYTHONPATH`` at an older checkout to get that
version's numbers beside these; the script only reads fields every version
writes.

    python scripts/threshold_rule_validation.py synth --out synth.jsonl
    python scripts/threshold_rule_validation.py real --out real.jsonl \\
        z32=data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif@32
    python scripts/threshold_rule_validation.py background \\
        cell4=data/demo/neurons/DMSO_220412_cell0004_after.ome.tif
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import numpy as np

SYNTH_CONDITIONS: list[dict[str, Any]] = (
    [dict(snr=s, n_microtubules=n) for s in (2.5, 4.0, 6.0, 10.0) for n in (10, 40)]
    + [
        dict(snr=6.0, n_microtubules=40, n_static_puncta=300),
        dict(snr=6.0, n_microtubules=40, background_texture=0.5),
    ]
)


def _detection_scores(detections, gt_points, gate_px: float = 3.0) -> tuple[float, float]:
    """Precision and recall of a one-to-one assignment within ``gate_px``, per frame."""
    from scipy.optimize import linear_sum_assignment
    from scipy.spatial.distance import cdist

    tp = 0
    for frame, g in gt_points.groupby("frame"):
        d = detections[detections["frame"] == frame]
        if len(d) == 0:
            continue
        cost = cdist(d[["y_px", "x_px"]].to_numpy(), g[["y_px", "x_px"]].to_numpy())
        big = gate_px * 1e3
        rows, cols = linear_sum_assignment(np.where(cost <= gate_px, cost, big))
        tp += int((cost[rows, cols] <= gate_px).sum())
    n_det, n_gt = len(detections), len(gt_points)
    precision = tp / n_det if n_det else float("nan")
    recall = tp / n_gt if n_gt else float("nan")
    return precision, recall


def run_synth(args: argparse.Namespace) -> list[dict[str, Any]]:
    from mtrack.cli import track
    from mtrack.synth import preset_params, simulate
    from mtrack.validate import score

    rows = []
    for cond in SYNTH_CONDITIONS:
        for seed in args.seeds:
            movie, gt = simulate(
                preset_params("realistic_tirf"), n_frames=args.frames, seed=seed, **cond
            )
            res = track(movie, compute_hash=False)
            sug = res.params.get("detect_suggestion") or {}
            precision, recall = _detection_scores(res.detections, gt.points)
            bio = score(res, gt).get("biology", {})
            rows.append({
                "condition": cond, "seed": seed,
                "threshold": sug.get("threshold_snr"), "source": sug.get("threshold_source"),
                "floor": sug.get("threshold_floor"),
                "precision": round(precision, 3), "recall": round(recall, 3),
                "growth_median_rel_err": bio.get("growth_rate_median_rel_err"),
                "growth_n": (bio.get("growth_rate_est") or {}).get("n"),
            })
            r = rows[-1]
            extra = {k: v for k, v in cond.items() if k not in ("snr", "n_microtubules")}
            err = r["growth_median_rel_err"]
            print(
                f"snr {cond['snr']:>4} mt {cond['n_microtubules']:>3} {str(extra or ''):<26} "
                f"seed {seed}  thr {r['threshold']:>5} {str(r['source']):<22} "
                f"P {r['precision']:.3f} R {r['recall']:.3f}  growth err "
                + ("  n/a" if err is None or not np.isfinite(err) else f"{100 * err:+5.1f}%")
                + f" (n {r['growth_n']})",
                flush=True,
            )
    return rows


def run_real(args: argparse.Namespace) -> list[dict[str, Any]]:
    from mtrack.cli import track

    rows = []
    for spec in args.movies:
        name, path = spec.split("=", 1)
        axes = None
        if "%" in path:
            path, axes = path.rsplit("%", 1)
        z: Any = "max"
        if "@" in path:
            path, zs = path.rsplit("@", 1)
            z = int(zs)
        res = track(path, z=z, axes=axes, compute_hash=False)
        sug = res.params.get("detect_suggestion") or {}
        g = res.summary.get("growth_rate_um_min") or {}
        trust = (res.qc or {}).get("trust", {}).get("growth_rate", {})
        rows.append({
            "name": name, "threshold": sug.get("threshold_snr"),
            "source": sug.get("threshold_source"), "floor": sug.get("threshold_floor"),
            "detections_per_frame": sug.get("detections_per_frame_at_threshold"),
            "n_detections": res.summary.get("n_detections"),
            "growth_median": g.get("median"), "growth_segments": g.get("n"),
            "status": trust.get("status"),
        })
        r = rows[-1]
        med = r["growth_median"]
        print(
            f"{name:<24} thr {r['threshold']:>5} {str(r['source']):<22} "
            f"det/frame {r['detections_per_frame']}  "
            f"growth {'n/a' if med is None else f'{med:.2f}'} (n {r['growth_segments']}) {r['status']}",
            flush=True,
        )
    return rows


def run_background(args: argparse.Namespace) -> list[dict[str, Any]]:
    """Single-frame noise detections in the empty background of real movies.

    Outside the cell every detection is noise, so the count there tests what the
    floor claims. Background: pixels more than ``--margin`` px from where a
    3 px Gaussian of the sampled frames' maximum projection exceeds its 80th
    percentile, and 8 px inside the frame edge. Frames are preprocessed as
    ``mtrack.track`` does; peaks are the detector's local maxima above T times
    the frame's response MAD, at the movie's suggested spot size.
    """
    import math

    from scipy import ndimage as ndi

    from mtrack import detect as D
    from mtrack.io import load_movie
    from mtrack.preprocess import preprocess

    rows = []
    for spec in args.movies:
        name, path = spec.split("=", 1)
        movie, _record = preprocess(load_movie(path))
        sug = D.suggest_params(movie)
        sigma, min_sep = sug["sigma_px"], sug["min_separation_px"]
        frames = movie.frames.astype(np.float64)
        idx = np.unique(np.linspace(0, frames.shape[0] - 1, 10).astype(int))
        top = ndi.gaussian_filter(frames[idx].max(axis=0), 3)
        cell = top > np.percentile(top, 80)
        bg = ndi.distance_transform_edt(~cell) > args.margin
        bg[:8, :] = bg[-8:, :] = bg[:, :8] = bg[:, -8:] = False
        size = max(3, int(2 * math.ceil(max(min_sep, 1.0)) + 1))
        counts = np.zeros(len(args.thresholds))
        for i in idx:
            r = D.dog_response(frames[i], sigma).astype(np.float64)
            s = D.estimate_noise(r)
            v = r[(r == ndi.maximum_filter(r, size=size, mode="nearest")) & bg]
            counts += [(v > t * s).sum() for t in args.thresholds]
        per_frame = (counts / idx.size).round(2).tolist()
        rows.append({"name": name, "floor": sug["threshold_floor"],
                     "background_fraction": round(float(bg.mean()), 3),
                     "thresholds": list(args.thresholds),
                     "background_detections_per_frame": per_frame})
        print(f"{name:<24} floor {sug['threshold_floor']}  background {bg.mean():.2f} of field  "
              + "  ".join(f"T{t:g}: {c}" for t, c in zip(args.thresholds, per_frame)), flush=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="part", required=True)
    s = sub.add_parser("synth")
    s.add_argument("--seeds", type=int, nargs="+", default=[1, 2])
    s.add_argument("--frames", type=int, default=60)
    s.add_argument("--out")
    r = sub.add_parser("real")
    r.add_argument("movies", nargs="+")
    r.add_argument("--out")
    b = sub.add_parser("background")
    b.add_argument("movies", nargs="+")
    b.add_argument("--thresholds", type=float, nargs="+", default=[4.0, 4.5, 5.0, 5.5])
    b.add_argument("--margin", type=float, default=12.0)
    b.add_argument("--out")
    args = p.parse_args(argv)
    runner = {"synth": run_synth, "real": run_real, "background": run_background}
    rows = runner[args.part](args)
    if args.out:
        with open(args.out, "w") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

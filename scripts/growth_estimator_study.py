"""Compare four growth-rate estimators on two simulators, for true and tracked tracks.

For each simulated movie (mtrack's ``synth`` and the independent ``sim2``,
held-out seeds), the same track table goes through four estimators:

(a) old:  median over every growth segment the changepoint fit returns
          (each at least ``min_segment_frames`` = 3 frames).
(b) eA:   median over growth segments with at least the linker's track minimum
          of real detections (5).
(c) step: per track of at least 5 real detections, the median of its
          frame-to-frame speeds over consecutive real detections; the movie
          value is the median over tracks.
(d) net:  per track of at least 5 real detections, start-to-end distance over
          elapsed time; the movie value is the median over tracks.
(e) segstep: per growth segment of at least 5 real detections (as in (b)), the
          median of its frame-to-frame speeds; the movie value is the median
          over segments.

Two inputs per movie: the simulator's true tracks, and mtrack's own tracks
(``mtrack.track`` at defaults). Truth is the median true episode speed of
episodes spanning at least 5 frames with at least 3 consecutive steps (what a
tracker that keeps 5-frame tracks could measure). Bias = (estimate - truth) /
truth in percent.

    python scripts/growth_estimator_study.py --seeds 9001 9002 9003 9004 --out study.jsonl
    python scripts/growth_estimator_study.py --summarise study.jsonl

``sim2.py`` (the independent simulator, numpy and scipy only) sits beside this
script. Each movie takes 10-30 s on one core.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

MIN_OBS = 5

#: condition: (synth overrides of realistic_tirf, sim2 overrides). Nominal step
#: at 15 µm/min, 0.107 µm/px, 2 s is 4.7 px/frame.
CONDITIONS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "v2": ({"growth_rate_um_min": 2.0, "growth_rate_sd_um_min": 0.5}, {"v_mean": 2.0, "v_sd": 0.5}),
    "v4": ({"growth_rate_um_min": 4.0, "growth_rate_sd_um_min": 1.0}, {"v_mean": 4.0, "v_sd": 1.0}),
    "dt1": ({"frame_interval_s": 1.0}, {"dt_s": 1.0}),
    "v8": ({"growth_rate_um_min": 8.0, "growth_rate_sd_um_min": 2.2}, {"v_mean": 8.0, "v_sd": 2.2}),
    "base": ({}, {}),
    "snr4": ({"snr": 4.0}, {"snr": 4.0}),
    "mt60": ({"n_microtubules": 60}, {"n_mt": 60}),
    "v25": ({"growth_rate_um_min": 25.0, "growth_rate_sd_um_min": 6.7}, {"v_mean": 25.0, "v_sd": 6.7}),
    "dt4": ({"frame_interval_s": 4.0}, {"dt_s": 4.0}),
    "v35": ({"growth_rate_um_min": 35.0, "growth_rate_sd_um_min": 9.4}, {"v_mean": 35.0, "v_sd": 9.4}),
}

ESTIMATORS = ("old", "eA", "step", "net", "segstep")


def make_movie(sim: str, cond: str, seed: int):
    """Frames, true points (track_id, frame, y_px, x_px, speed_um_min), px, dt."""
    over_mt, over_s2 = CONDITIONS[cond]
    if sim == "synth":
        from mtrack import synth

        p = replace(synth.preset_params("realistic_tirf"), seed=seed, **over_mt)
        movie, gt = synth.simulate(p)
        g = gt.points[["track_id", "frame", "y_px", "x_px", "speed_um_min"]].copy()
        return movie.frames, g, p.pixel_size_um, p.frame_interval_s
    import sim2

    kw = dict(over_s2)
    frames, g = sim2.simulate2(seed=seed, n_frames=120, **kw)
    return frames, g, kw.get("px_um", 0.107), kw.get("dt_s", 2.0)


def true_value(gt: pd.DataFrame) -> tuple[float, int]:
    out = []
    for _, g in gt.groupby("track_id"):
        f = np.sort(g["frame"].to_numpy())
        if f.max() - f.min() + 1 < MIN_OBS or (np.diff(f) == 1).sum() < 3:
            continue
        out.append(float(g["speed_um_min"].mean()))
    return (float(np.median(out)) if out else math.nan), len(out)


def _real(points: pd.DataFrame) -> pd.DataFrame:
    if "gap" in points:
        return points[~points["gap"].astype(bool)]
    return points


def per_track_step(points: pd.DataFrame, px_um: float, dt_s: float) -> np.ndarray:
    out = []
    for _, g in _real(points).groupby("track_id"):
        g = g.sort_values("frame")
        if len(g) < MIN_OBS:
            continue
        f = g["frame"].to_numpy()
        ok = np.diff(f) == 1
        if not ok.any():
            continue
        st = np.hypot(np.diff(g["y_px"].to_numpy()), np.diff(g["x_px"].to_numpy()))[ok]
        out.append(float(np.median(st)) * px_um * 60.0 / dt_s)
    return np.asarray(out)


def per_track_net(points: pd.DataFrame, px_um: float, dt_s: float) -> np.ndarray:
    out = []
    for _, g in _real(points).groupby("track_id"):
        g = g.sort_values("frame")
        if len(g) < MIN_OBS:
            continue
        f = g["frame"].to_numpy()
        d = math.hypot(g["y_px"].iat[-1] - g["y_px"].iat[0], g["x_px"].iat[-1] - g["x_px"].iat[0])
        out.append(d * px_um * 60.0 / ((f[-1] - f[0]) * dt_s))
    return np.asarray(out)


def segment_estimators(points: pd.DataFrame, result: Any, calib: Any, orient: str) -> dict[str, float]:
    """(a) and (b) through mtrack's own segmentation with the run's settings."""
    from mtrack.dynamics import segment_observations, segment_tracks
    from mtrack.link import filter_tracks

    D = result.params["dynamics"]
    pts = points.copy()
    if "gap" not in pts:
        pts["gap"] = False
    pts["gap"] = pts["gap"].astype(bool)
    pts["track_id"] = pts["track_id"].astype(int)
    pts["frame"] = pts["frame"].astype(int)
    pts = pts.sort_values(["track_id", "frame"]).drop_duplicates(["track_id", "frame"]).reset_index(drop=True)
    if "det_id" not in pts:
        pts["det_id"] = np.where(pts["gap"], -1, np.arange(len(pts)))
    filt = filter_tracks(pts, min_length_frames=MIN_OBS)
    seg = segment_tracks(
        filt, calib, comet_mode=True, coordinate_source="centroid", projection="pca",
        orient=orient, pause_speed_um_min=D["pause_speed_um_min"], n_sigma_pause=D["n_sigma_pause"],
        min_displacement_um=D["min_displacement_um"], min_segment_frames=D["min_segment_frames"],
        max_internal_gap_frames=D["max_internal_gap_frames"], penalty_scale=D["penalty_scale"],
    )
    g = seg[seg["kind"] == "growth"]
    v = g["speed_um_min"].to_numpy(float)
    keep = segment_observations(g, filt) >= MIN_OBS
    fin = np.isfinite(v)
    px_um, dt_s = float(calib.pixel_size_um), float(calib.frame_interval_s)
    real = filt[~filt["gap"]]
    by_track = {int(t): d.sort_values("frame") for t, d in real.groupby("track_id")}
    seg_step = []
    for row, ok in zip(g.itertuples(index=False), keep):
        if not ok:
            continue
        d = by_track.get(int(row.track_id))
        if d is None:
            continue
        d = d[(d["frame"] >= row.start_frame) & (d["frame"] <= row.end_frame)]
        f = d["frame"].to_numpy()
        cons = np.diff(f) == 1
        if not cons.any():
            continue
        st = np.hypot(np.diff(d["y_px"].to_numpy()), np.diff(d["x_px"].to_numpy()))[cons]
        seg_step.append(float(np.median(st)) * px_um * 60.0 / dt_s)
    return {
        "old": float(np.median(v[fin])) if fin.any() else math.nan,
        "eA": float(np.median(v[fin & keep])) if (fin & keep).any() else math.nan,
        "segstep": float(np.median(seg_step)) if seg_step else math.nan,
    }


def one(sim: str, cond: str, seed: int, orient: str = "first_phase") -> dict[str, Any]:
    from mtrack.cli import track
    from mtrack.trust import trust_for_result
    from mtrack.types import Calibration, Movie

    frames, gt, px_um, dt_s = make_movie(sim, cond, seed)
    calib = Calibration(pixel_size_um=px_um, frame_interval_s=dt_s, source="metadata")
    result = track(Movie(frames=np.asarray(frames, np.float32), calib=calib), compute_hash=False)
    truth, n_true = true_value(gt)
    row: dict[str, Any] = {
        "sim": sim, "cond": cond, "seed": seed, "orient": orient,
        "truth": truth, "n_true": n_true,
        "step_px": truth * dt_s / 60.0 / px_um,
        "shipped": (result.summary.get("growth_rate_um_min") or {}).get("median"),
        "status": trust_for_result(result)["growth_rate"].get("status"),
    }
    gt_pts = gt.assign(gap=False)
    for label, pts in (("true", gt_pts), ("mtrack", result.points)):
        vals = segment_estimators(pts, result, calib, orient)
        st = per_track_step(pts, px_um, dt_s)
        nt = per_track_net(pts, px_um, dt_s)
        vals["step"] = float(np.median(st)) if st.size else math.nan
        vals["net"] = float(np.median(nt)) if nt.size else math.nan
        for k in ESTIMATORS:
            row[f"{label}_{k}"] = vals[k]
            row[f"{label}_{k}_bias"] = (vals[k] - truth) / truth * 100.0
    return row


def summarise(rows: list[dict[str, Any]]) -> str:
    df = pd.DataFrame(rows)
    lines = []
    for sim in ("synth", "sim2"):
        d = df[df["sim"] == sim]
        if d.empty:
            continue
        lines.append(f"== {sim}: mean bias % over seeds (n seeds), true tracks | mtrack tracks")
        lines.append(f"{'cond':<6} {'step':>5}  " + " ".join(f"{'T-' + k:>7}" for k in ESTIMATORS)
                     + "  " + " ".join(f"{'M-' + k:>7}" for k in ESTIMATORS))
        for cond, g in sorted(d.groupby("cond"), key=lambda kv: kv[1]["step_px"].mean()):
            t = " ".join(f"{g[f'true_{k}_bias'].mean():>7.1f}" for k in ESTIMATORS)
            m = " ".join(f"{g[f'mtrack_{k}_bias'].mean():>7.1f}" for k in ESTIMATORS)
            lines.append(f"{cond:<6} {g['step_px'].mean():>5.1f}  {t}  {m}   n={len(g)}")
        t = " ".join(f"{d[f'true_{k}_bias'].mean():>7.1f}" for k in ESTIMATORS)
        m = " ".join(f"{d[f'mtrack_{k}_bias'].mean():>7.1f}" for k in ESTIMATORS)
        lines.append(f"{'mean':<6} {'':>5}  {t}  {m}")
        t = " ".join(f"{d.groupby('cond')[f'true_{k}_bias'].mean().abs().mean():>7.1f}" for k in ESTIMATORS)
        m = " ".join(f"{d.groupby('cond')[f'mtrack_{k}_bias'].mean().abs().mean():>7.1f}" for k in ESTIMATORS)
        lines.append(f"{'|mean|':<6} {'':>5}  {t}  {m}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seeds", type=int, nargs="*", default=[9001, 9002, 9003, 9004])
    ap.add_argument("--sims", nargs="*", default=["synth", "sim2"])
    ap.add_argument("--conditions", nargs="*", default=list(CONDITIONS))
    ap.add_argument("--orient", default="first_phase")
    ap.add_argument("--out", default="growth_estimator_study.jsonl")
    ap.add_argument("--summarise", metavar="JSONL")
    a = ap.parse_args(argv)
    if a.summarise:
        rows = [json.loads(x) for x in open(a.summarise, encoding="utf-8") if x.strip()]
        print(summarise(rows))
        return 0
    with open(a.out, "a", encoding="utf-8") as fh:
        for sim in a.sims:
            for cond in a.conditions:
                for seed in a.seeds:
                    row = one(sim, cond, seed, a.orient)
                    fh.write(json.dumps(row) + "\n")
                    fh.flush()
                    print(sim, cond, seed, round(row["mtrack_eA_bias"], 1), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

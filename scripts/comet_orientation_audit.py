#!/usr/bin/env python3
"""Compare comet-mode orientation policies on the product path.

Receipt for docs/SCIENCE.md §2.3 ("Which way a comet track points"). For each
simulator preset and seed it runs ``mtrack.cli.track`` once with every
default, captures the arguments the CLI passes to
``dynamics.segment_tracks`` and ``dynamics.compute_summary``, and repeats both
with each orientation policy. Each result is scored with ``validate.score``
against the simulator truth. The shipped code has only ``first_phase``; the
other policies are applied here by wrapping the private
``dynamics._orientation_sign``, so this script measures them without adding
them to the package.

Policies:
  first_phase   the shipped default (first resolvable block sets the sign)
  net           sign of the net displacement along the axis
  longest_block sign of the resolvable block with the longest frame span
  dominant_time sign holding the larger total frame span of resolvable blocks

Writes one CSV row per preset, seed and policy to ``--out`` (required; the
script writes nothing else). About four minutes for the default 18 movies.

    PYTHONPATH=python/src python scripts/comet_orientation_audit.py \
        --out examples/comet_orientation_audit.csv
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import warnings

import numpy as np

warnings.filterwarnings("ignore")

import mtrack  # noqa: E402
from mtrack import dynamics as D  # noqa: E402
from mtrack import synth, validate  # noqa: E402
from mtrack.types import Calibration  # noqa: E402


ORIG_SIGN = D._orientation_sign
ORIG_SEG = D.segment_tracks
ORIG_SUM = D.compute_summary
POLICY = {"name": "first_phase"}


def _resolvable_blocks(frames, sig, bounds, *, dt_s, pause_speed_um_min,
                       min_displacement_um, min_segment_frames, noise_sigma_um,
                       n_sigma_pause, real_observations):
    x = frames.astype(float)
    real = (np.ones(sig.size, dtype=bool) if real_observations is None
            else np.asarray(real_observations, dtype=bool))
    starts = [0] + list(bounds[1:-1])
    ends = list(bounds[1:-1]) + [sig.size - 1]
    out = []
    for lo, hi in zip(starts, ends):
        if hi <= lo:
            continue
        observed = np.flatnonzero(real[lo:hi + 1]) + lo
        if observed.size < min_segment_frames:
            continue
        ox, oy = x[observed], sig[observed]
        slope, _, _, _ = D._fit(ox, oy, 0, observed.size - 1)
        speed = slope * (60.0 / dt_s)
        length = slope * (ox[-1] - ox[0])
        sxx = float(((ox - ox.mean()) ** 2).sum())
        se = (noise_sigma_um / math.sqrt(sxx)) * (60.0 / dt_s) if sxx > 1e-12 else float("inf")
        kind, _b, _t = D._classify(speed, length, pause_speed_um_min,
                                   min_displacement_um, False, se, n_sigma_pause)
        if kind != "pause":
            out.append((float(ox[-1] - ox[0]), speed))
    return out


def patched_sign(frames, sig, bounds, *, policy, **kw):
    name = POLICY["name"]
    if name == "first_phase" or policy != "first_phase":
        return ORIG_SIGN(frames, sig, bounds, policy=policy, **kw)
    if name == "net":
        return ORIG_SIGN(frames, sig, bounds, policy="net", **kw)
    blocks = _resolvable_blocks(frames, sig, bounds, **kw)
    if blocks:
        if name == "longest_block":
            span, speed = max(blocks, key=lambda b: b[0])
            return -1.0 if speed < 0 else 1.0
        if name == "dominant_time":
            pos = sum(s for s, v in blocks if v > 0)
            neg = sum(s for s, v in blocks if v < 0)
            if pos != neg:
                return 1.0 if pos > neg else -1.0
    return ORIG_SIGN(frames, sig, bounds, policy="net", **kw)


D._orientation_sign = patched_sign
CAPTURE: dict = {}


def cap_seg(points, calib, **kw):
    CAPTURE["seg"] = (points, calib, dict(kw))
    return ORIG_SEG(points, calib, **kw)


def cap_sum(points, stats, segments, calib, **kw):
    CAPTURE["sum"] = (points, stats, calib, dict(kw))
    return ORIG_SUM(points, stats, segments, calib, **kw)


D.segment_tracks = cap_seg
D.compute_summary = cap_sum

POLICIES = ("first_phase", "net", "longest_block", "dominant_time")
PRESETS = ("easy", "realistic_tirf", "bleaching", "drifting", "crowded", "low_snr")


def run_one(preset, seed, extra_sum_kw=None):
    overrides = {} if seed is None else {"seed": seed}
    movie, gt = synth.simulate_preset(preset, **overrides)
    POLICY["name"] = "first_phase"
    res = mtrack.track(movie)
    pts, calib, skw = CAPTURE["seg"]
    spts, stats, scal, sumkw = CAPTURE["sum"]
    truth = gt.params.get("truth_dynamics") or {}
    rows = {}
    for pol in POLICIES:
        POLICY["name"] = pol
        seg = ORIG_SEG(pts, calib, **skw)
        kw = dict(sumkw)
        if extra_sum_kw:
            kw.update(extra_sum_kw)
        summ = ORIG_SUM(spts, stats, seg, scal, **kw)
        r = copy.copy(res)
        r.segments = seg
        new_summary = dict(res.summary)
        new_summary.update(summ)
        r.summary = new_summary
        sc = validate.score(r, gt, match_radius_px=3.0)
        bio = sc["biology"]
        cat = summ.get("catastrophe_freq_per_min") or {}
        pt = summ.get("percent_time") or {}
        g = summ.get("growth_rate_um_min") or {}
        dyn = summ["dynamics"]
        rows[pol] = {
            "growth_median": g.get("median"),
            "growth_n": g.get("n"),
            "growth_median_rel_err": bio.get("growth_rate_median_rel_err"),
            "growth_mean_rel_err": bio.get("growth_rate_mean_rel_err"),
            "upper": cat.get("upper"),
            "upper_n": dyn["catastrophe"].get("n_events_upper"),
            "true_termination": truth.get("growth_termination_freq_per_min"),
            "true_catastrophe": truth.get("catastrophe_freq_per_min"),
            "upper_rel_err_vs_termination": (
                (cat.get("upper") - truth["growth_termination_freq_per_min"])
                / truth["growth_termination_freq_per_min"]
                if cat.get("upper") is not None and truth.get("growth_termination_freq_per_min")
                else None
            ),
            "pct_growth": pt.get("growth"),
            "pct_pause": pt.get("pause"),
            "true_pct_growth": (truth.get("percent_time") or {}).get("growth"),
            "n_backward_segments": dyn.get("n_backward_segments"),
            "n_tracks_ending_backward": dyn.get("n_tracks_ending_backward_comet"),
            "time_backward_min": dyn.get("time_backward_comet_min"),
            "time_growth_min": dyn.get("time_growth_min"),
        }
    return rows


def t9():
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    import pandas as pd
    rows = []
    x = 40.0
    for f in range(4):
        rows.append(dict(track_id=1, frame=f, y_px=50.0, x_px=x)); x -= 3
    x += 3
    for f in range(4, 20):
        x += 3; rows.append(dict(track_id=1, frame=f, y_px=50.0, x_px=x))
    P = pd.DataFrame(rows); P["gap"] = False
    out = {}
    for pol in POLICIES:
        POLICY["name"] = pol
        seg = ORIG_SEG(P, cal, comet_mode=True, noise_sigma_um=0.01)
        s = ORIG_SUM(P, None, seg, cal, n_frames=40, shape_yx=(100, 200))
        out[pol] = {
            "segments": seg[["kind", "start_frame", "end_frame", "speed_um_min", "backward"]].values.tolist(),
            "growth_median": (s["growth_rate_um_min"] or {}).get("median"),
            "upper": s["catastrophe_freq_per_min"]["upper"],
            "pct": {k: s["percent_time"][k] for k in ("growth", "pause")} if s["percent_time"] else None,
        }
    return out


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--extra-seeds", type=int, nargs="*", default=[101, 102])
    ap.add_argument("--presets", nargs="*", default=list(PRESETS))
    ap.add_argument("--out", required=True, help="CSV path to write")
    args = ap.parse_args()
    import csv  # noqa: PLC0415

    print(json.dumps(t9(), indent=1, default=str), file=sys.stderr)
    fields = None
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        for preset in args.presets:
            for seed in [None] + list(args.extra_seeds):
                rows = run_one(preset, seed)
                for pol, r in rows.items():
                    row = {"preset": preset,
                           "seed": "default" if seed is None else seed,
                           "policy": pol, **r}
                    if fields is None:
                        fields = list(row)
                        writer = csv.DictWriter(fh, fieldnames=fields,
                                                lineterminator="\n")
                        writer.writeheader()
                    writer.writerow(row)
                    print(preset, seed, pol, r["growth_median_rel_err"],
                          r["upper"], file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()

"""Validate automatic kymograph streak measurement against known answers.

Simulated EB-comet movies (mtrack.synth, straight microtubules, no drift)
with known growth speeds, across noise, density and speed. For each true
growth episode with at least 10 frames, a line kymograph is drawn along the
episode's principal axis (extended by a quarter of its length at each end,
as track mode does), and mtrack's automatic streak measurement runs on it.

Reported per condition:
  recall       true episodes with a matched, passing automatic streak
  bias, MAE    matched streak speed minus the true speed (µm/min)
  false        passing streaks that follow no true comet on that path
  coverage95   true speed inside the streak's 95% interval (slope +- 1.96 SE)

Real movies (--real MOVIE RESULT): track-mode kymographs for the 40 longest
tracks (at least 10 points), and per comet the automatic streak rate beside
the tracker's rate for the same comet: matched count, median difference,
spread (median absolute difference), and Pearson correlation.

Simulated rates before the faint-streak cut: --faint-off. A persistent
background: --texture 0.4 2 2 matches the real kymographs' residual
statistics but leaves the false rate at 1.6%; --texture 1.0 2 2 (residual
SD ratio 2.3 against the real 1.44) is what brings it to the 27% that
matches the by-eye count (23%), so a Gaussian background is not the whole
story.

Usage: python scripts/validate_kymo_auto.py [--quick] [--json OUT]
       python scripts/validate_kymo_auto.py --real MOVIE RESULT [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python" / "src"))

from mtrack.kymograph import (  # noqa: E402
    _project_onto_roi,
    _rate_unit_and_factor,
    _tracker_cross_check,
    auto_measure,
    build_document,
)
from mtrack.synth import simulate  # noqa: E402


def episode_line(track, shape_yx, extend_fraction=0.25):
    yx = track[["y_px", "x_px"]].to_numpy(float)
    centre = yx.mean(axis=0)
    _, _, vt = np.linalg.svd(yx - centre)
    axis = vt[0]
    t = (yx - centre) @ axis
    lo, hi = t.min(), t.max()
    ext = (hi - lo) * extend_fraction
    a = centre + axis * (lo - ext)
    b = centre + axis * (hi + ext)
    h, w = shape_yx
    a = np.clip(a, [0, 0], [h - 1, w - 1])
    b = np.clip(b, [0, 0], [h - 1, w - 1])
    return [a.tolist(), b.tolist()]


PARAMS = None  # set by --direction-filter or --faint-off

# --- Background texture ----------------------------------------------------
# Real neuron kymographs carry a background that persists from frame to frame
# (diffuse, slowly changing fluorescence). The noise SD is measured from
# row-to-row differences, so such a background stands above it, puts ridge
# points on nothing, and the consensus fit drew lines through them: about one
# unseeded streak in four sat on nothing by eye. TEXTURE adds that background
# to the simulated movie: Gaussian noise smoothed over sigma_t frames and
# sigma_xy px, scaled to `amp` movie noise SDs. Measured on the real
# kymographs (passing streaks masked; scripts below): see REAL_TEXTURE.
TEXTURE = None  # (amp, sigma_t, sigma_xy) or None; set by --texture
# Residual texture of the 160 real kymographs (v4 records, passing streaks
# masked): robust SD over row-difference SD, and lag-one row correlation.
REAL_TEXTURE = {"ratio": 1.44, "rho1": 0.56}  # IQR 1.33-1.53, 0.52-0.61


def add_texture(movie, amp, sigma_t, sigma_xy, seed):
    from dataclasses import replace as dc_replace

    from scipy.ndimage import gaussian_filter

    frames = np.asarray(movie.frames, dtype=float)
    diff = np.diff(frames, axis=0).ravel()
    noise = 1.4826 * np.median(np.abs(diff - np.median(diff))) / math.sqrt(2.0)
    rng = np.random.default_rng(seed)
    field = gaussian_filter(rng.normal(size=frames.shape), (sigma_t, sigma_xy, sigma_xy))
    field *= amp * noise / max(float(field.std()), 1e-12)
    return dc_replace(movie, frames=(frames + field).astype(np.float32))


def texture_stats(doc, auto):
    """(ratio, rho1) per kymograph: residual robust SD over row-difference SD
    and lag-one row correlation, passing streaks masked (+-3 columns)."""
    from mtrack.kymo_auto import DEFAULT_PARAMS, _robust_sd, ridge_points
    from mtrack.kymograph import _decode_sampling

    out = []
    for roi in doc["rois"]:
        _c, _h, filt, _sd = ridge_points(_decode_sampling(roi), DEFAULT_PARAMS)
        if filt.shape[0] < 10 or filt.shape[1] < 10:
            continue
        mask = np.ones(filt.shape, bool)
        for s in auto["segments"]:
            if s["roi_id"] != roi["id"] or not s["quality"]["passes"]:
                continue
            r0, r1 = int(s["start"]["row"]), int(s["end"]["row"])
            for r in range(r0, r1 + 1):
                f = (r - r0) / max(r1 - r0, 1)
                c = s["start"]["column"] + f * (s["end"]["column"] - s["start"]["column"])
                mask[r, max(0, int(c - 3)) : int(c + 4)] = False
        both = mask[1:] & mask[:-1]
        sd_d = _robust_sd((filt[1:] - filt[:-1])[both]) / math.sqrt(2.0)
        x, y = filt[:-1][both], filt[1:][both]
        if sd_d > 0 and x.size > 10:
            out.append((_robust_sd(filt[mask]) / sd_d, float(np.corrcoef(x, y)[0, 1])))
    return out


TEXTURE_STATS = []


def run_condition(snr, n_mt, speed, seed, n_frames=100, min_frames=6):
    movie, gt = simulate(
        n_frames=n_frames,
        n_microtubules=n_mt,
        snr=snr,
        growth_rate_um_min=speed,
        growth_rate_sd_um_min=0.15 * speed,
        curvature_rad_per_um=0.0,
        seed=seed,
    )
    if TEXTURE is not None:
        movie = add_texture(movie, *TEXTURE, seed=seed + 1)
    pts = gt.points
    lengths = pts.groupby("track_id").size()
    ids = [int(i) for i in lengths[lengths >= min_frames].index][:16]
    out = {"n_true": 0, "matched": [], "false": 0, "n_passing": 0, "covered": 0}
    for k in range(0, len(ids), 8):
        chunk = ids[k : k + 8]
        lines = [
            episode_line(pts[pts.track_id == tid], movie.shape_yx) for tid in chunk
        ]
        doc = build_document(
            movie,
            mode="line",
            lines_yx=lines,
            marker_mode="comet",
            auto_measure_streaks=False,
        )
        auto = auto_measure(doc, params=PARAMS)
        TEXTURE_STATS.extend(texture_stats(doc, auto))
        unit, factor = _rate_unit_and_factor(doc["source"])
        for roi, tid in zip(doc["rois"], chunk):
            track = pts[pts.track_id == tid].sort_values("frame")
            true_speed = float(track["speed_um_min"].iloc[0])
            mine = [s for s in auto["segments"] if s["roi_id"] == roi["id"]]
            roi_for_check = dict(roi, source_track_id=tid)
            check = _tracker_cross_check(roi_for_check, mine, track, factor, unit)
            out["n_true"] += 1
            if check["kymograph_rate"] is not None:
                out["matched"].append((check["kymograph_rate"], true_speed))
                seg = next(s for s in mine if s["id"] == check["segment_ids"][0])
                if abs(seg["rate"]["value"] - true_speed) <= 1.96 * seg["rate"]["se"]:
                    out["covered"] += 1
            # False streaks: a passing segment that no true comet follows.
            coords = np.asarray(roi["coords_yx"], float)
            step = float(roi["step_px"])
            for seg in mine:
                if not seg["quality"]["passes"]:
                    continue
                out["n_passing"] += 1
                f0, f1 = seg["start"]["frame"], seg["end"]["frame"]
                window = pts[(pts.frame >= f0) & (pts.frame <= f1)]
                hit = False
                for _tid, g in window.groupby("track_id"):
                    cols, off = _project_onto_roi(
                        coords, g[["y_px", "x_px"]].to_numpy(float)
                    )
                    near = off <= 3.0
                    if near.sum() < 3:
                        continue
                    fr = g["frame"].to_numpy(float)[near]
                    pred = (
                        seg["start"]["distance_px"]
                        + seg["slope_px_per_frame"] * (fr - f0)
                    )
                    if np.median(np.abs(pred - cols[near] * step)) <= 3.0:
                        hit = True
                        break
                if not hit:
                    out["false"] += 1
    return out


# --- Seeded fit through crossing comets --------------------------------------
# Kymographs drawn directly, so the crossing rate, the track's slope error and
# the row correlation are known. Units: 0.147 µm/px and 1 s/frame (the demo
# neurons), so 1 px/frame = 8.82 µm/min.
UM_MIN_PER_PX_FRAME = 0.147 * 60.0
# Crossings per 10 rows of tracked streak, measured on the 160 real paths
# (other tracks within 2 px of the path that meet the tracked comet):
# 0.11 per 10 rows (DMSO 0.10, 0.07; taxol 0.13, 0.18). Run at that rate and
# at three times it.
REAL_CROSSINGS_PER_10_ROWS = 0.11


def simulate_seeded(rng, n_rows, snr, track_error, crossings_per_10_rows):
    """One tracked comet on a crowded kymograph, and a track for it.

    Returns image, frames, track frames, track columns, the true slope
    (columns per frame) and the crossing comets' slopes.
    """
    pad = 5
    rows = n_rows + 2 * pad
    cols = 120
    x = np.arange(cols, dtype=float)
    t = np.arange(rows, dtype=float)
    img = 1.0 + 0.3 * np.exp(-0.5 * ((x - rng.uniform(20, 100)) / 15.0) ** 2)[None, :] * np.ones((rows, 1))
    for _ in range(3):  # static spots
        img[:, int(rng.integers(0, cols))] += rng.uniform(0.3, 1.0)
    sigma = 1.3
    v = rng.choice([-1.0, 1.0]) * rng.uniform(0.8, 3.5)
    t0, t1 = pad, pad + n_rows - 1
    tm = 0.5 * (t0 + t1)
    xm = cols / 2 + rng.uniform(-5, 5)
    rho = rng.uniform(0.0, 0.8)
    jitter = np.zeros(rows)
    jitter[0] = rng.normal(0, 0.3)
    for k in range(1, rows):
        jitter[k] = rho * jitter[k - 1] + rng.normal(0, 0.3 * math.sqrt(1 - rho * rho))

    def comet(x_of_t, ta, tb, amp):
        for k in range(max(0, int(ta)), min(rows, int(tb) + 1)):
            a = amp * math.exp(rng.normal(0, 0.3))
            img[k] += a * np.exp(-0.5 * ((x - x_of_t(k)) / sigma) ** 2)

    comet(lambda k: xm + v * (k - tm) + jitter[k], t0, t1, 1.0)
    crossers = []
    n_cross = rng.poisson(crossings_per_10_rows * n_rows / 10.0)
    for _ in range(n_cross):
        while True:
            v2 = rng.choice([-1.0, 1.0]) * rng.uniform(0.8, 3.5)
            if abs(v2 - v) > 0.8:
                break
        tc_ = rng.uniform(t0, t1)
        xc = xm + v * (tc_ - tm)
        length = rng.integers(8, 30)
        ta = tc_ - rng.uniform(0.2, 0.8) * length
        comet(lambda k, xc=xc, tc_=tc_, v2=v2: xc + v2 * (k - tc_), ta, ta + length, rng.uniform(0.7, 1.5))
        crossers.append(v2)
    for _ in range(int(rng.integers(1, 4))):  # unrelated traffic
        v3 = rng.choice([-1.0, 1.0]) * rng.uniform(0.8, 3.5)
        x3 = rng.uniform(0, cols)
        ta = rng.uniform(-10, rows)
        comet(lambda k, x3=x3, ta=ta, v3=v3: x3 + v3 * (k - ta), ta, ta + rng.integers(8, 30), rng.uniform(0.5, 1.2))
    img = img + rng.normal(0, 1.0 / snr, img.shape)
    tf = np.arange(t0, t1 + 1, dtype=float)
    tcol = xm + v * (1.0 + track_error) * (tf - tm) + rng.normal(0, 0.5, tf.size)
    return img, t, tf, tcol, v, crossers


def _judge_fit(slope, se, v, crossers):
    """Wrong (not the tracked comet's slope), crossing comet's slope, covered."""
    near_cross = any(abs(slope - c) < abs(slope - v) for c in crossers)
    wrong = abs(slope - v) > max(0.25 * abs(v), 0.3)
    return {"wrong": wrong, "crosser_slope": bool(near_cross and wrong),
            "covered": abs(slope - v) <= 1.96 * se}


def run_seeded(split="held_out", rates=(REAL_CROSSINGS_PER_10_ROWS,), reps=20, method="pieces"):
    """Seeded measurement through crossings, by stratum.

    method "pieces" (v4, what auto_measure runs): every passing piece is a
    fit of its own; a comet is found when one passing piece follows it, each
    passing piece that does not is false, and coverage is over every passing
    piece. "consensus" is v3's single fit; "line_search" is method a.
    """
    from mtrack.kymo_auto import (
        DEFAULT_PARAMS, _search_window, _track_line, line_search_bootstrap,
        measure_seeded, measure_seeded_pieces, ridge_points,
    )

    offset = 0 if split == "dev" else 7919
    strata_rows = {"6-9": (6, 9), "10-19": (10, 19), "20-40": (20, 40)}
    out = []
    for rate in rates:
        for snr in (6.0, 10.0, 15.0):
            for label, (lo, hi) in strata_rows.items():
                for err in (-0.3, 0.0, 0.3):
                    seed = offset + int(rate * 1000) * 7 + int(snr) * 101 + lo * 13 + int((err + 1) * 10)
                    rng = np.random.default_rng(seed)
                    for _ in range(reps):
                        n_rows = int(rng.integers(lo, hi + 1))
                        img, fr, tf, tcol, v, crossers = simulate_seeded(rng, n_rows, snr, err, rate)
                        rec = {"rate": rate, "snr": snr, "rows": label, "track_error": err,
                               "truth": v, "n_cross": len(crossers), "passes": False,
                               "slope": None, "se": None}
                        if method == "line_search":
                            _p, _h, filt, _sd = ridge_points(img, DEFAULT_PARAMS)
                            rows_ = np.nonzero((fr >= tf[0]) & (fr <= tf[-1]))[0]
                            s0, fm, c0 = _track_line(tf, tcol)
                            sh, ch = _search_window(s0, 1.0, DEFAULT_PARAMS)
                            slope, se = line_search_bootstrap(filt, fr, rows_, fm, c0, s0, sh, ch)
                            se = se * DEFAULT_PARAMS.se_widening  # the same stated widening
                            rec.update(slope=slope, se=se,
                                       passes=bool(se > 0 and abs(slope) / se >= DEFAULT_PARAMS.min_slope_t
                                                   and abs(slope) * (tf[-1] - tf[0]) >= DEFAULT_PARAMS.min_displacement_px))
                        elif method == "pieces":
                            got, _why = measure_seeded_pieces(img, fr, tf, tcol, track_id=1)
                            span = int(tf.size)
                            rec["pieces"] = [
                                dict(slope=g.slope, se=g.slope_se, rows=int(g.rows.max() - g.rows.min() + 1),
                                     **_judge_fit(g.slope, g.slope_se, v, crossers))
                                for g in got if g.passes
                            ]
                            good = [g for g in rec["pieces"] if not g["wrong"]]
                            rec["row_cover"] = sum(g["rows"] for g in good) / span
                            if rec["pieces"]:
                                top = max(good or rec["pieces"], key=lambda g: g["rows"])
                                rec.update(slope=top["slope"], se=top["se"], passes=True)
                        else:
                            seg, _why = measure_seeded(img, fr, tf, tcol, track_id=1)
                            if seg is not None:
                                rec.update(slope=seg.slope, se=seg.slope_se, passes=bool(seg.passes))
                        if rec["slope"] is not None:
                            rec.update(_judge_fit(rec["slope"], rec["se"], v, crossers))
                        if "pieces" not in rec and rec["passes"]:
                            rec["pieces"] = [dict(slope=rec["slope"], se=rec["se"], rows=0,
                                                  wrong=rec["wrong"], crosser_slope=rec["crosser_slope"],
                                                  covered=rec["covered"])]
                        out.append(rec)
    return out


def summarise_seeded(recs, by=("rate",)):
    groups = {}
    for r in recs:
        groups.setdefault(tuple(r[k] for k in by), []).append(r)
    lines = []
    for key in sorted(groups):
        g = groups[key]
        # Every passing fit (v4: every passing piece) counts: a comet is found
        # when one of its passing fits follows it; bias over the fits that
        # follow it; coverage over every passing fit, wrong ones included.
        passing = [(r, pc) for r in g for pc in r.get("pieces", [])]
        wrong = [pc for _r, pc in passing if pc["wrong"]]
        good_fits = [(r, pc) for r, pc in passing if not pc["wrong"]]
        found = sum(1 for r in g if any(not pc["wrong"] for pc in r.get("pieces", [])))
        err = np.array([pc["slope"] - r["truth"] for r, pc in good_fits]) * UM_MIN_PER_PX_FRAME
        cov = np.mean([pc["covered"] for _r, pc in passing]) if passing else float("nan")
        split = sum(1 for r in g if len(r.get("pieces", [])) > 1)
        cover = [r["row_cover"] for r in g if "row_cover" in r]
        lines.append(
            f"{' '.join(f'{k}={v}' for k, v in zip(by, key))}: found {found}/{len(g)} "
            f"({found / len(g):.0%}), false {len(wrong)}/{len(passing)} "
            f"({len(wrong) / max(len(passing), 1):.1%}; crossing comet's slope {sum(pc['crosser_slope'] for pc in wrong)}), "
            f"bias {np.median(err) if len(err) else float('nan'):+.2f} µm/min, coverage95 {cov:.0%}"
            + (f", split {split}/{len(g)}, row cover median {np.median(cover):.0%}" if cover else "")
        )
    return lines


def run_real(movie_path, result_path, n_tracks=40, save_docs=None):
    from mtrack.io import load_movie
    from mtrack.kymograph import _points_from_result

    movie = load_movie(movie_path)
    pts, _, _ = _points_from_result(result_path, movie)
    if "gap" in pts:
        pts = pts[~pts["gap"].astype(bool)]
    lengths = pts.groupby("track_id").size().sort_values(ascending=False)
    ids = [int(i) for i in lengths[lengths >= 10].index[:n_tracks]]
    pairs, pooled, no_streak = [], [], 0
    seeded_rows = []  # (path index, track id, n frames, measured, reason)
    for k in range(0, len(ids), 8):
        doc = build_document(
            movie,
            mode="track",
            result=result_path,
            track_ids=ids[k : k + 8],
            marker_mode="comet",
        )
        if save_docs:
            Path(save_docs).mkdir(parents=True, exist_ok=True)
            (Path(save_docs) / f"real_{k // 8}.json").write_text(json.dumps(doc))
        auto = doc["auto_measurements"]
        pooled += [
            s["rate"]["value"]
            for s in auto["segments"]
            if s["quality"]["passes"] and s["status"] != "rejected"
        ]
        for j, row in enumerate(auto["rois"]):
            check = row["cross_check"]
            if check is not None:
                tid = int(check["track_id"])
                seeded_rows.append(
                    (
                        k + j,
                        tid,
                        int(lengths.loc[tid]),
                        check["kymograph_rate"] is not None,
                        check["reason"],
                    )
                )
        for row in auto["rois"]:
            no_streak += row["status"] == "no_streak"
            check = row["cross_check"]
            if check and check["difference"] is not None:
                pairs.append((check["kymograph_rate"], check["tracker_rate"]))
    m = np.array(pairs) if pairs else np.empty((0, 2))
    diff = m[:, 0] - m[:, 1]
    out = {
        "movie": Path(movie_path).name,
        "n_paths": len(ids),
        "n_no_streak": int(no_streak),
        "n_pairs": int(len(m)),
        "pooled_n": len(pooled),
        "pooled_median": float(np.median(pooled)) if pooled else None,
        "median_kymograph": float(np.median(m[:, 0])) if len(m) else None,
        "median_tracker": float(np.median(m[:, 1])) if len(m) else None,
        "median_difference": float(np.median(diff)) if len(m) else None,
        "median_abs_difference": float(np.median(np.abs(diff))) if len(m) else None,
        "pearson_r": float(np.corrcoef(m.T)[0, 1]) if len(m) > 2 else None,
        "within_10pct": int(np.sum(np.abs(diff) <= 0.1 * m[:, 1])) if len(m) else 0,
    }
    # Tracked comet measured from its own streak (the seeded segment), on
    # paths whose track has 6 or more frames. Even path indices were used
    # while developing; odd ones are the held-out half.
    for half, keep in (("all", lambda i: True), ("held_out", lambda i: i % 2 == 1)):
        rows6 = [r for r in seeded_rows if r[2] >= 6 and keep(r[0])]
        out[f"tracked_measured_{half}"] = [sum(r[3] for r in rows6), len(rows6)]
    out["tracked_misses"] = [
        {"path": r[0], "track_id": r[1], "frames": r[2], "reason": r[4]}
        for r in seeded_rows
        if not r[3]
    ]
    print(json.dumps(out, indent=1))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--real", nargs=2, metavar=("MOVIE", "RESULT"))
    ap.add_argument("--save-docs")
    ap.add_argument(
        "--split",
        choices=("dev", "held_out"),
        default="held_out",
        help="dev seeds were used while developing; held_out seeds were not",
    )
    ap.add_argument("--snr", type=float, nargs="*")
    ap.add_argument(
        "--direction-filter",
        action="store_true",
        help="evaluate Fourier direction filtering before ridge finding",
    )
    ap.add_argument(
        "--seeded",
        action="store_true",
        help="the tracked comet's own streak through crossing comets, by stratum",
    )
    ap.add_argument("--seed-method", choices=("pieces", "consensus", "line_search"), default="pieces")
    ap.add_argument(
        "--texture",
        type=float,
        nargs=3,
        metavar=("AMP", "SIGMA_T", "SIGMA_XY"),
        help="add a persistent background (amp in movie noise SDs, frames, px)",
    )
    ap.add_argument(
        "--faint-off",
        action="store_true",
        help="turn the faint-streak cut off (the rates before the cut)",
    )
    args = ap.parse_args(argv)
    global TEXTURE, PARAMS
    if args.texture:
        TEXTURE = tuple(args.texture)
    if args.faint_off:
        from dataclasses import replace as dc_replace

        from mtrack.kymo_auto import DEFAULT_PARAMS

        PARAMS = dc_replace(DEFAULT_PARAMS, faint_min_flank_z=0.0, faint_min_ridge_snr=0.0)
    if args.seeded:
        recs = run_seeded(
            args.split,
            rates=(REAL_CROSSINGS_PER_10_ROWS, 3 * REAL_CROSSINGS_PER_10_ROWS),
            method=args.seed_method,
        )
        for by in (("rate",), ("rate", "track_error"), ("rate", "rows"), ("rate", "snr"), ("rows", "snr")):
            print("\n".join(summarise_seeded(recs, by)))
        if args.json:
            Path(args.json).write_text(json.dumps(recs, indent=1, default=float))
        return
    if args.real:
        out = run_real(*args.real, save_docs=args.save_docs)
        if args.json:
            Path(args.json).write_text(json.dumps(out, indent=1))
        return
    snrs = (3.0, 6.0, 15.0)
    densities = (12, 40)
    speeds = (8.0, 15.0, 25.0)
    if args.direction_filter:
        from dataclasses import replace

        from mtrack.kymo_auto import DEFAULT_PARAMS

        PARAMS = replace(PARAMS or DEFAULT_PARAMS, direction_filter=True)
    if args.quick:
        snrs, densities, speeds = (6.0,), (12,), (15.0,)
    if args.snr:
        snrs = tuple(args.snr)
    offset = 0 if args.split == "dev" else 7919
    rows = []
    print(
        f"{'snr':>4} {'MTs':>4} {'speed':>5} | {'recall':>11} {'bias':>6} "
        f"{'MAE':>5} {'cov95':>5} | {'false/passing':>13}"
    )
    for snr in snrs:
        for n_mt in densities:
            for speed in speeds:
                r = run_condition(
                    snr, n_mt, speed, seed=int(snr * 100 + n_mt + speed) + offset
                )
                m = np.array(r["matched"]) if r["matched"] else np.empty((0, 2))
                diff = m[:, 0] - m[:, 1] if len(m) else np.array([np.nan])
                row = {
                    "snr": snr,
                    "n_microtubules": n_mt,
                    "speed_um_min": speed,
                    "n_true": r["n_true"],
                    "n_matched": int(len(m)),
                    "bias_um_min": float(np.median(diff)) if len(m) else None,
                    "mae_um_min": float(np.median(np.abs(diff))) if len(m) else None,
                    "coverage95": (r["covered"] / len(m)) if len(m) else None,
                    "n_passing": r["n_passing"],
                    "n_false": r["false"],
                }
                rows.append(row)
                print(
                    f"{snr:4.0f} {n_mt:4d} {speed:5.0f} | "
                    f"{len(m):3d}/{r['n_true']:<3d} ({len(m) / max(r['n_true'], 1):4.0%}) "
                    f"{np.median(diff):+6.2f} {np.median(np.abs(diff)):5.2f} "
                    f"{(r['covered'] / max(len(m), 1)):5.0%} | "
                    f"{r['false']:4d}/{r['n_passing']:<4d}"
                )
    good = [r for r in rows if r["snr"] >= 6]
    if good:
        found = sum(r["n_matched"] for r in good)
        true = sum(r["n_true"] for r in good)
        false = sum(r["n_false"] for r in good)
        passing = sum(r["n_passing"] for r in good)
        cov = sum(r["coverage95"] * r["n_matched"] for r in good if r["n_matched"])
        print(
            f"SNR >= 6 ({args.split} seeds): found {found}/{true} ({found / max(true, 1):.0%}), "
            f"false {false}/{passing} ({false / max(passing, 1):.1%}), "
            f"coverage95 {cov / max(found, 1):.0%}"
        )
    if TEXTURE_STATS:
        t = np.array(TEXTURE_STATS)
        print(
            f"residual texture ({len(t)} kymographs): SD ratio {np.median(t[:, 0]):.2f}, "
            f"rho1 {np.median(t[:, 1]):.2f} (real: {REAL_TEXTURE['ratio']}, {REAL_TEXTURE['rho1']})"
        )
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()

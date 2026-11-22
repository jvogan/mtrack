#!/usr/bin/env python3
"""Three detection thresholds measured on injected comets and on real-data nulls, by brightness
stratum (docs/SCIENCE.md 5.5, docs/VALIDATION.md 5.11).

Per movie, on F sampled frame pairs (t, t+1):
  strata   smoothed temporal median of the raw movie; Otsu splits background from cell, the cell
           splits at its median into dim and bright cytoplasm.
  gain     camera noise model var = a * mean + b, fitted from consecutive-frame differences binned
           by the smoothed temporal median (variance clipped at 3.5 robust sigma per bin; DN_FIT=rel fits
           relative residuals). Comets move between frames and
           are a small share of each bin, so the MAD ignores them.
  (a) global   T x MAD of the frame's DoG response (the shipped rule).
  (b) local    T x max(global MAD, 64 px tile MAD), bilinear between tiles.
  (c) vst      generalised Anscombe transform with the fitted (a, b), then the shipped chain and
               one floor T x MAD.
  T, sigma, separation and edge margin come from the movie's stored run of 2026-11-16.
Truths:
  injected  comets rendered with mtrack.synth's comet model (exponential tail of
            comet_length_um behind the tip, Gaussian PSF of sigma_px*sqrt(1.6)), shot noise from
            the fitted gain, added to the raw frame; amplitudes are multiples of the median
            amplitude of real detections in kept tracks (>= 5 frames). Found = a detection within
            2 px of the rendered peak; chance hits at the same spots on the uninjected frame are
            removed: recall = (hit - base) / (1 - base). The same comets score all three rules.
  negated   maxima of the negated response above each rule's threshold, farther than
            3 x 1.6 sigma from any detection of any rule, per 1000 px of that far area.
  shuffle   share of detections with a detection within the link distance in frame t+1, against
            the same frame paired with a frame half the movie away. Noise share <= 1 - (p-p0)/(1-p0).
Run from the repository root, with the demo movies under data/ (or under MOVIE_ROOT/data):
    PYTHONPATH=python/src python scripts/detection_noise_by_brightness.py OUT_PREFIX NAME [NAME ...]
    NAME: cil_40366 hela_z32 DMSO_220412_cell0004 Tax_220412_cell0000 eb3_nocodazole
    DN_F=12 DN_P=6 gave the table in docs/VALIDATION.md 5.11 (defaults 16 and 10).
Each movie is first tracked at defaults (or read from RESULTS_DIR/NAME.json when that environment
variable names a folder of saved results) for its threshold, filter, separation, edge margin, linking
distance and kept tracks. Rows go to OUT_PREFIX.jsonl."""
import copy
import json
import math
import os
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from skimage.filters import threshold_otsu

from mtrack import synth
from mtrack.detect import _local_maxima, dog_response, estimate_noise, fill_padding, movie_padding_mask
from mtrack.io import load_movie, read_result
from mtrack.preprocess import preprocess
from mtrack.types import Movie

# The movies live under data/ of a checkout that has them (MOVIE_ROOT), by default this one.
M = os.environ.get("MOVIE_ROOT", str(Path(__file__).resolve().parents[1]))
R = os.environ.get("RESULTS_DIR")
Z = f"{M}/data/demo/zstack/hela_eb3_lattice_lightsheet.ome.tif"
MOV = {
    "cil_40366": (f"{M}/data/cil_40366_eb1.tif", {}, None),
    "hela_z32": (Z, {"z": 32}, None),
    "DMSO_220412_cell0004": (f"{M}/data/demo/neurons/DMSO_220412_cell0004_after.ome.tif", {}, None),
    "Tax_220412_cell0000": (f"{M}/data/demo/neurons/Tax_220412_cell0000_after.ome.tif", {}, None),
    # frames 62-90: after the nocodazole transition (examples/demo/eb3-nocodazole manifest)
    "eb3_nocodazole": (f"{M}/data/eb3_timelapse.tif", {}, (62, 91)),
}
F = int(os.environ.get("DN_F", 16))  # frame pairs
P = int(os.environ.get("DN_P", 10))          # injection passes per frame
MULTS = [0.35, 0.5, 0.7, 1.0, 1.4, 2.0, 3.0]
# the median rung carries the decision, so it gets four of every fourteen comets
ASSIGN = [1.0, 0.35, 0.5, 1.0, 0.7, 1.4, 1.0, 2.0, 3.0, 1.0, 0.5, 0.7, 1.4, 2.0]
PER_STRATUM = 14  # comets per stratum per pass (2 per amplitude)
SPACING = 12.0
MATCH = 2.0
STRATA = ("dark", "dim", "bright")


def tile_mad(resp, tile=64):
    H, W = resp.shape
    ny, nx = max(1, round(H / tile)), max(1, round(W / tile))
    ye = np.linspace(0, H, ny + 1).astype(int)
    xe = np.linspace(0, W, nx + 1).astype(int)
    g = np.full((ny, nx), np.nan)
    for i in range(ny):
        for j in range(nx):
            v = resp[ye[i]:ye[i + 1], xe[j]:xe[j + 1]]
            v = v[np.isfinite(v)]
            if v.size >= 0.25 * tile * tile:
                g[i, j] = estimate_noise(v)
    return g, ye, xe


def expand(g, ye, xe, H, W, fallback):
    g = np.where(np.isfinite(g), g, fallback)
    cy = (ye[:-1] + ye[1:]) / 2
    cx = (xe[:-1] + xe[1:]) / 2
    yy = np.interp(np.arange(H), cy, np.arange(len(cy)))
    xx = np.interp(np.arange(W), cx, np.arange(len(cx)))
    return ndi.map_coordinates(g, np.meshgrid(yy, xx, indexing="ij"), order=1, mode="nearest")


def fit_gain(frames, idx, med_s, valid):
    """var = a * mean + b from consecutive differences, binned by the smoothed median."""
    d = np.concatenate([(frames[t + 1].astype(np.float64) - frames[t])[valid] for t in idx])
    m = np.concatenate([med_s[valid]] * len(idx))
    edges = np.unique(np.quantile(m, np.linspace(0, 1, 41)))
    xs, vs, ns = [], [], []
    which = np.clip(np.searchsorted(edges, m, side="right") - 1, 0, len(edges) - 2)
    for k in range(len(edges) - 1):
        dk = d[which == k]
        if dk.size < 2000:
            continue
        xs.append(float(np.median(m[which == k])))
        # clipped variance: the MAD of integer differences is itself quantized
        c0 = np.median(dk)
        s0 = 1.4826 * np.median(np.abs(dk - c0)) or float(np.std(dk))
        dk = dk[np.abs(dk - c0) < 3.5 * s0]
        vs.append(float(np.var(dk) / 2.0))
        ns.append(dk.size)
    xs, vs = np.array(xs), np.array(vs)
    keep = slice(0, max(3, int(len(xs) * 0.95)))  # the brightest bins hold the most comets
    if os.environ.get("DN_FIT") == "rel":
        # relative residuals: the dark bins, which set the global MAD, are fitted as well as the bright
        a, b = np.polyfit(xs[keep], vs[keep], 1, w=1.0 / vs[keep])
    else:
        a, b = np.polyfit(xs[keep], vs[keep], 1)
    pred = a * xs + b
    r2 = 1 - np.sum((vs - pred) ** 2) / np.sum((vs - vs.mean()) ** 2)
    return float(a), float(b), float(r2), xs.tolist(), vs.tolist()


def gat(x, a, b):
    if a <= 0:
        return x / math.sqrt(max(b, 1e-12))
    return (2.0 / a) * np.sqrt(np.maximum(a * x + b + 0.375 * a * a, 0.0))


def comet_template(sigma_psf, px_um, theta, off):
    p = synth.SimParams(pixel_size_um=px_um, psf_sigma_px=sigma_psf)
    pad = int(math.ceil(6 * sigma_psf)) + 4
    s_tip = synth._COMET_TAILS * p.comet_length_um
    side = int(math.ceil(s_tip / px_um)) * 2 + 2 * pad
    c = side / 2
    patch = np.zeros((side, side))
    mt = synth._MT(-1, c + off[0], c + off[1], theta, 0.0, 1e6, "max_length", [])
    ys, xs, ws = synth._comet_samples(mt, s_tip, p)
    synth._splat(patch, ys, xs, ws)
    patch = ndi.gaussian_filter(patch, sigma_psf, mode="constant")
    patch /= patch.max()
    py, px = np.unravel_index(np.argmax(patch), patch.shape)
    return patch, int(py), int(px)


def detect_all(pre_a, pre_c, pad, inner, T, sep, sigma):
    """Positive and negated maxima for the three rules on one frame."""
    out = {}
    for lab, img in (("a", pre_a), ("c", pre_c)):
        f = img if pad is None else fill_padding(img[None], pad)[0]
        resp = dog_response(f.astype(np.float32), sigma)
        st = np.array(resp, dtype=np.float64)
        if pad is not None:
            st[pad] = np.nan
        g = estimate_noise(st)
        thr = T * g
        if lab == "a":
            H, W = resp.shape
            thr_b = T * np.maximum(g, expand(*tile_mad(st), H, W, g))
            out["b"] = (_local_maxima(np.where(inner, resp, -np.inf), thr_b, sep),
                        _local_maxima(np.where(inner, -resp, -np.inf), thr_b, sep), resp)
        out[lab] = (_local_maxima(np.where(inner, resp, -np.inf), thr, sep),
                    _local_maxima(np.where(inner, -resp, -np.inf), thr, sep), resp)
    return out


def near(py, px, qy, qx, r):
    if len(py) == 0:
        return np.zeros(0, bool)
    if len(qy) == 0:
        return np.zeros(len(py), bool)
    from scipy.spatial import cKDTree
    d, _ = cKDTree(np.c_[qy, qx]).query(np.c_[py, px], k=1, distance_upper_bound=r)
    return np.isfinite(d)


def main():
    prefix = sys.argv[1]
    rng = np.random.default_rng(20261116)
    for name in sys.argv[2:]:
        path, kw, span = MOV[name]
        if R:
            r = read_result(f"{R}/{name}.json")
        else:
            from mtrack.cli import track
            r = track(path, compute_hash=False, **kw)
        D = r.params["detect"]
        sigma, T, sep, edge = D["sigma_px"], D["threshold_snr"], D["min_separation_px"], D["edge_margin_px"]
        link_r = float(r.params["link"]["max_distance_px"])
        movie = load_movie(path, compute_hash=False, **kw)
        raw = movie.frames.astype(np.float64)
        n = raw.shape[0]
        lo, hi = span if span else (0, n)
        pad = movie_padding_mask(movie)
        H, W = movie.shape_yx
        e = int(np.ceil(edge))
        inner = np.zeros((H, W), bool)
        inner[e:H - e, e:W - e] = True
        valid = np.ones((H, W), bool)
        if pad is not None:
            inner &= ndi.distance_transform_edt(~pad) >= e + 1
            valid &= ~pad
        pairs = np.unique(np.linspace(lo, hi - 2, F).astype(int))
        med = np.median(raw[np.unique(np.linspace(lo, hi - 1, 40).astype(int))], axis=0)
        med_s = ndi.gaussian_filter(med, 2)
        a, b, r2, gx, gv = fit_gain(raw, pairs, med_s, valid)
        sm = ndi.gaussian_filter(med, 5)
        cut = threshold_otsu(sm[valid])
        cell = (sm > cut) & valid
        split = np.median(sm[cell]) if cell.any() else cut
        strat = np.where(~cell, 0, np.where(sm > split, 2, 1))
        strat[~valid] = -1
        area = {s: int(((strat == i) & inner).sum()) for i, s in enumerate(STRATA)}

        def run_pre(frames_2d):
            meta = copy.deepcopy(movie.meta)
            if pad is not None:
                meta.__dict__["_padding_mask"] = pad
            mv = Movie(frames=np.asarray(frames_2d, np.float32), calib=movie.calib, meta=meta)
            pre, _ = preprocess(mv, estimate_drift_always=False)
            return pre.frames.astype(np.float64)

        # real comet amplitude: kept-track detections at the sampled frames
        pts = r.points
        tl = pts.groupby("track_id")["frame"].transform("size")
        kept = pts[(tl >= 5) & (pts["det_id"] >= 0)] if "det_id" in pts else pts[tl >= 5]
        sigma_psf = sigma * math.sqrt(1.6)
        px_um = float(movie.calib.pixel_size_um)
        tmpl = [comet_template(sigma_psf, px_um, th, (oy, ox))
                for th in np.linspace(0, np.pi, 8, endpoint=False) for oy in (0, .5) for ox in (0, .5)]
        unit = []
        for patch, py, px in tmpl[:8]:
            ph, pw = patch.shape
            canvas = np.zeros((ph + 40, pw + 40))
            canvas[20:20 + ph, 20:20 + pw] = patch
            pr = canvas - ndi.gaussian_filter(canvas, 15.0, mode="nearest")
            rr = dog_response(pr.astype(np.float32), sigma)
            unit.append(float(rr[20 + py, 20 + px]))
        unit = float(np.mean(unit))

        pre_raw = run_pre(raw[pairs])
        pre_gat = run_pre(gat(raw[pairs], a, b))
        pre_raw1 = run_pre(raw[pairs + 1])
        pre_gat1 = run_pre(gat(raw[pairs + 1], a, b))
        amps = {s: [] for s in STRATA}
        base = []
        for k, t in enumerate(pairs):
            det = detect_all(pre_raw[k], pre_gat[k], pad, inner, T, sep, sigma)
            det1 = detect_all(pre_raw1[k], pre_gat1[k], pad, inner, T, sep, sigma)
            kk = (k + len(pairs) // 2) % len(pairs)
            base.append((det, det1, kk))
            kt = kept[kept["frame"] == t]
            yy = np.clip(np.rint(kt["y_px"].to_numpy()).astype(int), 0, H - 1)
            xx = np.clip(np.rint(kt["x_px"].to_numpy()).astype(int), 0, W - 1)
            resp_a = det["a"][2]
            for y, x in zip(yy, xx):
                s = strat[y, x]
                if s >= 0:
                    amps[STRATA[s]].append(resp_a[y, x] / unit)
        allamp = np.concatenate([np.array(v) for v in amps.values()])
        A_med = float(np.median(allamp))
        amp_summary = {s: [round(float(np.percentile(v, q)), 1) for q in (10, 50, 90)] if len(v) else None
                       for s, v in amps.items()}
        amp_summary["all"] = [round(float(np.percentile(allamp, q)), 1) for q in (5, 10, 50, 90, 95)]

        # nulls and marks
        marks = {lab: {s: 0 for s in STRATA} for lab in "abc"}
        negfar = {lab: {s: 0 for s in STRATA} for lab in "abc"}
        farea = {s: 0 for s in STRATA}
        pers = {lab: {s: [0, 0, 0] for s in STRATA} for lab in "abc"}  # n, persist, persist_shuffled
        reach = int(np.ceil(3 * 1.6 * sigma))
        disk = np.hypot(*np.mgrid[-reach:reach + 1, -reach:reach + 1]) <= reach
        for k, (det, det1, kk) in enumerate(base):
            nearm = np.zeros((H, W), bool)
            for lab in "abc":
                (py, px), _, _ = det[lab]
                nearm[py, px] = True
            nearm = ndi.binary_dilation(nearm, structure=disk)
            far = inner & ~nearm
            for i, s in enumerate(STRATA):
                farea[s] += int((far & (strat == i)).sum())
            for lab in "abc":
                (py, px), (ny, nx), _ = det[lab]
                (qy, qx), _, _ = det1[lab]
                (sy, sx), _, _ = base[kk][1][lab]
                ps = near(py, px, qy, qx, link_r)
                pz = near(py, px, sy, sx, link_r)
                for i, s in enumerate(STRATA):
                    m = strat[py, px] == i
                    marks[lab][s] += int(m.sum())
                    pers[lab][s][0] += int(m.sum())
                    pers[lab][s][1] += int(ps[m].sum())
                    pers[lab][s][2] += int(pz[m].sum())
                    negfar[lab][s] += int(((strat[ny, nx] == i) & far[ny, nx]).sum())

        # injection
        inj = []
        for k, t in enumerate(pairs):
            det0 = base[k][0]
            for p_ in range(P):
                layer = np.zeros((H, W))
                truth = []
                for i, s in enumerate(STRATA):
                    ok = np.argwhere((strat == i) & inner)
                    if ok.shape[0] < 400:
                        continue
                    chosen = []
                    tries = 0
                    while len(chosen) < PER_STRATUM and tries < 400:
                        tries += 1
                        y, x = ok[rng.integers(ok.shape[0])]
                        if all((y - cy) ** 2 + (x - cx) ** 2 >= SPACING ** 2 for cy, cx, _ in truth + chosen):
                            chosen.append((int(y), int(x), s))
                    for j, (y, x, s_) in enumerate(chosen):
                        mult = ASSIGN[j % len(ASSIGN)]
                        patch, py, px = tmpl[rng.integers(len(tmpl))]
                        y0, x0 = y - py, x - px
                        ph, pw = patch.shape
                        ys0, xs0 = max(0, y0), max(0, x0)
                        ys1, xs1 = min(H, y0 + ph), min(W, x0 + pw)
                        layer[ys0:ys1, xs0:xs1] += mult * A_med * patch[ys0 - y0:ys1 - y0, xs0 - x0:xs1 - x0]
                        truth.append((y, x, s_ + f"|{mult}"))
                    truth = [tt for tt in truth]
                noisy = layer + (rng.standard_normal((H, W)) * np.sqrt(np.maximum(a, 0) * layer))
                fr = raw[t] + noisy
                pa = run_pre(fr[None])[0]
                pc = run_pre(gat(fr, a, b)[None])[0]
                det = detect_all(pa, pc, pad, inner, T, sep, sigma)
                ty = np.array([tt[0] for tt in truth])
                tx = np.array([tt[1] for tt in truth])
                row = {"lab": [tt[2] for tt in truth]}
                for lab in "abc":
                    (py, px), _, _ = det[lab]
                    (by, bx), _, _ = det0[lab]
                    row[lab] = near(ty, tx, py, px, MATCH)
                    row["base_" + lab] = near(ty, tx, by, bx, MATCH)
                inj.append(row)
        # summarise
        rec = {}
        for i, s in enumerate(STRATA):
            for mult in MULTS:
                key = f"{s}|{mult}"
                sel = [(row, np.array([l_ == key for l_ in row["lab"]])) for row in inj]
                nn = sum(int(m.sum()) for _, m in sel)
                if nn == 0:
                    continue
                cell_ = {"n": nn}
                for lab in "abc":
                    h = sum(int(row[lab][m].sum()) for row, m in sel) / nn
                    h0 = sum(int(row["base_" + lab][m].sum()) for row, m in sel) / nn
                    cell_[lab] = round((h - h0) / (1 - h0), 4) if h0 < 1 else None
                    cell_["raw_" + lab] = round(h, 4)
                    cell_["chance_" + lab] = round(h0, 4)
                rec[key] = cell_
        nf = len(pairs)
        summ = {
            "movie": name, "T": T, "sigma": sigma, "sep": sep, "link_px": link_r, "frames": pairs.tolist(),
            "gain": {"a": round(a, 4), "b": round(b, 3), "r2": round(r2, 4), "bins_mean": [round(v, 2) for v in gx],
                     "bins_var": [round(v, 3) for v in gv]},
            "area_px": area, "A_med": round(A_med, 2), "amp_p10_p50_p90": amp_summary,
            "marks_per_1000px": {lab: {s: round(1000 * marks[lab][s] / max(area[s] * nf, 1), 3) for s in STRATA} for lab in "abc"},
            "marks_per_frame": {lab: {s: round(marks[lab][s] / nf, 1) for s in STRATA} for lab in "abc"},
            "negfar_per_1000px": {lab: {s: round(1000 * negfar[lab][s] / max(farea[s], 1), 3) for s in STRATA} for lab in "abc"},
            "persist": {lab: {s: {"n": v[0], "p": round(v[1] / max(v[0], 1), 3), "p0": round(v[2] / max(v[0], 1), 3),
                                  "noise_share_upper": (round(1 - (v[1] - v[2]) / max(v[0] - v[2], 1), 3) if v[0] else None)}
                              for s, v in pers[lab].items()} for lab in "abc"},
            "recall": rec,
        }
        print(json.dumps(summ), flush=True)
        open(prefix + ".jsonl", "a").write(json.dumps(summ) + "\n")


if __name__ == "__main__":
    main()

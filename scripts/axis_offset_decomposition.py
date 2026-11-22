#!/usr/bin/env python
"""Decide whether an along-axis offset is a convention difference or a real error.

Scoring against the ISBI 2012 MICROTUBULE annotation gives an along-axis median of
-1.71 px with an across-axis median of 0.00 px. Read as accuracy that is alarming;
read correctly it is almost entirely a constant. This script is the evidence, and
it takes no position on trust: every number below is measured from the pixels.

Three quantities, per matched detection, on both the foreign dataset and our own
simulator so the comparison is like-for-like:

    A = along-axis (our detection - the annotated point)
    B = along-axis (local intensity maximum - the annotated point)
    A - B = how far our estimator sits behind the observable maximum

B involves no detector at all: it asks where the image is brightest along the
comet's own direction of travel. So B is a property of the *annotation*, and a
difference in B between two datasets is a difference in what they annotate.

Measured on the **first 25 frames** of ISBI snr 7 low density (2026-07-24). The
canonical whole-movie figures are the benchmark's — RMSE 1.756 -> 0.396 px, 77%
offset, `docs/DATA_WORKFLOW.md` §8; this default subset gives 1.786 -> 0.377 and
79%, which is the same conclusion from a tenth of the compute:

    ============================  ========  ========  ========
    dataset                              A         B      A-B
    ============================  ========  ========  ========
    ISBI (ref = challenge tip)      -1.737    -0.800   -0.937
    ours (ref = as_recorded max)    -0.589    -0.367   -0.222
    ============================  ========  ========  ========

Two separate causes, neither of them scatter:

1. **0.43 px of annotation convention.** The ISBI annotation sits 0.80 px ahead
   of the local intensity maximum; our ``as_recorded`` truth sits 0.37 px ahead
   of it. The two datasets mark different points on the same object, which is the
   distinction ``validate.score(position=...)`` exists to model.
2. **0.72 px of scale mismatch.** ``suggest_params`` measures a spot sigma of
   2.27 px on the ISBI imagery against 1.27 px on ours — the ISBI comets are
   1.8x broader. A windowed centroid on an asymmetric profile is pulled rearward
   in proportion to its window, so a broader comet moves the estimate further
   back. The estimator is landing where it is designed to land, on an object
   1.8x the width it was tuned for.

And the measurement that settles it: the offset's **MAD is 0.22 px around a
median of -1.74 px** — eight times smaller than its own magnitude. Error scatters
in proportion to itself; a bias does not. Removing the median drops RMSE by ~79%.

Debias both sides before comparing: our own synthetic presets go 0.60-1.05 px raw
to 0.34-0.76 px debiased (`examples/product_benchmark/benchmark_results_product.csv`,
the same `cli.track` path as the canonical ISBI figures above), since 27% to 42% of
our own headline RMSE is the same detector lag. That leaves 0.34-0.76 px of scatter
on ours against 0.40-0.76 px on the ISBI and EB1 references, and the gap between
our raw figures and a 1.76 px one is entirely which point the two datasets
annotate.

The high-density scenario is the control: same convention, same detector, more
crowding, MAD 0.32 px, and only 51% of its RMSE is offset. The EB1 splits are the
other control: along-axis ~0.00, and debiasing moves their RMSE by 0.002 px. So
this is a diagnostic, not a way to make any error look smaller.

Run:
    PYTHONPATH=python/src python scripts/axis_offset_decomposition.py
    PYTHONPATH=python/src python scripts/axis_offset_decomposition.py --frames 50
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

from mtrack import datasets                                    # noqa: E402
from mtrack.detect import detect_spots, suggest_params         # noqa: E402
from mtrack.synth import simulate                              # noqa: E402
from mtrack.types import Movie                                 # noqa: E402
from mtrack.validate import growth_axis_unit_vectors           # noqa: E402

#: Window for the local intensity maximum, in px along the axis. Wide enough to
#: contain any plausible convention difference, narrow enough that it cannot
#: wander onto a neighbouring comet.
FIT = np.arange(-3.0, 3.01, 0.1)

DEFAULT_DATASET = "zenodo-14043236-isbi-mt-snr7-low"


def bilinear(img: np.ndarray, y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Sample ``img`` at fractional coordinates. Sub-pixel matters here: the whole
    question is about offsets smaller than a pixel."""
    h, w = img.shape
    y = np.clip(y, 0, h - 1.001)
    x = np.clip(x, 0, w - 1.001)
    y0 = np.floor(y).astype(int)
    x0 = np.floor(x).astype(int)
    fy, fx = y - y0, x - x0
    return (
        img[y0, x0] * (1 - fy) * (1 - fx)
        + img[y0 + 1, x0] * fy * (1 - fx)
        + img[y0, x0 + 1] * (1 - fy) * fx
        + img[y0 + 1, x0 + 1] * fy * fx
    )


def local_max_offset(img: np.ndarray, y: float, x: float, uy: float, ux: float) -> float:
    """Where the intensity peaks along the axis, relative to ``(y, x)``."""
    prof = bilinear(img, y + FIT * uy, x + FIT * ux)
    k = int(np.argmax(prof))
    if 0 < k < len(prof) - 1:
        a, b, c = prof[k - 1], prof[k], prof[k + 1]
        d = a - 2.0 * b + c
        s = 0.5 * (a - c) / d if d else 0.0
    else:
        s = 0.0
    return float(FIT[k] + s * (FIT[1] - FIT[0]))


def measure(movie: Movie, points, axes, n_frames: int, radius: float = 3.0) -> dict:
    """A, B and across-axis residuals for every matched pair."""
    sug = suggest_params(movie)
    det = detect_spots(
        movie, sigma_px=sug["sigma_px"], threshold_snr=sug["threshold_snr"],
        min_separation_px=sug["min_separation_px"],
    )
    det_by_t = {int(t): g[["y_px", "x_px"]].to_numpy() for t, g in det.groupby("frame")}

    ref: dict[int, tuple[list, list]] = {}
    for k in range(len(points)):
        t = int(points["frame"].iloc[k])
        if t >= n_frames or not np.isfinite(axes[k, 0]):
            continue
        ref.setdefault(t, ([], []))
        ref[t][0].append((float(points["y_px"].iloc[k]), float(points["x_px"].iloc[k])))
        ref[t][1].append((float(axes[k, 0]), float(axes[k, 1])))

    A, B, C = [], [], []
    for t, (pts_l, vec_l) in ref.items():
        if t not in det_by_t:
            continue
        pts = np.array(pts_l)
        vecs = np.array(vec_l)
        d = det_by_t[t]
        cost = np.linalg.norm(pts[:, None, :] - d[None, :, :], axis=2)
        img = movie.frames[t].astype(np.float64)
        for a, b in zip(*linear_sum_assignment(cost)):
            if cost[a, b] > radius:
                continue
            uy, ux = vecs[a]
            dy = d[b, 0] - pts[a, 0]
            dx = d[b, 1] - pts[a, 1]
            A.append(dy * uy + dx * ux)
            C.append(-dy * ux + dx * uy)
            B.append(local_max_offset(img, pts[a, 0], pts[a, 1], uy, ux))
    return {
        "A": np.array(A), "B": np.array(B), "C": np.array(C),
        "sigma_px": sug["sigma_px"], "threshold_snr": sug["threshold_snr"],
        "n_detections": len(det),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--frames", type=int, default=25)
    args = ap.parse_args()

    try:
        movie = datasets.load(args.dataset, fetch_if_missing=False)
        gt = datasets.load_ground_truth(args.dataset)
    except Exception as exc:                                   # noqa: BLE001
        print(f"Could not load {args.dataset}: {exc}")
        print("Fetch it first:  bash scripts/fetch_test_data.sh")
        return 2
    if gt is None:
        print(f"{args.dataset} has no ground truth registered; nothing to decompose.")
        return 2

    n = min(args.frames, movie.n_frames)
    sub = Movie(frames=movie.frames[:n], calib=movie.calib, meta=movie.meta)
    foreign = measure(sub, gt.points, growth_axis_unit_vectors(gt.points), n)

    own_mv, own_gt = simulate(
        n_frames=n, height_px=512, width_px=512, n_microtubules=30, snr=7.0, seed=31
    )
    own = measure(own_mv, own_gt.points, growth_axis_unit_vectors(own_gt.points), n)

    print(f"{args.dataset}, first {n} frames, against our own simulator at the same SNR")
    print()
    print(f"{'':32s} {'A':>8s} {'B':>8s} {'A-B':>8s} {'sigma':>7s} {'n':>7s}")
    print("  A   = our detection - annotated point, along axis")
    print("  B   = local intensity maximum - annotated point, along axis (no detector)")
    print("  A-B = our estimator's lag behind the observable maximum")
    print()
    for label, r in ((args.dataset, foreign), ("our simulator (as_recorded)", own)):
        a, b = float(np.median(r["A"])), float(np.median(r["B"]))
        print(f"{label:32.32s} {a:+8.3f} {b:+8.3f} {a - b:+8.3f} "
              f"{r['sigma_px']:7.2f} {len(r['A']):7d}")

    a = foreign["A"]
    c = foreign["C"]
    med = float(np.median(a))
    mad = float(np.median(np.abs(a - med)))
    raw = float(np.sqrt(np.mean(a**2 + c**2)))
    deb = float(np.sqrt(np.mean((a - med) ** 2 + c**2)))
    print()
    print(f"along-axis  median {med:+.3f} px   MAD {mad:.3f} px "
          f"({abs(med) / mad:.1f}x its own scatter)")
    print(f"across-axis median {float(np.median(c)):+.3f} px   "
          f"MAD {float(np.median(np.abs(c - np.median(c)))):.3f} px")
    print(f"RMSE {raw:.3f} px raw -> {deb:.3f} px debiased "
          f"({100 * (1 - deb / raw):.0f}% of it was a constant)")
    print()
    conv = abs(float(np.median(foreign["B"])) - float(np.median(own["B"])))
    scale = abs((float(np.median(foreign["A"])) - float(np.median(foreign["B"])))
                - (float(np.median(own["A"])) - float(np.median(own["B"]))))
    print(f"of the {abs(med - float(np.median(own['A']))):.2f} px difference from our own simulator:")
    print(f"  {conv:.2f} px is where the two datasets put the annotated point")
    print(f"  {scale:.2f} px is our estimator on comets {foreign['sigma_px'] / own['sigma_px']:.1f}x broader")
    verdict = "systematic" if mad * 4 < abs(med) else "NOT clearly systematic"
    print()
    print(f"verdict: the offset is {verdict}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

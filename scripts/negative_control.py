#!/usr/bin/env python
"""Measure false positives against a biological negative control.

Every other false-positive number in this repo is measured against something
that could itself be wrong: a simulator we wrote, or another tracker's output.
This one is different. If a drug destroys the objects being detected, and the
detector keeps detecting them, those detections are false — and no reference
tracker had to be assumed correct to say so.

The control used here is nocodazole, which depolymerises microtubules. In a
movie where it is added partway through, comets are abundant before and
essentially gone after. The detection count after the drug is therefore a direct
false-positive signal, and its ratio to the count before is a threshold-selection
criterion grounded in biology rather than in noise statistics.

Run:
    PYTHONPATH=python/src python scripts/negative_control.py
    PYTHONPATH=python/src python scripts/negative_control.py --movie X.tif --event 59

Two honest caveats, stated because they bound what the number means:

* Nocodazole leaves a residual population of stable, drug-resistant
  microtubules. Post-drug truth is "near zero", not zero, so a small surviving
  count is expected and the target ratio below is not infinite.
* The post-drug field is not empty — depolymerised EB3 fills the cytoplasm with
  bright, textured, diffuse signal. So this measures false positives against
  *structured biological background*, which is the realistic failure mode and a
  harder test than blank background would be.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

#: Default control: EB3-GFP, nocodazole added midway. Cell type unstated at source.
#: Provenance, licence, calibration, and digest are authoritative in
#: data/registry.json under zenodo-4501412-eb3-timelapse.
DEFAULT_MOVIE = REPO / "data" / "eb3_timelapse.tif"

#: Ratio of pre-drug to post-drug detections we require of a usable threshold.
#: Not arbitrary: at a ratio of 2 the detector is finding half as many objects
#: after the objects were destroyed, which cannot be signal. 10 allows for the
#: residual stable-microtubule population while still demanding that most of the
#: detection count actually depend on the biology.
TARGET_RATIO = 10.0


def find_event_frame(counts: np.ndarray, edge: int = 8) -> int:
    """Locate the perturbation from the detection count alone.

    Deliberately reference-free: the drug frame is found from the data rather
    than read from the deposit, so the result does not depend on prose that has
    already been wrong once (see docs/REAL_DATA_RESULTS.md).

    Returns the frame with the steepest sustained drop — the largest difference
    between the mean of a trailing and a leading window.
    """
    n = len(counts)
    if n < 4 * edge:
        return n // 2
    best_frame, best_drop = n // 2, -np.inf
    for f in range(edge, n - edge):
        drop = counts[max(0, f - edge):f].mean() - counts[f:f + edge].mean()
        if drop > best_drop:
            best_frame, best_drop = f, drop
    return best_frame


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--movie", default=str(DEFAULT_MOVIE))
    parser.add_argument("--event", type=int, default=None,
                        help="perturbation frame; detected from the data if omitted")
    parser.add_argument("--thresholds", default="6,9,12,15,20,25,30")
    parser.add_argument("--settle", type=int, default=20,
                        help="frames to skip either side of the event while the drug acts")
    args = parser.parse_args()

    path = Path(args.movie)
    if not path.exists():
        print(f"Movie not found: {path}\n"
              f"Fetch it with:  bash scripts/fetch_test_data.sh", file=sys.stderr)
        return 1

    from mtrack import detect, io

    movie = io.load_movie(str(path))
    print(f"{path.name}: {movie.n_frames} frames, {movie.shape_yx[0]}x{movie.shape_yx[1]}, "
          f"calibration {movie.calib.source}")

    suggested = detect.suggest_params(movie)
    sigma = float(suggested["sigma_px"])
    auto = float(suggested["threshold_snr"])
    print(f"suggest_params: sigma {sigma:.2f} px, threshold_snr {auto:.2f}\n")

    thresholds = sorted({float(t) for t in args.thresholds.split(",")} | {auto})

    # One detection pass per threshold, counted per frame.
    per_frame: dict[float, np.ndarray] = {}
    for thr in thresholds:
        det = detect.detect_spots(movie, sigma_px=sigma, threshold_snr=thr)
        counts = np.zeros(movie.n_frames)
        if len(det):
            idx, n = np.unique(det["frame"].to_numpy().astype(int), return_counts=True)
            counts[idx] = n
        per_frame[thr] = counts

    event = args.event if args.event is not None else find_event_frame(per_frame[min(thresholds)])
    pre = slice(args.settle // 2, max(args.settle // 2 + 1, event - 4))
    post = slice(min(event + args.settle, movie.n_frames - 2), movie.n_frames)
    print(f"perturbation frame {event} of {movie.n_frames} "
          f"({'given' if args.event is not None else 'detected from the data'})")
    print(f"comparing frames {pre.start}-{pre.stop} (before) with "
          f"{post.start}-{post.stop} (after)\n")

    print(f"{'threshold':>10}  {'before/frame':>13}  {'after/frame':>12}  {'ratio':>8}   verdict")
    print("-" * 68)
    recommended = None
    for thr in thresholds:
        counts = per_frame[thr]
        before, after = counts[pre].mean(), counts[post].mean()
        ratio = before / after if after > 0 else float("inf")
        ok = ratio >= TARGET_RATIO
        if ok and recommended is None:
            recommended = thr
        mark = "" if ok else "  <-- survives the drug"
        auto_mark = "  (suggest_params)" if abs(thr - auto) < 1e-9 else ""
        ratio_s = "inf" if ratio == float("inf") else f"{ratio:.1f}x"
        print(f"{thr:>10.1f}  {before:>13.1f}  {after:>12.1f}  {ratio_s:>8}"
              f"{mark}{auto_mark}")

    print()
    auto_counts = per_frame[auto]
    auto_before, auto_after = auto_counts[pre].mean(), auto_counts[post].mean()
    auto_ratio = auto_before / auto_after if auto_after > 0 else float("inf")
    survives = 100.0 * auto_after / auto_before if auto_before else 0.0

    if auto_ratio < TARGET_RATIO:
        print(f"FINDING: suggest_params chose {auto:.1f}, where {survives:.0f}% of the "
              f"detection count\nsurvives destruction of the objects being detected "
              f"(ratio {auto_ratio:.1f}x, target {TARGET_RATIO:.0f}x).")
        if recommended is not None:
            print(f"A threshold of {recommended:.1f} reaches the target — "
                  f"roughly {recommended / auto:.1f}x more conservative.")
        print("\nsuggest_params sets the threshold at a noise-only floor, which is the\n"
              "right idea on a blank background and too permissive against structured\n"
              "cytoplasmic background.")
        return 2

    print(f"suggest_params chose {auto:.1f}, ratio {auto_ratio:.1f}x — passes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

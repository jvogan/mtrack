#!/usr/bin/env python
"""Estimate detection recall on a real movie, with no human annotation.

Every recall number this project has is measured against something we made or
something we borrowed: the ISBI simulator, or another tracker's output taken as
truth. Neither says how much of a *real* movie the detector is missing, and the
registry contains no hand-annotated real imagery, so the honest answer has been
"we do not know".

This gives a bounded answer instead. A frame's bright puncta are found directly
from the pixels, the bar for "bright" is calibrated against that frame's own
in-cell background rather than chosen by hand, and the detections are matched
against them. On cil-40366-eb1 frame 19 it reported 96 puncta and 25% recall at
tuned parameters versus 6% at defaults, which is the first recall figure here
that does not depend on a simulator.

Run:
    PYTHONPATH=python/src python scripts/detection_recall.py --result out/x.result.json
    PYTHONPATH=python/src python scripts/detection_recall.py --result out/x.result.json \\
        --frames 0,10,19 --json-out out/recall.json

Offline by design: the movie must already be cached, every load passes
``fetch_if_missing=False``, and nothing here reaches the network.

WHAT "REAL PUNCTUM" MEANS HERE, because the number is worthless without it:

  A pixel is counted as a punctum when it is a local maximum in a 5x5
  neighbourhood and its local contrast — brightest pixel in the central disc,
  minus the median of a surrounding annulus, divided by that annulus's robust
  sigma — is at or above the CONTRAST percentile of the same statistic measured
  at random points inside the cell. So the reference is "objects this frame's
  own background does not produce", not "microtubule tips".

Four caveats that bound what this can and cannot settle:

* It is not ground truth and cannot adjudicate a disagreement. A punctum with no
  detection may be a missed comet OR a bright thing that is not a comet — a
  stable microtubule bundle, an aggregate, an out-of-focus blob. Treat the recall
  figure as "fraction of bright objects the detector found", which upper-bounds
  how much real signal is being missed without proving any single miss.
* One frame cannot distinguish a comet from a static bright blob, because a comet
  is defined by motion. High recall here is necessary, not sufficient: this
  project has already shipped tracks that sat on genuinely bright puncta which
  never moved. Use scripts/track_plausibility.py for that half.
* Dim real comets fall below the bar and are absent from the reference entirely,
  so recall is measured against bright objects and is optimistic about faint
  ones. Lowering --contrast-percentile widens the reference and will lower recall.
* Detections not matching any punctum are reported, but are NOT a false-positive
  count: a detection sitting on a punctum just under the bar, or just outside
  --match-px, counts as unmatched. It is an upper bound on false positives.
* THE ADAPTIVE BAR IS NOT COMPARABLE ACROSS FRAMES WHOSE BACKGROUND DIFFERS.
  Recalibrating per frame is what makes a single frame's number meaningful, and
  it is exactly what breaks a before/after. Measured on the EB3 nocodazole movie:
  depolymerisation replaces sharp comets with a smooth bright lattice, the
  background's own contrast spread falls, the bar drops from 6.21 to 3.79, and
  the punctum reference inflates from 394 to 1540 — so post-treatment recall
  reads 0.9% for reasons that have nothing to do with the detector. Pass
  --contrast-bar to hold one bar across frames whenever the regimes differ, and
  quote the adaptive number only per frame.

A note on where recall is measured, learned the hard way: it varies enormously
WITHIN one frame. On EB3 frame 40 the leading edge scored 60.2% while the rest of
the same frame scored 21.4%, against 34.0% for the frame as a whole. Judging a
zoomed crop and generalising overstated it by more than double. Quote the
whole-frame number, or state the region.

The inside-versus-outside-cell question is deliberately NOT answered here;
scripts/detect_consistency.py owns that metric. The cell mask below exists only
to keep control sampling out of the dark exterior, where background statistics
would flatter any detector.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import scipy.ndimage as ndi

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

#: Radii of the contrast estimator, in pixels. The core is the punctum, the
#: annulus is its immediate neighbourhood. Chosen to bracket the detector's own
#: sigma_px (~1.3 on these movies) without reaching into neighbouring puncta.
CORE_R = 1.5
RING_INNER_R = 6.0
RING_OUTER_R = 10.0

#: Control points sampled inside the cell to calibrate the contrast bar. 4000 is
#: enough that the 99th percentile is stable to about +/-0.1 between seeds.
N_CONTROL = 4000

#: Fixed so two runs on the same input agree exactly.
SEED = 0

#: Fraction of the blurred intensity range above which a pixel counts as cell.
#: The mask only has to exclude the dark exterior, so it is deliberately crude.
CELL_LEVEL = 0.45
CELL_BLUR_PX = 51


def cell_mask(image: np.ndarray) -> np.ndarray:
    """Coarse interior mask, used only to place control points."""
    blurred = ndi.uniform_filter(image, size=CELL_BLUR_PX, mode="reflect")
    lo, hi = float(blurred.min()), float(blurred.max())
    return blurred > lo + CELL_LEVEL * (hi - lo)


def _disc_offsets(radius: float) -> tuple[np.ndarray, np.ndarray]:
    r = int(np.ceil(radius))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    keep = np.hypot(yy, xx) <= radius
    return yy[keep], xx[keep]


def _annulus_offsets(inner: float, outer: float) -> tuple[np.ndarray, np.ndarray]:
    r = int(np.ceil(outer))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    rad = np.hypot(yy, xx)
    keep = (rad >= inner) & (rad <= outer)
    return yy[keep], xx[keep]


def contrast_at(image: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
    """Local contrast at each (y, x); NaN where the annulus leaves the frame.

    Robust rather than mean-based: a neighbouring punctum inside the annulus
    would drag a mean background upwards and quietly deflate the contrast of the
    punctum being measured.
    """
    h, w = image.shape
    core_dy, core_dx = _disc_offsets(CORE_R)
    ring_dy, ring_dx = _annulus_offsets(RING_INNER_R, RING_OUTER_R)
    margin = int(np.ceil(RING_OUTER_R))

    out = np.full(ys.shape, np.nan, dtype=float)
    inside = (ys >= margin) & (xs >= margin) & (ys < h - margin) & (xs < w - margin)
    if not np.any(inside):
        return out

    yi, xi = ys[inside].astype(int), xs[inside].astype(int)
    core = image[yi[:, None] + core_dy[None, :], xi[:, None] + core_dx[None, :]]
    ring = image[yi[:, None] + ring_dy[None, :], xi[:, None] + ring_dx[None, :]]
    background = np.median(ring, axis=1)
    sigma = 1.4826 * np.median(np.abs(ring - background[:, None]), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        value = (core.max(axis=1) - background) / sigma
    value[sigma <= 0] = np.nan
    out[inside] = value
    return out


def find_puncta(image: np.ndarray, threshold: float, match_px: float
                ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Local maxima at or above `threshold` contrast, thinned to one per object."""
    peak = image >= ndi.maximum_filter(image, size=5, mode="reflect")
    ys, xs = np.nonzero(peak)
    values = contrast_at(image, ys, xs)
    keep = np.isfinite(values) & (values >= threshold)
    ys, xs, values = ys[keep], xs[keep], values[keep]

    # Brightest first, then suppress anything within match_px of a kept peak, so
    # one elongated comet cannot be counted as several puncta.
    order = np.argsort(-values)
    kept_y: list[int] = []
    kept_x: list[int] = []
    kept_v: list[float] = []
    for i in order:
        y, x, v = int(ys[i]), int(xs[i]), float(values[i])
        if kept_y:
            d = np.hypot(np.array(kept_y) - y, np.array(kept_x) - x)
            if float(d.min()) <= match_px:
                continue
        kept_y.append(y)
        kept_x.append(x)
        kept_v.append(v)
    return np.array(kept_y), np.array(kept_x), np.array(kept_v)


def evaluate_frame(image: np.ndarray, det_y: np.ndarray, det_x: np.ndarray,
                   percentile: float, match_px: float, rng: np.random.Generator,
                   fixed_bar: float | None = None) -> dict:
    mask = cell_mask(image)
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        raise SystemExit("the cell mask is empty; this frame has no interior to sample")
    take = rng.choice(ys.size, size=int(min(N_CONTROL, ys.size)), replace=False)
    control = contrast_at(image, ys[take], xs[take])
    control = control[np.isfinite(control)]
    adaptive = float(np.percentile(control, percentile))
    threshold = adaptive if fixed_bar is None else float(fixed_bar)

    py, px, pv = find_puncta(image, threshold, match_px)
    det_c = contrast_at(image, np.round(det_y).astype(int), np.round(det_x).astype(int))
    det_c = det_c[np.isfinite(det_c)]

    if py.size and det_y.size:
        dist = np.hypot(py[:, None] - det_y[None, :], px[:, None] - det_x[None, :])
        hit = int(np.sum(dist.min(axis=1) <= match_px))
        unmatched = int(np.sum(dist.min(axis=0) > match_px))
    else:
        hit, unmatched = 0, int(det_y.size)

    return {
        "puncta": int(py.size),
        "detections": int(det_y.size),
        "matched": hit,
        "recall": (hit / py.size) if py.size else None,
        "unmatched_detections": unmatched,
        "contrast_threshold": round(threshold, 3),
        "contrast_threshold_adaptive": round(adaptive, 3),
        "bar_source": "fixed" if fixed_bar is not None else "adaptive",
        "control_median_contrast": round(float(np.median(control)), 3),
        "detection_median_contrast": (round(float(np.median(det_c)), 3) if det_c.size else None),
        "cell_fraction_of_field": round(float(mask.mean()), 3),
    }


def load_frames(result: dict, movie_arg: str | None, dataset_arg: str | None) -> np.ndarray:
    """Get the pixels the result was computed from, refusing a mismatch."""
    from mtrack import datasets, io  # imported here so --help needs no deps

    source = result.get("source") or {}
    if dataset_arg:
        movie = datasets.load(dataset_arg, fetch_if_missing=False)
        frames = np.asarray(movie.frames)
        digest = movie.meta.sha256
    else:
        path = Path(movie_arg) if movie_arg else Path(source.get("path", ""))
        if not path.exists():
            raise SystemExit(
                f"movie not found: {path or '<no path in result>'}\n"
                "The result records the absolute path of the machine that produced it, so "
                "pass --movie PATH or --dataset ID when running elsewhere."
            )
        movie = io.load_movie(path)
        frames = np.asarray(movie.frames)
        digest = movie.meta.sha256

    expected = source.get("sha256")
    if expected and digest and expected != digest:
        raise SystemExit(
            "movie digest does not match the one recorded in the result:\n"
            f"  result: {expected}\n  loaded: {digest}\n"
            "Measuring recall against different pixels than were tracked is worse than "
            "not measuring it. Pass the movie the result came from."
        )
    return frames


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Estimate detection recall against bright puncta found in the pixels.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="The reference is operational, not ground truth. Read the module docstring "
               "for exactly what is counted and the four caveats that bound it.",
    )
    ap.add_argument("--result", required=True, type=Path,
                    help="mtrack result JSON (supplies the detections and the source digest)")
    ap.add_argument("--movie", help="movie file, if the path recorded in the result is not local")
    ap.add_argument("--dataset", help="registry dataset id to load offline instead of a file")
    ap.add_argument("--frames", default="",
                    help="comma-separated frame indices (default: 5 spread through the result)")
    ap.add_argument("--frame-offset", type=int, default=0,
                    help="add this to each result frame index to reach the movie frame; needed "
                         "when the result was computed on a frame range that did not start at 0, "
                         "which the result JSON does not record (default: 0)")
    ap.add_argument("--match-px", type=float, default=4.0,
                    help="a detection matches a punctum within this distance (default: 4)")
    ap.add_argument("--contrast-percentile", type=float, default=99.0,
                    help="percentile of in-cell background contrast used as the bar for "
                         "'bright punctum'; lower widens the reference (default: 99)")
    ap.add_argument("--contrast-bar", type=float,
                    help="hold this absolute contrast bar for every frame instead of "
                         "recalibrating per frame; REQUIRED for a before/after across frames "
                         "whose background regimes differ, because the adaptive bar moves with "
                         "the background and makes the two numbers incomparable")
    ap.add_argument("--json-out", type=Path, help="also write the per-frame records here")
    args = ap.parse_args()

    result = json.loads(args.result.read_text())
    detections = result.get("detections") or []
    if not detections:
        raise SystemExit("this result carries no detections; re-run tracking with them retained")

    frames = load_frames(result, args.movie, args.dataset)
    det_frames = sorted({int(d["frame"]) for d in detections})
    if args.frames:
        wanted = [int(f) for f in args.frames.split(",")]
    else:
        idx = np.linspace(0, len(det_frames) - 1, num=min(5, len(det_frames)))
        wanted = [det_frames[int(round(i))] for i in idx]

    n_movie = frames.shape[0]
    if n_movie > (result.get("source") or {}).get("n_frames", n_movie) and args.frame_offset == 0:
        print(f"note: the movie has {n_movie} frames but the result covers "
              f"{(result.get('source') or {}).get('n_frames')}; if the result began at a frame "
              f"other than 0, pass --frame-offset or every number below is misaligned\n")

    rng = np.random.default_rng(SEED)
    print(f"{'frame':>6} {'puncta':>7} {'detns':>6} {'matched':>8} {'recall':>7} "
          f"{'unmatched':>10} {'bar':>6} {'bg':>6} {'det':>6}")
    records = []
    for f in wanted:
        movie_frame = f + args.frame_offset
        if not 0 <= movie_frame < n_movie:
            raise SystemExit(f"frame {f} + offset {args.frame_offset} is outside the movie")
        here = [d for d in detections if int(d["frame"]) == f]
        rec = evaluate_frame(
            np.asarray(frames[movie_frame], dtype=float),
            np.array([d["y_px"] for d in here], dtype=float),
            np.array([d["x_px"] for d in here], dtype=float),
            args.contrast_percentile, args.match_px, rng, args.contrast_bar,
        )
        rec["frame"] = f
        rec["movie_frame"] = movie_frame
        records.append(rec)
        recall = f"{rec['recall'] * 100:5.1f}%" if rec["recall"] is not None else "    --"
        print(f"{f:>6} {rec['puncta']:>7} {rec['detections']:>6} {rec['matched']:>8} "
              f"{recall:>7} {rec['unmatched_detections']:>10} "
              f"{rec['contrast_threshold']:>6.2f} {rec['control_median_contrast']:>6.2f} "
              f"{(rec['detection_median_contrast'] or float('nan')):>6.2f}")

    puncta = sum(r["puncta"] for r in records)
    matched = sum(r["matched"] for r in records)
    dets = sum(r["detections"] for r in records)
    print(f"\npooled over {len(records)} frame(s): {matched} of {puncta} bright puncta found "
          f"= {matched / puncta * 100:.1f}% recall" if puncta else "\nno puncta found")
    print(f"{dets} detections, {sum(r['unmatched_detections'] for r in records)} unmatched "
          f"(an upper bound on false positives, not a count of them)")
    if args.contrast_bar is not None:
        print(f"bar held fixed at {args.contrast_bar:g} for every frame; the adaptive bar each "
              "frame would have chosen is in the JSON as contrast_threshold_adaptive.")
    print("'bar' is the contrast a punctum must reach, set at the "
          f"{args.contrast_percentile:g}th percentile of in-cell background; "
          "'bg'/'det' are median contrasts of background and of detections.")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({
            "result": str(args.result),
            "settings": {
                "match_px": args.match_px,
                "contrast_percentile": args.contrast_percentile,
                "contrast_bar_fixed": args.contrast_bar,
                "frame_offset": args.frame_offset,
                "core_r": CORE_R, "ring_r": [RING_INNER_R, RING_OUTER_R],
                "n_control": N_CONTROL, "seed": SEED,
            },
            "frames": records,
        }, indent=2) + "\n")
        print(f"wrote {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

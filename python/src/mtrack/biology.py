"""The measurements a cell biologist reads from an EB-comet movie.

:func:`measure` turns a tracking result (and, when given, its movie) into the
numbers a methods section and a figure report: growth speed, growth lifetime
and length per growth segment, comet density, the rate at which new comets
appear, the comet-disappearance rate, the direction of growth, and growth
speed in the cell body against the processes. Each entry carries its
definition, unit, n, a spread or 95% interval, and, when the data cannot
support it, ``value=None`` with a ``not_measurable`` reason.

Definitions and conventions are in ``docs/SCIENCE.md`` section 7. Nothing here
changes a number the tracking result already stores: the growth speed and the
disappearance rate are read from the same segments and counts that
``summary`` holds, and only their intervals are new.

Intervals on per-segment statistics resample tracks, not segments (a cluster
bootstrap), because segments of one track are not independent. Rates of
counted events use the Garwood Poisson interval on the count. Its 95% coverage
holds only for a count over a fixed exposure whose endings are independent
(97.95% for 100 one-frame trials at a 25% ending chance); endings that come together, as when
comets end in step, can fall outside it (53.18% in one check).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np

__all__ = [
    "BIOLOGY_SCHEMA",
    "cell_mask_from_movie",
    "cell_outline",
    "check_outline",
    "find_cell_body",
    "measure",
    "format_table",
    "summary_figure",
    "figure_paths",
    "robustness_line",
    "write_document",
]

BIOLOGY_SCHEMA = "mtrack.biology.v1"
N_BOOT = 2000
#: A growth segment counts as moving along the cell (away or towards the cell
#: body) when its change in distance-along-the-cell is at least this fraction
#: of its straight-line length. Below it the segment runs across the process.
ALONG_FRACTION = 0.5
AWAY_LABEL = "Share of growth segments in processes heading away from the cell body"
#: Cell-body zone: within this many cell-body radii of its centre.
BODY_ZONE_RADII = 1.5
#: Processes: cell pixels outside the body zone and thinner than this fraction
#: of the cell-body radius.
PROCESS_THICKNESS_FRACTION = 0.5
#: The cell has elongated processes when they hold this share of its area.
MIN_PROCESS_AREA_FRACTION = 0.10
#: Tracked against true growth lifetime on simulated movies at the demo neurons'
#: settings (0.147 µm/px, 1 s, 61 frames, SNR 5, 2026-11-16): -10% at 2.7
#: comets per 100 µm², -30% at 29 (neuron-like).
#: Length: -11% and -32%. Tracked density there: 15 of 29 per 100 µm².
TRACKED_LIFETIME_SHORT_PCT = {"sparse": -10, "neuron_like": -30}
#: Detection-based density against simulator truth at the demo neurons' settings,
#: comets confined to a cell of 15% of the field (two seeds each, 2026-11-16):
#: +4% at 2.7, -7 to -9% at 29 (neuron-like), -15 to
#: -16% at 48 comets per 100 µm². With comets over the whole field the detector's
#: noise estimate rises with them and recall falls: -37% at 29.
DENSITY_VALIDATION = ("on simulated neuron-like movies it read +4% at 3, -7 to -9% at 29 and "
                      "-15% at 48 comets per 100 µm²")
#: Detections per frame per 100 µm² of the whole field above which the detector's
#: noise estimate is set by the comets themselves (simulated: 4-8 read within 10%,
#: 18 read 37% low); density is then not measured.
MAX_FIELD_DETECTIONS_PER_100UM2 = 10.0
#: One line under the table and the figure: what "tracked" lifetime and length mean.
TRACKED_NOTE = ("Tracked lifetime and length end when a comet crosses, blurs, fades or leaves focus: "
                "30% short in one simulation of neuron-like density.")
_TRACK_END = ("A track ends when its comet fades, leaves the focal plane or the field, or "
              "crosses or blurs into another comet, so on a dense movie it ends before the "
              "microtubule stops growing: in one simulation of a neuron-like movie (29 comets "
              "per 100 µm²) the tracked value was 30% short of the true one, 10% at low density.")
#: Rows that count detections per area, so noise-only marks in bright cytoplasm
#: (params.detect.noise_by_brightness) raise them. Rows from kept tracks
#: or speeds carry no noise note: the growth rate moved 2.5% without those marks.
DETECTION_COUNT_ROWS = ("comet_density",)
#: Why each row built on the growth rate is withheld when QC withholds the rate.
#: Every such row's JSON and CSV entry keeps it; the printed table states it on
#: the first of those rows and points the others back to it.
GROWTH_WITHHELD = "QC withheld the growth rate for this movie"
GROWTH_WITHHELD_AGAIN = "with the growth rate"


def noise_caveat(pct: int) -> str:
    """The note a detection-count row carries: 9 words."""
    return f"up to {int(pct):d}% of marks in bright regions are noise"


def noise_share_pct(params: Any) -> Optional[int]:
    """N for :func:`noise_caveat`, or None when the share is not to be stated.

    Whether to state it is :func:`mtrack.trust.mark_noise_clause`'s rule (its
    share and mark minimums; no share is recorded under drift correction).
    """
    from .trust import mark_noise_clause

    params = params if isinstance(params, Mapping) else None
    if not mark_noise_clause(params):
        return None
    share = params["detect"]["noise_by_brightness"]["strata"]["bright"]["noise_share_at_most"]
    return int(round(100 * float(share)))


def noise_bound_pct(params: Any) -> Optional[float]:
    """The bright-region noise bound in percent whenever it rests on enough marks,
    including a share under the note's 10% minimum; None when not recorded.

    A comparison of densities needs every movie's bound, stated or not.
    """
    from .trust import MARK_NOISE_MIN_MARKS

    try:
        bright = params["detect"]["noise_by_brightness"]["strata"]["bright"]
        share, marks = float(bright["noise_share_at_most"]), int(bright["n_marks"])
    except (KeyError, TypeError, ValueError):
        return None
    return 100.0 * share if math.isfinite(share) and marks >= MARK_NOISE_MIN_MARKS else None


# --------------------------------------------------------------------------- #
# Small statistics helpers
# --------------------------------------------------------------------------- #


def _poisson_ci(k: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact (Garwood) two-sided interval for a Poisson count."""
    from scipy.stats import chi2

    lo = 0.0 if k == 0 else float(chi2.ppf(alpha / 2, 2 * k) / 2)
    hi = float(chi2.ppf(1 - alpha / 2, 2 * k + 2) / 2)
    return lo, hi


def _iqr(values: np.ndarray) -> Optional[list[float]]:
    if values.size == 0:
        return None
    q1, q3 = np.percentile(values, [25, 75])
    return [float(q1), float(q3)]


def _weighted_medians(sorted_values: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Row-wise median of values repeated by integer ``weights`` (n_boot, n_values).

    Equal to ``np.median`` of the expanded sample: the middle value for an odd
    total, the mean of the two middle values for an even one.
    """
    cum = np.cumsum(weights, axis=1)
    half = cum[:, -1:] / 2.0
    top = sorted_values.size - 1
    lo = np.minimum((cum < half).sum(axis=1), top)
    hi = np.minimum((cum <= half).sum(axis=1), top)
    return (sorted_values[lo] + sorted_values[hi]) / 2.0


def _cluster_bootstrap_median(
    values: np.ndarray, groups: np.ndarray, seed: int = 0, n_boot: int = N_BOOT,
) -> Optional[list[float]]:
    """95% percentile interval for the median, resampling whole tracks."""
    if values.size < 2:
        return None
    order = np.argsort(values, kind="stable")
    v = values[order]
    g = groups[order]
    uniq, inverse = np.unique(g, return_inverse=True)
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, uniq.size, size=(n_boot, uniq.size))
    counts = np.zeros((n_boot, uniq.size), dtype=np.float64)
    rows = np.repeat(np.arange(n_boot), uniq.size)
    np.add.at(counts, (rows, picks.ravel()), 1.0)
    med = _weighted_medians(v, counts[:, inverse])
    lo, hi = np.percentile(med, [2.5, 97.5])
    return [float(lo), float(hi)]


def _cluster_bootstrap_fraction(
    hits: np.ndarray, groups: np.ndarray, seed: int = 0, n_boot: int = N_BOOT,
) -> Optional[list[float]]:
    """95% percentile interval for a proportion, resampling whole tracks."""
    if hits.size < 2:
        return None
    uniq, inverse = np.unique(groups, return_inverse=True)
    per_hits = np.bincount(inverse, weights=hits.astype(float), minlength=uniq.size)
    per_n = np.bincount(inverse, minlength=uniq.size).astype(float)
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, uniq.size, size=(n_boot, uniq.size))
    num = per_hits[picks].sum(axis=1)
    den = per_n[picks].sum(axis=1)
    frac = num / np.maximum(den, 1.0)
    lo, hi = np.percentile(frac, [2.5, 97.5])
    return [float(lo), float(hi)]


def _rayleigh_p(n: int, r: float) -> Optional[float]:
    """Rayleigh test of uniformity (Zar, Biostatistical Analysis, eq. 27.4)."""
    if n < 2:
        return None
    rn = r * n
    p = math.exp(math.sqrt(1 + 4 * n + 4 * (n * n - rn * rn)) - (1 + 2 * n))
    return float(min(1.0, max(0.0, p)))


def _entry(
    name: str, label: str, unit: str, definition: str, *,
    value: Optional[float] = None, n: Optional[Mapping[str, int]] = None,
    spread: Optional[Mapping[str, Any]] = None, interval: Optional[Sequence[float]] = None,
    not_measurable: Optional[str] = None, extra: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "label": label,
        "value": None if value is None or not math.isfinite(value) else float(value),
        "unit": unit,
        "definition": definition,
        "n": dict(n or {}),
        "spread": dict(spread) if spread else None,
        "ci95": None if interval is None else [float(interval[0]), float(interval[1])],
        "not_measurable": not_measurable,
    }
    if out["value"] is None and not_measurable is None:
        out["not_measurable"] = "no value could be computed"
    if extra:
        out.update(extra)
    return out


# --------------------------------------------------------------------------- #
# Cell outline and cell body
# --------------------------------------------------------------------------- #


#: Outline check (docs/SCIENCE.md §7, "The cell outline"). Comets are made only
#: in the cell, so an outline is trusted when comets reach nearly all of it and
#: almost none are found outside it.
OUTLINE_REACH_UM = 1.0
#: Share of the outline within OUTLINE_REACH_UM of a detection, at any frame.
MIN_OUTLINE_COVERAGE = 0.80
#: Share of detections farther than OUTLINE_REACH_UM outside the outline, and
#: their density there as a share of the density inside. Both are needed: a
#: missing process is a large share at a low density (the background is large),
#: and an outline drawn around the busiest part of a field full of comets is a
#: small share at a high density.
MAX_OUTSIDE_SHARE = 0.05
MAX_OUTSIDE_DENSITY_RATIO = 0.05
#: Share of detections whose pixel lies inside the outline: density counts only
#: these, so the 1 µm tolerance of the outside tests cannot hide a count lost at
#: the edge (demo neurons: 94-99%).
MIN_INSIDE_SHARE = 0.90
#: The whole field replaces an outline only when the outline already covers this
#: share of the field: comets everywhere around a small bright cell are other
#: cells or clutter, not a cell that fills the view (demo neurons: 8-16%; the
#: crowded preset's outline: 49%).
MIN_OUTLINE_FIELD_FOR_FALLBACK = 0.3
#: The illumination background is the time average's minimum over this window,
#: then averaged over it: wider than a neuron's cell body, so the cell does not
#: lift its own background.
BACKGROUND_WINDOW_UM = 20.0


def _detection_hits(detections: Any, shape: tuple[int, int]) -> Optional[np.ndarray]:
    """``(frame, y, x)`` rows (array or table) as integer pixel rows, or None."""
    if detections is None:
        return None
    if hasattr(detections, "columns"):
        if detections.empty or not {"frame", "y_px", "x_px"} <= set(detections.columns):
            return None
        arr = np.c_[detections["frame"].to_numpy(float), detections["y_px"].to_numpy(float),
                    detections["x_px"].to_numpy(float)]
    else:
        arr = np.asarray(detections, dtype=float).reshape(-1, 3)
    arr = arr[np.isfinite(arr).all(axis=1)]
    if not arr.size:
        return None
    h, w = shape
    yi = np.clip(np.round(arr[:, 1]).astype(int), 0, h - 1)
    xi = np.clip(np.round(arr[:, 2]).astype(int), 0, w - 1)
    return np.c_[arr[:, 0].astype(int), yi, xi]


def check_outline(mask: np.ndarray, detections: Any, pixel_size_um: float,
                  imaged: Optional[np.ndarray] = None, *, spots: Optional[str] = None) -> dict[str, Any]:
    """Whether the comets agree with an outline: they reach it all and stay inside it.

    ``coverage`` is the share of the outline within 1 µm of a detection in any
    frame (an outline that takes in background has parts no comet reaches);
    ``outside_share`` is the share of detections more than 1 µm outside the
    outline, and ``outside_density_ratio`` their density there over the density
    inside (an outline that misses cell leaves comets outside). Trusted when
    coverage >= 0.80, both outside measures are <= 0.05, and at least 90% of
    detections fall on outline pixels (the ones density counts). ``spots`` names
    the detector that supplied the detections: spots outside the outline may then
    be its false spots, and the reason says so.
    """
    mask = np.asarray(mask, dtype=bool)
    out: dict[str, Any] = {"trusted": False, "reason": None, "coverage": None, "outside_share": None,
                           "outside_density_ratio": None, "n_detections": 0}
    hits = _detection_hits(detections, mask.shape)
    if hits is None:
        out["reason"] = "no detections to check it against"
        return out
    from scipy import ndimage as ndi

    imaged = np.ones(mask.shape, bool) if imaged is None else np.asarray(imaged, dtype=bool)
    reach = max(1.0, OUTLINE_REACH_UM / float(pixel_size_um))
    seen = np.zeros(mask.shape, bool)
    seen[hits[:, 1], hits[:, 2]] = True
    near_comet = ndi.distance_transform_edt(~seen) <= reach
    coverage = float((near_comet & mask).sum() / max(int(mask.sum()), 1))
    outside = imaged & ~mask & (ndi.distance_transform_edt(~mask) > reach)
    inside_n = int(mask[hits[:, 1], hits[:, 2]].sum())
    outside_n = int(outside[hits[:, 1], hits[:, 2]].sum())
    d_in = inside_n / max(int(mask.sum()), 1)
    d_out = outside_n / int(outside.sum()) if outside.any() else 0.0
    # No comet inside: the ratio is undefined; null in JSON (no infinity there).
    ratio = d_out / d_in if d_in > 0 else None
    share_out = outside_n / int(hits.shape[0])
    share_in = inside_n / int(hits.shape[0])
    out.update({"coverage": round(coverage, 4), "outside_share": round(share_out, 4),
                "inside_share": round(share_in, 4),
                "outside_density_ratio": None if ratio is None else round(ratio, 4),
                "n_detections": int(hits.shape[0]), "n_detections_inside": inside_n,
                "n_detections_outside": outside_n})
    if not mask.any() or inside_n == 0:
        out["reason"] = "no comet lies inside it"
    elif coverage < MIN_OUTLINE_COVERAGE:
        out["reason"] = f"comets reach only {coverage:.0%} of it, so it takes in background"
    elif share_out > MAX_OUTSIDE_SHARE:
        out["reason"] = (f"{share_out:.0%} of the spots from {spots} lie outside it, so they are "
                         "false or it misses cell" if spots else
                         f"{share_out:.0%} of comets lie outside it, so it misses cell")
    elif ratio > MAX_OUTSIDE_DENSITY_RATIO:
        out["reason"] = (f"spots from {spots} outside it reach {ratio:.0%} of the density inside, "
                         "so they are false or it misses cell" if spots else
                         f"comets outside it reach {ratio:.0%} of the density inside, so it misses cell")
    elif share_in < MIN_INSIDE_SHARE:
        out["reason"] = f"only {share_in:.0%} of comets fall inside it, so its edge cuts through them"
    else:
        out["trusted"] = True
    return out


def cell_outline(mean: np.ndarray, imaged: np.ndarray, pixel_size_um: float, *,
                 detections: Any = None, blocks: Any = None,
                 spots: Optional[str] = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Estimate the cell outline from the movie's time average and check it against the
    comets.

    Subtract an illumination background estimated by a 20 µm minimum filter followed
    by a 20 µm average. Log-scale the smoothed result and apply Otsu's threshold. Fill
    a hole if its area is under 4 µm² or its comet density is at least a quarter of
    the cell's. Drop specks under 4 µm².

    When ``detections`` are supplied, check the outline with :func:`check_outline`.
    Use the whole field if the outline covers at least 30% of it and the comets
    outside the outline extend throughout the field.
    """
    from scipy import ndimage as ndi
    from skimage.filters import threshold_otsu

    del blocks  # reserved: outline stability over the movie is not yet a test
    px = float(pixel_size_um)
    mean = np.asarray(mean, dtype=np.float32)
    imaged = np.asarray(imaged, dtype=bool)
    if not imaged.any():
        return np.zeros(mean.shape, dtype=bool), {"method": "no pixel changes over time", "threshold": None,
                                                  "trusted": False, "untrusted_reason": "no pixel changes over time"}
    sigma = max(1.0, 0.3 / px)
    smooth = ndi.gaussian_filter(np.where(imaged, mean, float(np.median(mean[imaged]))), sigma)
    window = max(3, int(round(BACKGROUND_WINDOW_UM / px)) | 1)
    background = ndi.uniform_filter(ndi.minimum_filter(smooth, size=window, mode="reflect"),
                                    size=window, mode="reflect")
    lifted = np.log1p(np.maximum(smooth - background, 0.0))
    info: dict[str, Any] = {
        "method": "Otsu threshold on the log of the 0.3 µm-smoothed time average less its 20 µm background",
        "smoothing_sigma_px": round(sigma, 3),
        "padding_pixels": int((~imaged).sum()),
    }
    hits = _detection_hits(detections, mean.shape)
    if float(lifted[imaged].max()) <= float(lifted[imaged].min()):
        mask = imaged.copy()
        info["method"] = "flat image; every imaged pixel taken as cell"
    else:
        raw = (lifted > float(threshold_otsu(lifted[imaged]))) & imaged
        holes, n_holes = ndi.label(ndi.binary_fill_holes(raw) & ~raw)
        mask = raw.copy()
        if n_holes:
            sizes = np.bincount(holes.ravel(), minlength=n_holes + 1)
            fill = sizes * px * px < 4.0
            if hits is not None and raw.any():
                per_hole = np.bincount(holes[hits[:, 1], hits[:, 2]], minlength=n_holes + 1)
                cell_density = raw[hits[:, 1], hits[:, 2]].sum() / raw.sum()
                fill |= per_hole / np.maximum(sizes, 1) >= 0.25 * cell_density
            fill[0] = False
            mask |= fill[holes]
        labels, n = ndi.label(mask)
        if n:
            sizes = np.bincount(labels.ravel())[1:]
            keep = np.flatnonzero(sizes >= 4.0 / px ** 2) + 1
            mask = np.isin(labels, keep)
    check = check_outline(mask, hits, px, imaged, spots=spots)
    if (hits is not None and not check["trusted"] and check["outside_share"] is not None
            and float(mask.sum()) >= MIN_OUTLINE_FIELD_FOR_FALLBACK * float(imaged.sum())
            and (check["outside_share"] > MAX_OUTSIDE_SHARE
                 or check["outside_density_ratio"] is None
                 or check["outside_density_ratio"] > MAX_OUTSIDE_DENSITY_RATIO)):
        whole = check_outline(imaged, hits, px, imaged, spots=spots)
        if whole["trusted"]:
            mask, check = imaged.copy(), whole
            info["method"] = ("the whole imaged field: comets are found throughout it, so the cell "
                              "fills the field")
    info.update({"fraction_of_field": round(float(mask.mean()), 4),
                 "check": check, "trusted": bool(check["trusted"]),
                 "untrusted_reason": None if check["trusted"] else check["reason"]})
    return mask, info


def cell_mask_from_movie(frames: np.ndarray, pixel_size_um: float, *, detections: Any = None,
                         spots: Optional[str] = None) -> tuple[np.ndarray, dict[str, Any]]:
    """The pixels that are cell, from the movie's time average (:func:`cell_outline`).

    EB proteins fill the cytoplasm at a low level, so the time average of an
    EB movie outlines the cell, comets included. Pixels that never change are
    padding, not cell or background.
    """
    stack = np.asarray(frames, dtype=np.float32)
    if stack.ndim == 2:
        stack = stack[None]
    imaged = stack.max(axis=0) > stack.min(axis=0) if stack.shape[0] > 1 else np.ones(stack.shape[1:], bool)
    return cell_outline(stack.mean(axis=0), imaged, pixel_size_um, detections=detections, spots=spots)


def find_cell_body(
    mask: np.ndarray, pixel_size_um: float, cell_body_yx: Optional[Sequence[float]] = None,
) -> dict[str, Any]:
    """Locate the cell body and the processes in a cell mask.

    The cell body is a thick part of the cell: of the local maxima of the
    distance to the cell edge that reach half the largest, the one with the
    shortest mean path inside the cell to the rest of it, with that distance as
    its radius. A given ``cell_body_yx`` overrides the centre.
    Processes are cell pixels outside 1.5 body radii that are thinner than
    half the body radius. The body cannot be placed when it touches the image
    edge (it may lie outside the field) or when the field holds no cell.
    """
    from scipy import ndimage as ndi

    mask = np.asarray(mask, dtype=bool)
    h, w = mask.shape
    out: dict[str, Any] = {"found": False, "source": None, "centre_yx": None,
                           "radius_um": None, "reason": None,
                           "process_area_fraction": None, "has_processes": False}
    if not mask.any():
        out["reason"] = "no cell was found in the field"
        return out
    edt = ndi.distance_transform_edt(np.pad(mask, 1, constant_values=False))[1:-1, 1:-1]
    if cell_body_yx is not None:
        cy, cx = float(cell_body_yx[0]), float(cell_body_yx[1])
        iy, ix = int(round(min(max(cy, 0), h - 1))), int(round(min(max(cx, 0), w - 1)))
        radius = float(edt[iy, ix]) if mask[iy, ix] else 0.0
        if radius <= 0:
            out["reason"] = "the given cell-body point lies outside the cell outline"
            return out
        out["source"] = "given"
    else:
        iy, ix = _central_thick_point(mask, edt)
        radius = float(edt[iy, ix])
        cy, cx = float(iy), float(ix)
        edge = min(iy, ix, h - 1 - iy, w - 1 - ix)
        if float(mask.mean()) > 0.9:
            out["reason"] = (f"the cell fills {mask.mean():.0%} of the field, so its body and "
                             "outline lie outside the view; give the cell-body position")
            return out
        if edge <= radius + 1:
            out["reason"] = ("the thickest part of the cell touches the image edge, so the "
                             "cell body may lie outside the field; give its position")
            out["centre_yx"] = [cy, cx]
            out["radius_um"] = radius * pixel_size_um
            return out
        out["source"] = "thickest part of the cell outline"
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.hypot(yy - cy, xx - cx)
    body = mask & (dist <= BODY_ZONE_RADII * radius)
    processes = mask & ~body & (edt < PROCESS_THICKNESS_FRACTION * radius)
    frac = float(processes.sum() / max(mask.sum(), 1))
    out.update({
        "found": True, "centre_yx": [cy, cx], "radius_um": radius * pixel_size_um,
        "process_area_fraction": round(frac, 4),
        "has_processes": frac >= MIN_PROCESS_AREA_FRACTION,
        "_body": body, "_processes": processes,
    })
    if not out["has_processes"]:
        out["reason"] = (f"processes hold {frac:.0%} of the cell area (needs "
                         f"{MIN_PROCESS_AREA_FRACTION:.0%}); the cell has no elongated processes")
    return out


def _central_thick_point(mask: np.ndarray, edt: np.ndarray) -> tuple[int, int]:
    """The cell body: of the thick points (local maxima of the distance to the edge at
    least half the thickest), the one closest to the rest of the cell along paths
    inside it. The thickest point alone can be a clump of bright debris on a
    process (Tax_220412_cell0003)."""
    from scipy import ndimage as ndi

    top = float(edt.max())
    size = max(3, int(top) | 1)
    peaks = (edt == ndi.maximum_filter(edt, size=size)) & (edt >= 0.5 * top) & mask
    labels, n = ndi.label(peaks)
    if n <= 1:
        iy, ix = np.unravel_index(int(np.argmax(edt)), edt.shape)
        return int(iy), int(ix)
    points = []
    for index in range(1, n + 1):
        ys, xs = np.nonzero(labels == index)
        k = int(np.argmax(edt[ys, xs]))
        points.append((float(edt[ys[k], xs[k]]), int(ys[k]), int(xs[k])))
    points = sorted(points, reverse=True)[:6]
    best = None
    for _r, y, x in points:
        geo = _geodesic_distance(mask, (y, x))
        # A pixel the point cannot reach inside the cell counts as far away.
        score = float(np.where(np.isfinite(geo), geo, float(sum(mask.shape)))[mask].mean())
        if best is None or score < best[0]:
            best = (score, y, x)
    return best[1], best[2]


def _geodesic_distance(mask: np.ndarray, centre_yx: Sequence[float]) -> np.ndarray:
    """Distance from the cell-body centre along paths inside the cell, in px."""
    from skimage.graph import MCP_Geometric

    cost = np.where(mask, 1.0, np.inf)
    cy, cx = int(round(centre_yx[0])), int(round(centre_yx[1]))
    mcp = MCP_Geometric(cost, fully_connected=True)
    dist, _ = mcp.find_costs([(cy, cx)])
    return np.asarray(dist, dtype=np.float64)


# --------------------------------------------------------------------------- #
# Reading the result
# --------------------------------------------------------------------------- #


def _as_result(result: Any):
    from .types import Result

    if isinstance(result, Result):
        return result
    from .io import read_result

    return read_result(result)


def _rejected_tracks(result) -> set[int]:
    """Tracks a review rejected. A curated result keeps them for audit, marked
    ``status == "rejected"``; no measurement here counts them."""
    stats = getattr(result, "track_stats", None)
    if stats is None or stats.empty or not {"status", "track_id"} <= set(stats.columns):
        return set()
    return {int(t) for t in stats.loc[stats["status"] == "rejected", "track_id"]}


def _growth_segments(result) -> Optional[Any]:
    seg = result.segments
    if seg is None or seg.empty:
        return None
    g = seg[seg["kind"] == "growth"]
    if "backward" in g.columns:
        g = g[~g["backward"].fillna(False).astype(bool)]
    rejected = _rejected_tracks(result)
    return g[~g["track_id"].isin(rejected)] if rejected else g


def _end_window_frames(result, dyn: Mapping[str, Any]) -> int:
    """The disappearance rate's movie-end censoring window, in frames.

    Read where :func:`mtrack.dynamics.compute_summary` stored it, else from the
    linker's gap and then the segmentation's internal-gap bound, the order
    dynamics itself falls back in; 0 (the last frame only) without any.
    """
    cat = dyn.get("catastrophe") if isinstance(dyn.get("catastrophe"), Mapping) else {}
    link = (result.params or {}).get("link") if isinstance(result.params, Mapping) else None
    attrs = getattr(result.segments, "attrs", {}) if result.segments is not None else {}
    meta = attrs.get("mtrack_dynamics") if isinstance(attrs.get("mtrack_dynamics"), Mapping) else {}
    for raw in (cat.get("movie_end_window_frames"),
                link.get("max_gap_frames") if isinstance(link, Mapping) else None,
                meta.get("max_internal_gap_frames")):
        if (isinstance(raw, (int, float, np.integer, np.floating)) and not isinstance(raw, (bool, np.bool_))
                and math.isfinite(float(raw)) and float(raw) >= 0 and float(raw) == int(raw)):
            return int(raw)
    return 0


#: The density row's reason when the detector ran and found no spot.
NONE_DETECTED = "no spot passed the detection threshold in any frame"


def _none_detected(result) -> bool:
    """True when the detector ran and found nothing: the detections table was
    stored empty and no track holds a detected point."""
    det = getattr(result, "detections", None)
    if not getattr(result, "detections_present", False) or (det is not None and not det.empty):
        return False
    pts = result.points
    if pts is None or pts.empty:
        return True
    return "gap" in pts.columns and bool(pts["gap"].astype(bool).all())


#: Why every row built from tracks is empty after a review edit that changed
#: track geometry and could not be re-fitted (curation marks the summary).
NOT_REMEASURED = "tracks were edited and their growth was not re-measured"


def _growth_not_remeasured(result) -> bool:
    summary = result.summary if isinstance(result.summary, Mapping) else {}
    dyn = summary.get("dynamics")
    params = result.params if isinstance(result.params, Mapping) else {}
    recorded = params.get("dynamics")
    return ((isinstance(dyn, Mapping) and dyn.get("status") == "stale_after_geometry_curation")
            or (isinstance(recorded, Mapping) and recorded.get("stale_after_geometry_curation") is True))


def _point_lookup(result) -> dict[tuple[int, int], tuple[float, float]]:
    pts = result.points
    if pts is None or pts.empty:
        return {}
    return {
        (int(t), int(f)): (float(y), float(x))
        for t, f, y, x in zip(pts["track_id"], pts["frame"], pts["y_px"], pts["x_px"])
    }


def _comet_positions(result, with_source: bool = False):
    """Every comet the detector found, ``(frame, y, x)``; tracked points when the result
    was stored without its detections."""
    det = getattr(result, "detections", None)
    if det is not None and not det.empty and {"frame", "y_px", "x_px"} <= set(det.columns):
        out, what = det, "detections"
    else:
        pts = result.points
        if pts is not None and not pts.empty and "gap" in pts.columns:
            pts = pts[~pts["gap"].astype(bool)]
        out, what = pts, "tracked points (the result holds no detections)"
    return (out, what) if with_source else out


def _supplied_spots(result) -> Optional[str]:
    """The name of the detector that supplied the spots, or None for mtrack's own."""
    det = (result.params or {}).get("detect") if isinstance(result.params, Mapping) else None
    if not isinstance(det, Mapping) or det.get("source") != "external":
        return None
    tool = det.get("detector") if isinstance(det.get("detector"), Mapping) else {}
    return str(tool.get("name") or "another detector")


def _edge_margin_px(result) -> float:
    det = (result.params or {}).get("detect") if isinstance(result.params, Mapping) else None
    value = det.get("edge_margin_px") if isinstance(det, Mapping) else None
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else 0.0


def _floor_unknown(result, frames: Any = None) -> Optional[str]:
    """Why the false detections at the noise floor cannot be estimated, or None."""
    params = result.params if isinstance(result.params, Mapping) else {}
    det = params.get("detect")
    if not isinstance(det, Mapping):
        return None  # no stored settings (a hand-built result): not estimated, stated
    if det.get("threshold_abs") is not None or det.get("threshold_snr") is None:
        return "the detection threshold is absolute, so the noise floor's false detections are unknown"
    sug = params.get("detect_suggestion")
    raw = sug.get("noise_raw") if isinstance(sug, Mapping) else None
    quantized = isinstance(raw, (int, float)) and raw <= 0
    if not quantized and frames is not None:
        first = np.asarray(frames[0] if np.ndim(frames) == 3 else frames)
        _vals, counts = np.unique(first, return_counts=True)
        quantized = bool(counts.max() > 0.5 * first.size)
    if quantized:
        return ("most pixels share one value, so the noise is not the white noise the floor "
                "assumes and its false detections are unknown")
    return None


def _false_detections_per_px(result, shape: tuple[int, int]) -> Optional[float]:
    """Detections per counted pixel per frame that white noise of this frame size gives
    through the run's own detector and threshold: the false detections expected at the
    noise floor (docs/SCIENCE.md §5.5). The detector's edge margin is left out
    of the pixels, as it is of the counted area. None without relative-threshold settings."""
    det = (result.params or {}).get("detect") if isinstance(result.params, Mapping) else None
    if not isinstance(det, Mapping) or det.get("threshold_abs") is not None or det.get("threshold_snr") is None:
        return None
    h, w = shape
    if not h or not w:
        return None
    from .detect import detect_spots
    from .types import Movie

    keys = ("method", "sigma_px", "threshold_snr", "min_separation_px", "edge_margin_px",
            "elongation", "n_orientations")
    kwargs = {k: det[k] for k in keys if det.get(k) is not None}
    n = 4
    frames = np.random.default_rng(0).normal(100.0, 10.0, (n, h, w)).astype(np.float32)
    try:
        spots = detect_spots(Movie(frames=frames, calib=result.calib), **kwargs)
    except Exception:  # noqa: BLE001 - the correction is small; its absence is stated
        return None
    band = int(math.ceil(_edge_margin_px(result)))
    interior = max(h - 2 * band, 0) * max(w - 2 * band, 0)
    return float(len(spots)) / (n * interior) if interior else None


def _trust_status(result) -> dict[str, str]:
    try:
        from .trust import trust_for_result

        block = trust_for_result(result)
        return {k: str(block[k]["status"]) for k in ("growth_rate", "event_rates")}
    except Exception:  # noqa: BLE001 - a status is advisory here, never fatal
        return {}


#: Trust reasons that say the links between detections are wrong: crowded or
#: merged spots, a linking distance that cuts comet steps, tracks that zigzag.
#: Every link reason blocks both the growth rate and the event rates.
LINK_BLOCKING_CODES = ("linking_too_permissive", "linking_gate_truncates_growth", "tracks_not_directed")
#: Rows built from tracks or their links. When links are unreliable each is
#: withheld: broken tracks add starts (new comets) and endings (disappearance),
#: and shorten lifetimes and lengths.
TRACK_ROWS = ("growth_speed", "growth_lifetime", "growth_length", "appearance_rate",
              "comet_disappearance", "orientation", "growth_away_from_body", "speed_by_region")


def links_unreliable(result, quantities: Sequence[str] = ("growth_rate", "event_rates"),
                     block: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """Why the result's links are unreliable, in at most 12 words with what to do, or None.

    Read from the trust block's blocking reasons for ``quantities``, so a row
    built from tracks never prints a value the linking status contradicts.
    Trust lists no blocking reason for a quantity it did not measure, so then
    the same link checks are read from the QC block. ``block`` is the trust
    block when the caller has it.
    """
    try:
        from .trust import (_linking_blocks, gate_truncation, trust_for_result,
                            undirected_tracks)

        block = block if isinstance(block, Mapping) else trust_for_result(result)
    except Exception:  # noqa: BLE001 - advisory, as _trust_status
        return None
    qc = result.qc if isinstance(getattr(result, "qc", None), Mapping) else {}
    codes = [r.get("code") for q in quantities
             for r in ((block.get(q) or {}).get("blocking") or []) if isinstance(r, Mapping)]
    if any((block.get(q) or {}).get("status") == "not_measured" for q in quantities):
        flags = {getattr(f, "code", None) for f in (getattr(result, "flags", None) or [])}
        summary = result.summary if isinstance(result.summary, Mapping) else {}
        comet = (summary.get("dynamics") or {}).get("comet_mode", True) if isinstance(
            summary.get("dynamics"), Mapping) else True
        codes += [c for c, holds in (
            ("linking_gate_truncates_growth", gate_truncation(qc) is not None),
            ("linking_too_permissive", "linking_too_permissive" in flags and _linking_blocks(qc)),
            ("tracks_not_directed", undirected_tracks(qc, bool(comet)) is not None)) if holds]
    code = next((c for c in codes if c in LINK_BLOCKING_CODES), None)
    if code == "tracks_not_directed":
        return "tracks zigzag, not like comets; check the frame order and threshold"
    if code == "linking_gate_truncates_growth":
        facts = gate_truncation(qc)
        if isinstance(facts, Mapping) and not facts.get("crowded") and not facts.get("at_speed_limit"):
            return "linking distance too short, so tracks break; re-run with a wider one"
        return "comets move too far between frames, so tracks break; image faster"
    if code == "linking_too_permissive":
        return "comets too close to follow, so tracks break and merge; image faster"
    return None


# --------------------------------------------------------------------------- #
# The measurements
# --------------------------------------------------------------------------- #


def measure(
    result: Any,
    movie: Any = None,
    *,
    cell_mask: Optional[np.ndarray] = None,
    cell_body_yx: Optional[Sequence[float]] = None,
    seed: int = 0,
    n_boot: int = N_BOOT,
    _classified: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Biological measurements from a tracking result.

    ``movie`` (a :class:`mtrack.types.Movie` or a ``(T, Y, X)`` array) is used
    only to outline the cell; without it, or a ``cell_mask``, the per-area
    quantities and the direction relative to the cell body are not measurable.
    ``cell_body_yx`` (pixels) overrides the automatic cell-body position.
    """
    result = _as_result(result)
    px = float(result.calib.pixel_size_um)
    dt = float(result.calib.frame_interval_s)
    n_frames = int(result.source.n_frames or 0)
    h, w = int(result.source.height_px or 0), int(result.source.width_px or 0)
    summary = result.summary if isinstance(result.summary, Mapping) else {}
    dyn = summary.get("dynamics") if isinstance(summary.get("dynamics"), Mapping) else {}
    comet = bool(dyn.get("comet_mode", True))
    min_len = int(summary.get("min_track_length_frames") or 5)
    trust = _trust_status(result)
    entries: dict[str, dict[str, Any]] = {}

    region = summary.get("analysis_region") if isinstance(summary.get("analysis_region"), Mapping) else None

    # ---- the cell outline ------------------------------------------------- #
    mask_info: dict[str, Any] = {"source": None}
    mask = None
    frames_for_floor = None
    if cell_mask is not None:
        mask = np.asarray(cell_mask, dtype=bool)
        mask_info = {"source": "given", "fraction_of_field": round(float(mask.mean()), 4)}
        if mask.shape == (h, w):
            # A given outline is the user's and is used as given; the check is reported.
            mask_info["check"] = check_outline(mask, _comet_positions(result), px, spots=_supplied_spots(result))
    elif movie is not None:
        if isinstance(movie, (str, os.PathLike)):
            movie = _load_movie_for(result, movie)
        _assert_same_image(result, movie)
        frames = getattr(movie, "frames", movie)
        frames_for_floor = np.asarray(frames)
        mask, info = cell_mask_from_movie(frames_for_floor, px, detections=_comet_positions(result),
                                          spots=_supplied_spots(result))
        mask_info = {"source": "movie", **info}
    no_mask_reason = None
    if mask is not None and (h and w) and mask.shape != (h, w):
        mask, mask_info = None, {"source": None, "reason": "mask shape does not match the movie"}
        no_mask_reason = "the cell mask does not have the movie's shape"
    elif mask is not None and not mask.any():
        mask = None
        mask_info["reason"] = "no cell found"
        no_mask_reason = "no cell was found in the time average of the movie"
    if mask is not None and mask_info.get("trusted") is False and region is None:
        # An outline the comets disagree with gives no per-area value and no
        # cell body: "not measured", never a number (docs/SCIENCE.md §7).
        no_mask_reason = f"the cell outline failed its check: {mask_info.get('untrusted_reason')}"
        mask = None
    if mask is None and no_mask_reason is None:
        no_mask_reason = "the cell outline needs the movie or a cell mask"
    area_um2 = float(mask.sum()) * px * px if mask is not None else None
    if mask is not None:
        mask_info["area_um2"] = round(area_um2, 1)
    elif mask_info.get("trusted") is False and "fraction_of_field" in mask_info:
        mask_info["area_um2"] = None
    if region is not None and mask is not None and cell_mask is None:
        # Tracks exist only inside the region, so the whole-cell area would dilute
        # every per-area value. A mask drawn for the region can be passed instead.
        mask = None
        mask_info = {"source": None, "reason": "analysis region"}
        no_mask_reason = ("the result covers part of the field; pass a cell mask of that "
                          "region for per-area values")

    # ---- growth segments and their geometry -------------------------------- #
    g = _growth_segments(result)
    lookup = _point_lookup(result)
    if g is not None and not g.empty:
        tracks = g["track_id"].to_numpy(dtype=np.int64)
        # One population and one speed for every growth row, the summary's:
        # segments with at least dynamics.growth_rate.min_observations real
        # detections, each at mtrack.dynamics.growth_segment_speeds.
        from .dynamics import growth_segment_speeds, segment_observations

        speeds = growth_segment_speeds(g, result.points, result.calib, comet_mode=comet)
        rate_block = dyn.get("growth_rate") if isinstance(dyn.get("growth_rate"), Mapping) else {}
        n_min_obs = rate_block.get("min_observations")
        if "counts_for_growth_rate" in g.columns:
            speeds = np.where(g["counts_for_growth_rate"].fillna(False).to_numpy(dtype=bool), speeds, np.nan)
        elif isinstance(n_min_obs, (int, np.integer)) and not isinstance(n_min_obs, bool):
            counted = segment_observations(g, result.points) >= int(n_min_obs)
            speeds = np.where(counted, speeds, np.nan)
        starts = g["start_frame"].to_numpy(dtype=np.int64)
        ends = g["end_frame"].to_numpy(dtype=np.int64)
        dur = g["duration_s"].to_numpy(dtype=np.float64)
        length = g["length_um"].to_numpy(dtype=np.float64)
        sy = np.array([lookup.get((t, f), (np.nan, np.nan))[0] for t, f in zip(tracks, starts)])
        sx = np.array([lookup.get((t, f), (np.nan, np.nan))[1] for t, f in zip(tracks, starts)])
        ey = np.array([lookup.get((t, f), (np.nan, np.nan))[0] for t, f in zip(tracks, ends)])
        ex = np.array([lookup.get((t, f), (np.nan, np.nan))[1] for t, f in zip(tracks, ends)])
    else:
        tracks = speeds = starts = ends = dur = length = np.zeros(0)
        sy = sx = ey = ex = np.zeros(0)
    finite_speed = np.isfinite(speeds)

    growth_withheld = trust.get("growth_rate") == "withheld"

    # 1. growth speed --------------------------------------------------------- #
    v = speeds[finite_speed]
    vt = tracks[finite_speed]
    entries["growth_speed"] = _entry(
        "growth_speed", "Growth speed", "µm/min",
        "Median over growth segments with at least the track minimum of detections of "
        "the speed from a straight-line fit of comet position against time, one value "
        "per growth segment (plusTipTracker's growth speed; the same number as "
        "summary.growth_rate_um_min); 95% CI resamples tracks.",
        value=float(np.median(v)) if v.size else None,
        n={"segments": int(v.size), "tracks": int(np.unique(vt).size), "fields": 1},
        spread={"iqr": _iqr(v), "mean": float(v.mean()) if v.size else None,
                "sd": float(v.std(ddof=1)) if v.size > 1 else None},
        interval=_cluster_bootstrap_median(v, vt, seed, n_boot),
        not_measurable=None if v.size else "no growth segment was measured",
        extra={"values": [round(float(x), 4) for x in v], "trust": trust.get("growth_rate")},
    )

    # 2-3. lifetime and length of growth segments seen from start to end ----- #
    # The disappearance rate's censoring window: the linker joins a comet across
    # this many missed frames, so a segment first or last seen within it of the
    # movie's first or last frame may have begun earlier or gone on later.
    window = _end_window_frames(result, dyn)
    in_window = finite_speed & (starts > window) & (ends < n_frames - 1 - window)
    # A segment that ends at the field edge may have grown on outside the field,
    # and one that enters the field there (its track's first point) may have
    # grown before it was seen: both censored, by the disappearance rate's
    # field-edge rule. A segment that starts at an observed rescue near the
    # edge was seen from its start and stays.
    from .events import BORDER_PX, _at_edge  # noqa: PLC0415

    def edge(ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        return np.array([bool(np.isfinite(y) and np.isfinite(x)
                              and _at_edge(y, x, (h, w) if h and w else None))
                         for y, x in zip(ys, xs)], dtype=bool)

    if len(tracks) and result.points is not None and not result.points.empty:
        first_frame = result.points.groupby("track_id")["frame"].min()
        enters = starts == first_frame.reindex(tracks).fillna(-1).to_numpy(dtype=np.int64)
    else:
        enters = np.zeros(len(tracks), dtype=bool)
    at_edge = (enters & edge(sy, sx)) | edge(ey, ex)
    complete = in_window & ~at_edge
    n_cens = int(finite_speed.sum() - complete.sum())
    n_edge = int((in_window & at_edge).sum())
    life = dur[complete]
    lens = length[complete]
    ct = tracks[complete]
    censor_note = (f"{n_cens - n_edge} segments seen within {window + 1} frames of the movie's start "
                   f"or end and {n_edge} entering or leaving the field at its edge are censored and left out")
    entries["growth_lifetime"] = _entry(
        "growth_lifetime", "Tracked growth lifetime", "s",
        "Duration of a tracked growth segment, from its first to its last frame ((frames - 1) x "
        "frame interval), for segments seen from start to end: a segment first seen in the "
        f"first {window + 1} frames or last seen in the last {window + 1} is censored, the "
        f"disappearance rate's window, and so is one that enters the field or ends within {BORDER_PX:g} px "
        "of the image edge, where the comet may have grown unseen. Growth shorter than "
        f"{min_len} frames is not tracked. Not the microtubule's growth lifetime. " + _TRACK_END,
        value=float(np.median(life)) if life.size else None,
        n={"segments": int(life.size), "tracks": int(np.unique(ct).size), "censored": n_cens},
        spread={"iqr": _iqr(life), "mean": float(life.mean()) if life.size else None},
        interval=_cluster_bootstrap_median(life, ct, seed + 1, n_boot),
        not_measurable=None if life.size else "no growth segment was seen from start to end",
        extra={"values": [round(float(x), 4) for x in life], "note": censor_note,
               "censoring_window_frames": window},
    )
    entries["growth_length"] = _entry(
        "growth_length", "Tracked growth length", "µm",
        "Distance grown in one tracked growth segment (fitted speed x duration) for the same "
        "segments as the tracked lifetime, seen from start to end. Not the microtubule's "
        "growth length. " + _TRACK_END,
        value=float(np.median(lens)) if lens.size else None,
        n={"segments": int(lens.size), "tracks": int(np.unique(ct).size), "censored": n_cens},
        spread={"iqr": _iqr(lens), "mean": float(lens.mean()) if lens.size else None},
        interval=_cluster_bootstrap_median(lens, ct, seed + 2, n_boot),
        not_measurable=None if lens.size else "no growth segment was seen from start to end",
        extra={"values": [round(float(x), 4) for x in lens]},
    )

    # 4-5. density and appearance --------------------------------------------- #
    pts = result.points
    # Analysed tracks: those the segmenter measured (the track filter's survivors),
    # less those a review rejected; the growth rate counts the same tracks.
    analysed: set[int] = set()
    if result.segments is not None and not result.segments.empty:
        analysed = set(int(t) for t in result.segments["track_id"].unique()) - _rejected_tracks(result)
    density_series: list[Optional[float]] = []
    if mask is None or n_frames < 1:
        entries["comet_density"] = _entry(
            "comet_density", "Comet density", "per 100 µm²",
            "Comets per 100 µm² of cell in each frame: detections inside the cell outline, less "
            "the false detections expected at the noise floor; median over frames.",
            not_measurable=no_mask_reason or "the movie has no frames")
    else:
        positions, counted_what = _comet_positions(result, with_source=True)
        # A reviewed result keeps the spots of rejected tracks; their det_id
        # tells them apart, and the density leaves them out.
        rejected_spots = 0
        if (counted_what == "detections" and "det_id" in positions.columns
                and pts is not None and "det_id" in pts.columns and _rejected_tracks(result)):
            ids = pts.loc[pts["track_id"].isin(_rejected_tracks(result)), "det_id"].to_numpy(float)
            gone = positions["det_id"].isin(ids[np.isfinite(ids) & (ids >= 0)].astype(np.int64))
            rejected_spots = int(gone.sum())
            positions = positions[~gone]
        hits = _detection_hits(positions, (h, w)) if counted_what == "detections" else None
        floor_why = _floor_unknown(result, frames_for_floor)
        margin = _edge_margin_px(result)
        counted = mask.copy()
        if margin > 0:
            band = int(math.ceil(margin))
            counted[:band] = counted[-band:] = False
            counted[:, :band] = counted[:, -band:] = False
        count_area = float(counted.sum()) * px * px
        if _none_detected(result) and count_area > 0:
            # The detector ran and found nothing: the density is 0, with the reason.
            entries["comet_density"] = _entry(
                "comet_density", "Comet density", "per 100 µm²",
                "Comets per 100 µm² of cell in each frame.",
                value=0.0, n={"frames": int(n_frames), "comets_counted": 0},
                extra={"status": "usable_with_caveats", "caveats": [NONE_DETECTED],
                       "area_um2": round(count_area, 1), "counted": "detections"})
        elif hits is None or count_area <= 0 or floor_why:
            entries["comet_density"] = _entry(
                "comet_density", "Comet density", "per 100 µm²",
                "Comets per 100 µm² of cell in each frame.",
                not_measurable=("the result was stored without its detections; track again to keep them"
                                if hits is None else floor_why if floor_why
                                else "the cell outline lies inside the detector's edge margin"))
        else:
            inside = counted[hits[:, 1], hits[:, 2]]
            frames_of = hits[:, 0]
            field_um2 = float(h * w) * px * px
            field_density = (float(np.median(np.bincount(frames_of[(frames_of >= 0) & (frames_of < n_frames)],
                                                         minlength=n_frames)[:n_frames]))
                             / field_um2 * 100.0) if field_um2 else 0.0
            keep = inside & (frames_of >= 0) & (frames_of < n_frames)
            counts = np.bincount(frames_of[keep], minlength=n_frames)[:n_frames].astype(float)
            false_px = _false_detections_per_px(result, (h, w))
            false_per_frame = None if false_px is None else false_px * float(counted.sum())
            net = counts - (false_per_frame or 0.0)
            per100 = net / count_area * 100.0
            density_series = [round(float(x), 5) for x in per100]
            # Density computed from points of kept tracks, for comparison with detection
            # density.
            tracked = None
            if analysed and pts is not None and not pts.empty:
                sel = pts[pts["track_id"].isin(analysed)]
                if "gap" in sel.columns:
                    sel = sel[~sel["gap"].astype(bool)]
                th = _detection_hits(sel, (h, w))
                lo_f, hi_f = min_len - 1, n_frames - min_len
                if th is not None and hi_f >= lo_f:
                    tc = np.bincount(th[counted[th[:, 1], th[:, 2]], 0], minlength=n_frames)[:n_frames]
                    tracked = float(np.median(tc[lo_f:hi_f + 1])) / count_area * 100.0
            crowded_field = field_density > MAX_FIELD_DETECTIONS_PER_100UM2
            entries["comet_density"] = _entry(
                "comet_density", "Comet density", "per 100 µm²",
                "Comets per 100 µm² of cell in each frame: detections inside the cell outline "
                "(away from the detector's edge margin), less the false detections expected at the "
                "movie's noise floor (white noise of this frame size through the same detector), "
                "divided by that area; median over frames. It counts comets, not kept tracks: a "
                f"comet seen in fewer than {min_len} frames counts. Comets closer than the "
                "detector's separation merge, so very dense movies read low "
                f"({DENSITY_VALIDATION}). A result stored without its detections has no density.",
                # Below zero only when the floor's expectation exceeds the count (noise only).
                value=None if crowded_field else max(0.0, float(np.median(per100))),
                not_measurable=(f"comets crowd the whole field ({field_density:.0f} per 100 µm² of "
                                "field), so the detector misses dim ones" if crowded_field else None),
                n={"frames": int(n_frames), "comets_counted": int(counts.sum())},
                spread={"iqr": _iqr(per100)},
                extra={"series": density_series, "series_frames": [0, n_frames - 1],
                       "area_um2": round(count_area, 1), "counted": counted_what,
                       "false_detections_per_frame": None if false_per_frame is None
                       else round(false_per_frame, 3),
                       "tracked_points_per_100um2": None if tracked is None else round(tracked, 3),
                       "fraction_of_comets_inside_outline": round(float(inside.mean()), 4),
                       "field_detections_per_100um2": round(field_density, 3),
                       "rejected_spots_left_out": rejected_spots},
            )

    not_remeasured = _growth_not_remeasured(result)
    if mask is None or n_frames <= min_len or not_remeasured:
        entries["appearance_rate"] = _entry(
            "appearance_rate", "New comets", "per 100 µm² per min",
            "Tracks that begin inside the cell after the first frame, per 100 µm² of cell "
            "per minute.",
            not_measurable=(NOT_REMEASURED if not_remeasured else no_mask_reason
                            or f"the movie is not longer than {min_len} frames"))
    else:
        first = (pts[pts["track_id"].isin(analysed)].sort_values("frame")
                 .groupby("track_id", sort=False).first())
        f0 = first["frame"].to_numpy(dtype=int)
        y0 = first["y_px"].to_numpy(dtype=float)
        x0 = first["x_px"].to_numpy(dtype=float)
        last_start = n_frames - min_len
        edge_px = 5.0
        # The linker bridges up to `window` missed frames, so a track first seen
        # in frames 0 to `window` may have begun before the movie: the
        # lifetimes' censoring window, not frame 1.
        in_window = (f0 > window) & (f0 <= last_start)
        off_edge = (y0 >= edge_px) & (x0 >= edge_px) & (y0 <= h - 1 - edge_px) & (x0 <= w - 1 - edge_px)
        yi = np.clip(np.round(y0).astype(int), 0, h - 1)
        xi = np.clip(np.round(x0).astype(int), 0, w - 1)
        k = int((in_window & off_edge & mask[yi, xi]).sum())
        window_min = max(last_start - window, 0) * dt / 60.0
        # The denominator leaves out the same edge band as the numerator.
        gy, gx = np.mgrid[0:h, 0:w]
        band = (gy >= edge_px) & (gx >= edge_px) & (gy <= h - 1 - edge_px) & (gx <= w - 1 - edge_px)
        app_area = float((mask & band).sum()) * px * px
        if window_min <= 0 or app_area <= 0:
            # No time or no cell area to count over: a row with no number, not NaN.
            entries["appearance_rate"] = _entry(
                "appearance_rate", "New comets", "per 100 µm² per min",
                "Tracks that begin inside the cell after the movie-start window, per 100 µm² of cell "
                "per minute.",
                not_measurable=(f"the movie is too short to count new comets between frame {window + 1} "
                                f"and frame {last_start}" if window_min <= 0
                                else f"no cell area lies more than {edge_px:g} px from the image edge"),
                n={"new_tracks": 0, "window_min": 0.0 if window_min <= 0 else round(window_min, 4)})
        else:
            scale = 100.0 / (app_area * window_min)
            lo, hi = _poisson_ci(k)
            entries["appearance_rate"] = _entry(
                "appearance_rate", "New comets", "per 100 µm² per min",
                f"Tracks that begin inside the cell outline between frame {window + 1} (an earlier "
                "start may have begun before the movie) and frame "
                f"{last_start} (a later start cannot reach the {min_len}-frame filter), away "
                "from the image edge, per 100 µm² of that cell area per minute. An apparent "
                "rate, not nucleation: a rescue, a comet entering the focal plane and a comet "
                "re-found after a long gap also begin a track, and comets seen in fewer than "
                f"{min_len} frames are missed, so the bias can run either way. 95% CI: Garwood Poisson interval on the count, "
                "conservative (covers at least 95%).",
                value=k * scale,
                n={"new_tracks": k, "window_min": round(window_min, 4)},
                interval=[lo * scale, hi * scale],
                extra={"area_um2": round(app_area, 1)},
            )

    # 6. comet disappearance -------------------------------------------------- #
    cat = dyn.get("catastrophe") if isinstance(dyn.get("catastrophe"), Mapping) else {}
    fpm = cat.get("freq_per_min") if isinstance(cat.get("freq_per_min"), Mapping) else {}
    risk = cat.get("risk_set") if isinstance(cat.get("risk_set"), Mapping) else {}
    # The risk set behind the reported rate: its endings, its exposure,
    # and the interval from mtrack.dynamics.ending_rate_interval.
    n_up = risk.get("n_events_upper", cat.get("n_events_upper"))
    t_up = risk.get("exposure_at_risk_min", cat.get("growth_time_min"))
    up = fpm.get("upper")
    # The unit names the detection after which growth counts (the track
    # minimum in force); a result without a risk set divided by all tracked
    # growth (mtrack.dynamics.ending_rate_exposure).
    from .dynamics import ending_rate_exposure

    qualifying = risk.get("qualifying_detections")
    exposure = ending_rate_exposure(qualifying)
    if comet and isinstance(n_up, (int, float)) and isinstance(t_up, (int, float)) and t_up > 0 and up is not None:
        from .dynamics import ending_rate_interval

        # With a risk set the interval goes through the rate's own transform,
        # and there is none when every interval at risk ended (a
        # count/exposure interval belongs to another estimator and can
        # exclude the rate). A result stored before the risk set reported
        # count/exposure, so its Poisson interval is that estimator's.
        if risk:
            ci = ending_rate_interval(risk, dt)
        else:
            ci = tuple(b / t_up for b in _poisson_ci(int(n_up)))
        n_lo = cat.get("n_events_lower")
        t_lo = cat.get("growth_time_lower_min")
        lower = fpm.get("lower")
        population = (
            f"endings of tracks that reached the track minimum ({int(qualifying)} detections), "
            "over their growth time after that detection, as a constant hazard"
            if exposure != "tracked growth"
            else "endings over all tracked growth time"
        )
        entries["comet_disappearance"] = _entry(
            "comet_disappearance", "Comet disappearance", f"per min of {exposure}",
            f"Comets that stop being tracked, per minute of {exposure}: {population}. "
            "It is not catastrophe frequency: pauses, fading, focal-plane "
            "loss and tracking breaks also end a track (12-19% high from tracker-made "
            "endings). When lifetimes are not exponential it reads 20-82% high if the "
            "ending rate rises with comet age and 22-34% low if it falls. Endings "
            "in the last frames are censored; endings at the image edge are counted, and the "
            "rate without them is given beside it. "
            + ("95% CI: exact binomial interval on the chance that a growth interval ends. " if risk
               else "95% CI: Garwood Poisson interval on the count. ")
            + "It assumes comets end independently; endings that come together can fall outside it.",
            value=float(up),
            n={"endings": int(n_up), "growth_time_min": round(float(t_up), 3)},
            interval=None if ci is None else [float(ci[0]), float(ci[1])],
            extra={
                "shrinkage_linked": None if lower is None else {
                    "value": float(lower), "n": n_lo,
                    "growth_time_min": t_lo,
                    "definition": "only disappearances followed by a comet reappearing "
                                  "behind the vanishing point (plusTipTracker's backward gap)",
                },
                "excluding_image_edge_endings": fpm.get("excluding_border_terminations"),
                "mean_growth_lifetime_implied_s": round(60.0 / float(up), 3) if up else None,
                "trust": trust.get("event_rates"),
            },
        )
    else:
        entries["comet_disappearance"] = _entry(
            "comet_disappearance", "Comet disappearance", f"per min of {exposure}",
            f"Comets that stop being tracked, per minute of {exposure}.",
            not_measurable=("the result holds no comet-disappearance estimate" if comet
                            else "labelled tips: see the catastrophe frequency instead"))

    # 7. direction ------------------------------------------------------------ #
    chord_y = ey - sy
    chord_x = ex - sx
    chord = np.hypot(chord_y, chord_x)
    has_dir = finite_speed & np.isfinite(chord) & (chord > 0)
    ang = np.degrees(np.arctan2(-chord_y[has_dir], chord_x[has_dir])) % 360.0
    if ang.size:
        rad = np.radians(ang)
        # Segments of one track share a direction, so the test runs on tracks:
        # each track contributes the unit mean of its growth segments' directions.
        dir_tracks = tracks[has_dir]
        uniq_t, inv_t = np.unique(dir_tracks, return_inverse=True)
        cx_t = np.bincount(inv_t, weights=np.cos(rad))
        sy_t = np.bincount(inv_t, weights=np.sin(rad))
        norm = np.hypot(cx_t, sy_t)
        keep_t = norm > 0
        ux, uy = cx_t[keep_t] / norm[keep_t], sy_t[keep_t] / norm[keep_t]
        n_t = int(keep_t.sum())
        r = float(np.hypot(ux.mean(), uy.mean())) if n_t else float("nan")
        mean_dir = float(np.degrees(np.arctan2(uy.mean(), ux.mean())) % 360.0) if n_t else float("nan")
        hist, edges = np.histogram(ang, bins=12, range=(0.0, 360.0))
        entries["orientation"] = _entry(
            "orientation", "Growth direction", "mean resultant length",
            "Direction of each growth segment from its first to its last point, in image "
            "coordinates (0° = right, 90° = up). Each track contributes one direction, the "
            "mean of its segments' unit vectors; the mean resultant length R over tracks "
            "(0 = no preferred direction, 1 = all one way) is tested with a Rayleigh test. "
            "The rose plot counts segments.",
            value=r,
            n={"segments": int(ang.size), "tracks": n_t},
            extra={"mean_direction_deg": round(mean_dir, 1),
                   "rayleigh_p": _rayleigh_p(n_t, r),
                   "histogram_30deg": [int(x) for x in hist],
                   "angles_deg": [round(float(a), 2) for a in ang]},
        )
    else:
        entries["orientation"] = _entry(
            "orientation", "Growth direction", "mean resultant length",
            "Direction of each growth segment.", not_measurable="no growth segment was measured")

    body = find_cell_body(mask, px, cell_body_yx) if mask is not None else None
    away_def = (
        "Share of growth segments in the processes that grow away from the cell body, "
        "among those that move along the process: distance from the cell body is measured "
        "along paths inside the cell outline, and a segment counts when that distance "
        f"changes by at least {ALONG_FRACTION:g} of its straight length. In an axon this "
        "is the plus-end-out fraction. 95% CI resamples tracks."
    )
    body_info = None
    if body is None:
        entries["growth_away_from_body"] = _entry(
            "growth_away_from_body", AWAY_LABEL, "%", away_def,
            not_measurable=no_mask_reason)
        entries["speed_by_region"] = _entry(
            "speed_by_region", "Speed in cell body vs processes", "µm/min",
            "Median growth speed of segments whose midpoint lies in the cell body or in the processes.",
            not_measurable=no_mask_reason)
    else:
        body_info = {k: v for k, v in body.items() if not k.startswith("_")}
        if not body["found"] or not body["has_processes"]:
            reason = body["reason"]
            entries["growth_away_from_body"] = _entry(
                "growth_away_from_body", AWAY_LABEL, "%", away_def,
                not_measurable=reason)
            entries["speed_by_region"] = _entry(
                "speed_by_region", "Speed in cell body vs processes", "µm/min",
                "Median growth speed of segments whose midpoint lies in the cell body or in the processes.",
                not_measurable=reason)
        else:
            geo = _geodesic_distance(mask, body["centre_yx"])
            from scipy import ndimage as ndi

            outside_px, (iy, ix) = ndi.distance_transform_edt(~mask, return_indices=True)
            # A point up to 1 µm outside the outline is snapped onto it (the outline
            # is a threshold on a blurred average); farther out it is not cell.
            near = outside_px <= max(1.0, 1.0 / px)

            def _snap(yv: np.ndarray, xv: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
                yi = np.clip(np.round(yv).astype(int), 0, h - 1)
                xi = np.clip(np.round(xv).astype(int), 0, w - 1)
                return iy[yi, xi], ix[yi, xi]

            ok = has_dir
            s_y, s_x = _snap(np.nan_to_num(sy[ok]), np.nan_to_num(sx[ok]))
            e_y, e_x = _snap(np.nan_to_num(ey[ok]), np.nan_to_num(ex[ok]))
            m_y, m_x = _snap(np.nan_to_num((sy[ok] + ey[ok]) / 2), np.nan_to_num((sx[ok] + ex[ok]) / 2))
            def _near(yv: np.ndarray, xv: np.ndarray) -> np.ndarray:
                yi = np.clip(np.round(np.nan_to_num(yv)).astype(int), 0, h - 1)
                xi = np.clip(np.round(np.nan_to_num(xv)).astype(int), 0, w - 1)
                return near[yi, xi]

            inside = _near(sy[ok], sx[ok]) & _near(ey[ok], ex[ok])
            # Unreachable pixels are infinite; inf - inf is nan and is dropped
            # by the isfinite test below, so numpy need not warn about it.
            with np.errstate(invalid="ignore"):
                delta = geo[e_y, e_x] - geo[s_y, s_x]
            along = inside & np.isfinite(delta) & (np.abs(delta) >= ALONG_FRACTION * chord[ok])
            in_proc = body["_processes"][m_y, m_x] & inside
            in_body = body["_body"][m_y, m_x] & inside
            use = along & in_proc
            away = delta[use] > 0
            tr = tracks[ok][use]
            if _classified is not None:
                # The viewer's green and red read these rows: one rule, never recomputed.
                rows = zip(tr, starts[ok][use], ends[ok][use], away)
                for t_id, f0, f1, is_away in rows:
                    _classified.setdefault("away" if is_away else "toward", []).append(
                        [int(t_id), int(f0), int(f1)])
            n_cls = int(use.sum())
            n_proc = int(in_proc.sum())
            entries["growth_away_from_body"] = _entry(
                "growth_away_from_body", AWAY_LABEL, "%", away_def,
                value=100.0 * float(away.mean()) if n_cls else None,
                n={"segments_classified": n_cls, "segments_in_processes": n_proc,
                   "tracks": int(np.unique(tr).size)},
                interval=None if n_cls < 2 else [100 * x for x in _cluster_bootstrap_fraction(away, tr, seed + 3, n_boot)],
                not_measurable=None if n_cls else "no growth segment runs along a process",
                extra={"n_away": int(away.sum()), "n_towards": int((~away).sum()),
                       "n_across": int((in_proc & ~along).sum()),
                       "cell_body": body_info},
            )
            vs = speeds[ok]
            vb, vp = vs[in_body], vs[in_proc]
            # A median from a handful of segments is not a speed: the movie's own
            # growth rate is withheld under GROWTH_MIN_SEGMENTS, so each side of
            # this comparison needs as many before the row prints a value.
            from .trust import GROWTH_MIN_SEGMENTS
            region_few = min(int(vb.size), int(vp.size)) < GROWTH_MIN_SEGMENTS
            region_reason = (
                None if not region_few else
                "no growth segment lies in a process" if not vp.size else
                f"under {GROWTH_MIN_SEGMENTS} growth segments in the cell body or in the processes"
            )
            entries["speed_by_region"] = _entry(
                "speed_by_region", "Speed in cell body vs processes", "µm/min",
                "Median growth speed of segments whose midpoint lies in the cell body zone "
                f"(within {BODY_ZONE_RADII:g} body radii of its centre) or in the processes; "
                "95% CIs resample tracks.",
                value=None if region_few else float(np.median(vp)),
                n={"segments_body": int(vb.size), "segments_processes": int(vp.size)},
                not_measurable=region_reason,
                extra={
                    "cell_body": None if not vb.size else {
                        "median": float(np.median(vb)), "n": int(vb.size),
                        "ci95": _cluster_bootstrap_median(vb, tracks[ok][in_body], seed + 4, n_boot)},
                    "processes": None if not vp.size else {
                        "median": float(np.median(vp)), "n": int(vp.size),
                        "ci95": _cluster_bootstrap_median(vp, tracks[ok][in_proc], seed + 5, n_boot)},
                },
            )

    # ---- withheld quantities ---------------------------------------------- #
    if not_remeasured:
        for key in TRACK_ROWS:
            if key in entries and entries[key].get("value") is None:
                entries[key]["not_measurable"] = NOT_REMEASURED
    if growth_withheld:
        for key in ("growth_speed", "growth_lifetime", "growth_length", "orientation",
                    "growth_away_from_body", "speed_by_region"):
            entries[key]["withheld"] = GROWTH_WITHHELD
    from .trust import Z_PLANE_ENDINGS_REASON, Z_PLANE_TRACKS_REASON, plane_of_stack  # noqa: PLC0415

    if plane_of_stack(getattr(result, "params", None)):
        # One plane of a z-stack: a comet that leaves the plane ends its track,
        # so endings, lifetimes and lengths all count exits.
        plane_why = {"growth_lifetime": Z_PLANE_TRACKS_REASON, "growth_length": Z_PLANE_TRACKS_REASON,
                     "comet_disappearance": Z_PLANE_ENDINGS_REASON[0].lower()
                     + Z_PLANE_ENDINGS_REASON[1:].rstrip(".")}
        for key, why in plane_why.items():
            if key in entries and not entries[key].get("withheld"):
                entries[key]["withheld"] = why
    if trust.get("event_rates") == "withheld" and "comet_disappearance" in entries and not entries[
            "comet_disappearance"].get("withheld"):
        entries["comet_disappearance"]["withheld"] = "QC withheld the event rates for this movie"
    # An assumed axis is a placeholder (QC raises no_calibration): every row in
    # µm or time units is withheld, and the header names the axis as unknown.
    px_known, dt_known = (
        (getattr(result.calib, field, None) or result.calib.source) not in ("assumed", None)
        for field in ("pixel_size_source", "frame_interval_source")
    )
    if not (px_known and dt_known):
        for key in ("growth_speed", "growth_lifetime", "growth_length", "comet_density",
                    "appearance_rate", "comet_disappearance", "speed_by_region"):
            if key in entries and not entries[key].get("withheld"):
                entries[key]["withheld"] = "the pixel size and frame interval are not both known"
    # Unreliable links: track starts and ends count breaks, not comets, so every
    # row built from tracks is withheld, not only those the growth rate covers.
    # Each row follows the quantity whose trust governs it, so it never
    # contradicts the growth line; new comets follows both.
    governed = {"comet_disappearance": ("event_rates",), "appearance_rate": ("growth_rate", "event_rates")}
    link_why: dict[tuple[str, ...], Optional[str]] = {}
    try:
        from .trust import trust_for_result

        trust_block = trust_for_result(result)
    except Exception:  # noqa: BLE001 - advisory, as _trust_status
        trust_block = None
    for key in TRACK_ROWS:
        quantities = governed.get(key, ("growth_rate",))
        if quantities not in link_why:
            link_why[quantities] = (links_unreliable(result, quantities, trust_block)
                                    if trust_block is not None else None)
        if link_why[quantities] and key in entries and not entries[key].get("withheld"):
            entries[key]["withheld"] = link_why[quantities]
    # A count of detections includes the noise-only marks bright cytoplasm keeps.
    noise_pct = noise_share_pct(getattr(result, "params", None))
    for key in DETECTION_COUNT_ROWS if noise_pct is not None else ():
        e = entries.get(key)
        if e and e.get("value") is not None and not e.get("withheld") and e["n"].get("comets_counted") != 0:
            e.update(status="usable_with_caveats", caveats=[noise_caveat(noise_pct)],
                     noise_share_pct=noise_pct)

    return {
        "schema": BIOLOGY_SCHEMA,
        "source": {"filename": result.source.filename, "n_frames": n_frames,
                   "frame_interval_s": dt if dt_known else None,
                   "pixel_size_um": px if px_known else None,
                   "marker": "comet" if comet else "labelled tip"},
        "cell_outline": mask_info,
        "cell_body": body_info,
        "measurements": entries,
    }


def viewer_cell_body(doc: Mapping[str, Any], classified: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The cell body and its away/toward growth segments, for the tracking viewer.

    ``doc`` is :func:`measure`'s output and ``classified`` the rows it filled
    through ``_classified``. ``None`` unless the away share was measured and not
    withheld: a failed or missing outline, a region run or withheld growth keeps
    the viewer's hue wheel.
    """
    body = doc.get("cell_body") if isinstance(doc, Mapping) else None
    entry = ((doc.get("measurements") or {}).get("growth_away_from_body") or {}) if body else {}
    if (not isinstance(body, Mapping) or body.get("found") is not True
            or entry.get("value") is None or entry.get("withheld")):
        return None
    outline = doc.get("cell_outline") if isinstance(doc.get("cell_outline"), Mapping) else {}
    check = outline.get("check") if isinstance(outline.get("check"), Mapping) else {}
    if outline.get("trusted") is False or check.get("trusted") is False:
        # A given mask the comets disagree with is used by the table as given,
        # but the viewer does not colour from it.
        return None
    centre = body.get("centre_yx")
    if not isinstance(centre, (list, tuple)) or len(centre) != 2:
        return None
    return {
        "found": True,
        "source": body.get("source"),
        "centre_yx": [float(centre[0]), float(centre[1])],
        "radius_um": body.get("radius_um"),
        "away_share_pct": round(float(entry["value"]), 1),
        "segments": {"away": [list(r) for r in classified.get("away", [])],
                     "toward": [list(r) for r in classified.get("toward", [])]},
    }


def robustness_line(check: Optional[Mapping[str, Any]]) -> Optional[str]:
    """One sentence from an ``mtrack check`` document: how far the growth speed moved.

    Tool settings belong in this sentence, never in a figure panel or a table
    row, unless the user asks how robust the result is.
    """
    if not isinstance(check, Mapping):
        return None
    parts = []
    for key, words in (("threshold_spread", "detection thresholds"), ("spread", "linking distances")):
        block = check.get(key)
        pct = block.get("percent_of_reference") if isinstance(block, Mapping) else None
        if isinstance(pct, (int, float)) and math.isfinite(pct):
            parts.append(f"{pct:.1f}% across {words}")
    if not parts:
        return None
    return "Growth speed stable within " + " and ".join(parts) + " (details on request)."


# --------------------------------------------------------------------------- #
# Text table
# --------------------------------------------------------------------------- #


def _fmt(x: Optional[float], digits: int = 3) -> str:
    if x is None or not math.isfinite(x):
        return "-"
    if x == 0:
        return "0"
    mag = math.floor(math.log10(abs(x)))
    decimals = max(0, digits - 1 - mag)
    return f"{x:.{decimals}f}"


def _range(pair: Optional[Sequence[float]], digits: int = 3) -> str:
    if not pair:
        return ""
    return f"{_fmt(pair[0], digits)}-{_fmt(pair[1], digits)}"


def format_table(doc: Mapping[str, Any], robustness: Optional[str] = None) -> str:
    """The compact table a reply leads with: one row per measurement."""
    m = doc["measurements"]
    rows: list[tuple[str, str, str, str]] = []
    skipped: list[str] = []

    def add(key: str, value_text: str, spread_text: str, n_text: str) -> None:
        e = m.get(key)
        if e is None:
            return
        if e.get("withheld"):
            why = e["withheld"]
            said = why == GROWTH_WITHHELD and any(row[2] == why for row in rows)
            rows.append((e["label"], "withheld", GROWTH_WITHHELD_AGAIN if said else why, ""))
        elif e.get("value") is None:
            skipped.append(f"{e['label'].lower()}: {e['not_measurable']}")
        else:
            rows.append((e["label"], value_text, spread_text, n_text))

    e = m["growth_speed"]
    add("growth_speed", f"{_fmt(e['value'])} µm/min",
        f"IQR {_range((e['spread'] or {}).get('iqr'))}; CI {_range(e['ci95'])}",
        f"{e['n'].get('segments', 0)} segments in {e['n'].get('tracks', 0)} tracks")
    e = m["growth_lifetime"]
    add("growth_lifetime", f"{_fmt(e['value'], 2)} s",
        f"IQR {_range((e['spread'] or {}).get('iqr'), 2)}",
        f"{e['n'].get('segments', 0)} segments seen start to end")
    e = m["growth_length"]
    add("growth_length", f"{_fmt(e['value'], 2)} µm",
        f"IQR {_range((e['spread'] or {}).get('iqr'), 2)}",
        f"{e['n'].get('segments', 0)} segments seen start to end")
    e = m["comet_density"]
    add("comet_density", f"{_fmt(e['value'], 2)} per 100 µm²",
        f"IQR {_range((e['spread'] or {}).get('iqr'), 2)} over frames",
        f"{e['n'].get('frames', 0)} frames, {_fmt(e.get('area_um2'), 3)} µm² of cell"
        + ("; spots of rejected tracks left out" if e.get("rejected_spots_left_out") else ""))
    e = m["appearance_rate"]
    add("appearance_rate", f"{_fmt(e['value'], 2)} per 100 µm²/min",
        f"CI {_range(e['ci95'], 2)}", f"{e['n'].get('new_tracks', 0)} new tracks")
    e = m["comet_disappearance"]
    add("comet_disappearance", f"{_fmt(e['value'], 3)} {e.get('unit') or 'per min of tracked growth'}",
        f"CI {_range(e['ci95'])}",
        f"{e['n'].get('endings', 0)} endings / {_fmt(e['n'].get('growth_time_min'), 3)} min")
    e = m["growth_away_from_body"]
    add("growth_away_from_body", f"{_fmt(e['value'], 2)}%",
        f"CI {_range(e['ci95'], 2)}%",
        f"{e['n'].get('segments_classified', 0)} segments in processes")
    e = m["orientation"]
    if e.get("value") is not None and not e.get("withheld"):
        p = e.get("rayleigh_p")
        # As the figure's title: below R 0.1 no single direction is named; an angle names its zero.
        angle = "" if e["value"] < 0.1 else f"mean {e.get('mean_direction_deg')}° (0° right, 90° up), "
        add("orientation", f"R = {_fmt(e['value'], 2)}",
            f"{angle}Rayleigh p {'< 0.001' if p is not None and p < 0.001 else _fmt(p, 2)}",
            f"{e['n'].get('tracks', 0)} tracks")
    else:
        add("orientation", "", "", "")
    e = m["speed_by_region"]
    body = (e.get("cell_body") or {})
    proc = (e.get("processes") or {})
    add("speed_by_region",
        f"{_fmt(body.get('median'))} vs {_fmt(proc.get('median'))} µm/min",
        "body vs processes", f"{body.get('n', 0)} / {proc.get('n', 0)} segments")

    header = ("Measurement", "Value", "Spread / 95% CI", "n")
    table = [header, *rows]
    widths = [max(len(r[i]) for r in table) for i in range(4)]
    src = doc.get("source", {})
    lines = [
        f"Biology: {src.get('filename') or 'movie'}, {src.get('n_frames')} frames at "
        + ("frame interval unknown" if src.get("frame_interval_s") is None else f"{_fmt(src.get('frame_interval_s'), 3)} s")
        + ", "
        + ("pixel size unknown" if src.get("pixel_size_um") is None else f"{_fmt(src.get('pixel_size_um'), 3)} µm/px")
        + ", one field."
    ]
    for r in table:
        lines.append("  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip())
    for e in m.values():
        if e.get("status") == "usable_with_caveats" and e.get("value") is not None and not e.get("withheld"):
            lines.append(f"{e['label']} usable with caveats: {'; '.join(e.get('caveats') or [])}.")
    if skipped:
        by_reason: dict[str, list[str]] = {}
        for item in skipped:
            label, reason = item.split(": ", 1)
            by_reason.setdefault(reason, []).append(label)
        def _series(labels: list[str]) -> str:
            return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]

        lines.append("Not measurable: " + "; ".join(
            f"{_series(labels)}, because {reason}" for reason, labels in by_reason.items()) + ".")
    outline = doc.get("cell_outline") or {}
    check = outline.get("check") or {}
    if outline.get("source") == "given" and check and check.get("trusted") is False:
        lines.append(f"The given cell mask fails mtrack's outline check ({check.get('reason')}); "
                     "its per-area values are as given.")
    if any(m[k].get("value") is not None and not m[k].get("withheld")
           for k in ("growth_lifetime", "growth_length")):
        lines.append(TRACKED_NOTE)  # only under a printed tracked value
    if robustness:
        lines.append(robustness)
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Figure
# --------------------------------------------------------------------------- #


def figure_paths(path: Any) -> list[Path]:
    """The three files a figure command writes: PNG, SVG and the CSV of plotted values."""
    stem = Path(path).expanduser()
    if stem.suffix.lower() in {".png", ".svg", ".pdf", ".csv"}:
        stem = stem.with_suffix("")
    return [stem.with_name(stem.name + suffix) for suffix in (".png", ".svg", ".csv")]


def _column_csv(columns: Sequence[tuple[str, Sequence[Any]]]) -> bytes:
    """Columns of unequal length side by side; each header names its unit."""
    import csv
    import io
    from itertools import zip_longest

    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow([name for name, _ in columns])
    writer.writerows(zip_longest(*(values for _, values in columns), fillvalue=""))
    return stream.getvalue().encode("utf-8")


def summary_figure(doc: Mapping[str, Any], path: Any, *, dpi: int = 200) -> Any:
    """Write the default results figure as PNG and SVG, and its plotted values as CSV.

    Panels: growth speed, tracked growth lifetime and length, growth direction,
    comet density over time, and the share growing away from the cell body (or
    new comets). Each title states the measurement and its number; a panel whose
    measurement is not measurable says why. Two columns, 8.3 in wide, so type is
    at least 13 px when the figure is shown 832 px wide. Returns the PNG path;
    the SVG and CSV sit beside it (:func:`figure_paths`).
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from .io import _atomic_write_bytes

    m = doc["measurements"]
    png, svg, csv_path = figure_paths(path)
    plotted: list[tuple[str, Sequence[Any]]] = []
    ink = "#1f3b57"
    with plt.rc_context({"font.size": 10, "axes.titlesize": 10.5, "axes.labelsize": 10,
                         "xtick.labelsize": 9.5, "ytick.labelsize": 9.5, "svg.fonttype": "none"}):
        fig = plt.figure(figsize=(8.3, 10.4))

        def _missing(ax, e):
            ax.set_axis_off()
            ax.set_title(e["label"], loc="left")
            ax.text(0.0, 0.8, "Not measurable:\n" + _wrap(e.get("withheld") or e["not_measurable"], 40),
                    va="top", transform=ax.transAxes)

        def _hist(ax, e, unit, title):
            vals = np.asarray(e.get("values") or [], dtype=float)
            if e.get("value") is None or e.get("withheld") or vals.size == 0:
                _missing(ax, e)
                return
            ax.hist(vals, bins=min(40, max(8, int(np.sqrt(vals.size)))), color=ink, alpha=0.85)
            ax.axvline(e["value"], color="#d1495b", lw=1.5)
            ax.set_xlabel(f"{e['label']} ({unit})")
            ax.set_ylabel("Growth segments")
            ax.set_title(title, loc="left")
            plotted.append((f"{e['label']} ({unit}), one per segment", [round(float(x), 4) for x in vals]))

        e = m["growth_speed"]
        _hist(fig.add_subplot(3, 2, 1), e, "µm/min",
              f"Growth speed {_fmt(e['value'])} µm/min\n(median of {e['n'].get('segments', 0)} segments)")
        e = m["growth_lifetime"]
        _hist(fig.add_subplot(3, 2, 2), e, "s",
              f"Tracked growth lasts {_fmt(e['value'], 2)} s\n(median of {e['n'].get('segments', 0)}"
              " seen start to end)")
        e = m["growth_length"]
        _hist(fig.add_subplot(3, 2, 3), e, "µm",
              f"Each tracked growth adds {_fmt(e['value'], 2)} µm\n(median, same segments)")

        e = m["orientation"]
        if e.get("value") is None or e.get("withheld"):
            _missing(fig.add_subplot(3, 2, 4), e)
        else:
            ax = fig.add_subplot(3, 2, 4, projection="polar")
            hist = np.asarray(e["histogram_30deg"], dtype=float)
            theta = np.radians(np.arange(12) * 30 + 15)
            ax.bar(theta, hist, width=np.radians(28), color=ink, alpha=0.85)
            ax.set_yticklabels([])
            ax.set_title(f"Growth direction: R = {_fmt(e['value'], 2)}\n"
                         f"({'no single preferred direction' if e['value'] < 0.1 else 'mean ' + str(e['mean_direction_deg']) + '°'})",
                         loc="left", pad=14)
            plotted.append(("Direction bin centre (°)", [int(x) for x in np.arange(12) * 30 + 15]))
            plotted.append(("Growth segments per 30° bin (count)", [int(x) for x in hist]))

        e = m["comet_density"]
        ax = fig.add_subplot(3, 2, 5)
        if e.get("value") is None or e.get("withheld"):
            _missing(ax, e)
        else:
            series = np.asarray(e["series"], dtype=float)
            dt = float(doc["source"]["frame_interval_s"])
            lo_f, hi_f = e.get("series_frames") or [0, series.size - 1]
            frames = np.arange(lo_f, hi_f + 1)
            # The line shows the frames the median uses (every frame since detections are counted).
            ax.plot(frames * dt, series[lo_f:hi_f + 1], color=ink, lw=1.2)
            ax.axhline(e["value"], color="#d1495b", lw=1, ls="--")
            ax.set_xlabel("Time (s)")
            ax.set_ylabel("Comets per 100 µm² of cell")
            ax.set_ylim(bottom=0)
            ax.set_title(f"{_fmt(e['value'], 2)} comets per 100 µm² of cell\n"
                         f"(median of {hi_f - lo_f + 1} frames)", loc="left")
            plotted.append(("Time (s)", [round(float(x), 4) for x in frames * dt]))
            plotted.append(("Comet density (per 100 µm² of cell)", [round(float(x), 4) for x in series[lo_f:hi_f + 1]]))

        e = m["growth_away_from_body"]
        ax = fig.add_subplot(3, 2, 6)
        if e.get("value") is not None and not e.get("withheld"):
            ax.bar(["away from\nthe cell body", "toward\nthe cell body"], [e["n_away"], e["n_towards"]],
                   color=[ink, "#8aa1b1"])
            ax.set_ylabel("Growth segments in processes")
            ax.set_title(f"{_fmt(e['value'], 2)}% grow away from the cell body\n"
                         f"(n={e['n'].get('segments_classified', 0)} segments in processes)", loc="left")
            plotted.append(("Direction along the process", ["away from the cell body", "toward the cell body"]))
            plotted.append(("Growth segments in processes (count)", [int(e["n_away"]), int(e["n_towards"])]))
        else:
            a = m["appearance_rate"]
            # n1 (7ed8058): an assumed calibration withholds the rate.
            if a.get("value") is not None and not a.get("withheld"):
                ax.set_axis_off()
                ax.set_title(f"{_fmt(a['value'], 2)} new comets\nper 100 µm² per min", loc="left")
                plotted.append(("New comets (per 100 µm² per min)", [round(float(a["value"]), 4)]))
                plotted.append(("New comets 95% CI (per 100 µm² per min)",
                                [round(float(x), 4) for x in (a["ci95"] or [])]))
                ax.text(0.0, 0.8, f"95% CI {_range(a['ci95'], 2)}; {a['n']['new_tracks']} new tracks.\n"
                        "Direction relative to the cell body:\n"
                        + _wrap(e.get("withheld") or e["not_measurable"] or "", 40),
                        va="top", transform=ax.transAxes)
            else:
                _missing(ax, e)

        src = doc.get("source", {})
        fig.suptitle(f"{src.get('filename') or 'movie'}: microtubule growth", fontsize=11.5, x=0.01, ha="left")
        fig.text(0.01, 0.005, _wrap(TRACKED_NOTE, 100), fontsize=9.5, va="bottom", ha="left", color="#333333")
        fig.tight_layout(rect=(0, 0.045, 1, 0.97))
        import io

        payloads = []
        for target, form in ((png, "png"), (svg, "svg")):
            stream = io.BytesIO()
            fig.savefig(stream, format=form, dpi=dpi)
            payloads.append((target, stream.getvalue()))
        plt.close(fig)
    payloads.append((csv_path, _column_csv(plotted)))
    for target, payload in payloads:
        _atomic_write_bytes(target, payload)
    return png


def _wrap(text: str, width: int = 44) -> str:
    import textwrap

    return "\n".join(textwrap.wrap(text, width))


# --------------------------------------------------------------------------- #
# Command line: mtrack biology RESULT.json [--movie M] [--figure F.png]
# --------------------------------------------------------------------------- #


def main(argv: Optional[Sequence[str]] = None, prog: str = "mtrack biology") -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog=prog,
        description="Print the biological measurements of a tracking result as a table, "
                    "and optionally write them as JSON and a summary figure.",
    )
    parser.add_argument("result", help="mtrack.result.v1 JSON written by mtrack track")
    parser.add_argument("--movie", help="the tracked movie; needed for per-area values and "
                        "direction relative to the cell body")
    parser.add_argument("--cell-body", metavar="Y,X", help="cell-body centre in pixels, "
                        "overriding the automatic choice")
    parser.add_argument("--check", metavar="CHECK.json", help="an mtrack check document; "
                        "its threshold spread becomes one sentence under the table")
    parser.add_argument("--json", metavar="OUT.json", help="write the measurements here")
    parser.add_argument("--figure", metavar="OUT.png", help="write the summary figure here, "
                        "as OUT.png, OUT.svg and OUT.csv (the plotted values)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    result = _as_result(args.result)
    movie = _load_movie_for(result, args.movie) if args.movie else None
    body = None
    if args.cell_body:
        try:
            body = [float(v) for v in args.cell_body.split(",")]
            assert len(body) == 2
        except (ValueError, AssertionError):
            parser.error("--cell-body takes Y,X in pixels, for example 250,231")
    check = None
    check_path = Path(args.check) if args.check else Path(args.result).with_name("check.json")
    if check_path.is_file():
        try:
            check = json.loads(check_path.read_text())
        except (OSError, ValueError):
            check = None
    doc = measure(result, movie, cell_body_yx=body)
    print(format_table(doc, robustness_line(check)))
    if args.json:
        Path(args.json).write_text(json.dumps(doc, indent=1, allow_nan=False, default=_json_default))
        print(f"Measurements written to {args.json}")
    if args.figure:
        summary_figure(doc, args.figure)
        png, svg, values = figure_paths(args.figure)
        print(f"Figure: {png}, {svg}; plotted values: {values}")
    return 0


def _assert_same_image(result: Any, movie: Any) -> None:
    """Refuse a loaded movie of another image of the result's file.

    Two images of one file share its SHA-256 and often its shape, so only the
    image index tells them apart. A bare array records no image and is used as
    given.
    """
    from .io import image_index, movie_image_index
    from .types import Movie

    if not isinstance(movie, Movie):
        return
    measured = image_index((result.params or {}).get("load"))
    if movie_image_index(movie) != measured:
        raise ValueError(
            f"the track result measured image {measured} of the file and the movie "
            f"is image {movie_image_index(movie)}; load the movie with series {measured}"
        )


def _load_movie_for(result, path: Any):
    """Load the movie a result was tracked from, with the result's channel, frames and plane."""
    from .io import load_movie, refuse_other_replayed_image, replay_series

    load = (result.params or {}).get("load") or {}
    z = result.source.z_reduction
    axes = result.source.axes_override or load.get("axes_override")
    movie = load_movie(path, channel=int(load.get("channel") or 0),
                       frame_range=load.get("frame_range"),
                       z=z if isinstance(z, (int, str)) and z != "" else "max",
                       axes=axes if isinstance(axes, str) else None,
                       compute_hash=False, series=replay_series(load))
    refuse_other_replayed_image(movie, result.source, load)
    return movie


def write_document(result: Any, path: Any, *, movie: Any = None,
                   check: Optional[Mapping[str, Any]] = None) -> Path:
    """Measure and write ``mtrack.biology.v1`` JSON, with the reply table as ``table_text``."""
    from .io import _atomic_write_bytes

    doc = measure(result, movie)
    doc["table_text"] = format_table(doc, robustness_line(check))
    data = json.dumps(doc, indent=1, ensure_ascii=False, allow_nan=False, default=_json_default)
    return _atomic_write_bytes(path, (data + "\n").encode("utf-8"))


def _json_default(value: Any) -> Any:
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")

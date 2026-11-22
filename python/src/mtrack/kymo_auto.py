"""Automatic streak measurement on a sampled kymograph.

A kymograph row is one frame and a column is one distance sample along the
path, so a moving EB comet draws a bright oblique streak whose slope is its
speed along the path. This module finds those streaks from the image alone,
never from tracker points, so it can cross-check the tracker.

Method (``ridge_trace_theil_sen.v1``):

1. Remove static background: subtract each column's temporal median (lattice,
   cell body, any fixed spot), then each row's median (frame-wide intensity
   changes and bleaching).
2. Smooth along distance only (Gaussian, ``smooth_sigma_px``); rows stay
   independent so fit residuals are not correlated by the filter.
3. Estimate the noise SD robustly (1.4826 x MAD of the background-removed
   image). In each row, a local maximum above ``peak_threshold_sd`` noise SDs is
   a ridge point; a three-point parabola gives its sub-pixel column.
4. Link ridge points row to row. A streak's first link may move at most
   ``max_jump_px``; later links must land within ``max_residual_px`` of the
   position its recent slope predicts. Links are assigned greedily by cost, and
   a streak may skip at most ``max_gap_rows`` rows.
5. Split each linked streak where its slope changes: one line against the best
   two-line split, compared by BIC, recursively.
6. Fit each piece robustly: Theil-Sen slope, inliers within
   max(3 robust SD, 0.75 px), then least squares on the inliers. The slope's
   standard error is the least-squares one, ``s / sqrt(Sxx)``, inflated by
   the AR(1) factor ``sqrt((1 + rho) / (1 - rho))`` for correlated residuals
   (rho small-sample corrected; see :func:`fit_segment`).
7. Score each segment and apply stated cut-offs: rows, displacement, residual
   RMS, contrast (SNR) and slope significance.

Everything here is in kymograph pixel units: rows, columns, and the frame
values each row maps to. :mod:`mtrack.kymograph` converts to physical units.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Optional, Sequence

import numpy as np
from scipy.ndimage import gaussian_filter1d

METHOD = "ridge_trace_theil_sen.v5+track_seeded_pieces"
MAX_SEGMENTS = 400
#: The path's reason when more streaks were traced than a record keeps.
CAP_REASON = f"over {MAX_SEGMENTS} streaks traced; the {MAX_SEGMENTS} strongest were kept"


@dataclass(frozen=True)
class StreakParams:
    """Detection and acceptance settings. Every field is recorded."""

    smooth_sigma_px: float = 1.0
    peak_threshold_sd: float = 2.5
    max_jump_px: float = 12.0
    max_residual_px: float = 1.5
    max_gap_rows: int = 1
    min_rows: int = 6
    min_displacement_px: float = 3.0
    max_rms_px: float = 1.0
    min_snr: float = 3.0
    min_slope_t: float = 5.0
    # v2: the tracked comet's own streak, found inside a corridor around the
    # track (half-width in source px), and the aliasing guard.
    seed_corridor_px: float = 3.0
    alias_max_step_fraction: float = 0.5
    max_comet_step_px: float = 12.0  # used when the record is not calibrated
    max_comet_speed_um_min: float = 40.0  # used when both axes are calibrated
    # The seeded ridge's identity comes from the track, so its scatter is
    # localisation noise (carried into the SE), not a sign of a wrong link.
    seed_max_rms_px: float = 1.5
    # v3: the seeded fit survives crossing comets. A consensus line
    # through every ridge point in a fan around the track; scatter and t on
    # its inliers; a minimum share of the spanned rows on the line.
    seed_inlier_px: float = 1.5
    seed_peak_threshold_sd: float = 2.0
    seed_max_gap_rows: int = 2
    seed_min_inlier_share: float = 0.6
    seed_slope_window_fraction: float = 0.5
    seed_slope_window_px: float = 1.0
    # v3: stated widening of every fitted slope's SE (seeded, traced and
    # consensus). The AR(1) SE alone covered 85-89% per stratum on simulated
    # crossings and 84-89% on simulated movies (dev seeds); x1.25 reaches 90%.
    se_widening: float = 1.25
    # v3: unseeded streaks the tracer missed, by the same consensus line.
    consensus_recall: bool = True
    consensus_inlier_px: float = 1.0
    consensus_min_share: float = 0.75
    # KymographClear-style Fourier direction filtering before ridge finding
    # (tried in v2; off unless it measures better).
    direction_filter: bool = False
    # v5: an unseeded streak must stand out of the image enough for a
    # person to see it. Judged by eye on 150 unseeded passing streaks from
    # four real movies, about one in four sat on nothing. The cut, chosen on
    # half of them and checked on the other half: flank_z (mean excess over
    # the brighter flank, in noise SDs, times sqrt(rows)) and ridge_snr
    # (median ridge height along the line, in noise SDs). 0 turns a test off.
    # Chosen on half A: 1 of 21 passing on nothing, 73% of clear streaks
    # kept; checked on half B: 1 of 30 (3%), 75% of clear kept, 31% of faint.
    faint_min_flank_z: float = 9.25
    faint_min_ridge_snr: float = 6.75
    # The ridge floor is for short lines, where texture fooled the fit; a
    # line spanning this many rows needs only the flank test (2 clear and 1
    # faint judged streaks were that long, none on nothing).
    faint_long_rows: int = 16

    def as_record(self) -> dict[str, Any]:
        return {
            "background": "column_median_then_row_median",
            "smooth_sigma_px": float(self.smooth_sigma_px),
            "peak_threshold_sd": float(self.peak_threshold_sd),
            "max_jump_px": float(self.max_jump_px),
            "max_residual_px": float(self.max_residual_px),
            "max_gap_rows": int(self.max_gap_rows),
            "min_rows": int(self.min_rows),
            "min_displacement_px": float(self.min_displacement_px),
            "max_rms_px": float(self.max_rms_px),
            "min_snr": float(self.min_snr),
            "min_slope_t": float(self.min_slope_t),
            "seed_corridor_px": float(self.seed_corridor_px),
            "seeded_segment_index": 0,
            "alias_max_step_fraction": float(self.alias_max_step_fraction),
            "max_comet_step_px": float(self.max_comet_step_px),
            "max_comet_speed_um_min": float(self.max_comet_speed_um_min),
            "seed_max_rms_px": float(self.seed_max_rms_px),
            "seed_inlier_px": float(self.seed_inlier_px),
            "seed_peak_threshold_sd": float(self.seed_peak_threshold_sd),
            "seed_max_gap_rows": int(self.seed_max_gap_rows),
            "seed_min_inlier_share": float(self.seed_min_inlier_share),
            "seed_slope_window_fraction": float(self.seed_slope_window_fraction),
            "seed_slope_window_px": float(self.seed_slope_window_px),
            "se_widening": float(self.se_widening),
            "consensus_recall": bool(self.consensus_recall),
            "consensus_inlier_px": float(self.consensus_inlier_px),
            "consensus_min_share": float(self.consensus_min_share),
            "se_model": "ar1_exact_design_t_times_se_widening",
            "se_floor_columns": float(SE_FLOOR_COLUMNS),
            "se_end_columns": float(SE_END_COLUMNS),
            # v4: the tracked comet is covered by consecutive straight pieces,
            # each its own segment; kymograph.auto_measure lists their ids in
            # params["seeded_segment_ids"].
            "seed_pieces": "consensus_split_at_slope_changes_corridor_fallback",
            "seed_max_pieces": int(SEED_MAX_PIECES),
            "seed_corridor_min_rows": int(CORRIDOR_MIN_ROWS),
            # v5: the faint-streak cut on unseeded streaks.
            "faint_min_flank_z": float(self.faint_min_flank_z),
            "faint_min_ridge_snr": float(self.faint_min_ridge_snr),
            "faint_long_rows": int(self.faint_long_rows),
        }


DEFAULT_PARAMS = StreakParams()


@dataclass
class Streak:
    """One fitted segment in kymograph pixel space."""

    rows: np.ndarray  # inlier rows used in the fit
    columns: np.ndarray  # inlier sub-pixel columns
    frames: np.ndarray  # frame value of each inlier row
    slope: float  # columns per frame
    intercept: float  # column at frame 0
    slope_se: float
    rms: float
    snr: float
    passes: bool = False
    reason: Optional[str] = None
    score: float = 0.0
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def n_rows(self) -> int:
        return int(np.unique(self.rows).size)

    @property
    def slope_t(self) -> float:
        if self.slope_se <= 0:
            return math.inf if self.slope != 0 else 0.0
        return abs(self.slope) / self.slope_se

    def column_at(self, frame: float) -> float:
        return self.intercept + self.slope * frame

    @property
    def displacement(self) -> float:
        return abs(self.slope) * float(self.frames.max() - self.frames.min())


def remove_background(image: np.ndarray) -> np.ndarray:
    """Column-median then row-median background removal."""
    img = np.asarray(image, dtype=float)
    out = img - np.median(img, axis=0, keepdims=True)
    out = out - np.median(out, axis=1, keepdims=True)
    return out


def _robust_sd(values: np.ndarray) -> float:
    values = np.asarray(values, dtype=float).ravel()
    if values.size == 0:
        return 0.0
    mad = float(np.median(np.abs(values - np.median(values))))
    return 1.4826 * mad


def noise_sd(filtered: np.ndarray) -> float:
    """Noise SD of a background-removed kymograph, robust to dense streaks.

    v1 took 1.4826 x MAD of every pixel, so on a crowded kymograph (streaks
    over much of the image) the streaks themselves inflated the "noise" and
    raised the ridge threshold until plain streaks went unseen. Rows are
    separate frames, so their noise is independent: the MAD of differences
    between neighbouring rows, divided by sqrt(2), measures it while a
    streak contributes only along its flanks. The smaller of the two
    estimates is used.
    """
    img = np.asarray(filtered, dtype=float)
    whole = _robust_sd(img)
    if img.shape[0] < 3:
        return whole
    rows = _robust_sd(np.diff(img, axis=0)) / math.sqrt(2.0)
    return float(min(whole, rows)) if rows > 0 else whole


def ridge_points(
    image: np.ndarray, params: StreakParams = DEFAULT_PARAMS
) -> tuple[list[np.ndarray], list[np.ndarray], np.ndarray, float]:
    """Per-row sub-pixel ridge columns and heights, plus the filtered image."""
    filtered = remove_background(image)
    if params.smooth_sigma_px > 0 and filtered.shape[1] >= 3:
        filtered = gaussian_filter1d(
            filtered, params.smooth_sigma_px, axis=1, mode="nearest"
        )
    sd = noise_sd(filtered)
    columns: list[np.ndarray] = []
    heights: list[np.ndarray] = []
    if sd <= 0 or filtered.shape[1] < 3:
        for _ in range(filtered.shape[0]):
            columns.append(np.empty(0))
            heights.append(np.empty(0))
        return columns, heights, filtered, sd
    threshold = params.peak_threshold_sd * sd
    left = filtered[:, :-2]
    mid = filtered[:, 1:-1]
    right = filtered[:, 2:]
    is_peak = (mid > left) & (mid >= right) & (mid > threshold)
    for row in range(filtered.shape[0]):
        idx = np.nonzero(is_peak[row])[0] + 1
        if idx.size == 0:
            columns.append(np.empty(0))
            heights.append(np.empty(0))
            continue
        a = filtered[row, idx - 1]
        b = filtered[row, idx]
        c = filtered[row, idx + 1]
        denom = a - 2.0 * b + c
        with np.errstate(divide="ignore", invalid="ignore"):
            delta = np.where(denom < 0, 0.5 * (a - c) / denom, 0.0)
        delta = np.clip(delta, -0.5, 0.5)
        columns.append(idx + delta)
        heights.append(b - 0.25 * (a - c) * delta)
    return columns, heights, filtered, sd


def local_slopes(filtered: np.ndarray, sigma: float = 1.5) -> np.ndarray:
    """Streak direction at every pixel, as columns per row (structure tensor).

    The direction filtering of KymographClear in its simplest form: the
    smoothed gradient tensor's dominant orientation is across the streak, so
    the streak runs perpendicular to it. Near-horizontal orientations (faster
    than 50 columns per row) are clipped.
    """
    from scipy.ndimage import gaussian_filter, sobel

    gx = sobel(filtered, axis=1, mode="nearest")
    gt = sobel(filtered, axis=0, mode="nearest")
    jxx = gaussian_filter(gx * gx, sigma, mode="nearest")
    jtt = gaussian_filter(gt * gt, sigma, mode="nearest")
    jxt = gaussian_filter(gx * gt, sigma, mode="nearest")
    theta = 0.5 * np.arctan2(2.0 * jxt, jxx - jtt)  # gradient angle in (x, t)
    cos_t = np.cos(theta)
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = -np.sin(theta) / np.where(np.abs(cos_t) < 0.02, 0.02, cos_t)
    return np.clip(slope, -50.0, 50.0)


def link_ridges(
    columns: Sequence[np.ndarray],
    frames: np.ndarray,
    params: StreakParams = DEFAULT_PARAMS,
    slopes: Optional[np.ndarray] = None,
    step_px: float = 1.0,
) -> list[list[tuple[int, float]]]:
    """Link per-row ridge points into streaks (lists of (row, column)).

    ``slopes`` (columns per row, from :func:`local_slopes`) seeds the first
    link of a streak with the local streak direction, so in a dense
    kymograph the first step follows the streak rather than the nearest
    neighbouring comet.
    """
    active: list[list[tuple[int, float]]] = []
    done: list[list[tuple[int, float]]] = []
    # Bounds are stated in source pixels; the image is in columns of step_px.
    max_jump = params.max_jump_px / step_px
    max_residual = params.max_residual_px / step_px

    def predict(streak: list[tuple[int, float]], row: int) -> tuple[float, bool]:
        last_row, last_col = streak[-1]
        if len(streak) < 2:
            if slopes is not None:
                c = int(np.clip(round(last_col), 0, slopes.shape[1] - 1))
                guess = last_col + float(slopes[last_row, c]) * (row - last_row)
                if abs(guess - last_col) <= max_jump:
                    return guess, True
            return last_col, False
        tail = streak[-5:]
        f = np.array([frames[r] for r, _ in tail], dtype=float)
        c = np.array([col for _, col in tail], dtype=float)
        if np.ptp(f) <= 0:
            return last_col, False
        slope = float(np.polyfit(f, c, 1)[0])
        return last_col + slope * (frames[row] - frames[last_row]), True

    for row, cols in enumerate(columns):
        still: list[list[tuple[int, float]]] = []
        for streak in active:
            if row - streak[-1][0] - 1 > params.max_gap_rows:
                done.append(streak)
            else:
                still.append(streak)
        active = still
        pairs: list[tuple[float, int, int]] = []
        for s_index, streak in enumerate(active):
            guess, predicted = predict(streak, row)
            bound = max_residual if predicted else max_jump
            if predicted:
                gap = row - streak[-1][0]
                bound = bound * math.sqrt(gap)
            for p_index, col in enumerate(cols):
                cost = abs(float(col) - guess)
                if cost <= bound:
                    pairs.append((cost, s_index, p_index))
        pairs.sort()
        used_s: set[int] = set()
        used_p: set[int] = set()
        for cost, s_index, p_index in pairs:
            if s_index in used_s or p_index in used_p:
                continue
            used_s.add(s_index)
            used_p.add(p_index)
            active[s_index].append((row, float(cols[p_index])))
        for p_index, col in enumerate(cols):
            if p_index not in used_p:
                active.append([(row, float(col))])
    done.extend(active)
    return [s for s in done if len(s) >= 2]


def _ols(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    """Slope, intercept, residual sum of squares."""
    xm, ym = float(x.mean()), float(y.mean())
    sxx = float(((x - xm) ** 2).sum())
    if sxx <= 0:
        return 0.0, ym, float(((y - ym) ** 2).sum())
    slope = float(((x - xm) * (y - ym)).sum() / sxx)
    intercept = ym - slope * xm
    rss = float(((y - intercept - slope * x) ** 2).sum())
    return slope, intercept, rss


def _split_points(
    x: np.ndarray, y: np.ndarray, min_rows: int, depth: int = 0
) -> list[tuple[int, int]]:
    """Recursive BIC split of a linked streak into straight pieces."""
    n = x.size
    if n < 2 * min_rows or depth > 6:
        return [(0, n)]
    floor = n * 0.05**2  # localisation floor keeps log() finite
    _, _, rss1 = _ols(x, y)
    bic1 = n * math.log(max(rss1, floor) / n) + 2 * math.log(n)
    best = None
    for k in range(min_rows, n - min_rows + 1):
        _, _, ra = _ols(x[:k], y[:k])
        _, _, rb = _ols(x[k:], y[k:])
        rss2 = ra + rb
        if best is None or rss2 < best[0]:
            best = (rss2, k)
    if best is None:
        return [(0, n)]
    bic2 = n * math.log(max(best[0], floor) / n) + 5 * math.log(n)
    if bic2 >= bic1 - 6.0:
        return [(0, n)]
    k = best[1]
    left = _split_points(x[:k], y[:k], min_rows, depth + 1)
    right = _split_points(x[k:], y[k:], min_rows, depth + 1)
    return left + [(a + k, b + k) for a, b in right]


def theil_sen(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    n = x.size
    if n < 2:
        return 0.0, float(y.mean()) if n else 0.0
    i, j = np.triu_indices(n, k=1)
    dx = x[j] - x[i]
    keep = dx != 0
    if not keep.any():
        return 0.0, float(np.median(y))
    slope = float(np.median((y[j] - y[i])[keep] / dx[keep]))
    intercept = float(np.median(y - slope * x))
    return slope, intercept


SE_FLOOR_COLUMNS = 0.05
# v4: unseeded streaks of 6-9 rows at SNR 15 were covered 23 of 30
# times on held-out seeds, 2-6 SE off and 9 of 10 misses low; 7 of 10 were
# comets on microtubules under 1 µm long, whose comet peak lags the tip by a
# growing amount. That error sits at the streak's ends and does not shrink
# with more rows inside it, so each fit's SE gains sqrt(2) * SE_END_COLUMNS /
# (frames spanned) in quadrature: large on a 6-row streak, negligible on 30.
SE_END_COLUMNS = 0.25


def ar1_slope_se(x: np.ndarray, resid: np.ndarray) -> float:
    """Standard error of an OLS slope whose errors follow an AR(1) process.

    Ridge positions in neighbouring rows share pixel-locking and background
    errors, so the residuals are correlated and the iid ``s / sqrt(Sxx)`` is
    too small; the asymptotic factor ``sqrt((1 + rho) / (1 - rho))`` is still
    too small on short traces. This uses the exact finite-sample result for
    the actual design instead:

    - rho: lag-1 autocorrelation of the residuals in x order, plus the
      short-trace correction ``(2 + 4 max(rho, 0)) / n`` (fitted residuals
      understate it), clipped to [0, 0.95];
    - sigma^2 = RSS / tr(M R), unbiased for AR(1) errors (M = I - H, the
      residual maker; R_ij = rho^|i - j| over the row spacing);
    - Var(slope) = sigma^2 w' R w with w = (x - mean) / Sxx;
    - then scaled by t(0.975, df) / 1.96 with df = effective n - 2, so that
      slope +- 1.96 SE is a 95% interval on short traces too.

    A 0.05 px localisation floor (``SE_FLOOR_COLUMNS``) keeps a noiseless fit
    from claiming SE 0.
    """
    x = np.asarray(x, dtype=float)
    r = np.asarray(resid, dtype=float)
    n = x.size
    xm = float(x.mean())
    sxx = float(((x - xm) ** 2).sum())
    if n < 3 or sxx <= 0:
        return math.inf
    order = np.argsort(x)
    xs, rs = x[order], r[order]
    rho = 0.0
    if n >= 4:
        r0 = float((rs**2).sum())
        if r0 > 0:
            rho = float((rs[1:] * rs[:-1]).sum() / r0)
        rho = rho + (2.0 + 4.0 * max(rho, 0.0)) / n
    rho = min(max(rho, 0.0), 0.95)
    # Correlation decays with the row spacing actually present (gaps count).
    gaps = np.abs(xs[:, None] - xs[None, :])
    unit = float(np.median(np.diff(xs))) if n > 1 else 1.0
    unit = unit if unit > 0 else 1.0
    big_r = rho ** (gaps / unit)
    design = np.column_stack([np.ones(n), xs])
    hat = design @ np.linalg.pinv(design.T @ design) @ design.T
    m = np.eye(n) - hat
    trace = float(np.trace(m @ big_r))
    rss = float((rs**2).sum())
    sigma2 = rss / trace if trace > 0 else rss / max(n - 2, 1)
    sigma2 = max(sigma2, SE_FLOOR_COLUMNS**2)
    w = (xs - xm) / sxx
    var = sigma2 * float(w @ big_r @ w)
    n_eff = n * (1.0 - rho) / (1.0 + rho)
    df = max(n_eff - 2.0, 1.0)
    from scipy.stats import t as student_t

    scale = float(student_t.ppf(0.975, df)) / 1.959964
    return math.sqrt(max(var, 0.0)) * scale


def fit_segment(
    rows: np.ndarray,
    cols: np.ndarray,
    frames_of_rows: np.ndarray,
    filtered: np.ndarray,
    noise_sd: float,
) -> Optional[Streak]:
    """Theil-Sen, inlier selection, then least squares with its standard error."""
    f = frames_of_rows[rows].astype(float)
    ts_slope, ts_int = theil_sen(f, cols)
    resid = cols - (ts_int + ts_slope * f)
    tol = max(3.0 * _robust_sd(resid), 0.75)
    inl = np.abs(resid) <= tol
    if inl.sum() < 3:
        return None
    fi, ci, ri = f[inl], cols[inl], rows[inl]
    slope, intercept, rss = _ols(fi, ci)
    n = fi.size
    sxx = float(((fi - fi.mean()) ** 2).sum())
    if sxx <= 0:
        return None
    slope_se = ar1_slope_se(fi, ci - (intercept + slope * fi))
    # v4: an end-position error the residuals cannot show (see SE_END_COLUMNS).
    span = float(fi.max() - fi.min())
    slope_se = math.hypot(slope_se, math.sqrt(2.0) * SE_END_COLUMNS / span)
    rms = math.sqrt(rss / n)
    col_idx = np.clip(np.rint(ci).astype(int), 0, filtered.shape[1] - 1)
    heights = filtered[ri, col_idx]
    snr = float(np.median(heights) / noise_sd) if noise_sd > 0 else 0.0
    return Streak(
        rows=ri,
        columns=ci,
        frames=fi,
        slope=slope,
        intercept=intercept,
        slope_se=slope_se,
        rms=rms,
        snr=snr,
    )


def judge(
    streak: Streak, params: StreakParams = DEFAULT_PARAMS, step_px: float = 1.0
) -> Streak:
    """Apply the stated cut-offs (in source pixels) and a 0..1 ranking score."""
    displacement_px = streak.displacement * step_px
    rms_px = streak.rms * step_px
    checks = (
        (streak.n_rows >= params.min_rows, f"shorter than {params.min_rows} rows"),
        (
            displacement_px >= params.min_displacement_px,
            f"moves less than {params.min_displacement_px:g} px",
        ),
        (rms_px <= params.max_rms_px, f"scatter above {params.max_rms_px:g} px RMS"),
        (streak.snr >= params.min_snr, f"contrast below SNR {params.min_snr:g}"),
        (
            streak.slope_t >= params.min_slope_t,
            f"slope not distinct from zero (t < {params.min_slope_t:g})",
        ),
    )
    failed = [reason for ok, reason in checks if not ok]
    streak.passes = not failed
    streak.reason = failed[0] if failed else None
    length_term = min(1.0, streak.n_rows / (3.0 * params.min_rows))
    snr_term = min(1.0, streak.snr / (3.0 * params.min_snr))
    rms_term = max(0.0, 1.0 - rms_px / (2.0 * params.max_rms_px))
    streak.score = round((length_term + snr_term + rms_term) / 3.0, 6)
    return streak


# v5: the faint-streak cut is a downgrade the validator rechecks the same way.
ALIAS_REASON_PREFIXES = ("steps ", "streaks repeat every ", "faint streak")


def streak_spacing(filtered: np.ndarray) -> tuple[Optional[float], float]:
    """Typical distance between parallel streaks, and the ridge width (columns).

    The autocorrelation along distance, averaged over rows: its first peak
    after the central lobe is the streak spacing (None when the kymograph has
    no repeat, i.e. the peak is under 0.15 of the zero-lag value), and its
    half-width at half maximum times sqrt(2) is the ridge FWHM.
    """
    img = np.asarray(filtered, dtype=float)
    img = img - img.mean(axis=1, keepdims=True)
    n_cols = img.shape[1]
    if n_cols < 6:
        return None, 1.0
    size = 1 << int(math.ceil(math.log2(2 * n_cols)))
    spec = np.fft.rfft(img, n=size, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=size, axis=1)[:, :n_cols].sum(axis=0)
    ac = ac / np.maximum(n_cols - np.arange(n_cols), 1)
    if ac[0] <= 0:
        return None, 1.0
    ac = ac / ac[0]
    below = np.nonzero(ac < 0.5)[0]
    if below.size == 0:
        return None, float(n_cols)
    k = int(below[0])
    hwhm = (k - 1) + (ac[k - 1] - 0.5) / max(ac[k - 1] - ac[k], 1e-9)
    width = math.sqrt(2.0) * hwhm
    limit = n_cols // 2
    trough = None
    for lag in range(k, limit - 1):
        if trough is None and ac[lag] <= ac[lag + 1]:
            trough = lag
        if trough is not None and ac[lag] >= ac[lag - 1] and ac[lag] > ac[lag + 1]:
            if ac[lag] >= 0.15 and ac[lag] - ac[trough] >= 0.1:
                a, b, c = ac[lag - 1], ac[lag], ac[lag + 1]
                denom = a - 2 * b + c
                delta = 0.5 * (a - c) / denom if denom < 0 else 0.0
                return float(lag + np.clip(delta, -0.5, 0.5)), width
            # A weak peak (dim comets between bright ones) may hide a strong
            # repeat further out: keep looking from the next trough.
            trough = None
    return None, width


def alias_reason(
    filtered: np.ndarray,
    frames_of_rows: np.ndarray,
    row0: int,
    row1: int,
    col0: float,
    col1: float,
    slope: float,
    params: StreakParams = DEFAULT_PARAMS,
    step_px: float = 1.0,
    cap_px_per_frame: Optional[float] = None,
) -> Optional[str]:
    """Why an unseeded passing streak is downgraded, from the stored pixels.

    The aliasing guard first (:func:`_alias_only_reason`), then (v5) the
    faint-streak cut (:func:`faint_reason`). Only unseeded streaks reach it,
    in :func:`measure_streaks` and in the record validator's recheck.
    """
    why = _alias_only_reason(
        filtered, frames_of_rows, row0, row1, col0, col1, slope, params, step_px,
        cap_px_per_frame,
    )
    if why is not None:
        return why
    return faint_reason(filtered, frames_of_rows, row0, row1, col0, col1, params)


def _alias_only_reason(
    filtered: np.ndarray,
    frames_of_rows: np.ndarray,
    row0: int,
    row1: int,
    col0: float,
    col1: float,
    slope: float,
    params: StreakParams = DEFAULT_PARAMS,
    step_px: float = 1.0,
    cap_px_per_frame: Optional[float] = None,
) -> Optional[str]:
    """Why an unseeded streak's slope may be an alias of its neighbours'.

    With parallel streaks every ``s`` columns, a tracer that joins comet A in
    one row to comet B in the next draws a straight line whose step per row
    is the true step minus a multiple of ``s``: a confident, wrong slope. In
    a repeating field the sampled image cannot tell a step ``v`` from
    ``v +- s``, so the streak fails when, around it (its own rows, columns
    within reach), the streaks repeat and either
    1. its step per row exceeds ``alias_max_step_fraction`` (half) of ``s``, or
    2. a step one spacing away is still a plausible comet step
       (``cap_px_per_frame``: ``max_comet_speed_um_min`` when calibrated,
       else ``max_comet_step_px``).
    ``slope`` is in columns per frame; ``col0``/``col1`` are the fitted
    line's columns at ``row0``/``row1``.
    """
    img = np.asarray(filtered, dtype=float)
    frames = np.asarray(frames_of_rows, dtype=float)
    row0, row1 = int(row0), int(row1)
    if row1 <= row0:
        return None
    per_row = float(frames[row1] - frames[row0]) / float(row1 - row0)
    step = slope * per_row  # columns per row, signed
    cap_px = params.max_comet_step_px if cap_px_per_frame is None else cap_px_per_frame
    cap = cap_px / step_px * per_row
    margin = int(math.ceil(cap + abs(step) + 16.0 / step_px))
    lo = int(max(0, math.floor(min(col0, col1)) - margin))
    hi = int(min(img.shape[1], math.ceil(max(col0, col1)) + margin + 1))
    crop = img[row0 : row1 + 1, lo:hi]
    if crop.shape[0] < 2 or crop.shape[1] < 6:
        return None
    spacing, _width = streak_spacing(crop)
    if spacing is None or spacing <= 0:
        return None
    sp_px = spacing * step_px
    if abs(step) > params.alias_max_step_fraction * spacing:
        return (
            f"steps {abs(step) * step_px:.1f} px per row, over half the "
            f"{sp_px:.1f} px streak spacing; may join neighbouring comets"
        )
    alternative = min(abs(step + spacing), abs(step - spacing))
    if alternative <= cap:
        return (
            f"streaks repeat every {sp_px:.1f} px; a comet stepping "
            f"{alternative * step_px:.1f} px per row would draw the same picture"
        )
    return None


FAINT_REASON = "faint streak: not measured"
FAINT_FLANK_COLUMNS = (3.0, 4.0, 5.0)


def faint_line_stats(
    filtered: np.ndarray,
    frames_of_rows: np.ndarray,
    row0: int,
    row1: int,
    col0: float,
    col1: float,
    sd: Optional[float] = None,
    peak_threshold_sd: float = DEFAULT_PARAMS.peak_threshold_sd,
    ridge_reach_columns: float = 1.0,
) -> tuple[float, float]:
    """How far a drawn line stands out of the filtered kymograph.

    Returns ``(flank_z, ridge_snr)``. In each row from ``row0`` to ``row1``
    the line's value is compared with the brighter of its two flanks (the
    mean 3-5 columns out on each side); ``flank_z`` is the mean of that
    difference in noise SDs times the square root of the rows (rows are
    independent: smoothing runs along distance only). ``ridge_snr`` is the
    median height, in noise SDs, of the ridge point nearest the line in each
    row (within ``ridge_reach_columns``; found as :func:`ridge_points` finds
    them), so it follows the fit's own SNR. Both come from the stored pixels
    and the stored line ends, so a record's validator can recompute them.
    """
    img = np.asarray(filtered, dtype=float)
    frames = np.asarray(frames_of_rows, dtype=float)
    row0, row1 = int(row0), int(row1)
    if sd is None:
        sd = noise_sd(img)
    if row1 < row0 or sd <= 0 or img.shape[1] < 3:
        return 0.0, 0.0
    span = float(frames[row1] - frames[row0])
    xs = np.arange(img.shape[1], dtype=float)
    threshold = peak_threshold_sd * sd
    diff: list[float] = []
    heights: list[float] = []
    for r in range(row0, row1 + 1):
        frac = 0.0 if span <= 0 else float(frames[r] - frames[row0]) / span
        c = col0 + (col1 - col0) * frac
        v = float(np.interp(c, xs, img[r]))
        flanks = []
        for sign in (-1.0, 1.0):
            vals = [
                float(np.interp(c + sign * d, xs, img[r]))
                for d in FAINT_FLANK_COLUMNS
                if 0.0 <= c + sign * d <= xs[-1]
            ]
            if vals:
                flanks.append(float(np.mean(vals)))
        if flanks:
            diff.append(v - max(flanks))
        lo = int(max(1, math.floor(c - ridge_reach_columns)))
        hi = int(min(img.shape[1] - 2, math.ceil(c + ridge_reach_columns)))
        best_d, best_h = None, None
        for i in range(lo, hi + 1):
            pa, pb, pc = img[r, i - 1], img[r, i], img[r, i + 1]
            if not (pb > pa and pb >= pc and pb > threshold):
                continue
            denom = pa - 2.0 * pb + pc
            delta = float(np.clip(0.5 * (pa - pc) / denom, -0.5, 0.5)) if denom < 0 else 0.0
            d = abs(i + delta - c)
            if d <= ridge_reach_columns and (best_d is None or d < best_d):
                best_d, best_h = d, float(pb - 0.25 * (pa - pc) * delta)
        if best_h is not None:
            heights.append(best_h)
    flank_z = float(np.mean(diff) / sd * math.sqrt(len(diff))) if diff else 0.0
    ridge_snr = float(np.median(heights) / sd) if heights else 0.0
    return flank_z, ridge_snr


def faint_reason(
    filtered: np.ndarray,
    frames_of_rows: np.ndarray,
    row0: int,
    row1: int,
    col0: float,
    col1: float,
    params: StreakParams = DEFAULT_PARAMS,
) -> Optional[str]:
    """``FAINT_REASON`` when an unseeded line stands too little above its
    flanks, or (lines shorter than ``faint_long_rows``) sits on too faint a
    ridge, for a person to see a streak there (judged by eye on
    150 real streaks); otherwise None."""
    if params.faint_min_flank_z <= 0 and params.faint_min_ridge_snr <= 0:
        return None
    flank_z, ridge_snr = faint_line_stats(
        filtered, frames_of_rows, row0, row1, col0, col1,
        peak_threshold_sd=params.peak_threshold_sd,
    )
    if flank_z < params.faint_min_flank_z:
        return FAINT_REASON
    short = int(row1) - int(row0) + 1 < params.faint_long_rows
    if short and ridge_snr < params.faint_min_ridge_snr:
        return FAINT_REASON
    return None


def streak_line_ends(streak: Streak, frames_of_rows: np.ndarray, n_cols: int) -> tuple[int, int, float, float]:
    """First and last fitted rows and the fitted line's (clipped) columns there,
    exactly as the record stores them."""
    row0, row1 = int(streak.rows.min()), int(streak.rows.max())
    col0 = float(np.clip(streak.column_at(float(frames_of_rows[row0])), 0.0, n_cols - 1))
    col1 = float(np.clip(streak.column_at(float(frames_of_rows[row1])), 0.0, n_cols - 1))
    return row0, row1, col0, col1


def _corridor_ridge(
    filtered: np.ndarray,
    frames: np.ndarray,
    rows: np.ndarray,
    centre_at: np.ndarray,
    half: float,
    params: StreakParams,
) -> tuple[list[int], list[float], int, float]:
    """Ridge positions inside a corridor around ``centre_at`` (column per row).

    Each row is first averaged with its two neighbours shifted along the
    corridor's own local direction (weights 1/4, 1/2, 1/4); the symmetric
    average leaves the centre row's peak where the image puts it. Returns the
    rows and sub-pixel columns found, the count of rows whose brightest point
    lies just outside the corridor, and the noise SD used.
    """
    n_rows, n_cols = filtered.shape
    grid = np.arange(n_cols, dtype=float)
    oriented = filtered.copy()
    for r in range(1, n_rows - 1):
        up = np.interp(grid + (centre_at[r - 1] - centre_at[r]), grid, filtered[r - 1])
        down = np.interp(grid + (centre_at[r + 1] - centre_at[r]), grid, filtered[r + 1])
        oriented[r] = 0.5 * filtered[r] + 0.25 * (up + down)
    sd = noise_sd(oriented)
    threshold = params.peak_threshold_sd * sd
    got_rows: list[int] = []
    got_cols: list[float] = []
    edge = 0
    for r in rows:
        centre = float(centre_at[r])
        lo = int(max(0, math.floor(centre - half)))
        hi = int(min(n_cols - 1, math.ceil(centre + half)))
        if hi - lo < 2:
            continue
        window = oriented[r, lo : hi + 1]
        k = int(np.argmax(window))
        c = lo + k
        outside_higher = (
            (k == 0 and c > 0 and oriented[r, c - 1] > window[k])
            or (k == window.size - 1 and c < n_cols - 1 and oriented[r, c + 1] > window[k])
        )
        if outside_higher:
            edge += 1
            continue
        if window[k] <= threshold:
            continue
        aa = oriented[r, c - 1] if c > 0 else window[k]
        bb = oriented[r, c]
        cc = oriented[r, c + 1] if c < n_cols - 1 else window[k]
        denom = aa - 2.0 * bb + cc
        delta = float(np.clip(0.5 * (aa - cc) / denom, -0.5, 0.5)) if denom < 0 else 0.0
        got_rows.append(int(r))
        got_cols.append(c + delta)
    return got_rows, got_cols, edge, sd


def _track_line(tf: np.ndarray, tc: np.ndarray) -> tuple[float, float, float]:
    """The track's own line: Theil-Sen slope, its middle frame, and the
    column there. Used only to place the search window."""
    slope, intercept = theil_sen(tf, tc)
    fm = float(np.median(tf))
    return float(slope), fm, float(intercept + slope * fm)


def _search_window(s0: float, step_px: float, params: StreakParams) -> tuple[float, float]:
    """Half-widths of the seeded search, in columns per frame and columns.

    The slope window is wide enough that a track whose own slope is wrong by
    half (or by ``seed_slope_window_px`` px per frame when it barely moves)
    still has the true line inside it, so the window never holds the answer
    near the track's slope.
    """
    s_half = max(
        params.seed_slope_window_fraction * abs(s0),
        params.seed_slope_window_px / step_px,
    )
    return s_half, params.seed_corridor_px / step_px


def line_search(
    filtered: np.ndarray,
    frames: np.ndarray,
    rows: np.ndarray,
    fm: float,
    c0: float,
    s0: float,
    s_half: float,
    c_half: float,
    flank: float = 2.5,
    trim: float = 0.15,
) -> tuple[float, float, float]:
    """Local Radon transform around a guess (method a, kept for comparison).

    Candidate lines ``column = c + s (frame - fm)`` with ``|s - s0| <= s_half``
    and ``|c - c0| <= c_half`` are scored by the mean intensity along the
    line minus the mean of two flanks ``flank`` columns either side; the
    brightest ``trim`` share of rows is dropped first so a crossing comet's
    few bright rows do not choose the line. Returns the refined slope,
    offset and the peak score. Its row bootstrap is in
    :func:`line_search_bootstrap`.
    """
    contrib, slopes, offsets = _line_contributions(
        filtered, frames, rows, fm, c0, s0, s_half, c_half, flank
    )
    score = _trimmed_mean(contrib, trim)
    return _refine_peak(score, slopes, offsets)


def _line_contributions(filtered, frames, rows, fm, c0, s0, s_half, c_half, flank):
    n_cols = filtered.shape[1]
    s_step = max(0.02, s_half / 40.0)
    slopes = np.arange(s0 - s_half, s0 + s_half + 1e-9, s_step)
    offsets = np.arange(c0 - c_half, c0 + c_half + 1e-9, 0.25)
    grid = np.arange(n_cols, dtype=float)
    dt = frames[rows] - fm
    contrib = np.empty((rows.size, slopes.size, offsets.size))
    for k, r in enumerate(rows):
        x = offsets[None, :] + slopes[:, None] * dt[k]
        on = np.interp(x, grid, filtered[r], left=np.nan, right=np.nan)
        side = 0.5 * (
            np.interp(x - flank, grid, filtered[r], left=np.nan, right=np.nan)
            + np.interp(x + flank, grid, filtered[r], left=np.nan, right=np.nan)
        )
        contrib[k] = on - side
    return contrib, slopes, offsets


def _trimmed_mean(contrib: np.ndarray, trim: float) -> np.ndarray:
    n = contrib.shape[0]
    drop = int(math.floor(trim * n))
    filled = np.where(np.isnan(contrib), -np.inf, contrib)
    if drop > 0:
        part = np.sort(filled, axis=0)[: n - drop]
    else:
        part = filled
    part = np.where(np.isinf(part), np.nan, part)
    with np.errstate(invalid="ignore"):
        out = np.nanmean(part, axis=0)
    return np.where(np.isnan(out), -np.inf, out)


def _refine_peak(score: np.ndarray, slopes: np.ndarray, offsets: np.ndarray) -> tuple[float, float, float]:
    i, j = np.unravel_index(int(np.argmax(score)), score.shape)
    best = float(score[i, j])

    def parabola(a: float, b: float, c: float) -> float:
        denom = a - 2.0 * b + c
        if not np.isfinite(denom) or denom >= 0:
            return 0.0
        return float(np.clip(0.5 * (a - c) / denom, -0.5, 0.5))

    di = parabola(score[i - 1, j], score[i, j], score[i + 1, j]) if 0 < i < len(slopes) - 1 else 0.0
    dj = parabola(score[i, j - 1], score[i, j], score[i, j + 1]) if 0 < j < len(offsets) - 1 else 0.0
    s_step = slopes[1] - slopes[0] if len(slopes) > 1 else 0.0
    return float(slopes[i] + di * s_step), float(offsets[j] + dj * 0.25), best


def line_search_bootstrap(
    filtered, frames, rows, fm, c0, s0, s_half, c_half, n_boot=200, block=3, seed=0
) -> tuple[float, float]:
    """Slope from the line search and its SE from a moving-block bootstrap
    over rows (method a)."""
    contrib, slopes, offsets = _line_contributions(
        filtered, frames, rows, fm, c0, s0, s_half, c_half, 2.5
    )
    slope, _off, _score = _refine_peak(_trimmed_mean(contrib, 0.15), slopes, offsets)
    rng = np.random.default_rng(seed)
    n = rows.size
    starts = np.arange(max(n - block + 1, 1))
    reps = []
    for _ in range(n_boot):
        picks = rng.choice(starts, size=int(math.ceil(n / block)))
        idx = (picks[:, None] + np.arange(block)[None, :]).ravel()[:n]
        idx = np.clip(idx, 0, n - 1)
        reps.append(_refine_peak(_trimmed_mean(contrib[idx], 0.15), slopes, offsets)[0])
    return slope, float(np.std(reps, ddof=1))


def _best_runs(hit: np.ndarray, rows: np.ndarray, max_gap: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per candidate (axis 0), the longest run of hit rows whose gaps are at
    most ``max_gap`` missing rows: its hit count, first and last row index."""
    n_cand, n_rows = hit.shape
    best = np.zeros(n_cand, dtype=int)
    best_lo = np.zeros(n_cand, dtype=int)
    best_hi = np.zeros(n_cand, dtype=int)
    cur = np.zeros(n_cand, dtype=int)
    cur_lo = np.zeros(n_cand, dtype=int)
    last = np.full(n_cand, -10**6, dtype=int)
    for k in range(n_rows):
        h = hit[:, k]
        r = int(rows[k])
        cont = h & (r - last - 1 <= max_gap)
        start = h & ~cont
        cur = np.where(cont, cur + 1, np.where(start, 1, cur))
        cur_lo = np.where(start, k, cur_lo)
        last = np.where(h, r, last)
        better = h & (cur > best)
        best = np.where(better, cur, best)
        best_lo = np.where(better, cur_lo, best_lo)
        best_hi = np.where(better, k, best_hi)
    return best, best_lo, best_hi


def ransac_line(
    peaks: Sequence[np.ndarray],
    frames: np.ndarray,
    rows: np.ndarray,
    track_at: np.ndarray,
    s0: float,
    s_half: float,
    near: float,
    tol: float,
    min_sep: int,
    max_gap: int = 2,
    rival_dslope: float = math.inf,
    min_rows: int = 6,
) -> Optional[tuple[float, float, int, int, int, bool]]:
    """Consensus line through the ridge points (method b).

    Pairs of ridge points within ``near`` columns of the track, at least
    ``min_sep`` rows apart, propose lines (slope within ``s0 +- s_half``).
    Each line is scored by the longest run of rows (gaps of at most
    ``max_gap`` rows) holding a ridge point within ``tol`` of it, counting
    every ridge point in the row, near the track or not, so the line is the
    image's; rows of that run where the line stays near the track count
    once more, so a comet that only crosses the track loses to the one the
    track follows. A crossing comet that holds the brightest point for a
    few rows costs the streak those rows, not the line.

    Returns slope, intercept (column at frame 0), run hits, and the first
    and last row of the run.
    """
    pr_l: list[int] = []
    pc_l: list[float] = []
    for r in rows:
        for c in peaks[r]:
            if abs(c - track_at[r]) <= near:
                pr_l.append(int(r))
                pc_l.append(float(c))
    if len(pr_l) < 2:
        return None
    pr = np.asarray(pr_l)
    pc = np.asarray(pc_l)
    pf = frames[pr]
    i, j = np.triu_indices(pr.size, k=1)
    keep = (pr[j] - pr[i]) >= min_sep
    i, j = i[keep], j[keep]
    if i.size == 0:
        return None
    if i.size > 3000:
        pick = np.random.default_rng(0).choice(i.size, 3000, replace=False)
        i, j = i[pick], j[pick]
    dfr = pf[j] - pf[i]
    ok = dfr > 0
    i, j, dfr = i[ok], j[ok], dfr[ok]
    s = (pc[j] - pc[i]) / dfr
    c = pc[i] - s * pf[i]
    ok = np.abs(s - s0) <= s_half
    s, c = s[ok], c[ok]
    if s.size == 0:
        return None
    n_rows = rows.size
    resid_min = np.full((s.size, n_rows), np.inf)
    for k, r in enumerate(rows):
        cols = peaks[r]
        if cols.size:
            pred = c + s * frames[r]
            resid_min[:, k] = np.abs(cols[None, :] - pred[:, None]).min(axis=1)
    hit = resid_min <= tol
    line_at = c[:, None] + s[:, None] * frames[rows][None, :]
    close = hit & (np.abs(line_at - track_at[rows][None, :]) <= near)
    run, lo, hi = _best_runs(hit, rows, max_gap)
    in_run = (np.arange(n_rows)[None, :] >= lo[:, None]) & (np.arange(n_rows)[None, :] <= hi[:, None])
    score = run + (close & in_run).sum(axis=1)
    miss = np.where(hit & in_run, resid_min, 0.0).sum(axis=1)
    best = int(np.lexsort((miss, -score))[0])
    # A rival: another line, of a clearly different slope, with a run of its
    # own and at least 60% of the winner's score. Then the image holds two
    # comets near the track and which one the track follows is not known.
    rival = bool(
        np.any(
            (np.abs(s - s[best]) > rival_dslope)
            & (run >= min_rows)
            & (score >= 0.6 * score[best])
        )
    )
    return (
        float(s[best]), float(c[best]), int(run[best]),
        int(rows[lo[best]]), int(rows[hi[best]]), rival,
    )


def _run_of_line(
    peaks: Sequence[np.ndarray], frames: np.ndarray, rows: np.ndarray,
    slope: float, intercept: float, tol: float, max_gap: int = 2,
) -> tuple[int, int]:
    """First and last row of the longest gap-tolerant run of ridge points on a line."""
    hit = np.zeros((1, rows.size), dtype=bool)
    for k, r in enumerate(rows):
        cols = peaks[r]
        if cols.size:
            hit[0, k] = np.abs(cols - (intercept + slope * frames[r])).min() <= tol
    run, lo, hi = _best_runs(hit, rows, max_gap)
    if run[0] == 0:
        return int(rows[0]), int(rows[0]) - 1
    return int(rows[lo[0]]), int(rows[hi[0]])


def _nearest_points(
    peaks: Sequence[np.ndarray], frames: np.ndarray, rows: np.ndarray,
    slope: float, intercept: float, tol: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Per row, the ridge point nearest the line, if within ``tol``."""
    got_r: list[int] = []
    got_c: list[float] = []
    for r in rows:
        cols = peaks[r]
        if cols.size == 0:
            continue
        pred = intercept + slope * frames[r]
        k = int(np.argmin(np.abs(cols - pred)))
        if abs(cols[k] - pred) <= tol:
            got_r.append(int(r))
            got_c.append(float(cols[k]))
    return np.asarray(got_r, dtype=int), np.asarray(got_c, dtype=float)


EXTEND_GAP = 2  # extension gap, as a multiple of seed_max_gap_rows


SEED_REASONS = {
    "short": "the track is too short for a streak",
    "flat": "the kymograph is flat here",
    "no_ridge": "no clear streak along this track",
    "crossing": "crossing comets hide this streak",
    "partial": "the streak covers only part of the track; check the linking",
    "kink": "the streak changes speed; the track may join two comets",
    "slow": "this comet barely moves",
    "scatter": "the streak is too ragged to fit",
    "dim": "the streak is too faint to measure",
    "short_piece": "the streak runs straight for too few frames to time",
}


def _seeded_reason_for_cut(cut_reason: str, step_px_per_frame: Optional[float] = None) -> str:
    """One plain reason for a seeded streak that fails a cut-off.

    A slope not distinct from zero is a slow comet only when the slope is
    small (under 0.5 px per frame); otherwise the straight piece is too short
    to time.
    """
    if cut_reason.startswith("moves less than"):
        return SEED_REASONS["slow"]
    if cut_reason.startswith("slope not distinct"):
        if step_px_per_frame is not None and step_px_per_frame >= 0.5:
            return SEED_REASONS["short_piece"]
        return SEED_REASONS["slow"]
    if cut_reason.startswith("scatter above"):
        return SEED_REASONS["scatter"]
    if cut_reason.startswith("contrast below"):
        return SEED_REASONS["dim"]
    if cut_reason.startswith("ridge points on under"):
        return SEED_REASONS["crossing"]
    if cut_reason.startswith("shorter than"):
        return SEED_REASONS["crossing"]
    return cut_reason


def measure_seeded(
    image: np.ndarray,
    frames_of_rows: np.ndarray,
    track_frames: np.ndarray,
    track_columns: np.ndarray,
    params: StreakParams = DEFAULT_PARAMS,
    step_px: float = 1.0,
    track_id: Optional[int] = None,
    start: str = "consensus",
) -> tuple[Optional[Streak], Optional[str]]:
    """The tracked comet's own streak, from the image, through crossings.

    The track says where to look; the image says how fast. v3:

    1. Ridge points: every local maximum in every row (the unseeded search's
       background removal, smoothing along distance only, threshold and
       parabolic sub-pixel), not just the brightest point in a corridor, so
       the streak keeps its point in a row where a crossing comet is
       brighter.
    2. Search window: lines that pass within ``seed_corridor_px`` of the
       track at its middle frame, with a slope within
       ``seed_slope_window_fraction`` of the track's (at least
       ``seed_slope_window_px`` px per frame). The window is a fan, not a
       fixed corridor, so a track whose slope is 30% wrong does not hold
       the measurement near its own slope.
    3. Consensus line (:func:`ransac_line`): the line through the most ridge
       points within ``seed_inlier_px``; then per row the nearest ridge point
       to the line, fitted with :func:`fit_segment` (Theil-Sen, inliers,
       least squares, AR(1) SE), re-selected around the fitted line until
       the slope settles. Scatter and t are judged on these inliers.
    4. Inlier share: inlier rows over the rows the fitted streak spans must
       reach ``seed_min_inlier_share``; a crossing comet costs its rows, a
       wrong line costs most of them.

    Returns the judged streak (``extras["seeded"]``, ``extras["detail"]``,
    ``extras["inlier_share"]``) or None, and one plain reason (at most 14
    words) when the image does not give the tracked comet's speed or
    disagrees with the track. The long detail goes in ``extras``.
    """
    from dataclasses import replace

    img = np.asarray(image, dtype=float)
    frames = np.asarray(frames_of_rows, dtype=float)
    name = f"track {track_id}" if track_id is not None else "the track"
    tf = np.asarray(track_frames, dtype=float)
    tc = np.asarray(track_columns, dtype=float)
    order = np.argsort(tf)
    tf, tc = tf[order], tc[order]
    detail: dict[str, Any] = {}
    if img.shape[0] < params.min_rows or tf.size < 2:
        return None, SEED_REASONS["short"]
    rows = np.nonzero((frames >= tf[0]) & (frames <= tf[-1]))[0]
    if rows.size < params.min_rows:
        return None, SEED_REASONS["short"]
    peaks, _h, filtered, sd = ridge_points(
        img, replace(params, peak_threshold_sd=params.seed_peak_threshold_sd)
    )
    if sd <= 0:
        return None, SEED_REASONS["flat"]
    gap = int(params.seed_max_gap_rows)
    n_span = int(rows.size)
    s0, fm, c0 = _track_line(tf, tc)
    s_half, c_half = _search_window(s0, step_px, params)
    tol = params.seed_inlier_px / step_px
    near = c_half + tol
    track_at = np.interp(frames, tf, tc)
    min_sep = max(params.min_rows - 1, 3)
    if start == "line_search":
        ls, lc, _sc = line_search(filtered, frames, rows, fm, c0, s0, s_half, c_half)
        lo_r, hi_r = _run_of_line(peaks, frames, rows, ls, lc - ls * fm, tol, gap)
        found = (ls, lc - ls * fm, hi_r - lo_r + 1, lo_r, hi_r, False)
    else:
        rival_dslope = max(0.3 / step_px, 0.25 * abs(s0))
        found = ransac_line(
            peaks, frames, rows, track_at, s0, s_half, near, tol, min_sep, gap,
            rival_dslope, params.min_rows,
        )
    if found is None or found[2] < params.min_rows:
        return None, SEED_REASONS["no_ridge"]
    slope, intercept, _count, lo_r, hi_r, rival = found
    if rival:
        # Two lines of clearly different slope compete. When the winner also
        # strays from the track (median over its run more than
        # seed_corridor_px), which comet the track follows is not known:
        # withhold the number rather than pass a crossing comet's slope.
        run_rows = rows[(rows >= lo_r) & (rows <= hi_r)]
        stray = float(np.median(np.abs(intercept + slope * frames[run_rows] - track_at[run_rows])))
        if stray > c_half:
            return None, SEED_REASONS["crossing"]
    fitted = None
    r_arr = c_arr = np.empty(0)
    for _ in range(4):
        in_run = rows[(rows >= lo_r) & (rows <= hi_r)]
        rr, cc_ = _nearest_points(peaks, frames, in_run, slope, intercept, tol)
        if rr.size < params.min_rows:
            break
        again = fit_segment(rr, cc_, frames, filtered, sd)
        if again is None:
            break
        settled = fitted is not None and abs(again.slope - fitted.slope) < 0.005
        fitted, r_arr, c_arr = again, rr, cc_
        slope, intercept = again.slope, again.intercept
        if settled:
            break
        # Once the line is the image's, it may run on across longer gaps
        # (dotted streaks); rows off the line still do not count.
        lo_r, hi_r = _run_of_line(peaks, frames, rows, slope, intercept, tol, EXTEND_GAP * gap)
    if fitted is None:
        return None, SEED_REASONS["no_ridge"]
    reason: Optional[str] = None
    notes: list[str] = []
    # A kink: the consensus keeps the longest straight piece.
    pieces = _split_points(frames[fitted.rows], fitted.columns, params.min_rows)
    if len(pieces) > 1:
        slopes = [
            _ols(frames[fitted.rows[a_i:b_i]], fitted.columns[a_i:b_i])[0] * step_px
            for a_i, b_i in pieces
        ]
        jump = max(abs(x - y) for x, y in zip(slopes[:-1], slopes[1:]))
        typical = float(np.median(np.abs(slopes)))
        if jump >= max(0.3, 0.25 * typical):
            rates = ", then ".join(f"{abs(v):.1f}" for v in slopes)
            at = frames[fitted.rows[pieces[1][0]]]
            notes.append(
                f"the ridge around {name} changes slope at frame {at:g} ({rates} px/frame)"
            )
            reason = SEED_REASONS["kink"]
            longest = max(pieces, key=lambda ab: ab[1] - ab[0])
            sub_r = fitted.rows[longest[0] : longest[1]]
            sub_c = fitted.columns[longest[0] : longest[1]]
            refit = fit_segment(sub_r, sub_c, frames, filtered, sd)
            if refit is None:
                return None, reason
            fitted = refit
    row_lo, row_hi = int(fitted.rows.min()), int(fitted.rows.max())
    spanned = int(np.sum((rows >= row_lo) & (rows <= row_hi)))
    share = fitted.n_rows / max(spanned, 1)
    coverage_of_track = spanned / n_span
    fitted.extras["inlier_share"] = float(share)
    notes.append(
        f"{fitted.n_rows} of {spanned} rows on the line ({share:.0%}); the line spans "
        f"{coverage_of_track:.0%} of the track's {n_span} rows"
    )
    partial = coverage_of_track < 0.5
    # Where the track runs on outside the measured piece but away from its
    # line, the track has left this comet: a linking error looks like this.
    outside = rows[(rows < row_lo) | (rows > row_hi)]
    if reason is None and outside.size >= params.min_rows:
        away = np.abs(track_at[outside] - (fitted.intercept + fitted.slope * frames[outside]))
        if float(np.median(away)) > near:
            notes.append(
                f"outside frames {frames[row_lo]:g}-{frames[row_hi]:g} the track runs "
                f"a median {float(np.median(away)) * step_px:.1f} px off this line"
            )
            reason = SEED_REASONS["kink"]
    span_frames = frames[np.unique(fitted.rows)]
    drift = float(
        np.max(np.abs(fitted.intercept + fitted.slope * span_frames - np.interp(span_frames, tf, tc)))
    )
    if drift > c_half:
        notes.append(f"the image line drifts {drift * step_px:.1f} px from {name}")
    fitted.slope_se = fitted.slope_se * params.se_widening
    judge(fitted, replace(params, max_rms_px=params.seed_max_rms_px), step_px)
    if fitted.passes and share < params.seed_min_inlier_share:
        fitted.passes = False
        fitted.reason = (
            f"ridge points on under {params.seed_min_inlier_share:.0%} of its rows"
        )
    # One reason, the first that applies: why there is no number, else what
    # to check about the number.
    if not fitted.passes:
        reason = _seeded_reason_for_cut(str(fitted.reason), abs(fitted.slope) * step_px)
    elif reason is None and partial:
        reason = SEED_REASONS["partial"]
    if fitted.reason:
        notes.append(f"fails a cut-off ({fitted.reason})")
    fitted.extras["seeded"] = True
    fitted.extras["detail"] = "; ".join(notes)
    return fitted, reason


# --- v4: the whole tracked streak, piece by piece ---------------------------
# A comet that changes speed is not one straight line. v3 kept the longest
# straight piece and dropped the rest of the streak. v4 covers the track with
# consecutive straight pieces: the consensus line on the track's rows, split
# where its slope changes, then the same consensus again on the rows before
# and after it, until no piece of min_rows rows is left. Pieces never share a
# row. The v2 corridor fit is the fallback when it passes its own cut-offs,
# covers more rows, and gives the same slope from a track tilted 30% either
# way (so the track cannot be holding the slope).

SEED_MAX_PIECES = 8
CORRIDOR_MIN_ROWS = 10


def _kink_pieces(
    fr: np.ndarray, cols: np.ndarray, params: StreakParams, step_px: float,
    forced: Optional[int] = None,
) -> list[tuple[int, int]]:
    """Straight pieces of one run of ridge points, as index ranges.

    :func:`_split_points` proposes breaks (BIC). Two neighbouring pieces stay
    apart only when their slopes differ by at least max(0.3 px/frame, a
    quarter of the speed) and by 3 combined standard errors; otherwise they
    merge back, weakest pair first, so ridge jitter on one straight streak
    does not cut it into pieces that would each count in the pooled median.
    The test uses each piece's plain least-squares SE: the AR(1) SE with its
    t quantile is built for the interval, and on a 6-row piece it is so wide
    that no real change of speed would ever separate.
    """
    n_all = fr.size
    parts = (
        _split_points(fr, cols, params.min_rows) if forced is None
        else [(0, int(forced)), (int(forced), n_all)]
    )

    def stats(a: int, b: int) -> tuple[float, float]:
        x, y = fr[a:b], cols[a:b]
        s, i, rss = _ols(x, y)
        sxx = float(((x - x.mean()) ** 2).sum())
        se = math.sqrt(max(rss, 0.05**2 * x.size) / max(x.size - 2, 1) / sxx) if sxx > 0 else math.inf
        return s, se

    while len(parts) > 1:
        st = [stats(a, b) for a, b in parts]
        weakest: Optional[tuple[float, int]] = None
        for k in range(len(parts) - 1):
            (s1, e1), (s2, e2) = st[k], st[k + 1]
            jump = abs(s1 - s2) * step_px
            typical = 0.5 * (abs(s1) + abs(s2)) * step_px
            z = abs(s1 - s2) / max(math.hypot(e1, e2), 1e-12)
            if jump >= max(0.3, 0.25 * typical) and z >= 3.0:
                continue
            if weakest is None or z < weakest[0]:
                weakest = (z, k)
        if weakest is None:
            break
        k = weakest[1]
        parts = parts[:k] + [(parts[k][0], parts[k + 1][1])] + parts[k + 2 :]
    return parts


def _consensus_piece(
    peaks: Sequence[np.ndarray],
    filtered: np.ndarray,
    sd: float,
    frames: np.ndarray,
    span: np.ndarray,
    tf: np.ndarray,
    tc: np.ndarray,
    params: StreakParams,
    step_px: float,
) -> tuple[Optional[Streak], Optional[str]]:
    """The v3 consensus fit restricted to the rows ``span`` (unjudged).

    Returns the fitted streak, or None and a SEED_REASONS key.
    """
    gap = int(params.seed_max_gap_rows)
    s0, _fm, _c0 = _track_line(tf, tc)
    s_half, c_half = _search_window(s0, step_px, params)
    tol = params.seed_inlier_px / step_px
    near = c_half + tol
    track_at = np.interp(frames, tf, tc)
    min_sep = max(params.min_rows - 1, 3)
    rival_dslope = max(0.3 / step_px, 0.25 * abs(s0))
    found = ransac_line(
        peaks, frames, span, track_at, s0, s_half, near, tol, min_sep, gap,
        rival_dslope, params.min_rows,
    )
    if found is None or found[2] < params.min_rows:
        return None, "no_ridge"
    slope, intercept, _count, lo_r, hi_r, rival = found
    if rival:
        run_rows = span[(span >= lo_r) & (span <= hi_r)]
        stray = float(np.median(np.abs(intercept + slope * frames[run_rows] - track_at[run_rows])))
        if stray > c_half:
            return None, "crossing"
    fitted = None
    for _ in range(4):
        in_run = span[(span >= lo_r) & (span <= hi_r)]
        rr, cc_ = _nearest_points(peaks, frames, in_run, slope, intercept, tol)
        if rr.size < params.min_rows:
            break
        again = fit_segment(rr, cc_, frames, filtered, sd)
        if again is None:
            break
        settled = fitted is not None and abs(again.slope - fitted.slope) < 0.005
        fitted = again
        slope, intercept = again.slope, again.intercept
        if settled:
            break
        lo_r, hi_r = _run_of_line(peaks, frames, span, slope, intercept, tol, EXTEND_GAP * gap)
    if fitted is None:
        return None, "no_ridge"
    return fitted, None


def _corridor_fit(
    filtered: np.ndarray,
    frames: np.ndarray,
    rows: np.ndarray,
    track_at: np.ndarray,
    params: StreakParams,
    step_px: float,
) -> Optional[Streak]:
    """The v2 corridor fit, unjudged: the brightest ridge point per row
    within ``seed_corridor_px`` of the track, fitted, then the corridor
    re-centred on the image's own line until the slope settles."""
    half = params.seed_corridor_px / step_px
    got_rows, got_cols, _edge, sd = _corridor_ridge(filtered, frames, rows, track_at, half, params)
    if len(got_rows) < max(params.min_rows, 0.5 * rows.size):
        return None
    fitted = fit_segment(np.asarray(got_rows, int), np.asarray(got_cols, float), frames, filtered, sd)
    for _ in range(3):
        if fitted is None:
            break
        line_at = fitted.intercept + fitted.slope * frames
        rr, cc_, _e, sd2 = _corridor_ridge(filtered, frames, rows, line_at, half, params)
        if len(rr) < params.min_rows:
            break
        again = fit_segment(np.asarray(rr, int), np.asarray(cc_, float), frames, filtered, sd2)
        if again is None:
            break
        settled = abs(again.slope - fitted.slope) < 0.01
        fitted = again
        if settled:
            break
    return fitted


def _judge_piece(
    st: Streak, rows: np.ndarray, params: StreakParams, step_px: float
) -> Streak:
    """Widen the SE, apply the seeded cut-offs and the inlier share."""
    from dataclasses import replace

    row_lo, row_hi = int(st.rows.min()), int(st.rows.max())
    spanned = int(np.sum((rows >= row_lo) & (rows <= row_hi)))
    share = st.n_rows / max(spanned, 1)
    st.extras["inlier_share"] = float(share)
    st.slope_se = st.slope_se * params.se_widening
    judge(st, replace(params, max_rms_px=params.seed_max_rms_px), step_px)
    if st.passes and share < params.seed_min_inlier_share:
        st.passes = False
        st.reason = f"ridge points on under {params.seed_min_inlier_share:.0%} of its rows"
    st.extras["seeded"] = True
    return st


def _rows_covered(pieces: Sequence[Streak]) -> int:
    """Rows spanned by passing pieces (first to last fitted row of each)."""
    return int(sum(int(p.rows.max()) - int(p.rows.min()) + 1 for p in pieces if p.passes))


def _best_cover(first: Sequence[Streak], second: Sequence[Streak]) -> list[Streak]:
    """The passing pieces from two candidate sets that cover the most rows
    without sharing one (weighted interval scheduling); a tie keeps the
    first set's piece. Returns them in row order."""
    cands = [(int(p.rows.min()), int(p.rows.max()), 1e-3 * (k == 0), p)
             for k, group in enumerate((first, second)) for p in group if p.passes]
    cands.sort(key=lambda c: (c[1], c[0]))
    best: list[tuple[float, list[Streak]]] = [(0.0, [])]
    his = [c[1] for c in cands]
    for i, (lo, hi, bonus, p) in enumerate(cands):
        j = int(np.searchsorted(np.asarray(his[:i], dtype=float), lo, side="left"))
        take = best[j][0] + (hi - lo + 1) + bonus
        best.append((take, best[j][1] + [p]) if take > best[i][0] else best[i])
    return sorted(best[-1][1], key=lambda p: int(p.rows.min()))


def _split_and_judge(
    fitted: Streak, frames: np.ndarray, filtered: np.ndarray, sd: float,
    rows: np.ndarray, params: StreakParams, step_px: float,
) -> list[Streak]:
    order = np.argsort(fitted.rows)
    r_all, c_all = fitted.rows[order], fitted.columns[order]
    parts = _kink_pieces(frames[r_all], c_all, params, step_px)
    out: list[Streak] = []
    for a, b in parts:
        sub = fitted if len(parts) == 1 else fit_segment(r_all[a:b], c_all[a:b], frames, filtered, sd)
        if sub is not None:
            out += _halve_if_untimed(_judge_piece(sub, rows, params, step_px), frames, filtered, sd, rows, params, step_px)
    return out


def _halve_if_untimed(
    st: Streak, frames: np.ndarray, filtered: np.ndarray, sd: float,
    rows: np.ndarray, params: StreakParams, step_px: float, depth: int = 0,
) -> list[Streak]:
    """A piece that fails only its slope t (its residuals bend: the speed
    drifts inside it) is cut at its best break (least squares, at least
    min_rows each side) and the halves judged on their own; the halves
    replace it when one of them passes. At most two levels."""
    if st.passes or depth >= 2 or not str(st.reason).startswith("slope not distinct"):
        return [st]
    order = np.argsort(st.rows)
    r_all, c_all = st.rows[order], st.columns[order]
    n = r_all.size
    if n < 2 * params.min_rows:
        return [st]
    fr = frames[r_all]
    best = min(
        range(params.min_rows, n - params.min_rows + 1),
        key=lambda k: _ols(fr[:k], c_all[:k])[2] + _ols(fr[k:], c_all[k:])[2],
    )
    # Only where the slope changes, by the same rule as
    # _kink_pieces; jitter on a constant-speed comet must not buy it votes.
    if len(_kink_pieces(fr, c_all, params, step_px, forced=best)) < 2:
        return [st]
    halves: list[Streak] = []
    for a, b in ((0, best), (best, n)):
        h = fit_segment(r_all[a:b], c_all[a:b], frames, filtered, sd)
        if h is not None:
            halves += _halve_if_untimed(
                _judge_piece(h, rows, params, step_px), frames, filtered, sd, rows, params, step_px, depth + 1
            )
    return halves if any(h.passes for h in halves) else [st]


def measure_seeded_pieces(
    image: np.ndarray,
    frames_of_rows: np.ndarray,
    track_frames: np.ndarray,
    track_columns: np.ndarray,
    params: StreakParams = DEFAULT_PARAMS,
    step_px: float = 1.0,
    track_id: Optional[int] = None,
    fallback: bool = True,
) -> tuple[list[Streak], Optional[str]]:
    """The tracked comet's whole streak as consecutive straight pieces (v4).

    1. The v3 consensus line on the track's rows (fan around the track's
       slope, longest gap-tolerant run, rival check), split where its slope
       changes (:func:`_kink_pieces`).
    2. The same consensus on the track's rows before and after what is
       covered, with the track over those rows as the guess; a piece found
       there must lie along the track (median distance at most
       ``seed_corridor_px + seed_inlier_px``). Repeated until no piece is
       found (at most ``SEED_MAX_PIECES``).
    3. Each piece is judged on its own (seeded cut-offs, inlier share, at
       least ``min_rows`` rows) with its own slope and SE. Pieces never share
       a row: each is found inside rows no earlier piece covers.
    4. Fallback: the v2 corridor fit on the whole track, split the same way,
       replaces the pieces when its passing pieces cover more rows and the
       corridor fit gives the same slope (within 2 SE) from the track tilted
       30% either way about its middle frame.

    Returns every passing piece in row order (or, when none passes, the
    longest failing one) and one plain reason or None.
    """
    from dataclasses import replace

    img = np.asarray(image, dtype=float)
    frames = np.asarray(frames_of_rows, dtype=float)
    name = f"track {track_id}" if track_id is not None else "the track"
    tf = np.asarray(track_frames, dtype=float)
    tc = np.asarray(track_columns, dtype=float)
    order = np.argsort(tf)
    tf, tc = tf[order], tc[order]
    if img.shape[0] < params.min_rows or tf.size < 2:
        return [], SEED_REASONS["short"]
    rows = np.nonzero((frames >= tf[0]) & (frames <= tf[-1]))[0]
    if rows.size < params.min_rows:
        return [], SEED_REASONS["short"]
    peaks, _h, filtered, sd = ridge_points(
        img, replace(params, peak_threshold_sd=params.seed_peak_threshold_sd)
    )
    if sd <= 0:
        return [], SEED_REASONS["flat"]
    n_span = int(rows.size)
    track_at = np.interp(frames, tf, tc)
    c_half = params.seed_corridor_px / step_px
    near = c_half + params.seed_inlier_px / step_px
    pieces: list[Streak] = []
    notes: list[str] = []
    first_reason: Optional[str] = None
    spans: list[tuple[np.ndarray, bool]] = [(rows, True)]
    tries = 0
    while spans and tries < 2 * SEED_MAX_PIECES and len(pieces) < SEED_MAX_PIECES:
        span, is_first = spans.pop(0)
        if span.size < params.min_rows:
            continue
        tries += 1
        sub_tf, sub_tc = (tf, tc) if is_first else (frames[span], track_at[span])
        fitted, why = _consensus_piece(
            peaks, filtered, sd, frames, span, sub_tf, sub_tc, params, step_px
        )
        if fitted is None:
            if is_first:
                first_reason = why
            continue
        if not is_first:
            along = float(np.median(np.abs(
                fitted.intercept + fitted.slope * frames[fitted.rows] - track_at[fitted.rows]
            )))
            if along > near:
                notes.append(
                    f"a line in frames {frames[span[0]]:g}-{frames[span[-1]]:g} lies "
                    f"{along * step_px:.1f} px off {name}; not this comet"
                )
                continue
        pieces += _split_and_judge(fitted, frames, filtered, sd, rows, params, step_px)
        lo, hi = int(fitted.rows.min()), int(fitted.rows.max())
        spans += [(span[span < lo], False), (span[span > hi], False)]
    pieces.sort(key=lambda p: int(p.rows.min()))
    used = "consensus"
    if fallback:
        corr = _corridor_fit(filtered, frames, rows, track_at, params, step_px)
        if corr is not None:
            tilt_ok = True
            s0, fm, _c0 = _track_line(tf, tc)
            for e in (-0.3, 0.3):
                tilted = track_at + e * s0 * (frames - fm)
                alt = _corridor_fit(filtered, frames, rows, tilted, params, step_px)
                if alt is None or abs(alt.slope - corr.slope) > 2.0 * corr.slope_se * params.se_widening:
                    tilt_ok = False
                    break
            # Only corridor pieces of CORRIDOR_MIN_ROWS rows or more: in
            # simulation the corridor's false pieces were 6-7 rows of an
            # unrelated comet whose slope matched a track 30% off; its real
            # wins over the consensus were 11 to 47 rows.
            corr_pieces = [
                p for p in _split_and_judge(corr, frames, filtered, sd, rows, params, step_px)
                if int(p.rows.max()) - int(p.rows.min()) + 1 >= CORRIDOR_MIN_ROWS
            ]
            for p in corr_pieces:
                p.extras["corridor_fallback"] = True
            n_cons = _rows_covered(pieces)
            chosen = _best_cover(pieces, corr_pieces)
            n_best = _rows_covered(chosen)
            if tilt_ok and n_best > n_cons:
                notes.append(
                    f"kA2 corridor pieces added: passing pieces cover {n_best} rows, "
                    f"the consensus alone {n_cons}"
                )
                pieces, used = chosen, "consensus and corridor"
            elif n_best > n_cons:
                notes.append(
                    f"the corridor fit would cover {n_best} rows but its slope moves "
                    "with a tilted track; not used"
                )
    passing = [p for p in pieces if p.passes]
    covered = _rows_covered(pieces)
    for p in pieces:
        a, b = int(p.rows.min()), int(p.rows.max())
        notes.append(
            f"frames {frames[a]:g}-{frames[b]:g}: {abs(p.slope) * step_px:.2f} px/frame, "
            f"{p.n_rows} of {b - a + 1} rows on the line"
            + ("" if p.passes else f", fails ({p.reason})")
        )
    notes.append(f"passing pieces cover {covered} of the track's {n_span} rows ({used})")
    reason: Optional[str] = None
    if passing:
        if len(passing) > 1:
            speeds = [abs(p.slope) * step_px for p in passing]
            if max(speeds) - min(speeds) >= max(0.3, 0.25 * float(np.median(speeds))):
                notes.append(f"the streak changes speed along {name}")
        if covered / n_span < 0.5:
            reason = SEED_REASONS["partial"]
        out = passing
    elif pieces:
        longest = max(pieces, key=lambda p: (p.n_rows, -int(p.rows.min())))
        reason = _seeded_reason_for_cut(str(longest.reason), abs(longest.slope) * step_px)
        out = [longest]
    else:
        reason = SEED_REASONS[first_reason or "no_ridge"]
        out = []
    detail = "; ".join(notes)
    for p in out:
        p.extras["detail"] = detail
    return out, reason


def consensus_streaks(
    peaks: Sequence[np.ndarray],
    frames: np.ndarray,
    filtered: np.ndarray,
    sd: float,
    explained: Sequence[Streak],
    params: StreakParams = DEFAULT_PARAMS,
    step_px: float = 1.0,
    cap_px_per_frame: Optional[float] = None,
    max_streaks: int = 40,
    seed: int = 0,
) -> list[Streak]:
    """Streaks the row-to-row tracer missed, by the seeded fit's consensus.

    Ridge points that a passing traced streak already explains are set
    aside. Then, repeatedly, pairs of the remaining points (rows
    ``min_rows - 1`` to three times that apart, step within the comet cap)
    propose lines; the line with the longest gap-tolerant run of rows
    holding a point within ``seed_inlier_px`` wins, is fitted with
    :func:`fit_segment` on its nearest points and judged with the unseeded
    cut-offs, and its points are removed. On dense parallel streaks the
    tracer jumps between neighbours; a line through the image's own points
    does not. The caller applies the aliasing guard to every one.
    """
    n_rows = filtered.shape[0]
    tol = params.consensus_inlier_px / step_px
    cap_px = params.max_comet_step_px if cap_px_per_frame is None else cap_px_per_frame
    gap = int(params.seed_max_gap_rows)
    remaining = [np.asarray(c, dtype=float).copy() for c in peaks]
    for st in explained:
        if not st.passes:
            continue
        for r in range(int(st.rows.min()), int(st.rows.max()) + 1):
            cols = remaining[r]
            if cols.size:
                remaining[r] = cols[np.abs(cols - st.column_at(float(frames[r]))) > tol]
    all_rows = np.arange(n_rows)
    rng = np.random.default_rng(seed)
    min_sep = max(params.min_rows - 1, 3)
    out: list[Streak] = []
    for _ in range(max_streaks):
        pr = np.concatenate([np.full(c.size, r) for r, c in enumerate(remaining)]) if n_rows else np.empty(0)
        if pr.size < params.min_rows:
            break
        pc = np.concatenate(remaining)
        pf = frames[pr.astype(int)]
        n = pr.size
        i = rng.integers(0, n, 12000)
        j = rng.integers(0, n, 12000)
        sep = pr[j] - pr[i]
        keep = (sep >= min_sep) & (sep <= 3 * min_sep)
        i, j = i[keep], j[keep]
        if i.size == 0:
            break
        dfr = pf[j] - pf[i]
        okf = dfr > 0
        i, j, dfr = i[okf], j[okf], dfr[okf]
        sl = (pc[j] - pc[i]) / dfr
        cap_cols = cap_px / step_px
        okc = np.abs(sl) <= cap_cols
        sl, ic = sl[okc], (pc[i] - sl * pf[i])[okc]
        if sl.size == 0:
            break
        sl, ic = sl[:3000], ic[:3000]
        resid_min = np.full((sl.size, n_rows), np.inf)
        for r in range(n_rows):
            cols = remaining[r]
            if cols.size:
                pred = ic + sl * frames[r]
                resid_min[:, r] = np.abs(cols[None, :] - pred[:, None]).min(axis=1)
        hit = resid_min <= tol
        run, lo, hi = _best_runs(hit, all_rows, gap)
        best = int(np.argmax(run))
        if run[best] < params.min_rows:
            break
        slope, intercept = float(sl[best]), float(ic[best])
        lo_r, hi_r = int(lo[best]), int(hi[best])
        fitted = None
        for _it in range(3):
            rr, cc_ = _nearest_points(remaining, frames, all_rows[lo_r : hi_r + 1], slope, intercept, tol)
            if rr.size < params.min_rows:
                break
            again = fit_segment(rr, cc_, frames, filtered, sd)
            if again is None:
                break
            fitted = again
            slope, intercept = again.slope, again.intercept
            lo_r, hi_r = _run_of_line(remaining, frames, all_rows, slope, intercept, tol, gap)
            if hi_r < lo_r:
                break
        # Remove the winning line's points whatever the fit says, so the
        # search moves on.
        for r in range(int(lo[best]), int(hi[best]) + 1):
            cols = remaining[r]
            if cols.size:
                remaining[r] = cols[np.abs(cols - (float(ic[best]) + float(sl[best]) * frames[r])) > tol]
        if fitted is None:
            continue
        for r in np.unique(fitted.rows):
            cols = remaining[int(r)]
            if cols.size:
                remaining[int(r)] = cols[np.abs(cols - fitted.column_at(float(frames[int(r)]))) > tol]
        row_lo, row_hi = int(fitted.rows.min()), int(fitted.rows.max())
        share = fitted.n_rows / max(row_hi - row_lo + 1, 1)
        if share < params.consensus_min_share:
            continue  # too few of its rows on the line: not a streak
        fitted.slope_se = fitted.slope_se * params.se_widening
        judge(fitted, params, step_px)
        fitted.extras["consensus"] = True
        out.append(fitted)
    return out


def direction_parts(filtered: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Split a kymograph into forward- and backward-moving parts.

    KymographClear's Fourier direction filter: a streak x = x0 + v t puts its
    energy on the line k_t = -v k_x of the 2-D spectrum, so forward streaks
    (v > 0) live where k_x k_t < 0 and backward ones where k_x k_t > 0.
    Static structure (k_t = 0) goes to neither part.
    """
    img = np.asarray(filtered, dtype=float)
    spec = np.fft.fft2(img)
    kt = np.fft.fftfreq(img.shape[0])[:, None]
    kx = np.fft.fftfreq(img.shape[1])[None, :]
    prod = kt * kx
    forward = np.real(np.fft.ifft2(spec * (prod < 0)))
    backward = np.real(np.fft.ifft2(spec * (prod > 0)))
    return forward, backward


def measure_streaks(
    image: np.ndarray,
    frames_of_rows: Optional[np.ndarray] = None,
    params: StreakParams = DEFAULT_PARAMS,
    step_px: float = 1.0,
    cap_px_per_frame: Optional[float] = None,
) -> tuple[list[Streak], dict[str, Any]]:
    """Find, split, fit and judge every streak in one kymograph image.

    Returns the segments (sorted by start row, then column) and diagnostics
    including a reason when nothing passes.
    """
    img = np.asarray(image, dtype=float)
    n_rows = img.shape[0]
    frames = (
        np.arange(n_rows, dtype=float)
        if frames_of_rows is None
        else np.asarray(frames_of_rows, dtype=float)
    )
    info: dict[str, Any] = {"noise_sd": 0.0, "n_ridge_points": 0, "reason": None}
    if n_rows < params.min_rows:
        info["reason"] = (
            f"only {n_rows} frame{'' if n_rows == 1 else 's'} sampled; "
            f"a streak needs {params.min_rows}"
        )
        return [], info
    if img.shape[1] < 3:
        info["reason"] = "path shorter than 3 samples"
        return [], info
    columns, _heights, filtered, sd = ridge_points(img, params)
    info["noise_sd"] = sd
    info["n_ridge_points"] = int(sum(c.size for c in columns))
    if sd <= 0:
        info["reason"] = "the kymograph is flat after background removal"
        return [], info
    if info["n_ridge_points"] == 0:
        info["reason"] = (
            f"no ridge point rises {params.peak_threshold_sd:g} noise SDs above "
            "the background"
        )
        return [], info
    linked = link_ridges(columns, frames, params, local_slopes(filtered), step_px)
    if params.direction_filter:
        linked = []
        for part in direction_parts(filtered):
            part_sd = noise_sd(part)
            if part_sd <= 0:
                continue
            thr = params.peak_threshold_sd * part_sd
            left, mid, right = part[:, :-2], part[:, 1:-1], part[:, 2:]
            peak = (mid > left) & (mid >= right) & (mid > thr)
            part_cols = []
            for row in range(part.shape[0]):
                idx = np.nonzero(peak[row])[0] + 1
                a, b, c = part[row, idx - 1], part[row, idx], part[row, idx + 1]
                denom = a - 2.0 * b + c
                with np.errstate(divide="ignore", invalid="ignore"):
                    delta = np.where(denom < 0, 0.5 * (a - c) / denom, 0.0)
                part_cols.append(idx + np.clip(delta, -0.5, 0.5))
            linked += link_ridges(part_cols, frames, params, local_slopes(part), step_px)
    segments: list[Streak] = []
    for chain in linked:
        if len(chain) < params.min_rows:
            continue
        rows = np.array([r for r, _ in chain], dtype=int)
        cols = np.array([c for _, c in chain], dtype=float)
        for a, b in _split_points(frames[rows], cols, params.min_rows):
            fitted = fit_segment(rows[a:b], cols[a:b], frames, filtered, sd)
            if fitted is not None:
                fitted.slope_se = fitted.slope_se * params.se_widening
                segments.append(judge(fitted, params, step_px))
    if params.consensus_recall:
        segments += consensus_streaks(
            columns, frames, filtered, sd, segments, params, step_px, cap_px_per_frame
        )
    spacing, width = streak_spacing(filtered)
    info["spacing_columns"] = spacing
    info["ridge_width_columns"] = width
    for seg in segments:
        if not seg.passes:
            continue
        row0, row1, col0, col1 = streak_line_ends(seg, frames, filtered.shape[1])
        why = alias_reason(
            filtered, frames, row0, row1, col0, col1, seg.slope, params, step_px,
            cap_px_per_frame,
        )
        if why is not None:
            seg.passes = False
            seg.reason = why
    segments.sort(key=lambda s: (int(s.rows.min()), float(s.columns[0])))
    if len(segments) > MAX_SEGMENTS:
        info["n_traced"] = len(segments)
        info["truncated"] = CAP_REASON
        info["reason"] = CAP_REASON
        segments.sort(key=lambda s: (not s.passes, -s.score))
        segments = segments[:MAX_SEGMENTS]
        segments.sort(key=lambda s: (int(s.rows.min()), float(s.columns[0])))
    if not any(s.passes for s in segments):
        if not segments:
            info["reason"] = (
                f"ridge points never linked into a streak of {params.min_rows} rows"
            )
        else:
            reasons = [s.reason for s in segments if s.reason]
            common = max(set(reasons), key=reasons.count) if reasons else "no cut-off met"
            info["reason"] = (
                f"none of {len(segments)} candidate streaks passed (most: {common})"
            )
            if "truncated" in info:
                info["reason"] += f"; {info['truncated']}"
    return segments, info


__all__ = [
    "METHOD",
    "MAX_SEGMENTS",
    "CAP_REASON",
    "StreakParams",
    "DEFAULT_PARAMS",
    "Streak",
    "remove_background",
    "ridge_points",
    "link_ridges",
    "local_slopes",
    "theil_sen",
    "fit_segment",
    "judge",
    "measure_streaks",
    "measure_seeded",
    "measure_seeded_pieces",
    "direction_parts",
    "streak_spacing",
    "alias_reason",
    "streak_line_ends",
    "ar1_slope_se",
    "ALIAS_REASON_PREFIXES",
    "FAINT_REASON",
    "faint_line_stats",
    "faint_reason",
]

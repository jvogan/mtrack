"""Scoring a tracking result against known ground truth.

What this module is for
-----------------------
``mtrack.synth`` makes movies whose answer is known. This module turns
"the overlay looks right" into numbers, at three levels:

1. **Detection** — per frame, are the comets found, and where exactly?
2. **Tracking** — are they linked into the right trajectories? MOTA, MOTP,
   IDF1, identity switches, fragmentation, purity, target effectiveness.
3. **Biology** — the level that actually decides whether a paper is right. Is
   the recovered *growth-rate distribution* the true one? Is the recovered
   *catastrophe frequency* the true one? A tracker can post a fine MOTA and
   still get these wrong, because MOTA does not care which end of a track is
   which or how a track was cut in half.

Honesty about the metrics
-------------------------
Every metric below is either a published definition implemented faithfully
(with the citation in its docstring) or is clearly labelled as this package's
own convention. Where a published measure has no exact point-detection
equivalent — the Cell Tracking Challenge DET/TRA measures, which are defined on
*segmentation masks* via a >50% pixel-overlap detection test — it is **not**
implemented rather than approximated under its official name. See
``docs/VALIDATION.md``.

Matching, everywhere in this module, is per frame by Hungarian assignment
(:func:`scipy.optimize.linear_sum_assignment`) on Euclidean distance, gated at
``match_radius_px``, with previous-frame matches preserved where they remain
inside the gate — the standard CLEAR-MOT correspondence procedure, which is
what makes an identity switch a well-defined event.
"""

from __future__ import annotations

import itertools
import math
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
from scipy import ndimage, stats
from scipy.optimize import linear_sum_assignment

from .dynamics import COORDINATE_SOURCES
from .types import (
    DETECTION_COLUMNS,
    POINT_COLUMNS,
    Calibration,
    GroundTruth,
    Movie,
    Result,
    _safe_whole_number,
    empty_frame,
)

__all__ = [
    "score",
    "score_frames",
    "sweep",
    "baseline_pipeline",
    "load_pipeline",
    "growth_rates_from_points",
    "catastrophe_calibration_ratio",
    "json_safe",
    "flatten",
]

#: Coverage thresholds for the mostly-tracked / partially-tracked / mostly-lost
#: classification of Li, Huang, Nevatia, "Learning to associate", CVPR 2009.
_MT_COVERAGE = 0.8
_ML_COVERAGE = 0.2

#: Tracking metrics that charge unmatched predictions as errors. Against a
#: truth whose coverage says some real tracks were never reviewed, an unmatched
#: prediction may be one of those tracks, so these are withheld rather than
#: reported as tracker errors. The same list as ``mtrack.hybrid``'s withheld
#: metrics. Truth-side measures (``idr``, ``target_effectiveness``,
#: ``id_switches``, coverage classes) and the matched-pair ``motp_px`` stay.
INCOMPLETE_TRUTH_WITHHELD_TRACKING = (
    "mota",
    "idf1",
    "idp",
    "track_purity",
    "track_purity_median",
    "false_positive_tracks",
)


def _validation_number(
    value: Any,
    field: str,
    *,
    allow_zero: bool,
) -> float:
    """Validate a public scoring control without JSON-style coercion."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{field} must be a finite number; got {value!r}")
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite number; got {value!r}") from exc
    if not math.isfinite(numeric) or numeric < 0 or (
        not allow_zero and numeric == 0
    ):
        qualifier = "nonnegative" if allow_zero else "positive"
        raise ValueError(
            f"{field} must be a finite {qualifier} number; got {value!r}"
        )
    return numeric


def _validation_match_radius(value: Any) -> float:
    return _validation_number(value, "match_radius_px", allow_zero=False)


def _validate_scoring_points(
    points: pd.DataFrame,
    field: str,
    *,
    allow_missing_coordinate_pairs: bool = False,
    n_frames: Optional[int] = None,
) -> None:
    """Reject values pandas/numpy would otherwise coerce during matching."""
    parsed_frames: list[int] = []
    for row_index, value in enumerate(points["frame"].to_numpy()):
        frame = _safe_whole_number(value, f"{field}.frame[{row_index}]")
        if frame < 0 or (n_frames is not None and frame >= n_frames):
            bound = (
                f" in [0, {n_frames - 1}]" if n_frames is not None else " >= 0"
            )
            raise ValueError(
                f"{field}.frame[{row_index}] must be{bound}; got {value!r}"
            )
        parsed_frames.append(frame)

    if "gap" in points.columns:
        for row_index, value in points["gap"].items():
            if not isinstance(value, (bool, np.bool_)):
                raise ValueError(
                    f"{field}.gap[{row_index}] must be a boolean; got {value!r}"
                )

    if "track_id" in points:
        seen: set[tuple[Any, int]] = set()
        for row_index, (value, frame) in enumerate(
            zip(points["track_id"].to_numpy(), parsed_frames, strict=True)
        ):
            if pd.isna(value):
                raise ValueError(f"{field}.track_id[{row_index}] must not be missing")
            try:
                key = (value, frame)
                hash(key)
            except TypeError as exc:
                raise ValueError(
                    f"{field}.track_id[{row_index}] must be hashable"
                ) from exc
            if key in seen:
                raise ValueError(f"{field} has duplicate frame {frame} in track {value}")
            seen.add(key)
    y_values = points["y_px"].to_numpy()
    x_values = points["x_px"].to_numpy()
    for row_index, (y_value, x_value) in enumerate(zip(y_values, x_values)):
        parsed: list[float] = []
        for coordinate, value in (("y_px", y_value), ("x_px", x_value)):
            if isinstance(value, (bool, np.bool_)) or not isinstance(
                value, (int, float, np.integer, np.floating)
            ):
                raise ValueError(
                    f"{field}.{coordinate}[{row_index}] must be a finite number; "
                    f"got {value!r}"
                )
            try:
                numeric = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"{field}.{coordinate}[{row_index}] must be a finite number; "
                    f"got {value!r}"
                ) from exc
            parsed.append(numeric)
        if allow_missing_coordinate_pairs and all(math.isnan(v) for v in parsed):
            continue
        for coordinate, value, numeric in zip(
            ("y_px", "x_px"), (y_value, x_value), parsed
        ):
            if not math.isfinite(numeric):
                raise ValueError(
                    f"{field}.{coordinate}[{row_index}] must be a finite number; "
                    f"got {value!r}"
                )


def _calibration_axes_known(calib: Calibration) -> tuple[bool, bool]:
    """Exact axis availability, conservative for legacy assumed objects."""
    if calib.source != "assumed":
        return True, True
    return (
        calib.pixel_size_source in {"metadata", "user"},
        calib.frame_interval_source in {"metadata", "user"},
    )


# --------------------------------------------------------------------------- #
# Input normalisation
# --------------------------------------------------------------------------- #


def _as_points(obj: Any) -> tuple[pd.DataFrame, str]:
    """Coerce a Result / DataFrame / mapping into a point table.

    Returns ``(points, source_label)``. ``track_id`` may be absent, in which
    case only detection metrics are computed.
    """
    if isinstance(obj, Result):
        if not obj.points.empty:
            return obj.points.copy(), "result.points"
        if not obj.detections.empty:
            return obj.detections.copy(), "result.detections"
        return empty_frame(POINT_COLUMNS), "result.empty"
    if isinstance(obj, pd.DataFrame):
        return obj.copy(), "dataframe"
    if isinstance(obj, Mapping) and "points" in obj:
        return pd.DataFrame(obj["points"]), "mapping"
    raise TypeError(
        "score() expects an mtrack.types.Result, a DataFrame of points, or a "
        f"mapping with a 'points' key; got {type(obj).__name__}"
    )


def _require_columns(df: pd.DataFrame, cols: Sequence[str], what: str) -> None:
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise ValueError(f"{what} is missing required column(s) {missing}")


def _frame_index(df: pd.DataFrame) -> dict[int, np.ndarray]:
    """Map frame -> row positions, computed once."""
    out: dict[int, np.ndarray] = {}
    if df.empty:
        return out
    frames = df["frame"].to_numpy()
    order = np.argsort(frames, kind="stable")
    frames_sorted = frames[order]
    edges = np.flatnonzero(np.diff(frames_sorted)) + 1
    for chunk in np.split(order, edges):
        if chunk.size:
            out[int(frames[chunk[0]])] = chunk
    return out


# --------------------------------------------------------------------------- #
# The matcher
# --------------------------------------------------------------------------- #


@dataclass
class _Matching:
    """The full per-frame correspondence between truth and prediction."""

    #: (frame, gt_row, pred_row, distance_px) for every accepted match.
    matches: list[tuple[int, int, int, float]]
    #: Per-frame counts.
    per_frame: pd.DataFrame
    n_gt: int
    n_pred: int
    id_switches: int
    #: gt_id -> {pred_id: n_matched_frames}, counted over the CLEAR-MOT
    #: correspondence above. Purity, target effectiveness and fragments read it.
    overlap: dict[Any, dict[Any, int]]
    #: gt_id -> {pred_id: n_frames_within_gate}, counted over every pair inside
    #: the match radius whether or not CLEAR-MOT chose it. IDF1 reads this one.
    id_overlap: dict[Any, dict[Any, int]]
    #: gt_id -> sorted list of frames in which it was matched
    gt_matched_frames: dict[Any, list[int]]
    #: gt_id -> every frame in which it exists (matched or not)
    gt_frames: dict[Any, list[int]]
    gt_sizes: dict[Any, int]
    pred_sizes: dict[Any, int]
    has_ids: bool


def _hungarian_gated(
    gy: np.ndarray, gx: np.ndarray, py: np.ndarray, px: np.ndarray, radius: float
) -> list[tuple[int, int, float]]:
    """Minimum-total-distance one-to-one matching, then drop anything gated out.

    Out-of-gate pairs are given a sentinel cost before solving and any that the
    solver still picks are removed afterwards, so the assignment maximises the
    number of in-gate matches first and minimises their total distance second.

    **The sentinel has to scale with the matrix.** A fixed one is a budget the
    solver can save up: ``k`` assignments each cost at most ``radius``, so a
    constant sentinel is outbid once ``k * radius`` exceeds it, and the solver
    buys one forbidden edge with the savings from many near-gate ones. The
    forbidden edge is then thrown away by the filter below and a matching that
    was perfectly achievable comes back one pair short. At the old constant
    ``radius * 1000 + 1`` that happened from about 1001 objects per frame.
    Anything above ``min(n_gt, n_pred) * radius`` cannot be outbid by any
    combination of permitted edges.
    """
    if gy.size == 0 or py.size == 0:
        return []
    d = np.hypot(gy[:, None] - py[None, :], gx[:, None] - px[None, :])
    big = (float(radius) + 1.0) * (min(gy.size, py.size) + 1)
    cost = np.where(d <= radius, d, big)
    rows, cols = linear_sum_assignment(cost)
    return [
        (int(r), int(c), float(d[r, c]))
        for r, c in zip(rows, cols)
        if d[r, c] <= radius
    ]


def _match(
    gt_points: pd.DataFrame,
    pred_points: pd.DataFrame,
    match_radius_px: float,
    n_frames: Optional[int] = None,
) -> _Matching:
    """Per-frame correspondence with CLEAR-MOT identity continuity.

    Procedure (Bernardin & Stiefelhagen, *EURASIP J. Image Video Process.*
    2008:246309, section 2.1):

    1. Matches from the previous frame are preserved if both objects are still
       present and still within the gate.
    2. The remaining objects are matched by Hungarian assignment on distance,
       gated at ``match_radius_px``.
    3. An identity switch is recorded when a ground-truth object is matched to
       a predicted id different from the last predicted id it was matched to
       (persisting across frames in which it was unmatched, as in the original
       definition).

    Separately, ``id_overlap`` counts, for every identity pair, the frames in
    which the two lie within ``match_radius_px`` of each other. It ignores the
    choices made in steps 1 and 2, because IDF1 (Ristani et al. 2016) matches
    whole trajectories globally: a pair that lost a frame-level assignment to a
    neighbour still overlaps in that frame.
    """
    has_ids = "track_id" in gt_points.columns and "track_id" in pred_points.columns

    gt_by_frame = _frame_index(gt_points)
    pr_by_frame = _frame_index(pred_points)
    gy_all = gt_points["y_px"].to_numpy(dtype=float) if not gt_points.empty else np.zeros(0)
    gx_all = gt_points["x_px"].to_numpy(dtype=float) if not gt_points.empty else np.zeros(0)
    py_all = pred_points["y_px"].to_numpy(dtype=float) if not pred_points.empty else np.zeros(0)
    px_all = pred_points["x_px"].to_numpy(dtype=float) if not pred_points.empty else np.zeros(0)
    gid_all = (
        gt_points["track_id"].to_numpy() if has_ids else np.full(len(gt_points), -1)
    )
    pid_all = (
        pred_points["track_id"].to_numpy() if has_ids else np.full(len(pred_points), -1)
    )

    frames = sorted(set(gt_by_frame) | set(pr_by_frame))
    if n_frames is not None:
        frames = [f for f in frames if 0 <= f < n_frames]

    matches: list[tuple[int, int, int, float]] = []
    rows: list[dict[str, Any]] = []
    last_match: dict[Any, Any] = {}
    prev_pairs: dict[Any, Any] = {}
    id_switches = 0
    overlap: dict[Any, dict[Any, int]] = {}
    id_overlap: dict[Any, dict[Any, int]] = {}
    gt_matched_frames: dict[Any, list[int]] = {}

    for f in frames:
        g_rows = gt_by_frame.get(f, np.zeros(0, dtype=int))
        p_rows = pr_by_frame.get(f, np.zeros(0, dtype=int))
        frame_pairs: list[tuple[int, int, float]] = []

        if has_ids and g_rows.size and p_rows.size:
            # Every in-gate identity pair in this frame. Track ids are unique
            # within a frame (checked on input), so each pair adds at most one.
            within = np.hypot(
                gy_all[g_rows][:, None] - py_all[p_rows][None, :],
                gx_all[g_rows][:, None] - px_all[p_rows][None, :],
            ) <= match_radius_px
            for li, lj in zip(*np.nonzero(within)):
                gid, pid = gid_all[g_rows[li]], pid_all[p_rows[lj]]
                row = id_overlap.setdefault(gid, {})
                row[pid] = row.get(pid, 0) + 1
        used_g: set[int] = set()
        used_p: set[int] = set()

        if has_ids and prev_pairs and g_rows.size and p_rows.size:
            g_lookup = {gid_all[i]: i for i in g_rows}
            p_lookup = {pid_all[i]: i for i in p_rows}
            for gid, pid in prev_pairs.items():
                gi, pi = g_lookup.get(gid), p_lookup.get(pid)
                if gi is None or pi is None:
                    continue
                dist = math.hypot(gy_all[gi] - py_all[pi], gx_all[gi] - px_all[pi])
                if dist <= match_radius_px:
                    frame_pairs.append((gi, pi, dist))
                    used_g.add(gi)
                    used_p.add(pi)

        free_g = np.array([i for i in g_rows if i not in used_g], dtype=int)
        free_p = np.array([i for i in p_rows if i not in used_p], dtype=int)
        for li, lj, dist in _hungarian_gated(
            gy_all[free_g], gx_all[free_g], py_all[free_p], px_all[free_p],
            match_radius_px,
        ):
            frame_pairs.append((int(free_g[li]), int(free_p[lj]), dist))

        new_prev: dict[Any, Any] = {}
        for gi, pi, dist in frame_pairs:
            matches.append((f, gi, pi, dist))
            if has_ids:
                gid, pid = gid_all[gi], pid_all[pi]
                overlap.setdefault(gid, {})
                overlap[gid][pid] = overlap[gid].get(pid, 0) + 1
                gt_matched_frames.setdefault(gid, []).append(f)
                if gid in last_match and last_match[gid] != pid:
                    id_switches += 1
                last_match[gid] = pid
                new_prev[gid] = pid
        prev_pairs = new_prev

        n_g, n_p, n_m = len(g_rows), len(p_rows), len(frame_pairs)
        rows.append(
            {
                "frame": f,
                "n_gt": n_g,
                "n_pred": n_p,
                "tp": n_m,
                "fp": n_p - n_m,
                "fn": n_g - n_m,
                "mean_err_px": (
                    float(np.mean([d for _, _, d in frame_pairs])) if n_m else np.nan
                ),
            }
        )

    # Typed even when empty: a bare `columns=` DataFrame gives every column
    # object dtype, and a count or an error that arrives as `object` breaks the
    # arithmetic a caller does next.
    per_frame = pd.DataFrame(rows) if rows else pd.DataFrame(
        {
            "frame": pd.Series(dtype="int64"),
            "n_gt": pd.Series(dtype="int64"),
            "n_pred": pd.Series(dtype="int64"),
            "tp": pd.Series(dtype="int64"),
            "fp": pd.Series(dtype="int64"),
            "fn": pd.Series(dtype="int64"),
            "mean_err_px": pd.Series(dtype="float64"),
        }
    )
    gt_sizes = gt_points.groupby("track_id").size().to_dict() if has_ids else {}
    pred_sizes = pred_points.groupby("track_id").size().to_dict() if has_ids else {}
    gt_frames = (
        {k: sorted(int(f) for f in v)
         for k, v in gt_points.groupby("track_id")["frame"]}
        if has_ids
        else {}
    )
    return _Matching(
        matches=matches,
        per_frame=per_frame,
        n_gt=int(len(gt_points)),
        n_pred=int(len(pred_points)),
        id_switches=id_switches,
        overlap=overlap,
        id_overlap=id_overlap,
        gt_matched_frames=gt_matched_frames,
        gt_frames=gt_frames,
        gt_sizes=gt_sizes,
        pred_sizes=pred_sizes,
        has_ids=has_ids,
    )


# --------------------------------------------------------------------------- #
# Metric blocks
# --------------------------------------------------------------------------- #


def growth_axis_unit_vectors(points: pd.DataFrame) -> np.ndarray:
    """Per-point unit vector along each track's direction of travel, ``(N, 2)``.

    Central difference of the track's own coordinates (one-sided at the ends),
    so curvature is followed rather than approximated by a chord. Rows of tracks
    too short or too stationary to define a direction come back as NaN.

    This exists because a localisation bias along a comet's own axis is invisible
    in ``x``/``y``: every comet points a different way, so an along-axis error
    of several pixels averages to nearly zero in the image frame. Decomposing
    into along/across is the only way to see it — see
    :func:`_localisation_axes`.
    """
    n = len(points)
    out = np.full((n, 2), np.nan)
    if n == 0 or "track_id" not in points.columns:
        return out
    y = points["y_px"].to_numpy(dtype=float)
    x = points["x_px"].to_numpy(dtype=float)
    for _tid, idx in points.groupby("track_id", sort=False).indices.items():
        idx = np.asarray(idx)
        if idx.size < 2:
            continue
        order = idx[np.argsort(points["frame"].to_numpy()[idx], kind="stable")]
        yy, xx = y[order], x[order]
        dy = np.gradient(yy) if order.size > 2 else np.full(order.size, yy[-1] - yy[0])
        dx = np.gradient(xx) if order.size > 2 else np.full(order.size, xx[-1] - xx[0])
        norm = np.hypot(dy, dx)
        good = norm > 1e-9
        out[order[good], 0] = dy[good] / norm[good]
        out[order[good], 1] = dx[good] / norm[good]
    return out


def _localisation_axes(
    m: _Matching, gt: pd.DataFrame, pred: pd.DataFrame, calib: Calibration
) -> dict[str, Any]:
    """Localisation error resolved into the comet's own frame.

    ``along`` is positive when the prediction sits **ahead** of the ground truth,
    in the direction the plus end is travelling; ``across`` is the perpendicular
    component. A detector that reports the intensity centroid of an elongated
    comet while the ground truth records the plus-end tip shows a large,
    consistent ``along`` offset and a near-zero ``across`` offset — a signature
    that a scalar RMSE cannot distinguish from ordinary noise, and that cancels
    in ``x``/``y`` because comets point in every direction.

    Medians are the headline: the mean is dominated by the occasional match to a
    neighbouring comet in a crowded field.
    """
    if not m.matches:
        return {}
    axes = growth_axis_unit_vectors(gt)
    gi = np.array([a[1] for a in m.matches])
    pi = np.array([a[2] for a in m.matches])
    uy, ux = axes[gi, 0], axes[gi, 1]
    ok = np.isfinite(uy) & np.isfinite(ux)
    if not ok.any():
        return {}
    dy = pred["y_px"].to_numpy(dtype=float)[pi] - gt["y_px"].to_numpy(dtype=float)[gi]
    dx = pred["x_px"].to_numpy(dtype=float)[pi] - gt["x_px"].to_numpy(dtype=float)[gi]
    along = (dy * uy + dx * ux)[ok]
    across = (-dy * ux + dx * uy)[ok]
    spatial_known, _ = _calibration_axes_known(calib)
    nm = calib.pixel_size_um * 1000.0 if spatial_known else None
    return {
        "n_axis_pairs": int(along.size),
        "along_axis_median_px": float(np.median(along)),
        "across_axis_median_px": float(np.median(across)),
        "along_axis_median_nm": (
            float(np.median(along) * nm) if nm is not None else None
        ),
        "across_axis_median_nm": (
            float(np.median(across) * nm) if nm is not None else None
        ),
        "along_axis_mean_px": float(along.mean()),
        "across_axis_mean_px": float(across.mean()),
        # Median absolute deviation: robust spread, unaffected by the occasional
        # match to the wrong comet.
        "along_axis_mad_px": float(np.median(np.abs(along - np.median(along)))),
        "across_axis_mad_px": float(np.median(np.abs(across - np.median(across)))),
        # RMSE with the systematic along-axis offset removed — the scatter that
        # remains once a constant convention or scale difference is subtracted.
        #
        # This is emitted because a raw RMSE against a foreign annotation can be
        # almost entirely offset. Measured on ISBI 2012 MICROTUBULE snr 7 low:
        # along-axis median -1.71 px with a MAD of only 0.22 px, so the offset is
        # 8x its own scatter — a fixed bias, not error. RMSE 1.756 px falls to
        # 0.396 px once it is removed, i.e. 77% of the reported figure was a
        # constant. Quoting the raw number as localisation accuracy against a
        # dataset that annotates a different point on the object overstates the
        # error by 4x.
        #
        # It is not a way to make any error look smaller: on the EB1 splits, whose
        # along-axis median is ~0, debiasing moves RMSE by 0.002 px.
        #
        # Read the pair, not either alone: a large gap between `rmse_px` and this
        # means "systematic offset, check the conventions", and a small gap means
        # the raw RMSE really is scatter.
        "rmse_debiased_px": float(
            np.sqrt(np.mean((along - np.median(along)) ** 2 + across**2))
        ),
        "rmse_debiased_nm": (
            float(
                np.sqrt(
                    np.mean((along - np.median(along)) ** 2 + across**2)
                )
                * nm
            )
            if nm is not None
            else None
        ),
    }


def _detection_metrics(
    m: _Matching, gt: pd.DataFrame, pred: pd.DataFrame, calib: Calibration
) -> dict[str, Any]:
    """Precision / recall / F1 and localisation error over matched pairs."""
    tp = len(m.matches)
    fp = m.n_pred - tp
    fn = m.n_gt - tp
    precision = tp / (tp + fp) if (tp + fp) else float("nan")
    recall = tp / (tp + fn) if (tp + fn) else float("nan")
    # F1 = 2TP / (2TP + FP + FN), which is the harmonic mean of the two above
    # and stays defined when one of them is 0/0.
    denom = 2 * tp + fp + fn
    f1 = (2 * tp / denom) if denom else float("nan")

    if tp:
        gi = np.array([a[1] for a in m.matches])
        pi = np.array([a[2] for a in m.matches])
        d = np.array([a[3] for a in m.matches])
        dy = pred["y_px"].to_numpy(dtype=float)[pi] - gt["y_px"].to_numpy(dtype=float)[gi]
        dx = pred["x_px"].to_numpy(dtype=float)[pi] - gt["x_px"].to_numpy(dtype=float)[gi]
        rmse_px = float(np.sqrt(np.mean(d**2)))
        spatial_known, _ = _calibration_axes_known(calib)
        out_err = {
            "rmse_px": rmse_px,
            "rmse_nm": (
                rmse_px * calib.pixel_size_um * 1000.0
                if spatial_known
                else None
            ),
            "mean_err_px": float(d.mean()),
            "median_err_px": float(np.median(d)),
            "p95_err_px": float(np.percentile(d, 95)),
            "bias_y_px": float(dy.mean()),
            "bias_x_px": float(dx.mean()),
            "bias_norm_px": float(math.hypot(dy.mean(), dx.mean())),
        }
    else:
        out_err = {
            k: float("nan")
            for k in ("rmse_px", "mean_err_px", "median_err_px",
                      "p95_err_px", "bias_y_px", "bias_x_px", "bias_norm_px")
        }
        out_err["rmse_nm"] = (
            float("nan") if _calibration_axes_known(calib)[0] else None
        )

    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision,
            "recall": recall, "f1": f1, **out_err}


def _coverage_restricted_precision(
    m: _Matching, pred: pd.DataFrame, coverage: Optional[Mapping[str, Any]]
) -> dict[str, Any]:
    """Precision over the frames where every prediction actually got a verdict.

    A partially curated ground truth breaks precision in a way it does not break
    recall. Every truth point is real, so a missed one is a real miss; but an
    unmatched *prediction* may be a false positive or may be a perfectly good
    comet nobody reviewed, and the arithmetic cannot tell. Reported as a
    whole-movie number it looks like a tracker failure and is a curation gap.

    :func:`mtrack.curation.coverage` already computes the frame ranges in which
    no track is unreviewed. This reads them. That is the whole point: the
    curation module was emitting a correct caveat into the truth file and the
    scorer was not looking at it, which makes the caveat a note beside the number
    rather than a property of it — and notes beside numbers do not survive being
    copied into a paper.

    Returns ``{}`` when coverage is absent (nothing to say) or complete (the
    whole-movie figure already is the error rate).
    """
    if not coverage or coverage.get("complete") is not False:
        return {}
    ranges = coverage.get("fully_reviewed_frames") or []
    reviewed: set[int] = set()
    for pair in ranges:
        if len(pair) == 2:
            reviewed.update(range(int(pair[0]), int(pair[1]) + 1))

    if not reviewed:
        return {
            "precision_scope": "no_fully_reviewed_frames",
            "precision_reviewed_frames": float("nan"),
            "n_reviewed_frames": 0,
            "precision_note": (
                f"{coverage.get('n_unreviewed')} track(s) were never reviewed and no "
                "frame is free of them, so there is no region of this movie over "
                "which precision is an error rate. The whole-movie figure counts "
                "unreviewed comets as false positives."
            ),
        }

    pred_frames = pred["frame"].to_numpy(dtype=int) if not pred.empty else np.zeros(0, int)
    n_pred_in = int(np.isin(pred_frames, list(reviewed)).sum())
    tp_in = sum(1 for f, _gi, _pi, _d in m.matches if int(f) in reviewed)
    prec = tp_in / n_pred_in if n_pred_in else float("nan")
    return {
        "precision_scope": "fully_reviewed_frames",
        "precision_reviewed_frames": prec,
        "n_reviewed_frames": len(reviewed),
        "n_pred_in_reviewed_frames": n_pred_in,
        "precision_note": (
            f"{coverage.get('n_unreviewed')} of {coverage.get('n_tracks_curated')} "
            f"track(s) were never reviewed. `precision` here is restricted to the "
            f"{len(reviewed)} fully-reviewed frame(s), where it is a real error "
            "rate; `precision_whole_movie` counts unreviewed comets as false "
            "positives and is a lower bound, not a measurement."
        ),
    }


def _mota(m: _Matching) -> dict[str, Any]:
    """CLEAR MOT accuracy and precision.

    ``MOTA = 1 - (FN + FP + IDSW) / n_GT``, summed over all frames
    (Bernardin & Stiefelhagen 2008, eq. 2). MOTA is unbounded below: a tracker
    reporting many more objects than exist scores negative, which is correct
    behaviour and not a bug.

    ``MOTP`` is reported in the distance form of the same paper (eq. 1),
    ``Sum(d) / Sum(matches)`` — the mean localisation error over matched pairs,
    in pixels. Lower is better. Some papers instead report
    ``1 - MOTP/threshold`` so that higher is better; the normalised form is
    given separately as ``motp_normalised`` to avoid ambiguity.
    """
    tp = len(m.matches)
    fp = m.n_pred - tp
    fn = m.n_gt - tp
    n_gt = m.n_gt
    mota = 1.0 - (fn + fp + m.id_switches) / n_gt if n_gt else float("nan")
    d = np.array([a[3] for a in m.matches]) if tp else np.zeros(0)
    motp = float(d.mean()) if tp else float("nan")
    return {
        "mota": mota,
        "motp_px": motp,
        "id_switches": int(m.id_switches),
    }


def _idf1(m: _Matching) -> dict[str, Any]:
    """ID-based precision / recall / F1.

    Ristani, Solera, Zou, Cucchiara, Tomasi, "Performance measures and a data
    set for multi-target, multi-camera tracking", ECCVW 2016, section 4.

    A *single global* one-to-one mapping between ground-truth and predicted
    identities is chosen to minimise the total number of mis-assigned
    detections. Writing ``a_ij`` for the number of frames in which ground-truth
    ``i`` and prediction ``j`` lie within the match radius of each other, the
    assignment cost of pairing them is ``(|GT_i| - a_ij) + (|PR_j| - a_ij)`` —
    the ID false negatives plus the ID false positives that pairing would incur.
    Leaving ``i`` unpaired costs ``|GT_i|``; leaving ``j`` unpaired costs
    ``|PR_j|``. Then

        IDP  = IDTP / (IDTP + IDFP)
        IDR  = IDTP / (IDTP + IDFN)
        IDF1 = 2 * IDTP / (2 * IDTP + IDFP + IDFN)

    Unlike MOTA, IDF1 penalises a tracker that swaps two identities for the
    whole rest of the movie in proportion to how long the error lasts, which is
    exactly the failure mode that ruins a growth-rate histogram.

    ``a_ij`` is not the CLEAR-MOT match count ``m_ij`` that MOTA and purity use.
    It counts every in-gate frame, including frames in which the frame-by-frame
    assignment paired ``i`` with a different prediction. Restricting it to the
    CLEAR-MOT pairs lets an early local choice remove a pair from the global
    matching. Two truth objects at x = 0 and x = 2 with predictions A, B at
    x = 0.9, 1.1 and then 2, 0 (gate 1.2 px) give IDTP 4 and IDF1 1.0 this way,
    and IDTP 2 and IDF1 0.5 from the CLEAR-MOT pairs; MOTA is 0.5 either way.
    """
    if not m.has_ids:
        return {k: float("nan") for k in ("idf1", "idp", "idr")} | {
            "idtp": 0, "idfp": 0, "idfn": 0
        }
    gt_ids = sorted(m.gt_sizes, key=str)
    pr_ids = sorted(m.pred_sizes, key=str)
    n, k = len(gt_ids), len(pr_ids)
    total_gt = sum(m.gt_sizes.values())
    total_pr = sum(m.pred_sizes.values())
    if n == 0 or k == 0:
        # Keep the literal IDP/IDR denominators from Ristani et al. rather than
        # marking both ratios undefined whenever one side is empty.  With only
        # predictions, IDP = 0/(0 + FP) = 0 while IDR has a zero denominator;
        # with only ground truth, IDR = 0/(0 + FN) = 0 while IDP is undefined.
        # IDF1 remains zero whenever either side has observations.
        idp = 0.0 if total_pr else float("nan")
        idr = 0.0 if total_gt else float("nan")
        return {"idf1": 0.0 if (total_gt or total_pr) else float("nan"),
                "idp": idp, "idr": idr,
                "idtp": 0, "idfp": int(total_pr), "idfn": int(total_gt)}

    big = float(total_gt + total_pr + 1)
    size = n + k
    cost = np.full((size, size), big, dtype=float)
    for i, g in enumerate(gt_ids):
        row = m.id_overlap.get(g, {})
        gsz = m.gt_sizes[g]
        for j, pid in enumerate(pr_ids):
            mij = row.get(pid, 0)
            cost[i, j] = (gsz - mij) + (m.pred_sizes[pid] - mij)
        cost[i, k + i] = gsz  # gt i left unmatched
    for j, pid in enumerate(pr_ids):
        cost[n + j, j] = m.pred_sizes[pid]  # pred j left unmatched
    cost[n:, k:] = 0.0

    rows, cols = linear_sum_assignment(cost)
    idtp = 0
    for r, c in zip(rows, cols):
        if r < n and c < k:
            idtp += m.id_overlap.get(gt_ids[r], {}).get(pr_ids[c], 0)
    idfn = total_gt - idtp
    idfp = total_pr - idtp
    idp = idtp / (idtp + idfp) if (idtp + idfp) else float("nan")
    idr = idtp / (idtp + idfn) if (idtp + idfn) else float("nan")
    idf1 = 2 * idtp / (2 * idtp + idfp + idfn) if (2 * idtp + idfp + idfn) else float("nan")
    return {"idf1": idf1, "idp": idp, "idr": idr,
            "idtp": int(idtp), "idfp": int(idfp), "idfn": int(idfn)}


def _identity_structure(m: _Matching) -> dict[str, Any]:
    """Purity, target effectiveness, fragmentation, MT/PT/ML, track counts.

    * **Track purity** (per predicted track) ``max_i m_ij / |PR_j|`` — the
      fraction of a predicted track's points that belong to its dominant
      ground-truth object. Unmatched (false-positive) points count against it,
      because they are exactly what a purity number should punish. Reported as
      the length-weighted mean over predicted tracks.
    * **Target effectiveness** (Wu & Nevatia, "Tracking of multiple, partially
      occluded humans", WACV 2006) ``sum_i max_j m_ij / sum_i |GT_i|`` — the
      fraction of all ground-truth observations captured by each target's
      single best-matching predicted track.
    * **Fragments per GT track** — the number of *distinct* predicted ids that
      ever match a ground-truth track (the "K predicted tracks cover one GT
      track" count). 1.0 is perfect.
    * **Fragmentations** — the CLEAR-MOT-family ``FM`` count: the number of
      times a ground-truth track goes from tracked to untracked and back again.
      Counts interruptions, not identities, so it is a different quantity from
      the one above.
    * **MT / PT / ML** — ground-truth tracks whose matched coverage is
      >= 80% / in between / <= 20% (Li et al., CVPR 2009).
    """
    if not m.has_ids:
        return {}
    total_gt = sum(m.gt_sizes.values())
    total_pr = sum(m.pred_sizes.values())

    # Purity, weighted by predicted-track length.
    best_for_pred: dict[Any, int] = {}
    for gid, row in m.overlap.items():
        for pid, cnt in row.items():
            if cnt > best_for_pred.get(pid, 0):
                best_for_pred[pid] = cnt
    purity_num = sum(best_for_pred.get(pid, 0) for pid in m.pred_sizes)
    purity = purity_num / total_pr if total_pr else float("nan")
    purities = [
        best_for_pred.get(pid, 0) / n for pid, n in m.pred_sizes.items() if n
    ]

    # Target effectiveness.
    te_num = sum(max(row.values()) for row in m.overlap.values() if row)
    target_eff = te_num / total_gt if total_gt else float("nan")

    # Fragments and coverage per GT track.
    frags, coverages, fm_total = [], [], 0
    for gid, gsize in m.gt_sizes.items():
        row = m.overlap.get(gid, {})
        frags.append(len(row))
        matched = set(m.gt_matched_frames.get(gid, []))
        coverages.append(len(matched) / gsize if gsize else 0.0)
        fm_total += _count_resumptions(m.gt_frames.get(gid, []), matched)
    cov = np.asarray(coverages) if coverages else np.zeros(0)
    n_gt_tracks = len(m.gt_sizes)

    return {
        "n_gt_tracks": n_gt_tracks,
        "n_pred_tracks": len(m.pred_sizes),
        "track_purity": purity,
        "track_purity_median": float(np.median(purities)) if purities else float("nan"),
        "target_effectiveness": target_eff,
        "fragments_per_gt_track": float(np.mean(frags)) if frags else float("nan"),
        "fragmentations": int(fm_total),
        "gt_coverage_mean": float(cov.mean()) if cov.size else float("nan"),
        "mostly_tracked": int((cov >= _MT_COVERAGE).sum()),
        "partially_tracked": int(
            ((cov > _ML_COVERAGE) & (cov < _MT_COVERAGE)).sum()
        ),
        "mostly_lost": int((cov <= _ML_COVERAGE).sum()),
        "missed_gt_tracks": int(sum(1 for g in m.gt_sizes if not m.overlap.get(g))),
        "false_positive_tracks": int(
            sum(1 for p in m.pred_sizes if best_for_pred.get(p, 0) == 0)
        ),
    }


def _count_resumptions(gt_frames: Sequence[int], matched: set[int]) -> int:
    """``FM``: tracked -> untracked -> tracked transitions for one GT track.

    Counted over the frames in which the target **exists** (``gt_frames``), not
    over all frames of the movie. That distinction is essential here: a ground
    truth comet track is a single growth episode and is contiguous, but a
    per-microtubule identity would be full of legitimate gaps during
    depolymerisation, and counting those as fragmentations would report a
    perfect tracker as badly fragmented.
    """
    was_tracked = False
    resumptions = 0
    started = False
    for f in sorted(gt_frames):
        now = f in matched
        if now and started and not was_tracked:
            resumptions += 1
        if now:
            started = True
        was_tracked = now
    return int(resumptions)


# --------------------------------------------------------------------------- #
# Biology-level accuracy
# --------------------------------------------------------------------------- #


#: Estimators available to :func:`growth_rates_from_points`.
GROWTH_RATE_METHODS = ("linear_fit", "displacement", "path_length")


def _measured_point_rows(points: pd.DataFrame) -> pd.DataFrame:
    """Return detector observations, validating an optional gap marker.

    Validation accepts arbitrary hashable prediction identities, including the
    string labels used by independent trackers, so this deliberately validates
    only the field needed to distinguish measured rows from interpolation.
    """
    if "gap" not in points.columns:
        return points
    keep = np.ones(len(points), dtype=bool)
    for position, (row_index, value) in enumerate(points["gap"].items()):
        if not isinstance(value, (bool, np.bool_)):
            raise ValueError(
                f"points[{row_index}].gap must be a boolean; got {value!r}"
            )
        keep[position] = not bool(value)
    return points.iloc[np.flatnonzero(keep)]


def growth_rates_from_points(
    points: pd.DataFrame,
    calib: Calibration,
    min_points: int = 3,
    method: str = "linear_fit",
) -> np.ndarray:
    """Per-track growth rate in µm/min, from the point table alone.

    Used when the prediction carries no ``segments`` table (i.e. when
    ``mtrack.dynamics`` did not run). For an EB-comet movie a track speed *is* a
    growth-rate estimate and not a generic speed: a comet exists only while the
    plus end polymerises, so a comet track is a growth episode by construction.

    The three methods differ in how they handle noise, and the differences are
    large enough to change a conclusion:

    ``linear_fit`` (default)
        Least-squares straight line through ``y(t)`` and ``x(t)`` separately,
        speed = ``hypot(dy/dt, dx/dt)``. For constant-velocity motion observed
        with isotropic Gaussian localisation error this is the maximum-likelihood
        speed and it uses every point. Each fitted component is unbiased, but
        their norm is not: noise in the two slopes adds length in expectation
        (not in every realisation), so the speed reads high on average, most
        of all on short or slow tracks. With per-point
        error ``sigma`` and frame offsets ``f``, a stationary track reads
        ``sigma * sqrt(pi / (2 * sum((f - mean(f))**2)))`` px/frame on average,
        0.56 px/frame for four frames at ``sigma = 1 px``. The bias shrinks as
        the true displacement grows against that noise, and is far smaller
        than ``path_length``'s.
    ``displacement``
        Straight-line start-to-end distance over elapsed time. Robust, but
        throws away the interior points and reads slightly low on a curved path.
    ``path_length``
        Summed step lengths over elapsed time. Do not use this as a growth rate:
        localisation error inflates every step, so the estimate is biased
        **upward** by a factor of about ``sqrt(1 + 4 sigma^2 / s^2)`` for
        per-point error ``sigma`` and true step ``s`` — 12% at
        ``sigma = 1 px``, ``s = 4 px``, and far worse once mislinking adds
        spurious jumps. It is computed anyway because comparing it against
        ``linear_fit`` is a cheap, sensitive diagnostic of exactly those two
        problems. See ``docs/VALIDATION.md``.
    """
    if method not in GROWTH_RATE_METHODS:
        raise ValueError(
            f"method must be one of {GROWTH_RATE_METHODS}; got {method!r}"
        )
    min_points = _safe_whole_number(min_points, "min_points")
    if min_points < 1:
        raise ValueError("min_points must be a positive integer")
    if not all(_calibration_axes_known(calib)):
        raise ValueError(
            "growth_rates_from_points requires calibrated pixel size and frame "
            "interval; fallback units cannot produce µm/min validation metrics"
        )
    if points.empty or "track_id" not in points.columns:
        return np.zeros(0)
    for row_index, value in enumerate(points["frame"].to_numpy()):
        frame = _safe_whole_number(value, f"points.frame[{row_index}]")
        if frame < 0:
            raise ValueError(f"points.frame[{row_index}] must be nonnegative")
    measured = _measured_point_rows(points)
    if measured.empty:
        return np.zeros(0)
    per_min = calib.pixel_size_um * 60.0 / calib.frame_interval_s
    rates: list[float] = []
    for _, grp in measured.groupby("track_id"):
        g = grp.sort_values("frame")
        if len(g) < min_points:
            continue
        y = g["y_px"].to_numpy(dtype=float)
        x = g["x_px"].to_numpy(dtype=float)
        f = g["frame"].to_numpy(dtype=float)
        span = f[-1] - f[0]
        if span <= 0:
            continue
        if method == "linear_fit":
            var = float(((f - f.mean()) ** 2).sum())
            if var <= 0:
                continue
            sy = float(((f - f.mean()) * (y - y.mean())).sum()) / var
            sx = float(((f - f.mean()) * (x - x.mean())).sum()) / var
            v_px_per_frame = math.hypot(sy, sx)
        elif method == "displacement":
            v_px_per_frame = math.hypot(y[-1] - y[0], x[-1] - x[0]) / span
        else:  # path_length
            v_px_per_frame = float(np.hypot(np.diff(y), np.diff(x)).sum()) / span
        rates.append(v_px_per_frame * per_min)
    return np.asarray(rates, dtype=float)


#: ``measurement_contract.dynamics_status`` values that say segmentation ran on
#: this result's tracks. ``measured`` with an empty table is a population whose
#: segmented tracks were all removed afterwards, by curation for one.
_SEGMENTED_STATUSES = frozenset({"measured", "completed_no_segments"})


def _segment_tracks_completed(metadata: Any) -> bool:
    """Whether a dynamics metadata block is one :func:`segment_tracks` wrote.

    Every return path of ``segment_tracks`` records ``n_tracks_segmented``,
    including the ones that find no admissible track, so that integer marks a
    completed segmentation. A block a person attached by hand without it, or
    the stale block curation keeps with ``status: "skipped"`` after it withheld
    the dynamics, does not.
    """
    if not isinstance(metadata, Mapping) or metadata.get("status") == "skipped":
        return False
    count = metadata.get("n_tracks_segmented")
    return isinstance(count, (int, np.integer)) and not isinstance(
        count, (bool, np.bool_)
    )


def _segmentation_found_nothing(pred: Any) -> bool:
    """Whether segmentation ran on this result and its table is empty.

    An empty segment table alone cannot say it, because a result that never
    ran dynamics carries the same empty table. Two carriers can:

    1. ``params.measurement_contract.dynamics_status``, which
       ``mtrack.cli.track`` and curation record. When present it decides:
       ``completed_no_segments`` or ``measured`` means segmentation ran;
       ``withheld``, ``disabled`` or ``pending`` means no completed
       segmentation describes these tracks.
    2. Otherwise the table's own ``mtrack_dynamics`` metadata from
       :func:`mtrack.dynamics.segment_tracks`, or its durable copy in
       ``params.dynamics``. This covers a result assembled in Python from
       ``segment_tracks`` output, which has no measurement contract.
    """
    params = getattr(pred, "params", None)
    params = params if isinstance(params, Mapping) else {}
    contract = params.get("measurement_contract")
    if isinstance(contract, Mapping) and contract.get("dynamics_status") is not None:
        return contract.get("dynamics_status") in _SEGMENTED_STATUSES
    attrs = getattr(getattr(pred, "segments", None), "attrs", None)
    if isinstance(attrs, Mapping) and attrs.get("mtrack_dynamics") is not None:
        return _segment_tracks_completed(attrs.get("mtrack_dynamics"))
    return _segment_tracks_completed(params.get("dynamics"))


def _estimated_growth_rates(
    pred: Any,
    points: pd.DataFrame,
    calib: Calibration,
    min_points: int = 3,
    pred_position_used: str = "centroid",
) -> tuple[np.ndarray, str, Optional[str]]:
    """Growth rates from ``segments`` when available, else from the points.

    An explicit growth-segment table (what ``mtrack.dynamics`` produces) wins,
    including when it holds no growth segment: segmentation then judged every
    phase to be pause, shrink or unresolved, and the growth sample is empty
    (``source == "segments"``, ``n == 0``). Fitting a whole-track speed instead
    would score a rate the product withheld. The same holds when segmentation
    ran and returned no segments at all, whether the run recorded that in its
    measurement contract or the empty table came straight from
    ``segment_tracks`` (see :func:`_segmentation_found_nothing`).

    Only a result that was never segmented is fitted from raw coordinates
    (``source == "points.linear_fit"``). ``track_stats`` is not a
    fallback: its ``mean_speed_um_min`` is accumulated path length divided by
    duration, a geometry/QC diagnostic that is positively biased by localisation
    noise. The chosen source is reported so a reader knows which number they are
    looking at.

    Returns ``(rates, source, coordinate)``. ``coordinate`` says which point the
    rates describe, and is ``None`` where that cannot be established.

    Only the segment branch needs checking against ``pred_position_used``. The
    ``points.linear_fit`` branch fits ``points``, which the caller has *already*
    repointed, so it agrees by construction.
    """
    if isinstance(pred, Result) and not pred.segments.empty:
        segs = pred.segments
        if "kind" in segs.columns and "speed_um_min" in segs.columns:
            g = segs[segs["kind"] == "growth"]
            v = g["speed_um_min"].to_numpy(dtype=float)
            v = v[np.isfinite(v)]
            measured = _segment_coordinate_source(pred)
            if v.size and measured is not None:
                _assert_segment_rates_match_localisation(
                    measured, pred_position_used
                )
            return v, "segments", measured
    if isinstance(pred, Result) and _segmentation_found_nothing(pred):
        return np.zeros(0), "segments", _segment_coordinate_source(pred)
    return (
        growth_rates_from_points(points, calib, min_points, method="linear_fit"),
        "points.linear_fit",
        pred_position_used,
    )


def _catastrophe_freq_from_tracks(
    points: pd.DataFrame,
    calib: Calibration,
    n_frames: int,
    min_points: int = 3,
    qualifying_detections: Optional[int] = None,
    end_window_frames: int = 0,
) -> dict[str, Any]:
    """Comet-disappearance rate, i.e. what a comet tracker can actually measure.

    A track ending before the last frame is an ending; one alive in the final
    frame is right-censored. A track is kept only once it has
    ``qualifying_detections`` detections (the tracker's minimum length;
    default ``min_points``, the selection this function applies itself), so
    the intervals before that detection could not have ended in a counted
    ending and are not at risk. Each kept track contributes the intervals
    after its qualifying detection, plus the interval in which it ended if it
    ended; with ``h = endings / intervals`` the rate is ``-ln(1-h)/dt``, the
    constant-hazard estimate (docs/SCIENCE.md §2.8). Counting every tracked
    interval instead, as this scorer did before, reads a constant hazard 12%
    low at 2 s frames and 41% low at 10 s, and matched the product's own bias
    so it could not see it. ``freq_per_min_all_tracked_time`` keeps that
    figure for comparison. A track last seen within ``end_window_frames`` of
    the last frame (the linker's gap window) could still have been linked
    after the end, so it is censored and its intervals stop at that cutoff,
    as in :func:`mtrack.dynamics.compute_summary`.

    This is **not** the catastrophe frequency, and calling it that is the most
    common overclaim in the EB-comet literature. A comet vanishes at
    catastrophe, but also when the plus end pauses, when it leaves the field or
    the focal plane, and when the detector simply loses it. Tracks still present
    in the last frame and unobserved terminal shortenings can instead lower the
    rate. It is therefore not a bound on catastrophe frequency. It estimates the
    observed *growth termination* rate. ``mtrack.synth`` records both quantities
    so validation can measure the difference.
    """
    if points.empty or "track_id" not in points.columns:
        return {"freq_per_min": float("nan"), "n_terminations": 0,
                "growth_time_min": 0.0, "n_tracks": 0}
    measured = _measured_point_rows(points)
    if measured.empty:
        return {"freq_per_min": float("nan"), "n_terminations": 0,
                "growth_time_min": 0.0, "n_tracks": 0}
    last = n_frames - 1
    dt = float(calib.frame_interval_s)
    tracks = []
    for _, grp in measured.groupby("track_id"):
        f = np.sort(grp["frame"].to_numpy(dtype=float))
        if f.size >= min_points:
            tracks.append(f)
    if not tracks:
        return {"freq_per_min": float("nan"), "n_terminations": 0,
                "growth_time_min": 0.0, "n_tracks": 0}
    q = max(
        int(qualifying_detections) if qualifying_detections is not None else 0,
        int(min_points),
        1,
    )
    cutoff = last - max(int(end_window_frames), 0)
    n_term = 0
    n_term_at_risk = 0
    total_s = 0.0
    intervals = 0.0
    for f in tracks:
        total_s += (f[-1] - f[0]) * dt
        n_term += int(f[-1] < last)
        if f.size < q:
            continue
        ended = bool(f[-1] < cutoff)
        intervals += max(0.0, float(min(f[-1], cutoff) - f[q - 1])) + (
            1.0 if ended else 0.0
        )
        n_term_at_risk += int(ended)
    minutes = total_s / 60.0
    h = n_term_at_risk / intervals if intervals > 0 else float("nan")
    freq = (
        float(-math.log1p(-h) / dt * 60.0)
        if np.isfinite(h) and h < 1.0 and dt > 0
        else float("nan")
    )
    return {
        "freq_per_min": freq,
        "freq_per_min_all_tracked_time": (
            float(n_term / minutes) if minutes > 0 else float("nan")
        ),
        "n_terminations": int(n_term),
        # The endings the rate counts: before the movie-end cutoff, in tracks
        # that reached the qualifying count.
        "n_terminations_at_risk": int(n_term_at_risk),
        "qualifying_detections": int(q),
        "intervals_at_risk": float(intervals),
        "growth_time_min": float(minutes),
        "n_tracks": int(len(tracks)),
    }


def _bracket_metrics(pred: Any, truth: Mapping[str, Any]) -> dict[str, Any]:
    """Score the contract's two catastrophe estimates against the truth.

    ``docs/CONTRACT.md`` emits `catastrophe_freq_per_min` as
    ``{upper, lower, point, excluding_border_terminations, calibration_ratio}``
    rather than a single corrected number. The ``upper`` and ``lower`` names are
    retained by the v1 contract, but coverage is measured rather than assumed.
    Two metrics describe the reported pair:

    ``bracket_inverted``
        Whether ``lower > upper``. The contract explicitly permits this because
        the two fields count different populations. In that case they are two
        estimates rather than an interval.
    ``covers``
        Does the numeric interval ``[lower, upper]`` contain the true
        catastrophe frequency? ``None`` for an inverted pair.
    ``width_ratio``
        ``(upper - lower) / true``. This records the estimates' separation so
        broad intervals do not receive the same score as narrow ones. ``None``
        for an inverted pair, whose span is not an interval width.

    Returns ``{}`` when the prediction reports no estimate pair.
    """
    if not isinstance(pred, Result) or not isinstance(pred.summary, Mapping):
        return {}
    br = pred.summary.get("catastrophe_freq_per_min")
    if not isinstance(br, Mapping):
        return {}
    true_cat = truth.get("catastrophe_freq_per_min")
    lo, hi = br.get("lower"), br.get("upper")
    out: dict[str, Any] = {
        "bracket_lower": lo,
        "bracket_upper": hi,
        "bracket_excluding_border": br.get("excluding_border_terminations"),
        "bracket_calibration_ratio": br.get("calibration_ratio"),
    }
    if lo is None or hi is None:
        return out
    lo, hi = float(lo), float(hi)
    inverted = bool(lo > hi)
    out["bracket_inverted"] = inverted
    if true_cat is None:
        return out
    true_cat = float(true_cat)
    out["bracket_covers_truth"] = (
        None if inverted else bool(lo <= true_cat <= hi)
    )
    out["bracket_width_ratio"] = (
        None
        if inverted
        else ((hi - lo) / true_cat if true_cat else float("nan"))
    )
    out["bracket_lower_rel_err"] = (lo - true_cat) / true_cat if true_cat else float("nan")
    out["bracket_upper_rel_err"] = (hi - true_cat) / true_cat if true_cat else float("nan")
    # The truth behind `excluding_border_terminations`, so the contract's third
    # estimator can be checked too rather than merely carried.
    excl_true = truth.get("growth_termination_freq_excluding_border_per_min")
    excl_est = br.get("excluding_border_terminations")
    if excl_true and excl_est is not None:
        out["bracket_excluding_border_rel_err"] = (
            float(excl_est) - float(excl_true)
        ) / float(excl_true)
    return out


def _transition_metrics(pred: Any, truth: Mapping[str, Any]) -> dict[str, Any]:
    """Compare a reported 3x3 transition-count matrix against the true one.

    The contract emits `transition_counts` because it is strictly more
    informative than any pair of frequencies. Scored as total absolute count
    error normalised by the true total, plus the two transitions that decide a
    catastrophe frequency (growth->shrink, growth->pause) individually.

    A comet-mode result reports ``transition_counts`` as ``None``, because
    comets cannot show those transitions. Then every estimate and error is
    NaN and the true counts are still reported, so the benchmark keeps the
    same columns and no unobservable count is scored as 0.
    """
    if not isinstance(pred, Result) or not isinstance(pred.summary, Mapping):
        return {}
    est = pred.summary.get("transition_counts")
    tru = truth.get("transition_counts")
    if not isinstance(tru, Mapping):
        return {}
    states = ("growth", "pause", "shrink")
    if est is None and "transition_counts" in pred.summary:
        nan = float("nan")
        total_true = float(
            sum(float((tru.get(a) or {}).get(b, 0) or 0) for a in states for b in states)
        )
        withheld: dict[str, Any] = {
            "transition_abs_err": nan,
            "transition_total_true": total_true,
            "transition_rel_err": nan,
        }
        for a, b in (("growth", "shrink"), ("growth", "pause"), ("shrink", "growth")):
            withheld[f"transition_{a}_to_{b}_est"] = nan
            withheld[f"transition_{a}_to_{b}_true"] = float(
                (tru.get(a) or {}).get(b, 0) or 0
            )
        return withheld
    if not isinstance(est, Mapping):
        return {}
    err = 0.0
    total = 0.0
    for a in states:
        for b in states:
            e = float((est.get(a) or {}).get(b, 0) or 0)
            t = float((tru.get(a) or {}).get(b, 0) or 0)
            err += abs(e - t)
            total += t
    out: dict[str, Any] = {
        "transition_abs_err": err,
        "transition_total_true": total,
        "transition_rel_err": (err / total) if total else float("nan"),
    }
    for a, b in (("growth", "shrink"), ("growth", "pause"), ("shrink", "growth")):
        e = float((est.get(a) or {}).get(b, 0) or 0)
        t = float((tru.get(a) or {}).get(b, 0) or 0)
        out[f"transition_{a}_to_{b}_est"] = e
        out[f"transition_{a}_to_{b}_true"] = t
    return out


#: Segmentation controls copied from a result's ``params["dynamics"]`` when
#: :func:`catastrophe_calibration_ratio` has to compute ``upper`` itself, so
#: the ideal and the fallback use the same settings the pipeline recorded.
_UPPER_SEGMENT_CONTROLS = (
    "pause_speed_um_min",
    "n_sigma_pause",
    "min_displacement_um",
    "min_segment_frames",
    "min_track_frames",
    "max_internal_gap_frames",
    "penalty_scale",
)


def _comet_upper_from_points(
    points: pd.DataFrame,
    calib: Calibration,
    n_frames: int,
    shape_yx: Optional[tuple[int, int]],
    controls: Mapping[str, Any],
) -> Optional[float]:
    """The product's ``catastrophe_freq_per_min.upper`` for a point table."""
    from . import dynamics  # noqa: PLC0415

    if points is None or points.empty:
        return None
    seg = dynamics.segment_tracks(points, calib, comet_mode=True, **dict(controls))
    summary = dynamics.compute_summary(
        points, None, seg, calib, comet_mode=True, n_frames=int(n_frames),
        shape_yx=shape_yx,
    )
    block = summary.get("catastrophe_freq_per_min") or {}
    upper = block.get("upper")
    return None if upper is None else float(upper)


def catastrophe_calibration_ratio(
    preset: str = "realistic_tirf",
    pipeline: Optional[Callable[..., Result]] = None,
    seeds: Sequence[int] = (0, 1, 2),
    match_radius_px: float = 3.0,
    sim_overrides: Optional[Mapping[str, Any]] = None,
    **pipeline_params: Any,
) -> dict[str, Any]:
    """Measure the ratio of the reported ``upper`` to true catastrophe frequency.

    This is the number ``docs/CONTRACT.md`` carries as
    ``summary.catastrophe_freq_per_min.calibration_ratio``, beside ``upper``,
    so it is measured on ``upper`` itself: comet terminations over growth
    segment time, with the product's censoring of movie-end, gap-window and
    backward-ending tracks. The contract is explicit that it must come from
    synthetic ground truth and must **not** be published as a universal
    constant: it depends on the detector, the linker, the SNR and the comet
    density, all of which this function therefore takes as inputs rather than
    assuming.

    Returns the mean and sample sd over ``seeds`` of

        ratio = (summary.catastrophe_freq_per_min.upper from the pipeline)
                / (true catastrophe frequency)

    When the pipeline's result has no ``upper`` (a tracker that does not run
    dynamics, such as :func:`baseline_pipeline`), comet-mode segmentation and
    :func:`mtrack.dynamics.compute_summary` are run on its points to produce
    one. ``ideal_ratio`` applies the same estimator to the ground-truth points,
    which is what the method imposes even with perfect tracking. The gap
    between ``ratio`` and ``ideal_ratio`` is tracker error; the gap between
    ``ideal_ratio`` and 1 is the method's ceiling and cannot be tuned away.
    ``per_seed`` records where each pipeline value came from
    (``upper_source``).

    This is not ``score()["biology"]["comet_disappearance_freq_per_min_est"]``:
    that field divides ends by whole-track duration over every track with three
    or more points. On the product benchmark it differs from ``upper`` by up to
    10% (easy preset: 2.553 against 2.319 per minute).

    Report it with the acquisition parameters attached, or not at all.
    ``n_seeds`` counts the seeds in the two means; a seed without a true
    frequency, an estimate or an ideal value is left out of both, and
    ``n_seeds_requested`` counts every seed run. The two ``_sd`` fields are NaN
    for fewer than two usable seeds.
    """
    from . import synth  # noqa: PLC0415

    if pipeline is None:
        pipeline, _label = load_pipeline("auto")

    ratios, ideals, rows = [], [], []
    for seed in seeds:
        overrides = dict(sim_overrides or {})
        overrides["seed"] = int(seed)
        movie, gt = synth.simulate_preset(preset, **overrides)
        truth = gt.params.get("truth_dynamics") or {}
        true_cat = truth.get("catastrophe_freq_per_min")

        pred = pipeline(movie, **pipeline_params)
        recorded = pred.params.get("dynamics") if isinstance(pred.params, Mapping) else None
        controls = {
            k: recorded[k]
            for k in _UPPER_SEGMENT_CONTROLS
            if isinstance(recorded, Mapping) and recorded.get(k) is not None
        }
        block = (
            pred.summary.get("catastrophe_freq_per_min")
            if isinstance(pred.summary, Mapping)
            else None
        )
        if isinstance(block, Mapping) and block.get("upper") is not None:
            est: Optional[float] = float(block["upper"])
            source = "summary.catastrophe_freq_per_min.upper"
        else:
            est = _comet_upper_from_points(
                pred.points, movie.calib, movie.n_frames, movie.shape_yx, controls
            )
            source = "compute_summary(comet_mode=True) on result.points"
        ideal = _comet_upper_from_points(
            gt.points, gt.calib, movie.n_frames, movie.shape_yx, controls
        )
        if true_cat and est is not None and ideal is not None:
            ratios.append(est / true_cat)
            ideals.append(ideal / true_cat)
        rows.append({"seed": int(seed), "true_catastrophe_freq_per_min": true_cat,
                     "estimated_upper_per_min": est,
                     "ideal_upper_per_min": ideal,
                     "upper_source": source})

    a, b = np.asarray(ratios, float), np.asarray(ideals, float)
    return {
        "preset": preset,
        "n_seeds": int(a.size),
        "n_seeds_requested": len(seeds),
        "estimator": "summary.catastrophe_freq_per_min.upper",
        "calibration_ratio": float(a.mean()) if a.size else float("nan"),
        # A sample sd needs two values; one seed has no measured spread.
        "calibration_ratio_sd": float(a.std(ddof=1)) if a.size > 1 else float("nan"),
        "ideal_ratio": float(b.mean()) if b.size else float("nan"),
        "ideal_ratio_sd": float(b.std(ddof=1)) if b.size > 1 else float("nan"),
        "pipeline_params": dict(pipeline_params),
        "sim_overrides": dict(sim_overrides or {}),
        "per_seed": rows,
        "warning": (
            "Valid only for this preset's optics, comet density and tracker "
            "settings. docs/CONTRACT.md forbids publishing it as a universal "
            "correction factor."
        ),
    }


def _biology_metrics(
    pred: Any,
    points: pd.DataFrame,
    gt: GroundTruth,
    min_points: int = 3,
    pred_position_used: str = "centroid",
) -> dict[str, Any]:
    """Estimated vs true growth-rate distribution and catastrophe frequency.

    The growth-rate comparison reports mean, sd, median, the relative error of
    the mean, and the two-sample Kolmogorov-Smirnov statistic
    (:func:`scipy.stats.ks_2samp`) between the estimated and true samples. The
    KS statistic is the right summary here because a tracker can match the mean
    while badly distorting the shape — over-segmentation, for instance, cuts
    long episodes into short ones and produces a spuriously wide distribution
    with the correct centre.

    ``sd`` is the sample standard deviation and is NaN below two values: one
    rate has no measured spread, and 0 would claim a perfectly reproducible
    one.

    The KS p-value is withheld (NaN, with ``growth_rate_ks_pvalue_status``
    saying why). ``ks_2samp`` assumes two independent samples of independent
    observations. Here both samples describe the same movie, segments from one
    microtubule are related, and the two sides are selected differently, so
    the p-value has no valid null. Repeating every value 100 times leaves the
    statistic unchanged and drives the nominal p-value from 1.0 to 2e-11.
    """
    calib = gt.calib
    truth = gt.params.get("truth_dynamics") or {}
    est, est_source, est_coordinate = _estimated_growth_rates(
        pred, points, calib, min_points, pred_position_used
    )
    # The product's rate counts growth segments with at least its track
    # minimum of detections (dynamics.growth_rate.min_observations); score the
    # same population, and against the truth an acquisition at this frame
    # interval could show: episodes covering at least that many frames.
    rate_min_obs: Optional[int] = None
    summary_pred = getattr(pred, "summary", None) if isinstance(pred, Result) else None
    if isinstance(summary_pred, Mapping):
        gr = (summary_pred.get("dynamics") or {}).get("growth_rate") or {}
        raw_min = gr.get("min_observations")
        if isinstance(raw_min, (int, np.integer)) and not isinstance(raw_min, bool):
            rate_min_obs = int(raw_min)
    if (
        rate_min_obs is not None
        and est_source == "segments"
        and isinstance(pred, Result)
        and not pred.segments.empty
    ):
        from .dynamics import growth_segment_speeds, segment_observations

        g_pred = pred.segments[pred.segments["kind"] == "growth"]
        keep = segment_observations(g_pred, pred.points) >= rate_min_obs
        # The same per-segment speed the summary uses
        # (mtrack.dynamics.growth_segment_speeds), so the score is the
        # shipped estimator's.
        comet_pred = bool((summary_pred.get("dynamics") or {}).get("comet_mode", False))
        est = growth_segment_speeds(
            g_pred, pred.points, pred.calib, comet_mode=comet_pred
        )[keep]
        est = est[np.isfinite(est)]

    true_rates = np.asarray(truth.get("growth_rates_um_min", []), dtype=float)
    if true_rates.size == 0 and not gt.segments.empty:
        g = gt.segments[gt.segments["kind"] == "growth"]
        true_rates = g["speed_um_min"].to_numpy(dtype=float)
    visible_rates = np.zeros(0)
    if not gt.segments.empty and "start_frame" in gt.segments.columns:
        g = gt.segments[gt.segments["kind"] == "growth"]
        span = (g["end_frame"] - g["start_frame"] + 1).to_numpy(dtype=float)
        visible_rates = g["speed_um_min"].to_numpy(dtype=float)[
            span >= (rate_min_obs or min_points)
        ]

    def _moments(a: np.ndarray) -> dict[str, Any]:
        a = a[np.isfinite(a)]
        if a.size == 0:
            return {"mean": float("nan"), "sd": float("nan"),
                    "median": float("nan"), "n": 0}
        return {"mean": float(a.mean()),
                "sd": float(a.std(ddof=1)) if a.size > 1 else float("nan"),
                "median": float(np.median(a)), "n": int(a.size)}

    est_m, true_m = _moments(est), _moments(true_rates)
    vis_m = _moments(visible_rates)
    if est.size >= 2 and true_rates.size >= 2:
        ks_stat = float(stats.ks_2samp(est, true_rates).statistic)
    else:
        ks_stat = float("nan")

    rel = (
        (est_m["mean"] - true_m["mean"]) / true_m["mean"]
        if true_m["n"] and true_m["mean"]
        else float("nan")
    )

    n_frames = gt.source.n_frames or (
        int(gt.points["frame"].max()) + 1 if not gt.points.empty else 0
    )
    qualifying = None
    if isinstance(summary_pred, Mapping):
        raw_q = summary_pred.get("min_track_length_frames")
        if isinstance(raw_q, (int, np.integer)) and not isinstance(raw_q, bool):
            qualifying = max(int(raw_q), int(min_points))
    window = 0
    link_params = getattr(pred, "params", None) if isinstance(pred, Result) else None
    if isinstance(link_params, Mapping):
        link_block = link_params.get("link") or link_params.get("linking") or {}
        raw_w = link_block.get("max_gap_frames") if isinstance(link_block, Mapping) else None
        if isinstance(raw_w, (int, np.integer)) and not isinstance(raw_w, bool):
            window = max(int(raw_w), 0)
    cat_est = _catastrophe_freq_from_tracks(
        points, calib, n_frames, min_points, qualifying_detections=qualifying,
        end_window_frames=window,
    )
    true_term = truth.get("growth_termination_freq_per_min")
    true_cat = truth.get("catastrophe_freq_per_min")

    def _relerr(a: Optional[float], b: Optional[float]) -> float:
        if a is None or b is None or not np.isfinite(a) or not np.isfinite(b) or b == 0:
            return float("nan")
        return float((a - b) / b)

    # The same tracks measured three ways. Agreement between linear_fit and
    # path_length means the localisation noise and the linking are both clean;
    # path_length running high is a direct, quantitative symptom of one or the
    # other. Cheap to compute and worth having on every benchmark row.
    diag: dict[str, Any] = {}
    for meth in GROWTH_RATE_METHODS:
        v = growth_rates_from_points(points, calib, min_points, method=meth)
        v = v[np.isfinite(v)]
        diag[f"growth_rate_by_{meth}"] = float(v.mean()) if v.size else float("nan")
    lf, pl = diag["growth_rate_by_linear_fit"], diag["growth_rate_by_path_length"]
    diag["path_length_inflation"] = (
        float(pl / lf) if np.isfinite(lf) and lf > 0 and np.isfinite(pl)
        else float("nan")
    )

    return {
        "growth_rate_source": est_source,
        # Which point the rates describe. It equals config.pred_position_used
        # wherever it is known, because a disagreement raises rather than being
        # reported — but "unrecorded" is a real answer for a segment table that
        # predates the provenance field, and a reader needs to see that rather
        # than infer agreement from silence.
        "growth_rate_coordinate": est_coordinate or "unrecorded",
        "growth_rate_est": est_m,
        "growth_rate_true": true_m,
        "growth_rate_mean_rel_err": rel,
        "growth_rate_median_rel_err": _relerr(est_m["median"], true_m["median"]),
        # Truth restricted to episodes covering at least the product's segment
        # minimum of frames: the population any tracker at this frame interval
        # could measure. The all-episode figure above also carries the
        # selection of short, often faster episodes (docs/VALIDATION.md).
        "growth_rate_true_visible": vis_m,
        "growth_rate_visible_min_frames": int(rate_min_obs or min_points),
        "growth_rate_median_rel_err_vs_visible": _relerr(
            est_m["median"], vis_m["median"]
        ),
        "growth_rate_sd_rel_err": _relerr(est_m["sd"], true_m["sd"]),
        "growth_rate_ks_stat": ks_stat,
        # Kept as a key so older readers find it, but never a number: see the
        # docstring for why no p-value here has a valid null.
        "growth_rate_ks_pvalue": float("nan"),
        "growth_rate_ks_pvalue_status": "withheld_samples_not_independent",
        **diag,
        # The comet-observable rate, against the truth of the same quantity.
        "comet_disappearance_freq_per_min_est": cat_est["freq_per_min"],
        "comet_disappearance_freq_per_min_all_tracked_time": cat_est.get(
            "freq_per_min_all_tracked_time", float("nan")
        ),
        "growth_termination_freq_per_min_true": true_term,
        "growth_termination_rel_err": _relerr(cat_est["freq_per_min"], true_term),
        # ... and against the underlying biological parameter, which is what a
        # reader will assume the number means.
        "catastrophe_freq_per_min_true": true_cat,
        "catastrophe_freq_rel_err_if_reported_as_such": _relerr(
            cat_est["freq_per_min"], true_cat
        ),
        "n_terminations_est": cat_est["n_terminations"],
        "tracked_growth_time_min": cat_est["growth_time_min"],
        "true_growth_time_min": truth.get("growth_time_min"),
        "percent_time_true": truth.get("percent_time"),
        # The ratio a caller would need to turn a comet-disappearance count into
        # a catastrophe frequency, for this movie only.
        "termination_over_catastrophe_ratio_true": truth.get(
            "termination_over_catastrophe_ratio"
        ),
        # Scored only when the prediction uses the bracketed / transition-matrix
        # conventions of docs/CONTRACT.md; empty otherwise.
        **_bracket_metrics(pred, truth),
        **_transition_metrics(pred, truth),
    }


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


#: Ground-truth position conventions ``score`` can be pointed at. See
#: ``docs/VALIDATION.md`` §3 for what each one means and why the default is what
#: it is.
POSITION_CONVENTIONS = ("as_recorded", "peak", "centroid", "tip")


#: How to pick the predicted position when scoring. ``"auto"`` pairs like with
#: like: scoring against the ground-truth tip uses the prediction's own
#: plus-end estimate when it has one.
PRED_POSITIONS = ("auto", "centroid", "tip")


#: The conventions a segment table can have been *resolved* to.
#:
#: Derived from :data:`mtrack.dynamics.COORDINATE_SOURCES` rather than restated,
#: so a convention added there cannot quietly bypass the pairing check below. It
#: appears here automatically, and
#: ``test_scoring_conventions_cover_every_dynamics_coordinate_source`` then fails
#: until it has been given a scoring counterpart in :data:`PRED_POSITIONS`.
#:
#: ``"auto"`` is excluded because it is a request and never an answer:
#: ``dynamics._resolve_coordinate_source`` always returns a concrete
#: ``"centroid"`` or ``"tip"``.
PAIRABLE_COORDINATE_SOURCES = tuple(
    source for source in COORDINATE_SOURCES if source != "auto"
)


def _segment_coordinate_source(pred: Any) -> Optional[str]:
    """Which coordinate the segment table's rates were fitted on, if recorded.

    Read from ``summary["dynamics"]`` first, because pandas ``attrs`` do not
    survive a JSON round trip and this has to work on a result read back from
    disk. ``segments.attrs`` is the fallback for a :class:`~mtrack.types.Result`
    assembled in memory whose summary was never populated.

    ``None`` means the table arrived without provenance — an older result, or one
    built by hand. That is reported rather than guessed at: assuming "centroid"
    would be right most of the time and silently wrong exactly when it matters.
    """
    summary = getattr(pred, "summary", None)
    if isinstance(summary, dict):
        block = summary.get("dynamics")
        if isinstance(block, dict) and block.get("coordinate_source_used") is not None:
            return str(block["coordinate_source_used"])
    attrs = getattr(getattr(pred, "segments", None), "attrs", None)
    if isinstance(attrs, dict):
        block = attrs.get("mtrack_dynamics")
        if isinstance(block, dict) and block.get("coordinate_source_used") is not None:
            return str(block["coordinate_source_used"])
    return None


def _assert_segment_rates_match_localisation(
    measured: str, pred_position_used: str
) -> None:
    """Refuse to report rates and localisation measured on different coordinates.

    ``_estimated_growth_rates`` prefers the segment table, and ``_repoint_pred``
    independently chooses which coordinate the localisation metrics are scored
    on. Nothing made the two agree, so a score could report
    ``config.pred_position_used = "centroid"`` over growth rates fitted on the
    tip, and a reader has no way to tell.

    Raising rather than warning, for the same reason ``pred_position="auto"``
    raises on a broken tip column: the penalty is a definitional offset of about
    one comet length — the centroid of an EB comet sits behind the plus end —
    and it is indistinguishable, in the output, from a detector that localises
    badly. A warning would let that be published as a detector result.
    """
    if measured not in PAIRABLE_COORDINATE_SOURCES:
        raise ValueError(
            f"The segment table records coordinate_source_used={measured!r}, which "
            f"this scorer has no pairing rule for (it knows {list(PAIRABLE_COORDINATE_SOURCES)}). "
            "A coordinate convention added to mtrack.dynamics needs a matching entry in "
            f"validate.PRED_POSITIONS before results measured on it can be scored."
        )
    if measured == pred_position_used:
        return
    raise ValueError(
        f"The growth rates come from a segment table fitted on the {measured}, but "
        f"localisation is being scored on the {pred_position_used}. These are different "
        "measurements of different points: the centroid of an EB comet sits behind its "
        "plus end by a fraction of the comet length, so one score would carry that offset "
        "and the other would not, under a single config.pred_position_used that names only "
        "one of them. The offset is not distinguishable from a detector that localises "
        "badly, which is what makes this worth refusing rather than warning about. "
        f"Either re-segment on the coordinate being scored — "
        f"mtrack.dynamics.segment_tracks(..., coordinate_source={pred_position_used!r}) — "
        f"or score against the matching ground-truth convention, "
        f"validate.score(..., position={measured!r})."
    )


#: How far a *predicted* comet tip may be displaced from the centroid it was
#: derived from.
#:
#: A tip is not an independent measurement. :func:`mtrack.detect` walks the
#: intensity profile out to ``max(6 * sigma_px * elongation, 20)`` px either
#: side of the centroid and puts the tip at a half-maximum crossing found
#: inside that window (``detect.py:604-662``), so ``hypot(tip - centroid)``
#: cannot exceed the reach — about 26 px at the default steerable parameters.
#: 64 px is over twice that, so no honest detector setting comes near it.
#:
#: What it does catch is a tip column written in different units or a different
#: frame of reference from the centroids, which is the failure that makes
#: tip-against-tip scoring quietly meaningless: the Hungarian matcher gates on
#: ``match_radius_px``, so a systematically displaced tip column does not raise
#: — it drives recall to zero, or matches the wrong comets, and returns a
#: number.
#:
#: Deliberately the same constant, on the same quantity, as
#: ``MAX_TIP_DISPLACEMENT_PX`` in ``connector/src/document.ts``. The two guards
#: agree by construction rather than by coincidence: both bound
#: ``hypot(tip - centroid)`` at 64 px, and
#: ``test_tip_bounds_match_the_connector`` reads the TypeScript constant and
#: fails if they drift apart.
MAX_TIP_DISPLACEMENT_PX = 64.0


#: How far outside the frame an extrapolated tip may fall.
#:
#: A comet growing towards an edge legitimately puts its *tip* just outside the
#: picture, so this is deliberately generous; rejecting those would throw away
#: real measurements.
#:
#: Unlike in ``connector/src/document.ts``, this bound is *not* redundant with
#: the displacement bound above. The connector separately requires every
#: centroid to be inside the image, which makes "within 64 px of an in-frame
#: centroid" imply "within 64 px of the frame". Nothing here bounds a predicted
#: centroid at all — a prediction table is scored as given — so a tip and its
#: centroid that have been shifted *together* into a different frame of
#: reference sits at displacement zero and passes the first check untouched.
#: This is the check that catches it.
#:
#: Only applied when the ground truth records a frame size: a
#: :class:`~mtrack.types.SourceMeta` with ``height_px``/``width_px`` still at
#: their 0 default has not recorded one, and a bound of zero would fail
#: everything.
MAX_TIP_FRAME_OVERSHOOT_PX = 64.0


def _assert_tip_is_a_displacement(
    pred: pd.DataFrame, source: Optional[Any] = None
) -> None:
    """Refuse to score a tip column that is not a displacement of its centroid.

    Raises rather than falling back to centroid scoring. Falling back would swap
    what is being compared without being asked: the ground truth would still be
    at the plus end while the prediction moved to the centroid, and the score
    would silently absorb the definitional offset of roughly one comet length
    that :func:`score` documents as the reason to pair like with like. A wrong
    number returned confidently is the outcome worth preventing here.

    Rows whose tip is NaN are skipped, not counted against the bound.
    :func:`mtrack.detect` writes NaN for both tip axes wherever the profile had
    no usable peak, and that is a reported absence rather than a bad value.
    """
    if not {"y_px", "x_px"} <= set(pred.columns):
        # Nothing to measure the displacement against. `score` requires these
        # columns a few lines later and will say so.
        return
    tip_y = pred["tip_y_px"].to_numpy(dtype=float)
    tip_x = pred["tip_x_px"].to_numpy(dtype=float)
    cy = pred["y_px"].to_numpy(dtype=float)
    cx = pred["x_px"].to_numpy(dtype=float)
    usable = (
        np.isfinite(tip_y) & np.isfinite(tip_x)
        & np.isfinite(cy) & np.isfinite(cx)
    )
    if not usable.any():
        return

    displacement = np.hypot(tip_y[usable] - cy[usable], tip_x[usable] - cx[usable])
    over = displacement > MAX_TIP_DISPLACEMENT_PX
    if over.any():
        worst = float(displacement.max())
        raise ValueError(
            f"{int(over.sum())} of {int(usable.sum())} predicted tips lie more "
            f"than {MAX_TIP_DISPLACEMENT_PX:g} px from their own centroid "
            f"(median displacement {float(np.median(displacement)):.2f} px, "
            f"worst {worst:.2f} px). A tip is the centroid walked along the "
            "comet axis to a half-maximum crossing, so it cannot leave the "
            "sampled profile — roughly 26 px at default detector parameters. "
            "This says the tip columns are in different units or a different "
            "frame of reference from the centroids, which would not raise "
            "during matching: it would drive recall down or pair the wrong "
            "comets and still return a number. Fix the tip columns, or pass "
            "pred_position='centroid' to score the centroids explicitly."
        )

    if source is None:
        return
    height = int(getattr(source, "height_px", 0) or 0)
    width = int(getattr(source, "width_px", 0) or 0)
    if height <= 0 or width <= 0:
        return
    margin = MAX_TIP_FRAME_OVERSHOOT_PX
    outside = (
        (tip_y[usable] < -margin) | (tip_y[usable] >= height + margin)
        | (tip_x[usable] < -margin) | (tip_x[usable] >= width + margin)
    )
    if outside.any():
        raise ValueError(
            f"{int(outside.sum())} of {int(usable.sum())} predicted tips lie "
            f"more than {margin:g} px outside the {height} x {width} px source "
            "image. An extrapolated tip may sit just off the frame — a comet "
            "growing towards an edge does that, and those are kept — but not "
            "this far. Fix the tip columns, or pass pred_position='centroid'."
        )


def _repoint(gt_points: pd.DataFrame, position: str) -> pd.DataFrame:
    """Re-point ``y_px``/``x_px`` at one of the stored GT conventions."""
    if position == "as_recorded":
        return gt_points
    if position not in POSITION_CONVENTIONS:
        raise ValueError(
            f"position must be one of {POSITION_CONVENTIONS}; got {position!r}"
        )
    ycol, xcol = f"{position}_y_px", f"{position}_x_px"
    if ycol not in gt_points.columns:
        raise ValueError(
            f"ground truth has no {ycol!r} column, so it cannot be scored against "
            f"the {position!r} convention. Ground truth from mtrack.synth always "
            "carries peak_*, centroid_* and tip_*."
        )
    out = gt_points.copy()
    out["y_px"] = out[ycol]
    out["x_px"] = out[xcol]
    return out


def _repoint_pred(
    pred: pd.DataFrame,
    pred_position: str,
    gt_position: str,
    source: Optional[Any] = None,
) -> tuple[pd.DataFrame, str]:
    """Select which predicted coordinate to score, and say which was used.

    A detector that estimates the plus end (``mtrack.detect``'s steerable method
    emits ``tip_y_px``/``tip_x_px``) should be scored tip-against-tip, not tip
    against centroid — otherwise the score charges it for a definitional offset
    of roughly one comet length that it did not make. ``"auto"`` therefore pairs
    like with like and reports what it chose in ``config.pred_position_used``.
    """
    if pred_position not in PRED_POSITIONS:
        raise ValueError(
            f"pred_position must be one of {PRED_POSITIONS}; got {pred_position!r}"
        )
    has_tip = {"tip_y_px", "tip_x_px"} <= set(pred.columns)
    want_tip = pred_position == "tip" or (
        pred_position == "auto" and gt_position == "tip" and has_tip
    )
    if not want_tip:
        return pred, "centroid"
    if not has_tip:
        raise ValueError(
            "pred_position='tip' needs tip_y_px/tip_x_px on the prediction. "
            "mtrack.detect emits them for method='steerable'."
        )
    # Before the swap, while `y_px`/`x_px` are still the centroids the tips were
    # derived from. Afterwards there is nothing left to compare them against.
    _assert_tip_is_a_displacement(pred, source)
    out = pred.copy()
    out["y_px"] = out["tip_y_px"]
    out["x_px"] = out["tip_x_px"]
    return out, "tip"


def _comet_length_metrics(
    pred: pd.DataFrame, gt: GroundTruth,
    detector_smoothing_px: Optional[float] = None,
) -> dict[str, Any]:
    """Compare a reported comet length against the simulated decay length.

    ``mtrack.detect`` (steerable) emits ``comet_length_px``. The simulator's
    ``comet_length_um`` is the **exponential decay constant**, while a detector
    measures a half-width of the imaged profile — different definitions of the
    same object, differing by nearly a factor of two.

    So the ratio is reported against *every* candidate width, computed from the
    same PSF-convolved profile the renderer produced
    (:func:`mtrack.synth.comet_profile_widths`). The one nearest 1.0 identifies
    which quantity the detector is actually reporting, which is a far more
    useful statement than "the ratio is 0.76". Reported, never asserted: no
    definition here is the privileged one.
    """
    if "comet_length_px" not in pred.columns:
        return {}
    v = pred["comet_length_px"].to_numpy(dtype=float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return {}
    med = float(np.median(v))
    out: dict[str, Any] = {
        "comet_length_px_est_median": med,
        "comet_length_px_iqr": float(np.percentile(v, 75) - np.percentile(v, 25)),
    }
    true_um = gt.params.get("comet_length_um")
    if true_um is None:
        return out
    if not _calibration_axes_known(gt.calib)[0]:
        out["comet_length_physical_reference"] = (
            "unavailable_no_spatial_calibration"
        )
        return out
    # A detector measures the profile after its own smoothing, so the reference
    # width has to include its filter kernel or the comparison drifts with that
    # setting rather than describing the comet.
    #
    # This must be supplied by the caller. It is deliberately NOT inferred from
    # the `sigma_px` column. That column is a windowed second-moment estimate
    # whose window is itself sized from the filter sigma, so it carries both the
    # spot width and the filter setting and separates neither. Measured against
    # a requested filter sigma of 1.0 / 1.2 / 1.5 / 1.8 / 2.2 it reports
    # 0.85 / 1.20 / 1.22 / 1.64 / 2.13 — it *partially* tracks, with plateaus.
    # That is worse than a constant would be: on the 1.2-1.5 plateau it looks
    # unrelated to the filter, and at 2.2 it looks like a clean read of it, so
    # a spot check at either place misleads about the whole.
    filt = float(detector_smoothing_px or 0.0)

    try:
        from . import synth  # noqa: PLC0415

        kw = dict(
            comet_length_um=float(true_um),
            pixel_size_um=gt.calib.pixel_size_um,
            psf_sigma_px=gt.params.get("psf_sigma_px_resolved"),
        )
        widths = synth.comet_profile_widths(**kw)
        eff = synth.comet_profile_widths(extra_smoothing_px=filt, **kw) if filt else None
    except Exception:  # noqa: BLE001 - never let a diagnostic break scoring
        widths, eff = {"decay_constant_px": float(true_um) / gt.calib.pixel_size_um}, None

    ratios = {}
    for name in ("decay_constant_px", "hwhm_rear_px", "fwhm_px", "ln2_lambda_px"):
        w = widths.get(name)
        if w:
            out[f"comet_{name}_true"] = float(w)
            ratios[name] = med / float(w)
            out[f"comet_length_ratio_vs_{name}"] = ratios[name]
    if eff:
        # Referenced to the detector's *effective* width. This is the ratio that
        # stays constant when the detector's sigma_px changes, so it is the one
        # that can be quoted without an operating point attached.
        out["comet_detector_sigma_px"] = filt
        out["comet_effective_sigma_px"] = eff.get("effective_sigma_px")
        out["comet_hwhm_rear_px_at_effective_sigma"] = eff["hwhm_rear_px"]
        out["comet_length_ratio_vs_hwhm_rear_at_effective_sigma"] = (
            med / eff["hwhm_rear_px"] if eff["hwhm_rear_px"] else float("nan")
        )
    # Kept for continuity: the headline ratio is against the decay constant.
    out["comet_length_ratio"] = ratios.get("decay_constant_px", float("nan"))
    if ratios:
        best = min(ratios, key=lambda k: abs(ratios[k] - 1.0))
        out["comet_length_best_match"] = best
        out["comet_length_best_match_ratio"] = ratios[best]
    return out


def score(
    result_or_points: Any,
    groundtruth: GroundTruth,
    match_radius_px: float = 3.0,
    min_track_points: int = 3,
    position: str = "as_recorded",
    pred_position: str = "auto",
    detector_smoothing_px: Optional[float] = None,
) -> dict[str, Any]:
    """Score a tracking result against ground truth.

    Parameters
    ----------
    result_or_points
        An :class:`mtrack.types.Result`, or a DataFrame with at least
        ``frame``, ``y_px``, ``x_px``. Add ``track_id`` to get the tracking and
        biology metrics as well; without it only detection metrics are computed.
        For a ``Result`` with linked points, the detection block scores every
        reported track state, including retrospective interpolated gap points.
        It is therefore end-to-end tracker-output recall, not raw detector
        recall. Pass ``result.detections`` explicitly to score the detector
        table. ``detection.prediction_scope`` and
        ``n_interpolated_gap_points_scored`` make the distinction structural.
    groundtruth
        A :class:`mtrack.types.GroundTruth`, normally straight from
        ``mtrack.synth.simulate``.
    match_radius_px
        Gate for the per-frame Hungarian assignment. 3 px at 107 nm/px is
        ~320 nm, about the localisation error a comet detector achieves at
        moderate SNR, and comfortably below the ~4 px a comet travels per frame
        at 15 µm/min and 2 s exposure.
    min_track_points
        Tracks shorter than this are excluded from the *biology* block only
        (they carry no usable rate). They still count for detection and
        tracking metrics, because a tracker that emits thousands of 2-point
        fragments should be penalised for it, not excused.
    position
        Which ground-truth position convention to score against.
        ``"as_recorded"`` (default) uses ``y_px``/``x_px`` as the simulator
        wrote them, which is the **observable** comet position — the maximum of
        the PSF-convolved profile, where a detector's estimate actually lands.
        ``"tip"`` scores against the true plus end instead, which is what the
        biology cares about but what no diffraction-limited measurement can
        reach directly; expect a consistent along-axis offset of roughly one
        comet decay length. ``"peak"`` and ``"centroid"`` name the other two
        stored conventions explicitly. See ``docs/VALIDATION.md`` §3.
    detector_smoothing_px
        The detector's own filter sigma, if it reports a ``comet_length_px``.
        A detector measures the profile after smoothing it, so the reference
        width must include that kernel or the comparison tracks the setting
        rather than the comet. Not inferred from the ``sigma_px`` column, which
        is a fitted spot width and a different quantity.

    Returns
    -------
    dict
        Nested, JSON-safe-able dict with keys ``counts``, ``detection``,
        ``tracking``, ``biology`` and ``config``, plus flat top-level aliases
        for the headline numbers (``recall``, ``precision``, ``f1``,
        ``localisation_rmse_px``, ``track_purity``, ``target_effectiveness``,
        ``mota``, ``idf1``) so a smoke test does not have to know the nesting.
        Pass it through :func:`json_safe` before ``json.dumps``.

        ``precision_scope`` is always present and says what ``precision`` covers:
        ``"whole_movie"`` normally, ``"fully_reviewed_frames"`` when the ground
        truth is a partial manual curation (in which case ``precision`` is
        restricted to the reviewed frames, ``precision_whole_movie`` holds the
        unrestricted lower bound, and ``f1`` is NaN because mixing a
        whole-movie recall with a restricted precision would produce a number
        that means nothing). See :func:`mtrack.curation.coverage`.

        ``tracking_scope`` is present whenever tracking metrics are computed.
        It is ``"whole_movie"`` normally and ``"withheld_incomplete_truth"``
        when the truth's coverage says some tracks were never reviewed. In
        that case every metric in :data:`INCOMPLETE_TRUTH_WITHHELD_TRACKING`
        is NaN (``false_positive_tracks`` is ``None``), because each one
        counts an unreviewed real track as a tracker error. Unlike precision
        there is no reviewed-frames version: an identity can cross the edge of
        the reviewed frames, so restricting the frames does not give a clean
        population.
    """
    match_radius_px = _validation_match_radius(match_radius_px)
    min_track_points = _safe_whole_number(
        min_track_points, "min_track_points"
    )
    if min_track_points < 1:
        raise ValueError("min_track_points must be a positive integer")
    if detector_smoothing_px is not None:
        detector_smoothing_px = _validation_number(
            detector_smoothing_px,
            "detector_smoothing_px",
            allow_zero=True,
        )

    pred, pred_source = _as_points(result_or_points)
    declared_n_frames = groundtruth.source.n_frames or None
    for df, what in (
        (pred, "prediction"),
        (groundtruth.points, "ground truth"),
    ):
        if not df.empty:
            _require_columns(df, ("frame", "y_px", "x_px"), what)
            _validate_scoring_points(df, what, n_frames=declared_n_frames)
    gt_points = _repoint(groundtruth.points, position)
    pred, pred_position_used = _repoint_pred(
        pred, pred_position, position, groundtruth.source
    )
    calib = groundtruth.calib
    spatial_known, temporal_known = _calibration_axes_known(calib)
    physical_rates_known = spatial_known and temporal_known

    for df, what in ((pred, "prediction"), (gt_points, "ground truth")):
        if not df.empty:
            _require_columns(df, ("frame", "y_px", "x_px"), what)
            _validate_scoring_points(
                df,
                what,
                allow_missing_coordinate_pairs=(
                    what == "prediction" and pred_position_used == "tip"
                ),
                n_frames=declared_n_frames,
            )
    pred = pred.reset_index(drop=True)
    gt_points = gt_points.reset_index(drop=True)

    n_frames = groundtruth.source.n_frames or (
        int(max(
            gt_points["frame"].max() if not gt_points.empty else 0,
            pred["frame"].max() if not pred.empty else 0,
        )) + 1
    )

    m = _match(gt_points, pred, float(match_radius_px), n_frames=n_frames)
    n_interpolated = (
        int(pred["gap"].fillna(False).astype(bool).sum())
        if "gap" in pred.columns
        else 0
    )
    if pred_source == "result.detections":
        prediction_scope = "raw_detections"
    elif n_interpolated:
        prediction_scope = "tracked_points_including_interpolated_gaps"
    else:
        prediction_scope = "provided_points"

    out: dict[str, Any] = {
        "config": {
            "match_radius_px": float(match_radius_px),
            "match_radius_nm": (
                float(match_radius_px) * calib.pixel_size_um * 1000.0
                if spatial_known
                else None
            ),
            "min_track_points": int(min_track_points),
            "position": position,
            "pred_position": pred_position,
            "pred_position_used": pred_position_used,
            "prediction_source": pred_source,
            "pixel_size_um": calib.pixel_size_um if spatial_known else None,
            "frame_interval_s": (
                calib.frame_interval_s if temporal_known else None
            ),
            "pixel_size_calibration": (
                calib.pixel_size_source
                or ("unknown" if calib.source == "assumed" else calib.source)
            ),
            "frame_interval_calibration": (
                calib.frame_interval_source
                or ("unknown" if calib.source == "assumed" else calib.source)
            ),
            "n_frames": int(n_frames),
        },
        "counts": {
            "n_gt_points": m.n_gt,
            "n_pred_points": m.n_pred,
            "n_gt_tracks": len(m.gt_sizes),
            "n_pred_tracks": len(m.pred_sizes),
        },
        "detection": {
            "prediction_scope": prediction_scope,
            "n_interpolated_gap_points_scored": n_interpolated,
            **_detection_metrics(m, gt_points, pred, calib),
            **_localisation_axes(m, gt_points, pred, calib),
            **_comet_length_metrics(pred, groundtruth, detector_smoothing_px),
        },
    }

    # A manually curated truth may cover only part of the movie. If so, the
    # whole-movie precision is not an error rate; see
    # `_coverage_restricted_precision` for why recall is unaffected.
    cov = groundtruth.params.get("coverage") if groundtruth.params else None
    restricted = _coverage_restricted_precision(m, pred, cov)
    if restricted:
        det = out["detection"]
        det["precision_whole_movie"] = det["precision"]
        det.update(restricted)
        # `precision` becomes the figure that IS an error rate. Renaming rather
        # than overwriting would let a consumer keep reading the old key and get
        # the misleading number; `precision_scope` travels in the same dict so
        # the substitution cannot go unnoticed.
        if np.isfinite(restricted["precision_reviewed_frames"]):
            det["precision"] = restricted["precision_reviewed_frames"]
            det["f1"] = float("nan")  # mixes two scopes; recomputing would hide that
        else:
            det["precision"] = float("nan")
            det["f1"] = float("nan")
    else:
        out["detection"]["precision_scope"] = "whole_movie"
    if m.has_ids:
        out["tracking"] = {**_mota(m), **_idf1(m), **_identity_structure(m)}
        out["tracking"]["motp_normalised"] = (
            1.0 - out["tracking"]["motp_px"] / float(match_radius_px)
            if np.isfinite(out["tracking"]["motp_px"])
            else float("nan")
        )
        if cov and cov.get("complete") is False:
            trk = out["tracking"]
            for key in INCOMPLETE_TRUTH_WITHHELD_TRACKING:
                if key in trk:
                    trk[key] = None if key == "false_positive_tracks" else float("nan")
            trk["tracking_scope"] = "withheld_incomplete_truth"
            trk["tracking_note"] = (
                f"{cov.get('n_unreviewed')} track(s) in the truth were never "
                "reviewed. MOTA, IDF1, IDP and purity count an unmatched "
                "prediction as an error, and here it may be one of those "
                "tracks, so they are withheld. Recall-side measures (IDR, "
                "target effectiveness, coverage) are kept."
            )
        else:
            out["tracking"]["tracking_scope"] = "whole_movie"
        if physical_rates_known:
            out["biology"] = _biology_metrics(
                result_or_points,
                pred,
                groundtruth,
                min_track_points,
                pred_position_used,
            )
        else:
            out["biology"] = {
                "status": "unavailable_no_calibration",
                "note": (
                    "Biology-rate validation requires calibrated pixel size and "
                    "frame interval. Detection and tracking metrics remain in "
                    "pixel/frame units."
                ),
            }
    else:
        out["tracking"] = {
            "note": "no track_id column in the prediction; tracking and biology "
                    "metrics were not computed"
        }
        out["biology"] = {}

    # Flat aliases for the headline numbers. The nested blocks stay the source
    # of truth; these exist so a smoke test or a log line does not have to know
    # which block a metric lives in.
    det, trk = out["detection"], out["tracking"]
    out.update(
        {
            "precision": det.get("precision"),
            "precision_scope": det.get("precision_scope"),
            "recall": det.get("recall"),
            "f1": det.get("f1"),
            "localisation_rmse_px": det.get("rmse_px"),
            "localisation_rmse_nm": det.get("rmse_nm"),
            "along_axis_median_px": det.get("along_axis_median_px"),
            "across_axis_median_px": det.get("across_axis_median_px"),
            "track_purity": trk.get("track_purity"),
            "target_effectiveness": trk.get("target_effectiveness"),
            "mota": trk.get("mota"),
            "idf1": trk.get("idf1"),
            "tracking_scope": trk.get("tracking_scope"),
        }
    )
    return out


def score_frames(
    result_or_points: Any,
    groundtruth: GroundTruth,
    match_radius_px: float = 3.0,
) -> pd.DataFrame:
    """Per-frame detection counts and errors.

    One row per **movie** frame: ``n_gt, n_pred, tp, fp, fn, mean_err_px``, plus
    ``precision`` and ``recall``. Useful for the ``bleaching`` preset, where the
    interesting result is not a single recall number but the frame at which
    recall falls off a cliff.

    A frame holding neither truth nor predictions gets a zero-count row rather
    than being dropped. :func:`_match` visits only occupied frames, because the
    CLEAR-MOT identity chain is defined over observations, but a curve indexed by
    row position and missing its empty frames is shorter than the movie and
    shifts every later frame left — which hides exactly the interval a reader
    scanning for a cliff is looking for. ``precision`` and ``recall`` stay NaN on
    those rows: nothing was there to get right or wrong.
    """
    match_radius_px = _validation_match_radius(match_radius_px)
    pred, _ = _as_points(result_or_points)
    for df, what in ((pred, "prediction"), (groundtruth.points, "ground truth")):
        if not df.empty:
            _require_columns(df, ("frame", "y_px", "x_px"), what)
            _validate_scoring_points(
                df,
                what,
                n_frames=groundtruth.source.n_frames or None,
            )
    n_frames = groundtruth.source.n_frames or None
    m = _match(
        groundtruth.points.reset_index(drop=True),
        pred.reset_index(drop=True),
        float(match_radius_px),
        n_frames=n_frames,
    )
    df = m.per_frame.copy()
    present = df["frame"].to_numpy(dtype=int) if not df.empty else np.zeros(0, dtype=int)
    span = int(n_frames) if n_frames else (int(present.max()) + 1 if present.size else 0)
    wanted = np.union1d(np.arange(span, dtype=int), present)
    if wanted.size == 0:
        return df
    if wanted.size != present.size:
        df = pd.DataFrame({"frame": wanted}).merge(df, on="frame", how="left")
        for col in ("n_gt", "n_pred", "tp", "fp", "fn"):
            df[col] = df[col].fillna(0).astype("int64")
    df["precision"] = df["tp"] / df["n_pred"].where(df["n_pred"] > 0)
    df["recall"] = df["tp"] / df["n_gt"].where(df["n_gt"] > 0)
    return df


# --------------------------------------------------------------------------- #
# A baseline pipeline, so the harness is testable before detect/link exist
# --------------------------------------------------------------------------- #


def baseline_pipeline(
    movie: Movie,
    threshold_sigma: float = 4.0,
    dog_sigma_px: tuple[float, float] = (1.0, 3.0),
    min_separation_px: int = 3,
    max_link_px: float = 8.0,
    min_track_len: int = 3,
    centroid_window_px: int = 3,
) -> Result:
    """A deliberately simple detector + linker: difference-of-Gaussians and
    nearest-neighbour assignment.

    This is **not** the product. It exists so that
    :func:`sweep`, :func:`score` and ``scripts/benchmark.py`` are exercisable
    and testable before ``mtrack.detect`` and ``mtrack.link`` land, and so that
    the real implementation has a floor to beat. If the real tracker cannot beat
    50 lines of difference-of-Gaussians, that is a finding worth having.

    Detection: band-pass with a DoG, threshold at ``threshold_sigma`` robust
    standard deviations above the median of the filtered frame, take local
    maxima separated by ``min_separation_px``, refine to sub-pixel by an
    intensity-weighted centroid in a small window.
    Linking: per frame pair, Hungarian assignment on distance gated at
    ``max_link_px``; no gap closing, no motion model.
    """
    lo, hi = dog_sigma_px
    det_rows: list[dict[str, Any]] = []
    det_id = 0
    half = int(centroid_window_px)

    for f in range(movie.n_frames):
        img = movie.frames[f].astype(np.float64)
        band = ndimage.gaussian_filter(img, lo) - ndimage.gaussian_filter(img, hi)
        med = float(np.median(band))
        mad = float(np.median(np.abs(band - med)))
        noise = 1.4826 * mad if mad > 0 else float(band.std())
        thr = med + threshold_sigma * noise

        peaks = _local_maxima(band, thr, min_separation_px)
        for (py, pxx) in peaks:
            y, x, wsum = _centroid(band, py, pxx, half, med)
            det_rows.append(
                {
                    "frame": f, "det_id": det_id, "y_px": y, "x_px": x,
                    "intensity": float(band[py, pxx]),
                    "snr": float((band[py, pxx] - med) / noise) if noise > 0 else np.nan,
                    "sigma_px": float(lo), "angle_rad": np.nan, "elongation": np.nan,
                }
            )
            det_id += 1

    dets = pd.DataFrame(det_rows) if det_rows else empty_frame(DETECTION_COLUMNS)
    points = _greedy_link(dets, max_link_px, min_track_len)

    res = Result(
        source=movie.meta, calib=movie.calib,
        params={
            "detect": {"method": "baseline_dog", "threshold_sigma": threshold_sigma,
                       "dog_sigma_px": list(dog_sigma_px),
                       "min_separation_px": min_separation_px,
                       "centroid_window_px": centroid_window_px},
            "link": {"method": "baseline_lap_nn", "max_link_px": max_link_px,
                     "min_track_len": min_track_len},
        },
        detections=dets, points=points, movie=movie,
    )
    return res


def _local_maxima(
    band: np.ndarray, threshold: float, min_separation: int
) -> list[tuple[int, int]]:
    """Local maxima above ``threshold``, thinned to one per neighbourhood."""
    size = 2 * int(min_separation) + 1
    mx = ndimage.maximum_filter(band, size=size, mode="nearest")
    mask = (band == mx) & (band > threshold)
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return []
    order = np.argsort(-band[ys, xs])
    return [(int(ys[i]), int(xs[i])) for i in order]


def _centroid(
    band: np.ndarray, py: int, px: int, half: int, floor: float
) -> tuple[float, float, float]:
    """Intensity-weighted centroid in a window, for sub-pixel localisation."""
    h, w = band.shape
    y0, y1 = max(0, py - half), min(h, py + half + 1)
    x0, x1 = max(0, px - half), min(w, px + half + 1)
    patch = band[y0:y1, x0:x1] - floor
    patch = np.clip(patch, 0.0, None)
    s = float(patch.sum())
    if s <= 0:
        return float(py), float(px), 0.0
    yy, xx = np.mgrid[y0:y1, x0:x1]
    return float((yy * patch).sum() / s), float((xx * patch).sum() / s), s


def _greedy_link(
    dets: pd.DataFrame, max_link_px: float, min_track_len: int
) -> pd.DataFrame:
    """Frame-to-frame Hungarian linking with no gap closing."""
    if dets.empty:
        return empty_frame(POINT_COLUMNS)
    by_frame = _frame_index(dets)
    y = dets["y_px"].to_numpy(dtype=float)
    x = dets["x_px"].to_numpy(dtype=float)
    ids = dets["det_id"].to_numpy()
    assign: dict[int, int] = {}
    next_track = 0
    frames = sorted(by_frame)

    for a, b in zip(frames, frames[1:]):
        ra, rb = by_frame[a], by_frame[b]
        for i in ra:
            if i not in assign:
                assign[i] = next_track
                next_track += 1
        if b - a != 1:
            continue
        for li, lj, _d in _hungarian_gated(y[ra], x[ra], y[rb], x[rb], max_link_px):
            assign[int(rb[lj])] = assign[int(ra[li])]
    for f in frames:
        for i in by_frame[f]:
            if i not in assign:
                assign[i] = next_track
                next_track += 1

    rows = []
    for i, tid in assign.items():
        rows.append({"track_id": tid, "frame": int(dets["frame"].iloc[i]),
                     "y_px": float(y[i]), "x_px": float(x[i]),
                     "det_id": int(ids[i]), "gap": False})
    pts = pd.DataFrame(rows)
    if min_track_len > 1:
        counts = pts.groupby("track_id").size()
        keep = set(counts[counts >= min_track_len].index)
        pts = pts[pts["track_id"].isin(keep)]
    # Renumber compactly and deterministically.
    if not pts.empty:
        pts = pts.sort_values(["track_id", "frame"]).reset_index(drop=True)
        remap = {t: i for i, t in enumerate(pd.unique(pts["track_id"]))}
        pts["track_id"] = pts["track_id"].map(remap).astype("int64")
    return pts.reset_index(drop=True)


def load_pipeline(name: str = "auto") -> tuple[Callable[..., Result], str]:
    """Return ``(pipeline, label)``.

    ``"mtrack"`` uses :mod:`mtrack.detect` and :mod:`mtrack.link`; ``"baseline"``
    uses :func:`baseline_pipeline`; ``"auto"`` prefers the real modules and
    falls back to the baseline with a warning.

    The real modules are imported **inside this function**, never at module
    import time, so that ``validate`` and ``synth`` remain usable while
    ``detect``/``link`` are still being written.
    """
    if name in ("mtrack", "auto"):
        try:
            pipe = _mtrack_pipeline_factory()
            return pipe, "mtrack"
        except Exception as exc:  # noqa: BLE001 - the reason matters, not the type
            if name == "mtrack":
                raise RuntimeError(
                    f"the mtrack detect/link pipeline is not usable: {exc}"
                ) from exc
            warnings.warn(
                f"mtrack.detect/mtrack.link unavailable ({exc}); "
                "falling back to validate.baseline_pipeline",
                RuntimeWarning,
                stacklevel=2,
            )
    return baseline_pipeline, "baseline"


def _mtrack_pipeline_factory() -> Callable[..., Result]:
    """Build a pipeline from whatever entry points detect/link actually expose.

    ``detect.py`` and ``link.py`` are owned by another author and their exact
    signatures are not fixed at the time of writing, so this probes a list of
    plausible names and fails with a message that says what it looked for
    instead of a bare ``AttributeError``.
    """
    from . import detect as _detect  # noqa: PLC0415 - deliberately lazy
    from . import link as _link  # noqa: PLC0415

    det_names = ("detect_comets", "detect", "detect_spots", "run")
    link_names = ("link_tracks", "link", "link_detections", "run")
    det_fn = next((getattr(_detect, n) for n in det_names if hasattr(_detect, n)), None)
    link_fn = next((getattr(_link, n) for n in link_names if hasattr(_link, n)), None)
    if det_fn is None or link_fn is None:
        raise AttributeError(
            f"looked for one of {det_names} in mtrack.detect and one of "
            f"{link_names} in mtrack.link; found "
            f"detect={det_fn is not None}, link={link_fn is not None}"
        )

    def pipeline(movie: Movie, **params: Any) -> Result:
        det_kw = {k[len("detect_"):]: v for k, v in params.items()
                  if k.startswith("detect_")}
        link_kw = {k[len("link_"):]: v for k, v in params.items()
                   if k.startswith("link_")}
        rest = {k: v for k, v in params.items()
                if not k.startswith(("detect_", "link_"))}
        dets = det_fn(movie, **det_kw, **rest)
        link_params: dict[str, Any] = {}
        if isinstance(dets, Result):
            out = dets
        else:
            # The product path only lets trusted values drive physical gates.
            # Preserve the same rule in this low-level validation adapter so its
            # checked-in benchmark measures the calibrated linker users run.
            spatial_known, temporal_known = _calibration_axes_known(movie.calib)
            trusted_calib = movie.calib if spatial_known and temporal_known else None
            link_kw.pop("calib", None)
            link_kw.pop("return_params", None)
            linked = link_fn(
                dets,
                calib=trusted_calib,
                return_params=True,
                **link_kw,
            )
            if (
                isinstance(linked, tuple)
                and len(linked) == 2
                and isinstance(linked[1], Mapping)
            ):
                out, realized = linked
                link_params = dict(realized)
            else:
                out = linked
        if isinstance(out, Result):
            return out
        res = Result(source=movie.meta, calib=movie.calib, movie=movie)
        if isinstance(dets, pd.DataFrame):
            res.detections = dets
        if isinstance(out, pd.DataFrame):
            res.points = out
        if link_params:
            res.params["link"] = link_params
        return res

    return pipeline


# --------------------------------------------------------------------------- #
# Parameter sweeps
# --------------------------------------------------------------------------- #


def flatten(d: Mapping[str, Any], prefix: str = "", sep: str = "_") -> dict[str, Any]:
    """Flatten a nested metric dict into scalar columns for a DataFrame."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{sep}{k}" if prefix else str(k)
        if isinstance(v, Mapping):
            out.update(flatten(v, key, sep))
        elif isinstance(v, (list, tuple)):
            continue  # samples and histograms do not belong in a tidy table
        else:
            out[key] = v
    return out


def json_safe(obj: Any) -> Any:
    """Recursively replace NaN/inf with None and numpy scalars with Python ones.

    ``json.dumps`` emits bare ``NaN``, which is not valid JSON and which the
    viewer's ``JSON.parse`` rejects. Call this first.
    """
    if isinstance(obj, Mapping):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return json_safe(obj.tolist())
    return obj


def sweep(
    param_grid: Mapping[str, Sequence[Any]],
    preset: str = "realistic_tirf",
    pipeline: Optional[Callable[..., Result]] = None,
    seeds: Sequence[int] = (0,),
    match_radius_px: float = 3.0,
    sim_overrides: Optional[Mapping[str, Any]] = None,
    on_error: str = "record",
) -> pd.DataFrame:
    """Run a pipeline over a grid of parameters and score every cell.

    Parameters
    ----------
    param_grid
        ``{param_name: [values]}``. The Cartesian product is evaluated.
        Names are passed straight through to ``pipeline`` as keyword arguments.
    preset
        Name of an ``mtrack.synth`` preset to simulate.
    pipeline
        ``pipeline(movie, **params) -> Result``. Defaults to
        ``load_pipeline("auto")[0]``.
    seeds
        Simulate the preset once per seed and score each. More seeds means the
        difference between two grid cells can be compared against the
        seed-to-seed spread instead of being read off a single run.
    sim_overrides
        Extra ``SimParams`` overrides applied to the preset, e.g.
        ``{"n_frames": 40}`` to keep a wide sweep cheap.

    Returns
    -------
    DataFrame
        One tidy row per (seed x grid cell): the grid parameters, then every
        scalar metric with its block as a prefix (``detection_f1``,
        ``tracking_mota``, ``biology_growth_rate_mean_rel_err``, ...). This is
        the artefact you point at when you claim a default is well chosen.
    """
    from . import synth  # local: keeps validate importable without synth's deps

    if pipeline is None:
        pipeline, _label = load_pipeline("auto")

    keys = list(param_grid.keys())
    combos = list(itertools.product(*(list(param_grid[k]) for k in keys))) or [()]

    rows: list[dict[str, Any]] = []
    for seed in seeds:
        overrides = dict(sim_overrides or {})
        overrides["seed"] = int(seed)
        movie, gt = synth.simulate_preset(preset, **overrides)
        for combo in combos:
            params = dict(zip(keys, combo))
            row: dict[str, Any] = {"preset": preset, "seed": int(seed), **params}
            try:
                res = pipeline(movie, **params)
                metrics = score(res, gt, match_radius_px=match_radius_px)
                row.update(flatten(metrics))
                row["error"] = None
            except Exception as exc:  # noqa: BLE001
                if on_error == "raise":
                    raise
                row["error"] = f"{type(exc).__name__}: {exc}"
            rows.append(row)
    return pd.DataFrame(rows)

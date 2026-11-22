"""The ISBI 2012 Particle Tracking Challenge metrics, from the committee's spec.

The fourteen measures follow *Performance Evaluation for the ISBI'2012
Multiple Particle Tracking Challenge*, Challenge Committee, 10 Feb 2012.

    https://web.archive.org/web/20220121084851if_/http://www.bioimageanalysis.org/track/bench/MetricDescription.pdf
    sha256 605b2d28921e18d37edfe6574cd4fe09d683f1e6aa29d87f2c5ce564a1be70ea

The metrics use a global optimal pairing of whole tracks with the challenge's
distance penalty for unmatched positions. See :data:`PARITY` for agreement
with the organizers' evaluator.

Pairing conventions
-------------------

**A track's support is its whole span, and a missing position is a penalty.**
§I: a track runs from ``t_init`` to ``t_end`` and "we do not allow for missing
positions". So a frame inside that range with no coordinate is still part of the
track — a position that can never match — and the distance there is ε. Outside
both spans the distance is 0. Consequently ``d(θ, ∅) = ε · span(θ)``, which is
larger than ``ε · (number of recorded positions)`` for any track with a hole.
This convention affects β.

**FN is ground-truth-anchored, FP is candidate-anchored.**
The evaluator counts unmatched positions by source::

    FN = (all ground-truth positions) − TP
    FP = (all candidate positions)    − TP

An unmatched candidate position counts as a false positive even in a paired track.

**A tie in the optimal pairing goes to the dummy.**
A candidate with five matching and five extra positions costs the same as a dummy
for a five-position truth track. :func:`_demote_ties` selects the dummy as the
organizers' evaluator does.

Cost of the pairing
-------------------
§III is a rectangular assignment between the ``|X|`` ground-truth tracks and the
candidate tracks extended by ``|X|`` empty dummies, solved optimally with
Munkres. Done naively that is a dense ``|X| × (|Y| + |X|)`` matrix, which for a
high-density ISBI cell is gigabytes. :func:`_pairing_cost` drops any candidate
column that costs at least as much as a dummy for *every* ground-truth row:
there are ``|X|`` dummies and ``|X|`` rows, so dummies are never scarce, and any
assignment using such a column can be rewritten to use a dummy instead without
increasing the total. The reduction is exact, not a heuristic, and
``test_isbi.py`` checks it against the unreduced matrix.
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

__all__ = [
    "SCHEMA_ISBI",
    "EPSILON_PX",
    "PARITY",
    "score_isbi",
]

SCHEMA_ISBI = "mtrack.isbi.v1"

#: §II: "In the context of the particle tracking challenge, the value of ε is
#: set to 5 pixels." Both the distance gate and the per-timepoint penalty.
EPSILON_PX = 5.0

#: Said in one place so no caller has to paraphrase it. Every result carries it.
PARITY = (
    "Independent implementation of the ISBI'2012 Challenge Committee metric "
    "specification (MetricDescription.pdf, 10 Feb 2012), differentially tested "
    "against the organizers' own evaluator (trackingPerformanceEvaluation.jar, "
    "N. Chenouard, 5 Feb 2012, sha256 ada2a58973d0326d7dfebd18ffa4bce8806bbc5a2f"
    "451c2f992bbe9eeb2785a8). scripts/isbi_parity.py over 1018 scenes: 979 agree "
    "on all eleven measures the evaluator prints, 35 differ only where the "
    "optimal pairing is not unique and the specification does not say which to "
    "take, 4 were too large to adjudicate, 0 defects. RMSE and the min/max/sd of "
    "the error are NOT covered -- the evaluator does not print them. This is not "
    "a leaderboard score: the publicly reachable MICROTUBULE cells are a "
    "different realization from the ones scored in 2014, so no number here is "
    "comparable to a published challenge result."
)

_REQUIRED = ("track_id", "frame", "y_px", "x_px")


def _tracks(points: pd.DataFrame, *, label: str) -> list[dict[str, Any]]:
    """Group a points table into per-track supports and coordinate arrays.

    Returns one dict per track with ``frames`` (sorted int array) and ``xyz``
    (float array, one row per frame). ``z_px`` is used when the column exists;
    the gated distance is dimension-agnostic, so 2D and 3D both work.
    """
    missing = [c for c in _REQUIRED if c not in points.columns]
    if missing:
        raise ValueError(
            f"{label}: missing column(s) {missing}. Need {list(_REQUIRED)}; "
            "'z_px' is optional."
        )
    if points.empty:
        return []

    cols = ["frame", "y_px", "x_px"] + (["z_px"] if "z_px" in points.columns else [])
    df = points[["track_id", *cols]].copy()
    for c in cols:
        if not np.isfinite(df[c].to_numpy(dtype=float)).all():
            raise ValueError(
                f"{label}: column {c!r} contains NaN or inf. A position that is "
                "not a position cannot be scored — drop those rows deliberately, "
                "or the gate silently turns them into ε penalties."
            )

    out: list[dict[str, Any]] = []
    for tid, g in df.groupby("track_id", sort=True):
        g = g.sort_values("frame")
        frames = g["frame"].to_numpy(dtype=np.int64)
        if len(np.unique(frames)) != len(frames):
            raise ValueError(
                f"{label}: track {tid!r} has two positions in the same frame. "
                "A track is one position per timepoint (spec §I)."
            )
        out.append({
            "id": tid,
            "frames": frames,
            "xyz": g[cols[1:]].to_numpy(dtype=float),
            # §I: a track runs from t_init to t_end with no missing positions.
            # A frame inside that range with no coordinate is still part of the
            # track — it is a position that can never match. So `span` drives
            # every distance, while `frames` drives TP/FN/FP.
            "span": int(frames[-1]) - int(frames[0]) + 1,
            "lo": int(frames[0]),
            "hi": int(frames[-1]),
        })
    return out


def _pair_distance(a: dict[str, Any], b: dict[str, Any], eps: float) -> float:
    """§II: gated, summed over the union of the two tracks' *spans*.

    A timepoint contributes the gated distance when both tracks have a real
    coordinate there, and ε otherwise — whether the other track has not started,
    has already ended, or has a hole. Outside both spans it contributes 0, so
    the sequence length T never has to be known.
    """
    union = max(a["hi"], b["hi"]) - min(a["lo"], b["lo"]) + 1
    common, ia, ib = np.intersect1d(
        a["frames"], b["frames"], assume_unique=True, return_indices=True
    )
    if len(common) == 0:
        return eps * union
    d = np.minimum(np.linalg.norm(a["xyz"][ia] - b["xyz"][ib], axis=1), eps)
    return float(d.sum() + eps * (union - len(common)))


def _dummy_cost(a: dict[str, Any], eps: float) -> float:
    """d(θ, ∅): nothing in θ's span can match, so every timepoint in it costs ε."""
    return eps * a["span"]


def _pairing_cost(
    gt: list[dict[str, Any]], cand: list[dict[str, Any]], eps: float
) -> tuple[np.ndarray, list[int]]:
    """Cost matrix over ground-truth rows and the candidate columns worth keeping.

    Returns the matrix and the candidate indices its columns correspond to. See
    the module docstring for why dropping the rest is exact.
    """
    keep: list[int] = []
    columns: list[np.ndarray] = []
    dummy = np.array([_dummy_cost(a, eps) for a in gt], dtype=float)

    # Only a candidate that shares at least one frame with a ground-truth track
    # can ever beat that row's dummy: with no shared frame the distance is
    # eps*(|Sa| + |Sb|), which is strictly worse than eps*|Sa|.
    gt_frames: set[int] = {int(f) for a in gt for f in a["frames"]}

    for j, b in enumerate(cand):
        if not any(int(f) in gt_frames for f in b["frames"]):
            continue
        col = np.array([_pair_distance(a, b, eps) for a in gt], dtype=float)
        # Strict `<`. A column that merely ties a dummy is dropped, because
        # _demote_ties would send it back to the dummy anyway — and its
        # positions still reach FP, which counts every unmatched candidate
        # position regardless of whether its track was selected.
        if np.any(col < dummy):
            keep.append(j)
            columns.append(col)

    n = len(gt)
    cost = np.empty((n, len(keep) + n), dtype=float)
    if columns:
        cost[:, : len(keep)] = np.column_stack(columns)
    cost[:, len(keep):] = dummy[:, None]  # the |X| dummy columns
    return cost, keep


def _demote_ties(cost: np.ndarray, chosen: dict[int, int], n_real: int) -> int:
    """Send an equal-cost pairing back to the dummy, matching the evaluator.

    Where a real candidate costs a ground-truth row *exactly* what a dummy
    costs, the optimal pairing is not unique and the derived counts diverge
    sharply — ``TP_theta = 1`` against ``TP_theta = 0`` off the same total cost.
    ``linear_sum_assignment`` settles that by an implementation detail. The spec
    does not say either; the ISBI evaluator settles it toward the dummy, so that
    is what happens here. The two branches and the counts each one produces are
    pinned in ``python/tests/test_isbi.py`` by
    ``test_an_exact_tie_resolves_toward_the_dummy`` and
    ``test_a_merged_track_ties_both_truths_and_so_is_taken_by_neither``.

    Free dummy columns always exist: there are ``|X|`` of them for ``|X|`` rows.
    Total cost is unchanged, so the solution stays optimal. The count is
    returned and reported, because a result that was one of several equally
    optimal ones should say so.
    """
    if n_real == 0:
        return 0
    free = [c for c in range(n_real, cost.shape[1]) if c not in set(chosen.values())]
    demoted = 0
    for row in sorted(chosen):
        col = chosen[row]
        # Every dummy column costs a given row the same, so column n_real is a
        # stand-in for all of them when asking whether this is a tie.
        if col < n_real and free and cost[row, col] == cost[row, n_real]:
            chosen[row] = free.pop()
            demoted += 1
    return demoted


def score_isbi(
    pred_points: pd.DataFrame,
    gt_points: pd.DataFrame,
    *,
    epsilon_px: float = EPSILON_PX,
) -> dict[str, Any]:
    """Score candidate tracks against ground truth with the ISBI'2012 metrics.

    Parameters
    ----------
    pred_points, gt_points
        Point tables with ``track_id``, ``frame``, ``y_px``, ``x_px`` and
        optionally ``z_px`` — the same columns :class:`mtrack.types.Result` and
        :class:`mtrack.types.GroundTruth` already use. Ground truth for the
        MICROTUBULE scenario comes from ``datasets.read_isbi_xml``.
    epsilon_px
        The gate ε. 5 px is the challenge's value and changing it makes the
        result incomparable to any published number; it is a parameter only so
        the boundary can be tested.

    Returns
    -------
    dict
        All fourteen measures, flat, plus ``config`` and ``parity``. Track-level
        names carry a ``_theta`` suffix. ``rmse_px`` and friends are ``None``
        when there are no true-positive pairs to measure — an empty result
        scores 0, not 0.0 px of error.

    Notes
    -----
    The sequence length ``T`` in §II never appears here: at a timepoint where
    neither track is defined the distance is 0, so the sum over ``0..T-1``
    equals the sum over the union of the two supports. Nothing depends on
    knowing how long the movie was.
    """
    eps = float(epsilon_px)
    if not (eps > 0 and np.isfinite(eps)):
        raise ValueError(f"epsilon_px must be finite and positive, got {epsilon_px!r}")

    gt = _tracks(gt_points, label="ground truth")
    cand = _tracks(pred_points, label="prediction")
    if not gt:
        raise ValueError(
            "ground truth has no tracks; every ISBI score is a ratio against it "
            "and would be 0/0."
        )

    # Two different counts, and mixing them up is the single easiest way to get
    # this wrong. Distances are over track *spans*; TP/FN/FP are over the
    # positions that actually carry a coordinate. They differ only when a track
    # has a hole, which real ISBI ground truth never does but trackers do.
    n_gt_pos = sum(len(a["frames"]) for a in gt)
    d_x_empty = eps * sum(a["span"] for a in gt)  # d(X, ∅)

    ties_broken = 0
    if cand:
        cost, keep = _pairing_cost(gt, cand, eps)
        rows, cols = linear_sum_assignment(cost)
        d_x_y = float(cost[rows, cols].sum())
        # A column past the kept candidates is one of the |X| dummies.
        chosen = {int(r): int(c) for r, c in zip(rows, cols)}
        ties_broken = _demote_ties(cost, chosen, len(keep))
        paired: dict[int, Optional[int]] = {
            r: (keep[c] if c < len(keep) else None) for r, c in chosen.items()
        }
    else:
        keep = []
        d_x_y = d_x_empty
        paired = {i: None for i in range(len(gt))}

    selected = {j for j in paired.values() if j is not None}
    unselected = [b for j, b in enumerate(cand) if j not in selected]

    # β (§IV.2). ∅_Ỹ is a dummy set the size of the unselected tracks, so
    # d(Ỹ, ∅_Ỹ) is ε times their total span.
    beta_den = d_x_empty + eps * sum(b["span"] for b in unselected)
    alpha = 1.0 - d_x_y / d_x_empty if d_x_empty > 0 else 0.0
    beta = (d_x_empty - d_x_y) / beta_den if beta_den > 0 else 0.0

    # Position level (§IV.3-6). A pair at time t matches only when both are
    # non-dummy and the gated distance is strictly below ε. Everything the truth
    # has and the pairing did not match is a false negative; everything the
    # candidate set has and the pairing did not match is a false positive.
    tp = 0
    errors: list[np.ndarray] = []
    for i, a in enumerate(gt):
        j = paired[i]
        if j is None:
            continue
        b = cand[j]
        common, ia, ib = np.intersect1d(
            a["frames"], b["frames"], assume_unique=True, return_indices=True
        )
        if not len(common):
            continue
        d = np.linalg.norm(a["xyz"][ia] - b["xyz"][ib], axis=1)
        hit = d < eps
        tp += int(hit.sum())
        errors.append(d[hit])
    n_pred_pos = sum(len(b["frames"]) for b in cand)
    fn = n_gt_pos - tp
    fp = n_pred_pos - tp

    # Track level (§IV.7-10).
    tp_theta = len(selected)
    fn_theta = len(gt) - tp_theta
    fp_theta = len(unselected)

    err = np.concatenate(errors) if errors else np.zeros(0)
    have_err = err.size > 0

    return {
        "schema": SCHEMA_ISBI,
        "alpha": float(alpha),
        "beta": float(beta),
        "tp": int(tp),
        "fn": int(fn),
        "fp": int(fp),
        "jsc": float(tp / (tp + fn + fp)) if (tp + fn + fp) else 0.0,
        "tp_theta": int(tp_theta),
        "fn_theta": int(fn_theta),
        "fp_theta": int(fp_theta),
        "jsc_theta": (
            float(tp_theta / (tp_theta + fn_theta + fp_theta))
            if (tp_theta + fn_theta + fp_theta)
            else 0.0
        ),
        "rmse_px": float(np.sqrt(np.mean(err ** 2))) if have_err else None,
        "min_error_px": float(err.min()) if have_err else None,
        "max_error_px": float(err.max()) if have_err else None,
        "sd_error_px": float(err.std(ddof=0)) if have_err else None,
        # >0 means the optimal pairing was not unique and _demote_ties chose.
        "ties_demoted_to_dummy": int(ties_broken),
        "config": {
            "epsilon_px": eps,
            "n_gt_tracks": len(gt),
            "n_pred_tracks": len(cand),
            "n_gt_positions": int(n_gt_pos),
            "n_pred_positions": int(n_pred_pos),
            "d_x_y": float(d_x_y),
            "d_x_empty": float(d_x_empty),
        },
        "parity": PARITY,
    }

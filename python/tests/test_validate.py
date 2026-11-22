"""Tests for mtrack.validate.

Most of these are *hand-computable*: tiny fixtures whose MOTA, IDF1, purity and
switch counts are worked out in the docstring and then asserted exactly. A
scoring module that is itself only checked against "looks plausible" is worse
than no scoring module, because it launders a wrong answer into a number.

Runs under pytest, or directly:

    PYTHONPATH=python/src python python/tests/test_validate.py
"""

from __future__ import annotations

import json
import math
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mtrack import synth, types as mtypes, validate


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _points(rows) -> pd.DataFrame:
    """Build a point table from ``(track_id, frame, y, x)`` tuples."""
    df = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px"])
    df["det_id"] = -1
    df["gap"] = False
    return df


def _fake_gt(points: pd.DataFrame, n_frames: int, **truth) -> mtypes.GroundTruth:
    """A GroundTruth wrapping a hand-written point table."""
    return mtypes.GroundTruth(
        source=mtypes.SourceMeta(n_frames=n_frames, height_px=64, width_px=64),
        calib=mtypes.Calibration(pixel_size_um=0.1, frame_interval_s=2.0,
                                 source="metadata"),
        seed=0,
        points=points,
        segments=mtypes.empty_frame(mtypes.SEGMENT_COLUMNS),
        params={"truth_dynamics": truth} if truth else {},
    )


def _two_tracks():
    """Two well-separated tracks, 4 frames each, 8 ground-truth points."""
    gt = _points(
        [(0, f, 10.0, 10.0 + f) for f in range(4)]
        + [(1, f, 40.0, 40.0 + f) for f in range(4)]
    )
    return gt, _fake_gt(gt, n_frames=4)


# --------------------------------------------------------------------------- #
# Degenerate cases
# --------------------------------------------------------------------------- #


def test_perfect_prediction_scores_one():
    pts, gt = _two_tracks()
    s = validate.score(pts, gt, match_radius_px=3.0)
    d, t = s["detection"], s["tracking"]
    assert (d["tp"], d["fp"], d["fn"]) == (8, 0, 0)
    assert d["precision"] == d["recall"] == d["f1"] == 1.0
    assert d["rmse_px"] == 0.0 and d["rmse_nm"] == 0.0
    assert t["mota"] == 1.0 and t["idf1"] == 1.0
    assert t["id_switches"] == 0 and t["fragmentations"] == 0
    assert t["track_purity"] == 1.0 and t["target_effectiveness"] == 1.0
    assert t["fragments_per_gt_track"] == 1.0
    assert (t["mostly_tracked"], t["partially_tracked"], t["mostly_lost"]) == (2, 0, 0)
    assert t["missed_gt_tracks"] == 0 and t["false_positive_tracks"] == 0


def test_empty_prediction():
    """Nothing found: recall 0, MOTA 0 (all cost is FN, and FN <= n_gt)."""
    pts, gt = _two_tracks()
    empty = pts.iloc[0:0]
    s = validate.score(empty, gt)
    d, t = s["detection"], s["tracking"]
    assert (d["tp"], d["fp"], d["fn"]) == (0, 0, 8)
    assert d["recall"] == 0.0 and d["f1"] == 0.0
    assert math.isnan(d["precision"])
    assert t["mota"] == 0.0
    # IDR has a real denominator (all FN); IDP is undefined because there are
    # no predicted detections to put in its denominator.
    assert t["idr"] == 0.0 and math.isnan(t["idp"])
    assert t["missed_gt_tracks"] == 2 and t["mostly_lost"] == 2
    assert math.isnan(d["rmse_px"])


def test_empty_groundtruth_keeps_id_precision_and_recall_denominators_honest():
    """False-positive-only output has IDP=0, IDR undefined, and IDF1=0."""
    truth = _points([])
    gt = _fake_gt(truth, n_frames=3)
    pred = _points([("ghost", f, 20.0, 20.0 + f) for f in range(3)])

    tracking = validate.score(pred, gt)["tracking"]
    assert tracking["idtp"] == 0
    assert tracking["idfp"] == 3 and tracking["idfn"] == 0
    assert tracking["idp"] == 0.0
    assert math.isnan(tracking["idr"])
    assert tracking["idf1"] == 0.0


def test_interpolated_gap_recall_is_explicitly_tracker_output_not_detector_recall():
    truth = _points([(0, f, 10.0, 10.0 + f) for f in range(3)])
    gt = _fake_gt(truth, n_frames=3)
    pred = truth.copy()
    pred.loc[pred["frame"] == 1, "det_id"] = -1
    pred.loc[pred["frame"] == 1, "gap"] = True
    result = mtypes.Result(points=pred, source=gt.source, calib=gt.calib)

    scored = validate.score(result, gt)
    assert scored["detection"]["recall"] == 1.0
    assert scored["detection"]["prediction_scope"] == (
        "tracked_points_including_interpolated_gaps"
    )
    assert scored["detection"]["n_interpolated_gap_points_scored"] == 1


def test_score_rejects_non_boolean_gap_flags_before_detection_scope_coercion():
    """Detection-only scoring must not coerce string gaps to truthy values."""
    truth = _points([(0, f, 10.0, 10.0 + f) for f in range(3)])
    gt = _fake_gt(truth, n_frames=3)
    prediction = truth.drop(columns=["track_id"]).copy()
    prediction["gap"] = prediction["gap"].astype(object)
    prediction.loc[prediction["frame"] == 1, "gap"] = "False"

    try:
        validate.score(prediction, gt)
    except ValueError as exc:
        assert "prediction.gap[1] must be a boolean" in str(exc)
    else:
        raise AssertionError("score accepted a non-boolean gap flag")


def test_all_false_positives_gives_negative_mota():
    """MOTA = 1 - (8 FN + 8 FP + 0 IDSW)/8 = -1. Negative is correct, not a bug."""
    pts, gt = _two_tracks()
    bogus = pts.copy()
    bogus["y_px"] = bogus["y_px"] + 100.0
    s = validate.score(bogus, gt)
    assert s["detection"]["tp"] == 0
    assert s["detection"]["fp"] == 8 and s["detection"]["fn"] == 8
    assert s["tracking"]["mota"] == -1.0
    assert s["tracking"]["false_positive_tracks"] == 2


def test_localisation_error_and_bias():
    """A uniform 1 px shift in x: perfect recall, RMSE exactly 1 px, bias 1 px."""
    pts, gt = _two_tracks()
    shifted = pts.copy()
    shifted["x_px"] = shifted["x_px"] + 1.0
    s = validate.score(shifted, gt, match_radius_px=3.0)
    d = s["detection"]
    assert d["recall"] == 1.0
    assert abs(d["rmse_px"] - 1.0) < 1e-12
    assert abs(d["rmse_nm"] - 100.0) < 1e-9  # 1 px at 0.1 µm/px
    assert abs(d["bias_x_px"] - 1.0) < 1e-12
    assert abs(d["bias_y_px"]) < 1e-12
    assert abs(d["bias_norm_px"] - 1.0) < 1e-12
    assert s["tracking"]["motp_px"] == 1.0
    assert abs(s["tracking"]["motp_normalised"] - (1.0 - 1.0 / 3.0)) < 1e-12


def test_match_radius_gates():
    """A 4 px offset is outside a 3 px gate and inside a 5 px one."""
    pts, gt = _two_tracks()
    shifted = pts.copy()
    shifted["y_px"] = shifted["y_px"] + 4.0
    assert validate.score(shifted, gt, match_radius_px=3.0)["detection"]["tp"] == 0
    assert validate.score(shifted, gt, match_radius_px=5.0)["detection"]["tp"] == 8
    s = validate.score(shifted, gt, match_radius_px=5.0)
    assert s["config"]["match_radius_px"] == 5.0
    assert abs(s["config"]["match_radius_nm"] - 500.0) < 1e-9


def test_forbidden_edge_outbids_a_thousand_near_gate_edges():
    """A gated assignment must never buy an out-of-gate pair with the savings
    from many near-gate ones.

    Predictions sit ``radius`` apart along a line and each truth point sits a hair
    short of ``radius`` past one of them, so exactly two perfect assignments exist:

      A: ``g_i <-> p_i``, every edge just inside the gate, total ~ ``n * radius``
      B: ``g_i <-> p_(i+1)``, every edge ~0, plus one wildly out-of-gate edge

    B costs the sentinel; A costs ``n * radius``. With the sentinel fixed at
    ``radius * 1000 + 1`` the solver switched to B from about 1001 objects, the
    forbidden pair was then dropped by the gate filter, and a movie frame with a
    provably perfect matching came back one match short. A sentinel that scales
    with the matrix cannot be outbid at any size.
    """
    radius, delta = 3.0, 1e-6
    for n in (100, 1000, 1001, 1003, 2000):
        py = np.zeros(n)
        px = radius * np.arange(1, n + 1, dtype=float)
        gy = np.zeros(n)
        gx = px + radius - delta
        # `g_i <-> p_i` is inside the gate for every i, so n matches are available.
        assert np.all(np.hypot(gy - py, gx - px) <= radius)
        pairs = validate._hungarian_gated(gy, gx, py, px, radius)
        assert len(pairs) == n, f"{n} objects matched only {len(pairs)}"
        assert all(d <= radius for _r, _c, d in pairs)


# --------------------------------------------------------------------------- #
# Identity metrics, worked out by hand
# --------------------------------------------------------------------------- #


def test_identity_swap_is_counted_and_costed():
    """Two predicted tracks that trade identities halfway through.

    GT: track 0 at (10, 10+f), track 1 at (40, 40+f), frames 0-3.
    Pred: A sits on GT0 for frames 0-1 then on GT1 for frames 2-3; B does the
    reverse. Every point is exactly on a ground-truth point, so detection is
    perfect and only the identities are wrong.

    Frame 2 breaks both carried-forward matches (the partners are 30 px away),
    so the Hungarian step re-pairs GT0 with B and GT1 with A: **2 switches**.

        MOTA = 1 - (0 + 0 + 2)/8       = 0.75
        m_ij = 2 for all four pairs, so any pairing gives IDTP = 4,
        IDFN = IDFP = 8 - 4 = 4
        IDF1 = 2*4 / (2*4 + 4 + 4)     = 0.5
        purity = (2 + 2)/8             = 0.5
        target effectiveness           = 0.5
        fragments per GT track         = 2
        fragmentations (FM)            = 0  <- never interrupted, only relabelled
    """
    _pts, gt = _two_tracks()
    pred = _points(
        [("A", f, 10.0, 10.0 + f) for f in (0, 1)]
        + [("A", f, 40.0, 40.0 + f) for f in (2, 3)]
        + [("B", f, 40.0, 40.0 + f) for f in (0, 1)]
        + [("B", f, 10.0, 10.0 + f) for f in (2, 3)]
    )
    s = validate.score(pred, gt)
    d, t = s["detection"], s["tracking"]
    assert (d["tp"], d["fp"], d["fn"]) == (8, 0, 0), "detection should be perfect"
    assert t["id_switches"] == 2
    assert abs(t["mota"] - 0.75) < 1e-12
    assert (t["idtp"], t["idfn"], t["idfp"]) == (4, 4, 4)
    assert abs(t["idf1"] - 0.5) < 1e-12
    assert abs(t["idp"] - 0.5) < 1e-12 and abs(t["idr"] - 0.5) < 1e-12
    assert abs(t["track_purity"] - 0.5) < 1e-12
    assert abs(t["target_effectiveness"] - 0.5) < 1e-12
    assert t["fragments_per_gt_track"] == 2.0
    assert t["fragmentations"] == 0


def test_track_split_in_two_is_fragmentation_not_interruption():
    """One GT track covered by two predicted tracks, back to back.

    GT: one track, frames 0-5. Pred: A on frames 0-2, B on frames 3-5.

        id_switches = 1  (GT's partner changes from A to B at frame 3)
        MOTA = 1 - (0 + 0 + 1)/6            = 0.8333...
        IDTP = 3 (best single pairing), IDFN = 3, IDFP = 3
        IDF1 = 6/12                          = 0.5
        fragments per GT track               = 2
        fragmentations (FM)                  = 0  <- coverage was continuous
        coverage = 6/6                       -> mostly tracked
    """
    gt_pts = _points([(0, f, 20.0, 20.0 + f) for f in range(6)])
    gt = _fake_gt(gt_pts, n_frames=6)
    pred = _points(
        [("A", f, 20.0, 20.0 + f) for f in range(3)]
        + [("B", f, 20.0, 20.0 + f) for f in range(3, 6)]
    )
    t = validate.score(pred, gt)["tracking"]
    assert t["id_switches"] == 1
    assert abs(t["mota"] - 5.0 / 6.0) < 1e-12
    assert (t["idtp"], t["idfn"], t["idfp"]) == (3, 3, 3)
    assert abs(t["idf1"] - 0.5) < 1e-12
    assert t["fragments_per_gt_track"] == 2.0
    assert t["fragmentations"] == 0
    assert t["mostly_tracked"] == 1
    assert t["n_pred_tracks"] == 2


def test_gap_in_coverage_is_a_fragmentation():
    """One GT track, frames 0-5; one predicted track covering 0, 1, 4, 5.

        FN = 2, FP = 0, IDSW = 0  ->  MOTA = 1 - 2/6 = 0.6667
        FM = 1        (tracked, tracked, lost, lost, tracked, tracked)
        coverage = 4/6 = 0.667    ->  partially tracked
        fragments per GT track = 1 (only ever one predicted identity)
    """
    gt_pts = _points([(0, f, 20.0, 20.0 + f) for f in range(6)])
    gt = _fake_gt(gt_pts, n_frames=6)
    pred = _points([("A", f, 20.0, 20.0 + f) for f in (0, 1, 4, 5)])
    t = validate.score(pred, gt)["tracking"]
    assert t["id_switches"] == 0
    assert abs(t["mota"] - 4.0 / 6.0) < 1e-12
    assert t["fragmentations"] == 1
    assert t["fragments_per_gt_track"] == 1.0
    assert (t["mostly_tracked"], t["partially_tracked"], t["mostly_lost"]) == (0, 1, 0)
    assert abs(t["gt_coverage_mean"] - 4.0 / 6.0) < 1e-12


def test_spurious_track_lowers_purity_but_not_recall():
    """A perfect track plus a wholly invented one.

        GT 4 points; pred 8 points (4 real + 4 false).
        FP = 4  ->  MOTA = 1 - 4/4 = 0
        purity = 4/8 = 0.5, target effectiveness = 4/4 = 1.0
        IDTP = 4, IDFN = 0, IDFP = 4  ->  IDF1 = 8/12 = 0.6667
    """
    gt_pts = _points([(0, f, 20.0, 20.0 + f) for f in range(4)])
    gt = _fake_gt(gt_pts, n_frames=4)
    pred = _points(
        [("A", f, 20.0, 20.0 + f) for f in range(4)]
        + [("ghost", f, 50.0, 50.0) for f in range(4)]
    )
    t = validate.score(pred, gt)["tracking"]
    assert abs(t["mota"]) < 1e-12
    assert abs(t["track_purity"] - 0.5) < 1e-12
    assert abs(t["target_effectiveness"] - 1.0) < 1e-12
    assert abs(t["idf1"] - 2.0 / 3.0) < 1e-12
    assert t["false_positive_tracks"] == 1
    assert t["missed_gt_tracks"] == 0


def test_merged_track_takes_both_targets():
    """One predicted track that abandons one target and adopts another.

    GT0 frames 0-3, GT1 frames 0-3. Pred A sits on GT0 for frames 0-1 and on
    GT1 for frames 2-3. Nothing else is predicted.

        TP = 4, FP = 0, FN = 4
        IDSW = 0  <- and this is the point of the test.

    A switch is defined on the *ground-truth* object whose partner changes
    (Bernardin & Stiefelhagen 2008: a mismatch is recorded when object i is
    matched to a hypothesis different from the one it was last matched to).
    Here GT0 simply stops being tracked and GT1 was never tracked before, so
    neither object's mapping *changes* — no mismatch is recorded, and the whole
    error is charged as 4 misses:

        MOTA = 1 - (4 + 0 + 0)/8       = 0.5

    That is a genuine blind spot in MOTA's switch term, and it is why IDF1 is
    also reported: IDF1 sees it plainly.

        IDTP = 2, IDFN = 6, IDFP = 2  ->  IDF1 = 4/12 = 0.3333
        purity = 2/4 = 0.5   (A's 4 points split 2/2 between two targets)
        target effectiveness = (2 + 2)/8 = 0.5
    """
    _pts, gt = _two_tracks()
    pred = _points(
        [("A", f, 10.0, 10.0 + f) for f in (0, 1)]
        + [("A", f, 40.0, 40.0 + f) for f in (2, 3)]
    )
    t = validate.score(pred, gt)["tracking"]
    assert t["id_switches"] == 0
    assert abs(t["mota"] - 0.5) < 1e-12
    assert (t["idtp"], t["idfn"], t["idfp"]) == (2, 6, 2)
    assert abs(t["idf1"] - 1.0 / 3.0) < 1e-12
    assert abs(t["track_purity"] - 0.5) < 1e-12
    assert abs(t["target_effectiveness"] - 0.5) < 1e-12
    # IDF1 is much harsher than MOTA here, which is the whole reason to report
    # both rather than picking a favourite.
    assert t["idf1"] < t["mota"]


def test_previous_match_is_preserved_over_a_marginally_closer_rival():
    """CLEAR-MOT continuity: an established match is not stolen by a rival that
    happens to be a hair closer this frame.

    Frame 0: GT0 at (10,10) matched by A at (10,10).
    Frame 1: GT0 at (10,10); A at (10,11) (1 px away), B at (10,10.5).
    Without continuity the Hungarian step would pick B and record a switch.
    With it, A keeps the match and there are no switches.
    """
    gt_pts = _points([(0, 0, 10.0, 10.0), (0, 1, 10.0, 10.0)])
    gt = _fake_gt(gt_pts, n_frames=2)
    pred = _points(
        [("A", 0, 10.0, 10.0), ("A", 1, 10.0, 11.0), ("B", 1, 10.0, 10.5)]
    )
    t = validate.score(pred, gt)["tracking"]
    assert t["id_switches"] == 0, "an established identity was stolen"
    assert abs(t["motp_px"] - 0.5) < 1e-12  # errors 0.0 and 1.0 -> mean 0.5


def test_hungarian_beats_greedy_assignment():
    """Two ground-truth points and two predictions arranged so that greedy
    nearest-neighbour matching leaves one unmatched and Hungarian matches both.

    GT: g0 at (0,0), g1 at (0,4). Pred: p0 at (0,2.4), p1 at (0,4.4).
    Greedy would take the globally shortest edge (g1-p1, 0.4), then g0-p0 (2.4):
    total 2.8, both matched. Instead consider g0's nearest, p0 at 2.4, leaving
    g1 to p1 at 0.4 as well. Either way both match, so instead check the
    solver's total cost is minimal: the alternative pairing (g0-p1, g1-p0) costs
    4.4 + 1.6 = 6.0 and must not be chosen.
    """
    gt_pts = _points([(0, 0, 0.0, 0.0), (1, 0, 0.0, 4.0)])
    gt = _fake_gt(gt_pts, n_frames=1)
    pred = _points([("p0", 0, 0.0, 2.4), ("p1", 0, 0.0, 4.4)])
    s = validate.score(pred, gt, match_radius_px=5.0)
    assert s["detection"]["tp"] == 2
    assert abs(s["tracking"]["motp_px"] - (2.4 + 0.4) / 2) < 1e-12


def test_detection_only_when_no_track_id():
    pts, gt = _two_tracks()
    s = validate.score(pts.drop(columns=["track_id"]), gt)
    assert s["detection"]["tp"] == 8
    assert "note" in s["tracking"]
    assert s["biology"] == {}


# --------------------------------------------------------------------------- #
# Along/across-axis localisation bias
# --------------------------------------------------------------------------- #


def test_along_axis_bias_is_invisible_in_xy_but_caught_by_the_decomposition():
    """The failure this decomposition exists to catch, made hand-computable.

    Eight tracks fan out at 45 deg intervals, each moving 3 px/frame along its
    own heading. Every prediction is displaced **+2 px along its own track's
    direction of travel** — a large, perfectly systematic error.

    Because the eight headings cancel, the x/y bias is ~0 and no un-projected
    metric can see it. In the comet's own frame it is exactly what it is:

        bias_y_px, bias_x_px    ->  ~0      (the trap)
        along_axis_median_px    ->  +2.0    (the truth)
        across_axis_median_px   ->  ~0
        rmse_px                 ->  2.0     (says "2 px of noise", not "bias")
    """
    rows, preds = [], []
    for t, theta in enumerate(np.arange(8) * math.pi / 4):
        uy, ux = math.sin(theta), math.cos(theta)
        for f in range(6):
            # Start 12 px out along each heading, not all at one point. With a
            # common origin the eight frame-0 truth positions are identical, the
            # per-frame Hungarian assignment pairs them across tracks arbitrarily,
            # and the axis decomposition is scrambled for a sixth of the pairs.
            # The median and MAD survived that by majority vote; the per-pair
            # values did not, so the debiased RMSE below caught it.
            r = 12.0 + 3.0 * f
            y, x = 60 + r * uy, 60 + r * ux
            rows.append((t, f, y, x))
            preds.append((t, f, y + 2.0 * uy, x + 2.0 * ux))
    gt_pts = _points(rows)
    gt = _fake_gt(gt_pts, n_frames=6)
    d = validate.score(_points(preds), gt, match_radius_px=3.0)["detection"]

    assert d["tp"] == 48, d
    # The trap: the image-frame bias is essentially zero.
    assert abs(d["bias_y_px"]) < 1e-9 and abs(d["bias_x_px"]) < 1e-9
    assert abs(d["bias_norm_px"]) < 1e-9
    # ... while the error is plainly 2 px, and RMSE alone cannot tell a
    # systematic offset from noise.
    assert abs(d["rmse_px"] - 2.0) < 1e-9
    # The decomposition names it.
    assert abs(d["along_axis_median_px"] - 2.0) < 1e-6, d["along_axis_median_px"]
    assert abs(d["across_axis_median_px"]) < 1e-6, d["across_axis_median_px"]
    assert abs(d["along_axis_median_nm"] - 200.0) < 1e-4  # 2 px at 0.1 µm/px
    # A systematic offset has near-zero spread; that is how you tell it from noise.
    assert d["along_axis_mad_px"] < 1e-6
    assert d["n_axis_pairs"] == 48
    # And the debiased RMSE says how much of the headline number the offset was:
    # here, all of it. 2.0 px raw against ~0 with the constant removed.
    assert d["rmse_debiased_px"] < 1e-6, d["rmse_debiased_px"]


def test_debiased_rmse_leaves_genuine_scatter_alone():
    """The counterpart, and the reason `rmse_debiased_px` is not a way to make any
    error disappear: with no systematic component to remove, it must agree with
    the raw figure. A metric that always flatters the result measures nothing.

    Random displacements in random directions, so the median along-axis offset is
    ~0 and subtracting it changes almost nothing.
    """
    rng = np.random.default_rng(4)
    rows, preds = [], []
    for t, theta in enumerate(np.arange(24) * math.pi / 12):
        uy, ux = math.sin(theta), math.cos(theta)
        # Give each track its own well-separated origin.  With a common origin,
        # all 24 frame-0 truth points are identical and the Hungarian assignment
        # is deliberately free to pair predictions across tracks; tie-breaking
        # then makes the along-axis median depend on SciPy/platform details
        # instead of on the random-scatter fixture this test is meant to assess.
        origin_y = 40.0 + 60.0 * (t // 6)
        origin_x = 40.0 + 60.0 * (t % 6)
        for f in range(8):
            y = origin_y + 3 * f * uy
            x = origin_x + 3 * f * ux
            rows.append((t, f, y, x))
            jy, jx = rng.normal(0.0, 0.5, 2)
            preds.append((t, f, y + jy, x + jx))
    gt = _fake_gt(_points(rows), n_frames=8)
    d = validate.score(_points(preds), gt, match_radius_px=3.0)["detection"]

    assert abs(d["along_axis_median_px"]) < 0.15, d["along_axis_median_px"]
    # Scatter, not bias: the MAD is comparable to the median's magnitude, not 8x it.
    assert d["along_axis_mad_px"] > 0.2
    ratio = d["rmse_debiased_px"] / d["rmse_px"]
    assert 0.95 < ratio <= 1.0, f"debiasing must not shrink genuine scatter: {ratio}"


def test_along_axis_sign_convention():
    """Positive `along` means the prediction is AHEAD of the ground truth."""
    gt_pts = _points([(0, f, 10.0, 10.0 + 4.0 * f) for f in range(5)])
    gt = _fake_gt(gt_pts, n_frames=5)
    ahead = _points([(0, f, 10.0, 10.0 + 4.0 * f + 1.5) for f in range(5)])
    behind = _points([(0, f, 10.0, 10.0 + 4.0 * f - 1.5) for f in range(5)])
    assert validate.score(ahead, gt)["detection"]["along_axis_median_px"] > 1.4
    assert validate.score(behind, gt)["detection"]["along_axis_median_px"] < -1.4
    # A purely perpendicular offset shows up only in `across`.
    side = _points([(0, f, 10.0 + 1.5, 10.0 + 4.0 * f) for f in range(5)])
    sd = validate.score(side, gt)["detection"]
    assert abs(sd["along_axis_median_px"]) < 1e-6
    assert abs(abs(sd["across_axis_median_px"]) - 1.5) < 1e-6


def test_growth_axis_follows_curvature():
    """The axis is a central difference, so it tracks a curving path."""
    theta = np.linspace(0.0, math.pi / 2, 12)
    pts = _points([(0, f, 50 - 30 * math.cos(t), 50 + 30 * math.sin(t))
                   for f, t in enumerate(theta)])
    ax = validate.growth_axis_unit_vectors(pts)
    assert np.isfinite(ax).all()
    assert np.allclose(np.hypot(ax[:, 0], ax[:, 1]), 1.0)
    # Direction rotates monotonically along the arc.
    ang = np.unwrap(np.arctan2(ax[:, 0], ax[:, 1]))
    assert np.all(np.diff(ang) < 0) or np.all(np.diff(ang) > 0), ang
    # A one-point track cannot define a direction.
    assert not np.isfinite(validate.growth_axis_unit_vectors(
        _points([(0, 0, 1.0, 1.0)])
    )).any()


def test_position_option_selects_the_ground_truth_convention():
    """Scoring the same detections against each stored convention.

    The three conventions lie at different points along the comet, so the
    along-axis offset must order tip < peak < centroid, and scoring against a
    convention several pixels from what a detector reports must cost recall.
    """
    _mv, gt = synth.simulate_preset("realistic_tirf", n_frames=20)
    # A perfect "detector" that reports the observable comet position.
    obs = gt.points[["frame", "peak_y_px", "peak_x_px"]].rename(
        columns={"peak_y_px": "y_px", "peak_x_px": "x_px"}
    )
    along = {}
    for pos in ("as_recorded", "peak", "centroid", "tip"):
        d = validate.score(obs, gt, position=pos)["detection"]
        along[pos] = d["along_axis_median_px"]
    assert abs(along["as_recorded"] - along["peak"]) < 1e-9, (
        "the default convention must be the peak"
    )
    assert abs(along["peak"]) < 0.05, along["peak"]
    # The tip is ahead of the peak, so a peak-reporting detector reads negative
    # against it; the centroid is behind, so it reads positive.
    assert along["tip"] < -0.5 < 0.5 < along["centroid"], along
    assert validate.score(obs, gt, position="peak")["recall"] > 0.99
    assert validate.score(obs, gt, position="centroid")["recall"] < 0.5, (
        "the whole-comet centroid is far enough from the peak to fall outside "
        "the default 3 px gate — this is the bogus-0.23 failure mode"
    )
    try:
        validate.score(obs, gt, position="nonsense")
    except ValueError as exc:
        assert "position" in str(exc)
    else:
        raise AssertionError("accepted an invalid position convention")


def test_pred_position_pairs_like_with_like():
    """Scoring a plus-end estimate must compare it against the plus end.

    A detector that reports where the *tip* is should not be charged for the
    ~one-comet-length offset between a tip and a centroid. ``pred_position``
    selects which predicted coordinate is scored, and ``"auto"`` pairs it with
    the ground-truth convention being used.
    """
    gt_pts = _points([(0, f, 20.0, 20.0 + 4.0 * f) for f in range(6)])
    # Ground truth carries all three conventions; the tip leads the peak by 3 px.
    for col, off in (("peak", 0.0), ("centroid", -5.0), ("tip", 3.0)):
        gt_pts[f"{col}_y_px"] = gt_pts["y_px"]
        gt_pts[f"{col}_x_px"] = gt_pts["x_px"] + off
    gt = _fake_gt(gt_pts, n_frames=6)

    # A detector reporting a centroid at y_px/x_px and a tip 3 px ahead: exactly
    # right on both counts.
    pred = _points([(0, f, 20.0, 20.0 + 4.0 * f) for f in range(6)])
    pred["tip_y_px"] = pred["y_px"]
    pred["tip_x_px"] = pred["x_px"] + 3.0

    # Centroid against centroid, and tip against tip: both exact.
    a = validate.score(pred, gt, position="peak")
    assert a["detection"]["rmse_px"] < 1e-9
    assert a["config"]["pred_position_used"] == "centroid"

    b = validate.score(pred, gt, position="tip")
    assert b["detection"]["rmse_px"] < 1e-9, "auto should have paired tip with tip"
    assert b["config"]["pred_position_used"] == "tip"

    # Deliberately mismatched: the full 3 px definitional offset is charged, and
    # the decomposition shows it is purely along-axis.
    c = validate.score(pred, gt, position="tip", pred_position="centroid")
    assert abs(c["detection"]["rmse_px"] - 3.0) < 1e-9
    assert abs(c["detection"]["along_axis_median_px"] + 3.0) < 1e-6
    assert abs(c["detection"]["across_axis_median_px"]) < 1e-9

    # Asking for a tip the prediction does not carry must fail loudly.
    try:
        validate.score(pred.drop(columns=["tip_y_px", "tip_x_px"]), gt,
                       position="tip", pred_position="tip")
    except ValueError as exc:
        assert "tip_y_px" in str(exc)
    else:
        raise AssertionError("scored a tip that was never reported")
    try:
        validate.score(pred, gt, pred_position="nonsense")
    except ValueError as exc:
        assert "pred_position" in str(exc)
    else:
        raise AssertionError("accepted an invalid pred_position")


def _tip_fixture(tip_offsets_x):
    """A 6-frame prediction and ground truth, with per-row tip offsets in x."""
    gt_pts = _points([(0, f, 20.0, 20.0 + 4.0 * f) for f in range(6)])
    for col, off in (("peak", 0.0), ("centroid", -5.0), ("tip", 3.0)):
        gt_pts[f"{col}_y_px"] = gt_pts["y_px"]
        gt_pts[f"{col}_x_px"] = gt_pts["x_px"] + off
    gt = _fake_gt(gt_pts, n_frames=6)
    pred = _points([(0, f, 20.0, 20.0 + 4.0 * f) for f in range(6)])
    pred["tip_y_px"] = pred["y_px"]
    pred["tip_x_px"] = pred["x_px"] + np.asarray(tip_offsets_x, dtype=float)
    return pred, gt


def test_a_tip_that_is_not_a_displacement_of_its_centroid_is_refused():
    """A tip column in the wrong units must not be scored as a plus end.

    This is the failure the bound exists for, and it does not announce itself:
    matching is Hungarian assignment gated at ``match_radius_px``, so a
    systematically displaced tip column raises nothing. It drives recall to zero
    or pairs the wrong comets, and returns a number either way.

    Both sides of the bound are pinned, and both sit inside the frame, so it is
    the displacement being measured and not the distance to an edge.
    """
    at_limit, _ = _tip_fixture([-64.0] * 6)
    _, gt = _tip_fixture([3.0] * 6)
    scored = validate.score(at_limit, gt, position="tip")
    assert scored["config"]["pred_position_used"] == "tip"

    past_limit, _ = _tip_fixture([-64.5] * 6)
    try:
        validate.score(past_limit, gt, position="tip")
    except ValueError as exc:
        message = str(exc)
        assert "6 of 6 predicted tips" in message, message
        assert "64.50 px" in message, message
        assert "different units or a different frame of reference" in message
    else:
        raise AssertionError("scored a tip 64.5 px from its own centroid")

    # One bad row among five good ones is still refused, and the message says
    # so — the counts and the median separate an outlier from a broken column.
    one_bad, _ = _tip_fixture([3.0, 3.0, 3.0, 3.0, 3.0, -400.0])
    try:
        validate.score(one_bad, gt, position="tip")
    except ValueError as exc:
        assert "1 of 6 predicted tips" in str(exc), str(exc)
        assert "median displacement 3.00 px" in str(exc), str(exc)
    else:
        raise AssertionError("scored a prediction with one impossible tip")

    # And the escape hatch the message names actually works on the same data.
    fallback = validate.score(one_bad, gt, position="tip",
                              pred_position="centroid")
    assert fallback["config"]["pred_position_used"] == "centroid"


def test_a_broken_tip_column_is_not_silently_downgraded_to_centroid():
    """``pred_position="auto"`` must raise rather than swap what is compared.

    Falling back would leave the ground truth at the plus end while the
    prediction moved to the centroid, absorbing the definitional offset of
    roughly one comet length into the score without saying so.
    """
    broken, gt = _tip_fixture([-400.0] * 6)
    for pred_position in ("auto", "tip"):
        try:
            validate.score(broken, gt, position="tip",
                           pred_position=pred_position)
        except ValueError as exc:
            assert "pred_position='centroid'" in str(exc), str(exc)
        else:
            raise AssertionError(
                f"pred_position={pred_position!r} scored a broken tip column"
            )


def test_tips_reported_as_nan_are_skipped_not_counted():
    """``mtrack.detect`` writes NaN where the profile had no usable peak.

    That is a reported absence, not a bad value, and it must not be charged
    against the displacement bound.
    """
    pred, gt = _tip_fixture([3.0] * 6)
    pred.loc[[1, 4], "tip_y_px"] = np.nan
    pred.loc[[1, 4], "tip_x_px"] = np.nan
    scored = validate.score(pred, gt, position="tip")
    assert scored["config"]["pred_position_used"] == "tip"

    # All-NaN is also not an error: there is nothing to bound.
    empty_tips, _ = _tip_fixture([3.0] * 6)
    empty_tips["tip_y_px"] = np.nan
    empty_tips["tip_x_px"] = np.nan
    validate.score(empty_tips, gt, position="tip")


def test_a_coherently_shifted_tip_and_centroid_is_caught_by_the_frame_bound():
    """The case the displacement bound structurally cannot see.

    Nothing here bounds a predicted *centroid* — a prediction table is scored as
    given — so a tip and its centroid shifted together into a different frame of
    reference sit at displacement zero. Only the frame bound catches it, which
    is why the two are kept separate.
    """
    shifted, gt = _tip_fixture([3.0] * 6)
    shifted["y_px"] = shifted["y_px"] + 400.0
    shifted["tip_y_px"] = shifted["tip_y_px"] + 400.0
    try:
        validate.score(shifted, gt, position="tip")
    except ValueError as exc:
        assert "outside the 64 x 64 px source image" in str(exc), str(exc)
    else:
        raise AssertionError("scored a prediction from a different frame of reference")

    # Displacement alone would have accepted it: the shift is common-mode.
    displacement = np.hypot(
        shifted["tip_y_px"] - shifted["y_px"],
        shifted["tip_x_px"] - shifted["x_px"],
    )
    assert float(displacement.max()) <= validate.MAX_TIP_DISPLACEMENT_PX

    # And a source with no recorded frame size cannot be bounded, so it is not.
    unsized = mtypes.GroundTruth(
        source=mtypes.SourceMeta(n_frames=6),
        calib=gt.calib, seed=0, points=gt.points,
        segments=mtypes.empty_frame(mtypes.SEGMENT_COLUMNS),
    )
    validate.score(shifted, unsized, position="tip")


def test_tip_bounds_match_the_connector():
    """The Python and TypeScript guards must agree by construction.

    Both bound ``hypot(tip - centroid)``, and a document rejected at one
    boundary and accepted at the other would be worse than either bound alone:
    the connector would refuse a document `mtrack.validate` had already scored,
    or the reverse. Reading the constant rather than restating it is what makes
    them one decision instead of two that currently coincide.
    """
    document_ts = (
        Path(__file__).resolve().parents[2] / "connector" / "src" / "document.ts"
    )
    assert document_ts.is_file(), (
        f"{document_ts} is missing; the Python and connector tip bounds are "
        "pinned to each other and cannot be checked separately"
    )
    source = document_ts.read_text(encoding="utf-8")
    for name, value in (
        ("MAX_TIP_DISPLACEMENT_PX", validate.MAX_TIP_DISPLACEMENT_PX),
        ("MAX_TIP_FRAME_OVERSHOOT_PX", validate.MAX_TIP_FRAME_OVERSHOOT_PX),
    ):
        declaration = f"const {name} = {value:g};"
        assert declaration in source, (
            f"connector/src/document.ts does not declare {declaration!r}; "
            f"mtrack.validate.{name} is {value:g} and the two guards have drifted"
        )


def _result_with_segments(gt, coordinate_source_used, *, tip_offset_px=3.0):
    """A prediction carrying tip columns and a growth-segment table.

    The segment speeds are the simulator's own, so the matched case scores well
    and any failure is about the convention check rather than about the numbers.
    """
    points = gt.points[list(mtypes.POINT_COLUMNS)].copy()
    points["tip_y_px"] = points["y_px"]
    points["tip_x_px"] = points["x_px"] + tip_offset_px
    rates = np.asarray(
        gt.params["truth_dynamics"]["growth_rates_um_min"], dtype=float
    )
    segments = pd.DataFrame({
        "track_id": np.arange(rates.size),
        "kind": ["growth"] * rates.size,
        "speed_um_min": rates,
    })
    result = mtypes.Result(
        points=points, segments=segments, calib=gt.calib, source=gt.source
    )
    if coordinate_source_used is not None:
        result.summary = {
            "dynamics": {"coordinate_source_used": coordinate_source_used}
        }
    return result


def test_growth_rates_and_localisation_must_be_measured_on_the_same_point():
    """A segment table's coordinate must match the one localisation is scored on.

    `_estimated_growth_rates` prefers the segment table and `_repoint_pred`
    independently chooses the localisation coordinate. Nothing made the two
    agree, so a score could report growth rates fitted on the tip under a
    `config.pred_position_used` of "centroid", and the reader could not tell.
    """
    _mv, gt = synth.simulate_preset("easy")

    # Matched: rates fitted on the tip, localisation scored on the tip.
    matched = _result_with_segments(gt, "tip")
    scored = validate.score(matched, gt, position="tip", pred_position="tip")
    assert scored["config"]["pred_position_used"] == "tip"
    assert scored["biology"]["growth_rate_source"] == "segments"
    assert scored["biology"]["growth_rate_coordinate"] == "tip"

    # Matched the other way: centroid rates, centroid localisation.
    centroid = _result_with_segments(gt, "centroid")
    centroid_scored = validate.score(centroid, gt, position="centroid")
    assert centroid_scored["config"]["pred_position_used"] == "centroid"
    assert centroid_scored["biology"]["growth_rate_coordinate"] == "centroid"

    # Mismatched: tip-measured rates scored against centroid ground truth. This
    # is the case that must not return a number.
    mismatched = _result_with_segments(gt, "tip")
    try:
        validate.score(mismatched, gt, position="centroid")
    except ValueError as exc:
        message = str(exc)
        assert "fitted on the tip" in message, message
        assert "scored on the centroid" in message, message
        # Both remedies, spelled out well enough to paste.
        assert "coordinate_source='centroid'" in message, message
        assert "position='tip'" in message, message
    else:
        raise AssertionError(
            "scored tip-measured growth rates against centroid localisation"
        )

    # And the reverse mismatch is refused too, not just the tip-shaped one.
    try:
        validate.score(
            _result_with_segments(gt, "centroid"), gt,
            position="tip", pred_position="tip",
        )
    except ValueError as exc:
        assert "fitted on the centroid" in str(exc), str(exc)
    else:
        raise AssertionError(
            "scored centroid-measured growth rates against tip localisation"
        )


def test_a_segment_table_without_provenance_is_reported_not_guessed():
    """`coordinate_source_used` is newer than the results that may be scored.

    A table that predates it carries no convention, and assuming "centroid"
    would be right most of the time and silently wrong exactly when it is not.
    It scores, and says it does not know.
    """
    _mv, gt = synth.simulate_preset("easy")
    unrecorded = _result_with_segments(gt, None)
    scored = validate.score(unrecorded, gt, position="centroid")
    assert scored["biology"]["growth_rate_source"] == "segments"
    assert scored["biology"]["growth_rate_coordinate"] == "unrecorded"

    # An explicit null is the same case as the field being absent.
    explicit_null = _result_with_segments(gt, None)
    explicit_null.summary = {"dynamics": {"coordinate_source_used": None}}
    assert (
        validate.score(explicit_null, gt, position="centroid")
        ["biology"]["growth_rate_coordinate"] == "unrecorded"
    )

    # pandas attrs are the in-memory fallback for a Result whose summary was
    # never populated. They do not survive JSON, which is why the summary is
    # read first, but they must still be honoured — and still be checked.
    from_attrs = _result_with_segments(gt, None)
    from_attrs.segments.attrs["mtrack_dynamics"] = {"coordinate_source_used": "tip"}
    assert (
        validate.score(from_attrs, gt, position="tip", pred_position="tip")
        ["biology"]["growth_rate_coordinate"] == "tip"
    )
    try:
        validate.score(from_attrs, gt, position="centroid")
    except ValueError as exc:
        assert "fitted on the tip" in str(exc), str(exc)
    else:
        raise AssertionError("attrs-recorded provenance was not checked")


def test_rates_derived_from_points_agree_with_localisation_by_construction():
    """The non-segment branches must not be caught by the segment check.

    `points.linear_fit` fits the coordinates the caller already repointed, so it
    cannot disagree. A path-length statistic in `track_stats` must not override
    that unbiased fit.
    """
    _mv, gt = synth.simulate_preset("easy")
    points = gt.points[list(mtypes.POINT_COLUMNS)].copy()
    points["tip_y_px"] = points["y_px"]
    points["tip_x_px"] = points["x_px"] + 3.0
    from_points = mtypes.Result(points=points, calib=gt.calib, source=gt.source)
    scored = validate.score(from_points, gt, position="tip", pred_position="tip")
    assert scored["biology"]["growth_rate_source"] == "points.linear_fit"
    assert scored["biology"]["growth_rate_coordinate"] == "tip"

    with_stats = mtypes.Result(
        points=points, calib=gt.calib, source=gt.source,
        track_stats=pd.DataFrame({
            "track_id": [0, 1],
            "mean_speed_um_min": [150.0, 170.0],
        }),
    )
    stats_scored = validate.score(with_stats, gt, position="tip", pred_position="tip")
    assert stats_scored["biology"]["growth_rate_source"] == "points.linear_fit"
    assert stats_scored["biology"]["growth_rate_coordinate"] == "tip"
    assert stats_scored["biology"]["growth_rate_est"]["mean"] < 150.0


def test_a_lengthening_comet_makes_the_two_conventions_disagree_on_the_rate():
    """Why the pairing check is worth refusing over, in µm/min.

    `docs/CONTRACT.md` states it: a *constant* centroid-to-tip offset cancels out
    of a slope, so the two conventions agree on a rate whenever comet length is
    stable. Every other fixture in this file has a fixed offset and therefore
    cannot tell them apart — which is exactly why this was easy to miss, and why
    a test that only checks the metadata would be checking nothing.

    A comet whose length changes is the case that does not cancel, and comet
    length changing is the biology. Hand-computable: the centroid advances
    2.0 px/frame and the tip 2.5 px/frame, which at 0.1 µm/px and 2.0 s/frame is
    6.0 against 7.5 µm/min — a 25% error, reported under whichever convention
    happened to be named.
    """
    frames = np.arange(8)
    points = _points([(0, int(f), 20.0, 10.0 + 2.0 * f) for f in frames])
    # The comet lengthens by 0.5 px per frame, so the tip outruns its centroid.
    points["tip_y_px"] = points["y_px"]
    points["tip_x_px"] = points["x_px"] + 1.0 + 0.5 * frames
    calib = mtypes.Calibration(
        pixel_size_um=0.1, frame_interval_s=2.0, source="metadata"
    )

    on_centroid = validate.growth_rates_from_points(points, calib, 3, method="linear_fit")
    tipped = points.copy()
    tipped["y_px"] = tipped["tip_y_px"]
    tipped["x_px"] = tipped["tip_x_px"]
    on_tip = validate.growth_rates_from_points(tipped, calib, 3, method="linear_fit")

    assert abs(float(on_centroid[0]) - 6.0) < 1e-9, on_centroid
    assert abs(float(on_tip[0]) - 7.5) < 1e-9, on_tip
    # A quarter of the reported rate, from nothing but the convention.
    assert abs(float(on_tip[0]) / float(on_centroid[0]) - 1.25) < 1e-9

    # And the offset stays far inside the tip-displacement bound throughout, so
    # this is an ordinary lengthening comet and not a malformed tip column.
    displacement = np.hypot(
        points["tip_y_px"] - points["y_px"], points["tip_x_px"] - points["x_px"]
    )
    assert float(displacement.max()) < validate.MAX_TIP_DISPLACEMENT_PX


def test_scoring_conventions_cover_every_dynamics_coordinate_source():
    """A convention added to `dynamics` must not silently bypass the pairing.

    The same reasoning as `test_tip_bounds_match_the_connector`: the two modules
    have to agree by construction, not by someone remembering. Here they are in
    one language, so the set is *derived* from `dynamics.COORDINATE_SOURCES`
    rather than restated — and this asserts every value it can resolve to has a
    scoring counterpart, so a third convention fails here instead of reaching
    `_assert_segment_rates_match_localisation` as an unpairable string.
    """
    from mtrack import dynamics  # noqa: PLC0415

    assert set(validate.PAIRABLE_COORDINATE_SOURCES) == (
        set(dynamics.COORDINATE_SOURCES) - {"auto"}
    )
    unpairable = set(validate.PAIRABLE_COORDINATE_SOURCES) - set(validate.PRED_POSITIONS)
    assert not unpairable, (
        f"mtrack.dynamics can resolve a segment table to {sorted(unpairable)}, which "
        "validate.PRED_POSITIONS cannot score against. Give it a scoring meaning "
        "before results measured on it can be scored."
    )
    # "auto" is a request and never an answer, so it must not be pairable.
    assert "auto" not in validate.PAIRABLE_COORDINATE_SOURCES

    # An unpairable value reaching the check fails loudly rather than being read
    # as a mismatch, which would name the wrong remedy.
    try:
        validate._assert_segment_rates_match_localisation("peak", "centroid")
    except ValueError as exc:
        assert "no pairing rule" in str(exc), str(exc)
    else:
        raise AssertionError("an unknown coordinate convention was accepted")


def test_steerable_tip_estimate_is_scored_against_the_true_plus_end():
    """Integration check on the real detector's plus-end output.

    Detection is a core product stage. Import, execution, or schema regressions
    must fail this test rather than being printed as a pseudo-skip.
    """
    from mtrack import detect

    _mv, gt = synth.simulate_preset("realistic_tirf", n_frames=20)
    mv, _g = synth.simulate_preset("realistic_tirf", n_frames=20)
    d = detect.detect_spots(mv, method="steerable", threshold_snr=8.0)
    assert {"tip_y_px", "tip_x_px"} <= set(d.columns)

    s = validate.score(d, gt, position="tip")
    assert s["config"]["pred_position_used"] == "tip"
    det = s["detection"]
    # Pairing tip with tip must beat charging the definitional offset.
    mismatched = validate.score(d, gt, position="tip", pred_position="centroid")
    assert det["rmse_px"] < mismatched["detection"]["rmse_px"], (
        "tip-vs-tip should localise better than tip-vs-centroid"
    )
    assert abs(det["across_axis_median_px"]) < 0.3, det["across_axis_median_px"]


def test_tip_survives_the_linker_and_scores_the_same_as_the_raw_detections():
    """Check that detector tip coordinates survive linking, gap-filled points carry NaN,
    and scoring the linked result agrees with scoring the raw detections.
    """
    from mtrack import detect, link

    mv, gt = synth.simulate_preset("realistic_tirf", n_frames=25)
    d = detect.detect_spots(mv, method="steerable", threshold_snr=8.0)
    pts = link.link(
        d,
        mv.calib,
        carry_columns=["tip_y_px", "tip_x_px", "comet_length_px"],
    )
    assert {"tip_y_px", "tip_x_px"} <= set(d.columns)

    assert {"tip_y_px", "tip_x_px"} <= set(pts.columns), (
        "link() dropped the tip columns; validate.score(..., position='tip') "
        "cannot reach the detector's plus-end estimate"
    )
    assert list(mtypes.POINT_COLUMNS) == list(pts.columns[: len(mtypes.POINT_COLUMNS)]), (
        "carried columns must be appended, not interleaved"
    )
    if "gap" in pts.columns and bool(pts["gap"].any()):
        assert pts.loc[pts["gap"], "tip_y_px"].isna().all(), (
            "a gap-filled point has no detection behind it, so a tip there "
            "would be fabricated"
        )

    res = mtypes.Result(points=pts, detections=d, calib=mv.calib, source=mv.meta)
    linked = validate.score(res, gt, position="tip")["detection"]
    raw = validate.score(d, gt, position="tip")["detection"]
    assert abs(linked["along_axis_median_px"] - raw["along_axis_median_px"]) < 0.15, (
        f"linking moved the tip: {linked['along_axis_median_px']:+.3f} vs "
        f"{raw['along_axis_median_px']:+.3f}"
    )
    assert abs(linked["rmse_px"] - raw["rmse_px"]) < 0.15


def test_comet_profile_widths_are_ordered_and_self_consistent():
    """The candidate comet widths must stand in the right relation to each other."""
    w = synth.comet_profile_widths(synth.preset_params("realistic_tirf"))
    # Rear half-max is the bulk of the FWHM; the front side is just the PSF.
    assert w["fwhm_px"] == w["hwhm_rear_px"] + w["hwhm_front_px"] or abs(
        w["fwhm_px"] - (w["hwhm_rear_px"] + w["hwhm_front_px"])
    ) < 1e-6
    assert w["hwhm_front_px"] < w["hwhm_rear_px"] < w["decay_constant_px"]
    # The PSF broadens the rear half-max beyond the bare-exponential ln2*lambda.
    assert w["ln2_lambda_px"] < w["hwhm_rear_px"]
    assert abs(w["ln2_lambda_px"] - math.log(2) * w["decay_constant_px"]) < 1e-9
    assert 0.0 < w["peak_offset_behind_tip_px"] < w["hwhm_rear_px"]
    # A sharper PSF pushes the rear half-max toward the bare-exponential limit.
    sharp = synth.comet_profile_widths(
        synth.preset_params("realistic_tirf"), psf_sigma_px=0.05
    )
    assert abs(sharp["hwhm_rear_px"] - sharp["ln2_lambda_px"]) < 0.1
    assert sharp["hwhm_rear_px"] < w["hwhm_rear_px"]


def test_reported_comet_length_does_not_track_the_sampling_window():
    """A comet length must measure the comet, not the window it was measured in.

    ``comet_length_px`` once varied 5.47 → 7.01 px as the ``elongation`` filter
    parameter went 3 → 8, because the background was read from inside the
    profile's own tail and the sample count was fixed while the window grew.
    ``elongation`` is a filter setting and says nothing about how long a real
    comet is, so any dependence on it is an artefact.

    Scored from this side because the simulator knows the true answer: the comet
    is identical in all three runs, so the measure must be too.
    """
    from mtrack import detect

    mv, gt = synth.simulate_preset("realistic_tirf", n_frames=25)
    medians = []
    for elong in (3.0, 5.0, 8.0):
        d = detect.detect_spots(
            mv, method="steerable", threshold_snr=8.0, elongation=elong
        )
        assert "comet_length_px" in d.columns
        v = d["comet_length_px"].to_numpy(dtype=float)
        v = v[np.isfinite(v)]
        assert v.size > 0, "steerable detector reported no finite comet lengths"
        medians.append(float(np.median(v)))
    spread = max(medians) - min(medians)
    assert spread < 1.0, (
        f"comet_length_px still tracks the sampling window: {medians} "
        f"(spread {spread:.2f} px across elongation 3/5/8)"
    )
    # And it should land on the rearward half-width of the rendered profile.
    w = synth.comet_profile_widths(
        comet_length_um=gt.params["comet_length_um"],
        pixel_size_um=gt.calib.pixel_size_um,
        psf_sigma_px=gt.params["psf_sigma_px_resolved"],
    )
    ratio = float(np.median(medians)) / w["hwhm_rear_px"]
    assert 0.85 < ratio < 1.15, (
        f"reported comet length is {ratio:.3f} x the rendered rearward "
        f"half-width ({w['hwhm_rear_px']:.2f} px)"
    )


def test_reference_width_must_include_the_detectors_own_smoothing():
    """A reported comet length is broadened by the detector's filter kernel.

    Referenced to the bare optical PSF, the measured/true ratio drifts with the
    detector's ``sigma_px`` — the number then describes the *setting*, not the
    comet, and cannot be quoted without an operating point attached.
    Referencing to ``sqrt(psf^2 + filter^2)`` removes almost all of that drift.
    """
    from mtrack import detect

    mv, gt = synth.simulate_preset("realistic_tirf", n_frames=25)
    optics, effective = [], []
    for f_sigma in (1.0, 1.3, 1.8):
        d = detect.detect_spots(
            mv, method="steerable", threshold_snr=8.0, sigma_px=f_sigma
        )
        assert "comet_length_px" in d.columns
        x = validate.score(d, gt, detector_smoothing_px=f_sigma)["detection"]
        optics.append(x["comet_length_ratio_vs_hwhm_rear_px"])
        effective.append(x["comet_length_ratio_vs_hwhm_rear_at_effective_sigma"])

    drift_optics = max(optics) - min(optics)
    drift_effective = max(effective) - min(effective)
    assert drift_effective < drift_optics, (
        f"including the filter kernel should flatten the ratio: optics drift "
        f"{drift_optics:.3f}, effective drift {drift_effective:.3f}"
    )
    assert drift_effective < 0.05, f"still filter-dependent: {effective}"
    # Without the filter sigma the effective reference must be absent rather
    # than silently guessed from the fitted spot width, which is a different
    # quantity and stays near 1.2 px whatever the filter is set to.
    d = detect.detect_spots(mv, method="steerable", threshold_snr=8.0)
    plain = validate.score(d, gt)["detection"]
    assert not any("effective" in k for k in plain)
    if "sigma_px" in d.columns:
        fitted = float(np.nanmedian(d["sigma_px"].to_numpy(dtype=float)))
        assert 0.5 < fitted < 3.0, fitted


def test_comet_length_identifies_which_definition_is_being_reported():
    """The scorer must name the width a detector is measuring, not just a ratio.

    Reporting "ratio 0.76 against the decay constant" is not actionable.
    Reporting "this matches the rearward half-width to 3 %" is.
    """
    _mv, gt = synth.simulate_preset("realistic_tirf", n_frames=10)
    w = synth.comet_profile_widths(
        comet_length_um=gt.params["comet_length_um"],
        pixel_size_um=gt.calib.pixel_size_um,
        psf_sigma_px=gt.params["psf_sigma_px_resolved"],
    )
    pred = gt.points[["frame", "y_px", "x_px", "track_id"]].copy()
    for name in ("decay_constant_px", "hwhm_rear_px", "fwhm_px"):
        pred["comet_length_px"] = w[name]
        d = validate.score(pred, gt)["detection"]
        assert d["comet_length_best_match"] == name, (
            f"reported {name} but the scorer named {d['comet_length_best_match']}"
        )
        assert abs(d["comet_length_best_match_ratio"] - 1.0) < 1e-6


def test_comet_length_is_reported_against_the_true_decay_length():
    """A reported comet length is compared as a ratio, not a difference.

    The simulator's `comet_length_um` is an exponential decay constant; a
    detector's `comet_length_px` measures visible extent. Different definitions,
    so only the ratio is meaningful — and it must be reported rather than
    asserted to be 1.
    """
    _mv, gt = synth.simulate_preset("realistic_tirf", n_frames=10)
    pred = gt.points[["frame", "y_px", "x_px"]].copy()
    pred["track_id"] = gt.points["track_id"].to_numpy()
    true_px = gt.params["comet_length_um"] / gt.calib.pixel_size_um

    # The headline ratio stays against the decay constant, for continuity.
    pred["comet_length_px"] = true_px
    d = validate.score(pred, gt)["detection"]
    assert abs(d["comet_length_ratio"] - 1.0) < 1e-9
    assert abs(d["comet_decay_constant_px_true"] - true_px) < 1e-9
    assert d["comet_length_px_iqr"] == 0.0

    # One reporting half of it scores 0.5 — proportional, not absolute.
    pred["comet_length_px"] = true_px / 2.0
    assert abs(validate.score(pred, gt)["detection"]["comet_length_ratio"] - 0.5) < 1e-9

    # Absent column: no keys, no crash.
    d3 = validate.score(pred.drop(columns=["comet_length_px"]), gt)["detection"]
    assert not any("comet_length" in k for k in d3)


def test_flat_aliases_match_the_nested_values():
    """The convenience aliases must never drift from their nested sources."""
    _mv, gt = synth.simulate_preset("easy", n_frames=15)
    s = validate.score(gt.points, gt)
    assert s["recall"] == s["detection"]["recall"]
    assert s["precision"] == s["detection"]["precision"]
    assert s["f1"] == s["detection"]["f1"]
    assert s["localisation_rmse_px"] == s["detection"]["rmse_px"]
    assert s["localisation_rmse_nm"] == s["detection"]["rmse_nm"]
    assert s["along_axis_median_px"] == s["detection"]["along_axis_median_px"]
    assert s["track_purity"] == s["tracking"]["track_purity"]
    assert s["target_effectiveness"] == s["tracking"]["target_effectiveness"]
    assert s["mota"] == s["tracking"]["mota"]
    assert s["idf1"] == s["tracking"]["idf1"]
    assert s["tracking_scope"] == s["tracking"]["tracking_scope"] == "whole_movie"
    # Detection-only input: the tracking aliases exist but are None, rather
    # than raising a KeyError on a caller that always reads them.
    s2 = validate.score(gt.points.drop(columns=["track_id"]), gt)
    assert s2["recall"] == 1.0
    assert s2["track_purity"] is None and s2["mota"] is None


def test_simulate_preset_accepts_keyword_overrides():
    """Preset defaults must be overridable per call, kwargs winning."""
    mv, gt = synth.simulate_preset(
        "realistic_tirf", n_frames=12, pixel_size_um=0.09,
        frame_interval_s=1.5, growth_rate_um_min=22.0, seed=99,
    )
    assert mv.frames.shape[0] == 12
    assert abs(mv.calib.pixel_size_um - 0.09) < 1e-12
    assert abs(mv.calib.frame_interval_s - 1.5) < 1e-12
    assert abs(gt.calib.pixel_size_um - 0.09) < 1e-12
    truth = gt.params["truth_dynamics"]["growth_rate_um_min"]["mean"]
    assert abs(truth - 22.0) / 22.0 < 0.15, truth
    # Untouched preset fields still come from the preset.
    assert gt.params["gamma_catastrophe"] is True
    assert synth.PRESETS["realistic_tirf"].n_frames == 120, "preset was mutated"


# --------------------------------------------------------------------------- #
# Per-frame breakdown
# --------------------------------------------------------------------------- #


def test_score_frames_is_per_frame():
    pts, gt = _two_tracks()
    partial = pts[pts["frame"] < 2]
    df = validate.score_frames(partial, gt)
    assert list(df["frame"]) == [0, 1, 2, 3]
    assert list(df["n_gt"]) == [2, 2, 2, 2]
    assert list(df["tp"]) == [2, 2, 0, 0]
    assert list(df["fn"]) == [0, 0, 2, 2]
    assert list(df["recall"]) == [1.0, 1.0, 0.0, 0.0]
    assert df["precision"].iloc[0] == 1.0
    assert pd.isna(df["precision"].iloc[2])  # nothing predicted in frame 2


def test_score_frames_drops_frames_holding_neither_truth_nor_prediction():
    """A 3-frame movie whose truth occupies only frame 0 must still return 3 rows.

    The matcher visits occupied frames only, because the CLEAR-MOT identity chain
    is defined over observations. Returning that list as the per-frame table made
    a recall curve shorter than the movie and shifted every later frame left,
    which is exactly the failure the ``bleaching`` preset uses this table to look
    for.
    """
    pts = _points([(0, 0, 10.0, 10.0)])
    gt = _fake_gt(pts, n_frames=3)
    df = validate.score_frames(pts, gt)
    assert list(df["frame"]) == [0, 1, 2]
    assert list(df["n_gt"]) == [1, 0, 0]
    assert list(df["tp"]) == [1, 0, 0]
    assert list(df["fp"]) == [0, 0, 0] and list(df["fn"]) == [0, 0, 0]
    # Nothing was there to get right or wrong, so neither rate is defined.
    assert df["recall"].iloc[0] == 1.0
    assert df["recall"].iloc[1:].isna().all()
    assert df["precision"].iloc[1:].isna().all()
    # The counts stay integers, so a consumer can sum them without a dtype cast.
    for col in ("n_gt", "n_pred", "tp", "fp", "fn"):
        assert df[col].dtype == np.int64, col


# --------------------------------------------------------------------------- #
# Biology-level accuracy
# --------------------------------------------------------------------------- #


def test_growth_rate_from_points_is_exact_on_a_straight_track():
    """A track moving 3 px/frame at 0.1 µm/px and 2 s/frame is 9 µm/min."""
    pts = _points([(0, f, 0.0, 3.0 * f) for f in range(5)])
    calib = mtypes.Calibration(
        pixel_size_um=0.1, frame_interval_s=2.0, source="metadata"
    )
    rates = validate.growth_rates_from_points(pts, calib)
    assert rates.shape == (1,)
    assert abs(rates[0] - 9.0) < 1e-12


def test_growth_rate_ignores_short_tracks():
    pts = _points([(0, 0, 0.0, 0.0), (0, 1, 0.0, 3.0)])
    calib = mtypes.Calibration(
        pixel_size_um=0.1, frame_interval_s=2.0, source="metadata"
    )
    assert validate.growth_rates_from_points(pts, calib, min_points=3).size == 0


def test_validation_biology_ignores_interpolated_gap_points():
    """Gap fills are linker hypotheses, not measured biological positions."""
    calib = mtypes.Calibration(
        pixel_size_um=0.1, frame_interval_s=2.0, source="metadata"
    )
    points = _points(
        [(0, 0, 0.0, 0.0), (0, 1, 0.0, 10.0)]
        + [(0, frame, 0.0, 10.0) for frame in range(2, 10)]
        + [(0, 10, 0.0, 10.0)]
    )
    points["gap"] = [False, False] + [True] * 8 + [False]
    points.loc[points["gap"], "det_id"] = -1
    measured = points[~points["gap"]].copy()

    for method in validate.GROWTH_RATE_METHODS:
        with_gaps = validate.growth_rates_from_points(
            points, calib, min_points=3, method=method
        )
        real_only = validate.growth_rates_from_points(
            measured, calib, min_points=3, method=method
        )
        assert np.array_equal(with_gaps, real_only), method

    assert validate.growth_rates_from_points(
        points, calib, min_points=4
    ).size == 0

    with_gaps_cat = validate._catastrophe_freq_from_tracks(
        points, calib, n_frames=12, min_points=3
    )
    real_only_cat = validate._catastrophe_freq_from_tracks(
        measured, calib, n_frames=12, min_points=3
    )
    assert with_gaps_cat.keys() == real_only_cat.keys()
    for key, value in with_gaps_cat.items():
        other = real_only_cat[key]
        if isinstance(value, float) and math.isnan(value):
            assert isinstance(other, float) and math.isnan(other), key
        else:
            assert value == other, key
    assert validate._catastrophe_freq_from_tracks(
        points, calib, n_frames=12, min_points=4
    )["n_tracks"] == 0


def test_validation_biology_rejects_non_boolean_gap_flags():
    points, gt = _two_tracks()
    points["gap"] = "false"
    for function, args in (
        (validate.growth_rates_from_points, (points, gt.calib)),
        (validate._catastrophe_freq_from_tracks, (points, gt.calib, 4)),
    ):
        try:
            function(*args)
        except ValueError as exc:
            assert "gap must be a boolean" in str(exc), str(exc)
        else:
            raise AssertionError(f"{function.__name__} accepted string gap flags")


def test_assumed_groundtruth_keeps_validation_in_pixel_units():
    pts, gt = _two_tracks()
    gt.calib = mtypes.Calibration()
    score = validate.score(pts, gt)
    assert score["detection"]["rmse_px"] == 0.0
    assert score["detection"]["rmse_nm"] is None
    assert score["config"]["match_radius_nm"] is None
    assert score["config"]["pixel_size_um"] is None
    assert score["config"]["frame_interval_s"] is None
    assert score["biology"]["status"] == "unavailable_no_calibration"
    assert score["localisation_rmse_nm"] is None
    try:
        validate.growth_rates_from_points(pts, gt.calib)
    except ValueError as exc:
        assert "requires calibrated pixel size" in str(exc)
    else:
        raise AssertionError("fallback units must not produce validation rates")


def test_biology_recovers_the_truth_from_perfect_tracks():
    """Scoring the ground truth against itself must return the true biology."""
    _mv, gt = synth.simulate_preset("easy")
    s = validate.score(gt.points, gt)
    b = s["biology"]
    assert b["growth_rate_source"] == "points.linear_fit"
    assert abs(b["growth_rate_mean_rel_err"]) < 0.03, b["growth_rate_mean_rel_err"]
    assert b["growth_rate_ks_stat"] < 0.35
    # The truth is events over all growth time of this movie's 24 episodes;
    # the scorer leaves out episodes that end before their third detection
    # and the first intervals of the rest. On so few episodes that difference
    # is of the order of 1/sqrt(endings) (27% here), so this checks the
    # plumbing, not consistency: test_rate_estimators_follow_their_definitions
    # checks recovery of a constant hazard, and
    # test_scorer_event_rate_is_the_left_truncated_hazard the arithmetic.
    n_term = b["n_terminations_est"]
    assert n_term >= 10
    assert abs(b["growth_termination_rel_err"]) < 2.0 / math.sqrt(n_term), (
        b["growth_termination_rel_err"]
    )


def test_scorer_event_rate_is_the_left_truncated_hazard():
    """Three tracks at 2 s frames in a 20-frame movie, kept with >= 5 points.

    Track A, frames 0..9, ends: at risk from its 5th detection (frame 4), so
    5 survived intervals plus the one it ended in, 6. Track B, frames 3..12,
    ends: 5 + 1 = 6. Track C, frames 10..19, is alive in the last frame:
    censored, 5 survived intervals. h = 2 / 17, rate = -ln(1 - 2/17) / 2 s.
    The old figure, 2 endings over 27 intervals of tracked time, is kept.
    """
    rows = []
    for tid, (a, b) in enumerate(((0, 9), (3, 12), (10, 19))):
        for f in range(a, b + 1):
            rows.append({"track_id": tid, "frame": f, "y_px": 10.0 + f, "x_px": 50.0})
    pts = pd.DataFrame(rows)
    cal = mtypes.Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    r = validate._catastrophe_freq_from_tracks(
        pts, cal, n_frames=20, min_points=3, qualifying_detections=5
    )
    assert r["n_terminations"] == 2
    assert r["intervals_at_risk"] == 17
    assert r["freq_per_min"] == pytest.approx(-math.log(1 - 2 / 17) / 2.0 * 60.0)
    assert r["freq_per_min_all_tracked_time"] == pytest.approx(2 / (27 * 2.0 / 60.0))
    # A 2-frame gap window moves the cutoff to frame 17: A and B still end
    # before it, and censored C's intervals stop there (frames 14..17, 3).
    w = validate._catastrophe_freq_from_tracks(
        pts, cal, n_frames=20, min_points=3, qualifying_detections=5,
        end_window_frames=2,
    )
    assert w["intervals_at_risk"] == 6 + 6 + 3
    assert w["freq_per_min"] == pytest.approx(-math.log(1 - 2 / 15) / 2.0 * 60.0)


def test_comet_disappearance_is_not_the_catastrophe_frequency():
    """The honesty test the whole project turns on.

    In a bounded field with rescues, comets vanish far more often than
    catastrophe occurs — growth also ends at the edge of the frame and at pause
    onset. A perfect tracker's comet-disappearance rate must therefore
    *overestimate* the catastrophe frequency substantially, and the scorer must
    report both so the difference is visible instead of hidden.
    """
    _mv, gt = synth.simulate_preset("easy")
    b = validate.score(gt.points, gt)["biology"]
    est = b["comet_disappearance_freq_per_min_est"]
    true_cat = b["catastrophe_freq_per_min_true"]
    true_term = b["growth_termination_freq_per_min_true"]
    assert true_term > true_cat, "preset does not exercise boundary termination"
    assert est > 1.5 * true_cat, (
        f"comet disappearance {est:.3f}/min vs true catastrophe "
        f"{true_cat:.3f}/min: expected a large overestimate"
    )
    assert b["catastrophe_freq_rel_err_if_reported_as_such"] > 0.5


def test_segments_are_used_when_present():
    """When the prediction carries a segment table, that is the growth-rate
    source rather than the path-length fallback."""
    pts, gt = _two_tracks()
    res = mtypes.Result(points=pts, calib=gt.calib, source=gt.source)
    res.segments = pd.DataFrame(
        [
            {"track_id": 0, "segment_index": 0, "kind": "growth", "start_frame": 0,
             "end_frame": 3, "duration_s": 6.0, "length_um": 1.0,
             "speed_um_min": 12.0, "r2": 0.99},
            {"track_id": 1, "segment_index": 0, "kind": "shrink", "start_frame": 0,
             "end_frame": 3, "duration_s": 6.0, "length_um": 2.0,
             "speed_um_min": 40.0, "r2": 0.99},
        ]
    )
    gt.params = {"truth_dynamics": {"growth_rates_um_min": [11.0, 13.0],
                                    "growth_time_min": 1.0,
                                    "growth_termination_freq_per_min": 2.0,
                                    "catastrophe_freq_per_min": 1.0}}
    b = validate.score(res, gt)["biology"]
    assert b["growth_rate_source"] == "segments"
    # Only the growth segment is used; the shrink segment must be ignored.
    assert b["growth_rate_est"]["n"] == 1
    assert abs(b["growth_rate_est"]["mean"] - 12.0) < 1e-12
    assert abs(b["growth_rate_true"]["mean"] - 12.0) < 1e-12
    assert abs(b["growth_rate_mean_rel_err"]) < 1e-12


def test_ks_statistic_detects_a_distorted_distribution():
    """Same mean, wrong shape: the KS statistic must catch what the mean misses."""
    truth = {"growth_rates_um_min": list(np.full(200, 15.0) + np.linspace(-1, 1, 200)),
             "growth_time_min": 10.0, "growth_termination_freq_per_min": 1.0,
             "catastrophe_freq_per_min": 1.0}
    pts = _points([(0, f, 0.0, 0.0) for f in range(3)])
    gt = _fake_gt(pts, n_frames=3, **truth)
    wide = mtypes.Result(points=pts, calib=gt.calib, source=gt.source)
    wide.segments = pd.DataFrame(
        [{"track_id": i, "segment_index": 0, "kind": "growth", "start_frame": 0,
          "end_frame": 2, "duration_s": 4.0, "length_um": 1.0,
          "speed_um_min": v, "r2": 1.0}
         for i, v in enumerate(np.linspace(5.0, 25.0, 200))]
    )
    b = validate.score(wide, gt)["biology"]
    assert abs(b["growth_rate_mean_rel_err"]) < 0.01, "means should agree"
    assert b["growth_rate_ks_stat"] > 0.3, "KS statistic missed a 10x wider spread"
    assert math.isnan(b["growth_rate_ks_pvalue"]), "the p-value has no valid null here"
    assert b["growth_rate_sd_rel_err"] > 5.0


def test_true_transition_counts_are_a_consistent_3x3():
    """The truth matrix must be self-consistent with the episode sequence.

    Diagonals are structurally zero (consecutive episodes never share a state),
    growth->shrink must dominate in a preset with few pauses, and the row sums
    must equal the number of episodes of that state minus its terminal one.
    """
    _mv, gt = synth.simulate_preset("realistic_tirf")
    t = gt.params["truth_dynamics"]
    tc = t["transition_counts"]
    states = ("growth", "pause", "shrink")
    assert set(tc) == set(states)
    for a in states:
        assert tc[a][a] == 0, f"{a}->{a} must be structurally impossible"
    assert tc["growth"]["shrink"] > tc["growth"]["pause"]
    assert tc["shrink"]["growth"] > 0
    # Every transition out of a state comes from an episode of that state.
    for a in states:
        assert sum(tc[a].values()) <= t["n_episodes"][a], a
    # Total transitions = total episodes - one terminal episode per microtubule.
    total_tr = sum(sum(r.values()) for r in tc.values())
    total_ep = sum(t["n_episodes"].values())
    n_mts = gt.points["mt_id"].nunique()
    assert total_tr == total_ep - n_mts, (total_tr, total_ep, n_mts)


def test_border_terminations_are_separated_from_catastrophe():
    """The three catastrophe-adjacent truths must be correctly ordered.

    all terminations >= terminations excluding border >= spontaneous catastrophe,
    and the ratio between the first and last is the number the contract's
    `calibration_ratio` field is meant to carry.
    """
    _mv, gt = synth.simulate_preset("realistic_tirf")
    t = gt.params["truth_dynamics"]
    all_term = t["growth_termination_freq_per_min"]
    excl = t["growth_termination_freq_excluding_border_per_min"]
    cat = t["catastrophe_freq_per_min"]
    assert all_term > excl >= cat > 0, (all_term, excl, cat)
    assert t["n_border_terminations"] > 0, "preset does not exercise border loss"
    assert abs(t["termination_over_catastrophe_ratio"] - all_term / cat) < 1e-6


def test_bracketed_catastrophe_frequency_is_scored_for_coverage_and_width():
    """A bracket is judged on whether it covers the truth and how wide it is.

    Constructed so the answers are arithmetic: true f_cat is read from the
    ground truth, and three brackets are scored — one that covers it, one that
    misses low, and one that covers it only by being absurdly wide.
    """
    _mv, gt = synth.simulate_preset("easy")
    true_cat = gt.params["truth_dynamics"]["catastrophe_freq_per_min"]
    base = gt.points[list(mtypes.POINT_COLUMNS)].copy()

    def _score(lower, upper):
        res = mtypes.Result(points=base.copy(), calib=gt.calib, source=gt.source)
        res.summary = {"catastrophe_freq_per_min": {"lower": lower, "upper": upper}}
        return validate.score(res, gt)["biology"]

    good = _score(true_cat * 0.7, true_cat * 1.4)
    assert good["bracket_covers_truth"] is True
    assert abs(good["bracket_width_ratio"] - 0.7) < 1e-9
    assert abs(good["bracket_lower_rel_err"] + 0.3) < 1e-9
    assert abs(good["bracket_upper_rel_err"] - 0.4) < 1e-9

    missed = _score(true_cat * 0.1, true_cat * 0.5)
    assert missed["bracket_covers_truth"] is False

    # Covering the truth by being enormous must not look like a good answer.
    lazy = _score(0.0, true_cat * 100.0)
    assert lazy["bracket_covers_truth"] is True
    assert lazy["bracket_width_ratio"] > 50.0

    # The contract permits lower > upper because the two operational estimates
    # count different populations. Such a pair is not an interval: do not emit a
    # false coverage result or a negative "width", but keep each signed error.
    inverted = _score(true_cat * 1.4, true_cat * 0.7)
    assert inverted["bracket_inverted"] is True
    assert inverted["bracket_covers_truth"] is None
    assert inverted["bracket_width_ratio"] is None
    assert abs(inverted["bracket_lower_rel_err"] - 0.4) < 1e-9
    assert abs(inverted["bracket_upper_rel_err"] + 0.3) < 1e-9

    # No bracket reported -> no bracket keys, and nothing breaks.
    plain = validate.score(base, gt)["biology"]
    assert not any(k.startswith("bracket_") for k in plain)


def test_transition_matrix_error_is_scored():
    _mv, gt = synth.simulate_preset("easy")
    tru = gt.params["truth_dynamics"]["transition_counts"]
    res = mtypes.Result(points=gt.points[list(mtypes.POINT_COLUMNS)].copy(),
                        calib=gt.calib, source=gt.source)
    # A perfect report scores zero error.
    res.summary = {"transition_counts": tru}
    b = validate.score(res, gt)["biology"]
    assert b["transition_abs_err"] == 0.0
    assert b["transition_rel_err"] == 0.0
    assert b["transition_growth_to_shrink_est"] == b["transition_growth_to_shrink_true"]
    # Moving 5 counts from growth->shrink to growth->pause costs 10 (5 missing
    # from one cell, 5 spurious in the other).
    import copy

    wrong = copy.deepcopy(tru)
    wrong["growth"]["shrink"] -= 5
    wrong["growth"]["pause"] += 5
    res.summary = {"transition_counts": wrong}
    b2 = validate.score(res, gt)["biology"]
    assert b2["transition_abs_err"] == 10.0


def test_calibration_ratio_separates_method_ceiling_from_tracker_error():
    """`catastrophe_calibration_ratio` must report both ratios, and the ideal one
    must exceed 1 — the method overstates catastrophe even with perfect tracking.
    """
    cr = validate.catastrophe_calibration_ratio(
        "easy", pipeline=validate.baseline_pipeline, seeds=(0, 1),
        sim_overrides={"n_frames": 30},
    )
    assert cr["n_seeds"] == 2 and len(cr["per_seed"]) == 2
    assert cr["ideal_ratio"] > 1.0, (
        "even perfect tracking must overstate catastrophe frequency, because "
        "growth also ends at pauses and at the field edge"
    )
    assert np.isfinite(cr["calibration_ratio"])
    assert "universal" in cr["warning"]
    assert cr["sim_overrides"] == {"n_frames": 30}


def test_biology_error_is_attributable_to_a_single_stage():
    """The harness must be able to say *which* stage got the biology wrong.

    Feeding perfect ground-truth points into the real ``mtrack.dynamics``
    segmenter isolates the segmenter from the tracker: if the growth rate comes
    back correct, then any error seen on real tracker output belongs to
    detection/linking and not to segmentation. Being able to make that split is
    the whole reason ``validate`` reports ``growth_rate_source`` and the
    ``growth_rate_by_*`` diagnostics.

    Dynamics is a core product stage. Import, execution, or empty-output
    regressions must fail this test.
    """
    from mtrack import dynamics

    _mv, gt = synth.simulate_preset("realistic_tirf")
    res = mtypes.Result(
        points=gt.points[list(mtypes.POINT_COLUMNS)].copy(),
        calib=gt.calib, source=gt.source,
    )
    res.segments = dynamics.segment_tracks(res.points, res.calib, comet_mode=True)
    assert res.segments is not None and not res.segments.empty

    b = validate.score(res, gt)["biology"]
    assert b["growth_rate_source"] == "segments", (
        "a non-empty growth segment table must take precedence over the "
        "coordinate-derived fallback"
    )
    assert abs(b["growth_rate_mean_rel_err"]) < 0.05, (
        "segmenting perfect ground truth should recover the true growth rate; "
        f"got {b['growth_rate_mean_rel_err']:+.1%}. Either dynamics regressed or "
        "the ground-truth convention changed."
    )
    # On noise-free, correctly-linked input the path-length estimator is
    # unbiased, so the inflation diagnostic reads ~1. That is what makes a
    # reading well above 1 on real output attributable to the tracker.
    assert 0.95 < b["path_length_inflation"] < 1.10, b["path_length_inflation"]


# --------------------------------------------------------------------------- #
# Baseline pipeline and sweep
# --------------------------------------------------------------------------- #


def test_baseline_pipeline_runs_and_is_reasonable():
    """The baseline must clear a low bar on the easiest preset, or it is not a
    useful floor to compare the real tracker against."""
    mv, gt = synth.simulate_preset("easy")
    res = validate.baseline_pipeline(mv)
    assert isinstance(res, mtypes.Result)
    assert not res.detections.empty and not res.points.empty
    assert set(mtypes.POINT_COLUMNS) <= set(res.points.columns)
    assert res.params["detect"]["method"] == "baseline_dog"
    s = validate.score(res, gt)
    assert s["detection"]["f1"] > 0.8, s["detection"]
    assert s["detection"]["rmse_px"] < 2.0, s["detection"]["rmse_px"]
    assert s["tracking"]["mota"] > 0.6, s["tracking"]["mota"]
    assert s["tracking"]["idf1"] > 0.6, s["tracking"]["idf1"]


def test_baseline_pipeline_is_deterministic():
    mv, _gt = synth.simulate_preset("easy", n_frames=15)
    a = validate.baseline_pipeline(mv)
    b = validate.baseline_pipeline(mv)
    pd.testing.assert_frame_equal(a.points, b.points)


def test_baseline_threshold_trades_precision_for_recall():
    """Raising the detection threshold must cost recall and buy precision.

    A harness that could not show this monotone trade-off would be unable to
    justify any threshold default at all, so it is asserted rather than assumed.
    Note the highest threshold detects nothing whatsoever, which makes precision
    genuinely undefined (0/0) rather than 1.0 — handled here, not glossed over.
    """
    mv, gt = synth.simulate_preset("low_snr", n_frames=25)
    rows = []
    for thr in (2.5, 4.0, 6.0, 10.0):
        s = validate.score(validate.baseline_pipeline(mv, threshold_sigma=thr), gt)
        rows.append((thr, s["detection"]["recall"], s["detection"]["precision"]))

    recalls = [r for _t, r, _p in rows]
    assert recalls == sorted(recalls, reverse=True), f"recall not monotone: {rows}"
    assert recalls[0] > 0.5 and recalls[-1] == 0.0

    defined = [(t, p) for t, _r, p in rows if not math.isnan(p)]
    precisions = [p for _t, p in defined]
    assert len(defined) >= 3
    assert precisions == sorted(precisions), f"precision not monotone: {rows}"
    assert precisions[0] < 0.2 and precisions[-1] > 0.9


def test_sweep_returns_a_tidy_table():
    df = validate.sweep(
        {"threshold_sigma": [3.0, 6.0], "max_link_px": [6.0]},
        preset="easy",
        pipeline=validate.baseline_pipeline,
        seeds=(0, 1),
        sim_overrides={"n_frames": 15},
    )
    assert len(df) == 4, df
    assert set(["preset", "seed", "threshold_sigma", "max_link_px"]) <= set(df.columns)
    for col in ("detection_f1", "detection_recall", "detection_rmse_px",
                "tracking_mota", "tracking_idf1",
                "biology_growth_rate_mean_rel_err"):
        assert col in df.columns, f"missing metric column {col}"
    assert df["error"].isna().all(), df["error"].tolist()
    assert df["seed"].nunique() == 2
    # No list-valued columns leaked into the tidy table.
    for col in df.columns:
        assert not df[col].apply(lambda v: isinstance(v, (list, tuple))).any(), col


def test_sweep_records_pipeline_failures_instead_of_dying():
    def broken(_movie, **_kw):
        raise RuntimeError("detector exploded")

    df = validate.sweep({"a": [1]}, preset="easy", pipeline=broken,
                        sim_overrides={"n_frames": 6})
    assert len(df) == 1
    assert "detector exploded" in df["error"].iloc[0]


def test_load_pipeline_falls_back_while_detect_and_link_are_absent():
    """Check that ``auto`` uses the tracking pipeline when available and warns before
    falling back to the baseline.
    """
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        fn, label = validate.load_pipeline("auto")
    assert label in ("mtrack", "baseline")
    assert callable(fn)
    if label == "baseline":
        assert fn is validate.baseline_pipeline
        assert any("baseline" in str(w.message) for w in caught), (
            "fell back silently; a fallback must be announced"
        )
    else:
        assert not caught


def test_load_pipeline_mtrack_raises_a_clear_error_if_unusable():
    try:
        validate.load_pipeline("mtrack")
    except RuntimeError as exc:
        assert "detect" in str(exc) or "link" in str(exc), str(exc)
    except Exception as exc:  # pragma: no cover - unexpected failure mode
        raise AssertionError(f"unexpected exception type: {type(exc).__name__}") from exc


def test_mtrack_adapter_passes_trusted_calibration_and_retains_link_params():
    from mtrack import detect as detect_mod, link as link_mod  # noqa: PLC0415

    original_detect = detect_mod.detect_spots
    original_link = link_mod.link
    seen = {}

    def fake_detect(_movie, **_kw):
        return pd.DataFrame(
            {"det_id": [0], "frame": [0], "y_px": [1.0], "x_px": [1.0]}
        )

    def fake_link(detections, **kwargs):
        seen.update(kwargs)
        points = detections.assign(track_id=0, gap=False)[
            list(mtypes.POINT_COLUMNS)
        ]
        return points, {"method": "lap_motion", "max_distance_px": 4.25}

    try:
        detect_mod.detect_spots = fake_detect
        link_mod.link = fake_link
        pipeline = validate._mtrack_pipeline_factory()
        calib = mtypes.Calibration(0.11, 1.7, source="metadata")
        movie = mtypes.Movie(
            np.zeros((1, 8, 8), dtype=np.float32),
            calib=calib,
            meta=mtypes.SourceMeta(n_frames=1, height_px=8, width_px=8),
        )
        result = pipeline(movie)
    finally:
        detect_mod.detect_spots = original_detect
        link_mod.link = original_link

    assert seen["calib"] is calib
    assert seen["return_params"] is True
    assert result.params["link"] == {
        "method": "lap_motion",
        "max_distance_px": 4.25,
    }


# --------------------------------------------------------------------------- #
# Serialisation helpers
# --------------------------------------------------------------------------- #


def test_json_safe_removes_non_finite_values():
    s = validate.json_safe(
        {"a": float("nan"), "b": float("inf"), "c": np.float64(1.5),
         "d": np.int64(3), "e": [float("nan"), 1.0], "f": np.array([1, 2]),
         "g": np.bool_(True)}
    )
    assert s["a"] is None and s["b"] is None
    assert s["c"] == 1.5 and isinstance(s["d"], int)
    assert s["e"] == [None, 1.0]
    assert s["f"] == [1, 2] and s["g"] is True
    json.dumps(s, allow_nan=False)  # must not raise


def test_score_output_is_json_serialisable():
    _mv, gt = synth.simulate_preset("easy", n_frames=12)
    s = validate.score(gt.points, gt)
    txt = json.dumps(validate.json_safe(s), allow_nan=False)
    assert len(txt) > 500
    assert "tracking" in json.loads(txt)


def test_flatten_prefixes_and_drops_samples():
    flat = validate.flatten({"a": {"b": 1, "c": {"d": 2}}, "e": [1, 2, 3], "f": 4})
    assert flat == {"a_b": 1, "a_c_d": 2, "f": 4}


def test_score_rejects_a_bad_prediction_type():
    _pts, gt = _two_tracks()
    try:
        validate.score("not a result", gt)
    except TypeError as exc:
        assert "Result" in str(exc)
    else:
        raise AssertionError("accepted a string as a prediction")


def test_score_rejects_missing_columns():
    _pts, gt = _two_tracks()
    try:
        validate.score(pd.DataFrame({"frame": [0], "y_px": [1.0]}), gt)
    except ValueError as exc:
        assert "x_px" in str(exc)
    else:
        raise AssertionError("accepted a prediction with no x_px column")


def test_score_rejects_controls_that_can_falsify_the_metrics():
    points, gt = _two_tracks()

    for value in (-1, 0, float("nan"), float("inf"), "3", True):
        try:
            validate.score(points, gt, match_radius_px=value)
        except ValueError as exc:
            assert "match_radius_px" in str(exc)
        else:
            raise AssertionError(f"accepted match_radius_px={value!r}")

    for value in (-1, 0, 1.5, float("nan"), "3", True):
        try:
            validate.score(points, gt, min_track_points=value)
        except ValueError as exc:
            assert "min_track_points" in str(exc)
        else:
            raise AssertionError(f"accepted min_track_points={value!r}")

    for value in (-1, float("nan"), float("inf"), "1", True):
        try:
            validate.score(points, gt, detector_smoothing_px=value)
        except ValueError as exc:
            assert "detector_smoothing_px" in str(exc)
        else:
            raise AssertionError(f"accepted detector_smoothing_px={value!r}")

    scored = validate.score(
        points,
        gt,
        match_radius_px=np.float64(3.0),
        min_track_points=np.int64(1),
        detector_smoothing_px=0,
    )
    assert scored["config"]["match_radius_px"] == 3.0
    assert scored["config"]["min_track_points"] == 1


def test_growth_rate_helper_rejects_controls_and_rows_it_would_coerce():
    points, gt = _two_tracks()
    for value in (0, 1.5, "3", True):
        try:
            validate.growth_rates_from_points(points, gt.calib, min_points=value)
        except ValueError as exc:
            assert "min_points" in str(exc), str(exc)
        else:
            raise AssertionError(f"accepted min_points={value!r}")

    malformed = points.copy()
    malformed["frame"] = malformed["frame"].astype(float)
    malformed.loc[malformed.index[0], "frame"] = 0.5
    try:
        validate.growth_rates_from_points(malformed, gt.calib)
    except ValueError as exc:
        assert "frame" in str(exc), str(exc)
    else:
        raise AssertionError("growth-rate helper accepted a fractional frame")


def test_score_frames_rejects_an_invalid_matching_gate():
    points, gt = _two_tracks()
    for value in (-1, 0, float("nan"), float("inf"), "3", True):
        try:
            validate.score_frames(points, gt, match_radius_px=value)
        except ValueError as exc:
            assert "match_radius_px" in str(exc)
        else:
            raise AssertionError(f"accepted match_radius_px={value!r}")


def test_scoring_rejects_values_numpy_would_silently_coerce():
    points, gt = _two_tracks()
    bad_values = (
        ("frame", 0.9),
        ("frame", "0"),
        ("y_px", "10.0"),
        ("x_px", float("inf")),
        ("x_px", float("nan")),
        ("y_px", True),
    )
    for field, value in bad_values:
        malformed = points.iloc[[0]].copy()
        malformed[field] = value
        for scorer in (validate.score, validate.score_frames):
            try:
                scorer(malformed, gt)
            except ValueError as exc:
                assert field in str(exc)
            else:
                raise AssertionError(
                    f"{scorer.__name__} accepted {field}={value!r}"
                )


def test_scoring_rejects_frames_outside_the_declared_movie():
    points, gt = _two_tracks()
    assert gt.source.n_frames == 4
    for bad_frame in (-1, 4):
        malformed = points.iloc[[0]].copy()
        malformed["frame"] = bad_frame
        for scorer in (validate.score, validate.score_frames):
            try:
                scorer(malformed, gt)
            except ValueError as exc:
                assert "frame" in str(exc), str(exc)
            else:
                raise AssertionError(
                    f"{scorer.__name__} accepted frame={bad_frame}"
                )


def test_scoring_rejects_duplicate_track_observations():
    points, gt = _two_tracks()
    duplicate = pd.concat([points, points.iloc[[0]]], ignore_index=True)
    for scorer in (validate.score, validate.score_frames):
        try:
            scorer(duplicate, gt)
        except ValueError as exc:
            assert "duplicate frame" in str(exc), str(exc)
        else:
            raise AssertionError(
                f"{scorer.__name__} accepted duplicate track observations"
            )


# --------------------------------------------------------------------------- #
# Runner for environments without pytest
# --------------------------------------------------------------------------- #


def _main() -> int:
    import time
    import traceback

    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failed = []
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            print(f"PASS  {name}  ({time.time() - t0:.2f}s)")
        except Exception:
            print(f"FAIL  {name}  ({time.time() - t0:.2f}s)")
            traceback.print_exc()
            failed.append(name)
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed")
    if failed:
        print("failed: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())


def test_calibration_ratio_is_measured_on_the_reported_upper():
    """Compare the reported ``upper`` estimate with truth. Run the same estimator on the
    ground-truth points for the ideal ratio.
    """
    from mtrack.types import Result

    def fixed_upper(movie):
        res = Result(calib=movie.calib)
        res.summary = {"catastrophe_freq_per_min": {"upper": 3.0}}
        return res

    out = validate.catastrophe_calibration_ratio(
        "easy", pipeline=fixed_upper, seeds=(0,), sim_overrides={"n_frames": 30}
    )
    row = out["per_seed"][0]
    assert out["calibration_ratio"] == pytest.approx(
        3.0 / row["true_catastrophe_freq_per_min"]
    )
    assert row["upper_source"] == "summary.catastrophe_freq_per_min.upper"
    assert out["estimator"] == "summary.catastrophe_freq_per_min.upper"
    assert out["ideal_ratio"] == pytest.approx(
        row["ideal_upper_per_min"] / row["true_catastrophe_freq_per_min"]
    )


def test_calibration_ratio_counts_only_the_seeds_in_its_means():
    """A seed with no estimate leaves the means and ``n_seeds`` together.

    Before, ``n_seeds`` was ``len(seeds)``, so a mean over one seed was
    reported as a mean over two.
    """
    from mtrack.types import Result

    calls = []

    def upper_on_second_call(movie):
        calls.append(1)
        res = Result(calib=movie.calib)
        if len(calls) == 2:
            res.summary = {"catastrophe_freq_per_min": {"upper": 3.0}}
        return res

    out = validate.catastrophe_calibration_ratio(
        "easy",
        pipeline=upper_on_second_call,
        seeds=(0, 1),
        sim_overrides={"n_frames": 20},
    )
    first, second = out["per_seed"]
    assert first["estimated_upper_per_min"] is None
    assert out["n_seeds"] == 1
    assert out["n_seeds_requested"] == 2
    assert out["calibration_ratio"] == pytest.approx(
        3.0 / second["true_catastrophe_freq_per_min"]
    )
    assert math.isnan(out["calibration_ratio_sd"])

def test_calibration_ratio_fallback_and_ideal_are_the_product_upper():
    """A pipeline without ``upper`` gets the product estimator on its points.

    ``baseline_pipeline`` runs no dynamics, so both the fallback estimate and
    the ideal come from ``_comet_upper_from_points``. Each must equal comet-mode
    ``segment_tracks`` plus ``compute_summary`` on the same points; the
    whole-track estimator ``score()`` uses gives a different number here.
    """
    from mtrack import dynamics

    out = validate.catastrophe_calibration_ratio(
        "easy",
        pipeline=validate.baseline_pipeline,
        seeds=(3,),
        sim_overrides={"n_frames": 30},
    )
    row = out["per_seed"][0]
    assert row["upper_source"] == "compute_summary(comet_mode=True) on result.points"

    movie, gt = synth.simulate_preset("easy", seed=3, n_frames=30)
    pred = validate.baseline_pipeline(movie)

    def product_upper(points, calib):
        seg = dynamics.segment_tracks(points, calib, comet_mode=True)
        summary = dynamics.compute_summary(
            points, None, seg, calib, comet_mode=True,
            n_frames=movie.n_frames, shape_yx=movie.shape_yx,
        )
        return summary["catastrophe_freq_per_min"]["upper"]

    estimated = product_upper(pred.points, movie.calib)
    ideal = product_upper(gt.points, gt.calib)
    assert row["estimated_upper_per_min"] == pytest.approx(estimated, rel=1e-12)
    assert row["ideal_upper_per_min"] == pytest.approx(ideal, rel=1e-12)
    whole_track = validate._catastrophe_freq_from_tracks(
        pred.points, movie.calib, movie.n_frames
    )["freq_per_min"]
    assert whole_track != pytest.approx(estimated, rel=1e-3)


def test_every_qc_speed_band_is_the_band_science_quotes():
    """Compare the code's QC bands with the QC-band table in SCIENCE §1.8."""
    import re

    from mtrack import qc

    science = (Path(__file__).resolve().parents[2] / "docs" / "SCIENCE.md").read_text(
        encoding="utf-8"
    )
    rows = {
        m.group(1): (
            (float(m.group(2)), float(m.group(3))),
            (float(m.group(4)), float(m.group(5))),
        )
        for m in re.finditer(
            r"^\| `([a-z_]+)` \| ([0-9.]+)–([0-9.]+) \| ([0-9.]+)–([0-9.]+) \|$",
            science,
            re.M,
        )
    }
    expected = {
        key: (tuple(band["growth"]), tuple(band["shrink"]))
        for key, band in qc.PLAUSIBLE_SPEED_UM_MIN.items()
    }
    assert rows == expected

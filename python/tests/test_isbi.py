"""Validation for the ISBI'2012 metrics.

Every expected value here is worked out by hand from the committee spec and
written into the test text, so a future reader can re-derive it without the PDF.
The two things most likely to be wrong are checked hardest: the construction of
the Munkres cost matrix, and the dummy-track convention.

These fixtures are also, separately, the input to a differential test against
the organizers' own evaluator — see :data:`mtrack.isbi.PARITY`. That harness
lives outside the repository because the evaluator jar is a third-party binary
with no licence, so it cannot be vendored or run in CI. It is what caught the
two counting rules this file originally asserted the wrong way round; the
comments below say which, so nobody re-derives the old reading from the prose
and "fixes" it back.
"""
import itertools

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import linear_sum_assignment

from mtrack import isbi

EPS = isbi.EPSILON_PX  # 5.0


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def track(tid, frames, xs, ys=None):
    """One track. `xs` may be a scalar to hold position constant."""
    frames = list(frames)
    xs = [xs] * len(frames) if np.isscalar(xs) else list(xs)
    ys = [0.0] * len(frames) if ys is None else (
        [ys] * len(frames) if np.isscalar(ys) else list(ys)
    )
    return pd.DataFrame({"track_id": tid, "frame": frames, "x_px": xs, "y_px": ys})


def points(*tracks):
    return pd.concat(tracks, ignore_index=True) if tracks else pd.DataFrame(
        columns=["track_id", "frame", "x_px", "y_px"]
    )


def brute_force_d(gt_pts, pred_pts, eps=EPS):
    """d(X, Y) from the *unreduced* |X| x (|Y| + |X|) matrix, per spec §III.

    Deliberately naive and independent of `_pairing_cost`'s column dropping,
    so it can check that optimisation.
    """
    gt = isbi._tracks(gt_pts, label="gt")
    cand = isbi._tracks(pred_pts, label="pred")
    n = len(gt)
    cost = np.empty((n, len(cand) + n))
    for i, a in enumerate(gt):
        for j, b in enumerate(cand):
            cost[i, j] = isbi._pair_distance(a, b, eps)
        cost[i, len(cand):] = eps * a["span"]
    r, c = linear_sum_assignment(cost)
    return float(cost[r, c].sum())


# --------------------------------------------------------------------------- #
# 1. the two ends of the scale
# --------------------------------------------------------------------------- #


def test_a_perfect_result_scores_one_everywhere():
    gt = points(track(1, range(5), 10.0), track(2, range(5), 40.0))
    s = isbi.score_isbi(gt.copy(), gt)
    assert s["alpha"] == 1.0 and s["beta"] == 1.0
    assert s["jsc"] == 1.0 and s["jsc_theta"] == 1.0
    assert (s["tp"], s["fn"], s["fp"]) == (10, 0, 0)
    assert (s["tp_theta"], s["fn_theta"], s["fp_theta"]) == (2, 0, 0)
    assert s["rmse_px"] == 0.0 and s["max_error_px"] == 0.0


def test_an_empty_result_scores_zero_and_reports_no_error_at_all():
    """0.0 px of localisation error would be a lie about a tracker that found
    nothing, so the error block is None rather than zero."""
    gt = points(track(1, range(5), 10.0))
    s = isbi.score_isbi(points(), gt)
    assert s["alpha"] == 0.0 and s["beta"] == 0.0 and s["jsc"] == 0.0
    assert (s["tp"], s["fn"], s["fp"]) == (0, 5, 0)
    assert (s["tp_theta"], s["fn_theta"], s["fp_theta"]) == (0, 1, 0)
    assert s["rmse_px"] is None and s["sd_error_px"] is None


def test_ground_truth_with_no_tracks_is_refused_not_scored_as_zero():
    with pytest.raises(ValueError, match="0/0"):
        isbi.score_isbi(points(track(1, range(3), 1.0)), points())


# --------------------------------------------------------------------------- #
# 2. hand-calculated miniatures
# --------------------------------------------------------------------------- #


def test_hand_calculated_mixed_case():
    """One 3-frame track; the candidate is 1 px off twice and 10 px off once.

        d(X,Y)  = 1 + 1 + min(10, 5) = 7
        d(X,0)  = 5 * 3              = 15
        alpha   = 1 - 7/15           = 0.5333...
        TP = 2 (the two within the gate)
        FN = |truth| - TP = 1;  FP = |candidate| - TP = 1
        JSC = 2/(2+1+1) = 1/2;  RMSE over [1, 1] = 1
    """
    gt = points(track(1, [0, 1, 2], [0.0, 0.0, 0.0]))
    pred = points(track(9, [0, 1, 2], [1.0, 1.0, 10.0]))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(7.0)
    assert s["config"]["d_x_empty"] == pytest.approx(15.0)
    assert s["alpha"] == pytest.approx(1 - 7 / 15)
    assert s["beta"] == pytest.approx(s["alpha"])  # nothing spurious
    assert (s["tp"], s["fn"], s["fp"]) == (2, 1, 1)
    assert s["jsc"] == pytest.approx(0.5)
    assert s["rmse_px"] == pytest.approx(1.0)
    assert s["min_error_px"] == pytest.approx(1.0)
    assert s["sd_error_px"] == pytest.approx(0.0)


def test_a_missing_position_costs_a_full_epsilon():
    """§I: the tracker must supply every position. Two exact, one absent:

        d = 0 + 0 + 5 = 5, d(X,0) = 15, alpha = 2/3, TP = 2, FN = 1
    """
    gt = points(track(1, [0, 1, 2], 0.0))
    pred = points(track(9, [0, 1], 0.0))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(5.0)
    assert s["alpha"] == pytest.approx(2 / 3)
    assert (s["tp"], s["fn"], s["fp"]) == (2, 1, 0)


def test_an_internal_gap_is_penalised_exactly_like_a_missing_end():
    """A gap-closed track that reports no position at t is charged for t."""
    gt = points(track(1, [0, 1, 2], 0.0))
    end_missing = isbi.score_isbi(points(track(9, [0, 1], 0.0)), gt)
    hole = isbi.score_isbi(points(track(9, [0, 2], 0.0)), gt)
    assert hole["config"]["d_x_y"] == end_missing["config"]["d_x_y"]
    assert hole["alpha"] == end_missing["alpha"]


def test_positions_beyond_the_truth_are_false_positives_not_false_negatives():
    """Where the two accounting rules pull apart. The candidate matches all
    three truth positions exactly and then runs on for two more frames:

        d = 0*3 + 5*2 = 10, alpha = 1 - 10/15 = 1/3
        TP = 3;  FN = 3 - 3 = 0;  FP = 5 - 3 = 2
        JSC = 3/(3+0+2) = 3/5

    Charging those two to FN instead would be the intuitive reading of §IV.4's
    "non-matching pairs", and it is what this returned before the evaluator was
    consulted. The totals happen to give the same JSC here; they do not in
    general, and the labels are wrong either way.
    """
    gt = points(track(1, [0, 1, 2], 0.0))
    pred = points(track(9, [0, 1, 2, 3, 4], 0.0))
    s = isbi.score_isbi(pred, gt)
    assert s["alpha"] == pytest.approx(1 / 3)
    assert (s["tp"], s["fn"], s["fp"]) == (3, 0, 2)
    assert s["jsc"] == pytest.approx(3 / 5)


def test_a_split_track_hand_calculated():
    """Truth spans 10 frames; the tracker emits two exact 5-frame halves.

        cost(GT, half) = 0*5 + 5*5 = 25 for either half; dummy = 5*10 = 50.
        One half is selected, the other is spurious.
        alpha = 1 - 25/50 = 0.5
        beta  = (50 - 25) / (50 + 5*5) = 25/75 = 1/3
        TP = 5;  FN = |union| - TP = 10 - 5 = 5;  FP = 5 positions
        JSC = 5/15 = 1/3;  JSC_theta = 1/(1+0+1) = 0.5
    """
    gt = points(track(1, range(10), 0.0))
    pred = points(track(8, range(0, 5), 0.0), track(9, range(5, 10), 0.0))
    s = isbi.score_isbi(pred, gt)
    assert s["alpha"] == pytest.approx(0.5)
    assert s["beta"] == pytest.approx(1 / 3)
    assert (s["tp"], s["fn"], s["fp"]) == (5, 5, 5)
    assert s["jsc"] == pytest.approx(1 / 3)
    assert (s["tp_theta"], s["fn_theta"], s["fp_theta"]) == (1, 0, 1)
    assert s["jsc_theta"] == pytest.approx(0.5)


def test_a_merged_track_ties_both_truths_and_so_is_taken_by_neither():
    """Two 5-frame truths in different places, one 10-frame candidate covering
    both. Against either truth it costs 0 over five exact matches plus 5 eps for
    the five frames it spends elsewhere — exactly the 25 that truth's dummy
    costs. Both pairings tie, both go to the dummy, and the candidate is
    spurious in full.
    """
    gt = points(track(1, range(5), 0.0), track(2, range(5, 10), 100.0))
    pred = points(track(9, range(10), [0.0] * 5 + [100.0] * 5))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(50.0)  # = d(X, empty)
    assert s["alpha"] == 0.0 and s["beta"] == 0.0
    assert (s["tp"], s["fn"], s["fp"]) == (0, 10, 10)
    assert (s["tp_theta"], s["fn_theta"], s["fp_theta"]) == (0, 2, 1)
    assert s["ties_demoted_to_dummy"] >= 0  # however scipy landed, we demoted


# --------------------------------------------------------------------------- #
# 3. the gate boundary
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dist,matches", [(4.999, True), (5.0, False), (5.001, False)])
def test_the_match_test_is_strictly_inside_epsilon(dist, matches):
    """§IV: a pair matches if the gated distance is `< epsilon`. At exactly
    epsilon it does not — and the distance contribution is epsilon either way,
    so alpha cannot tell 5.0 from 500.0 while TP can."""
    gt = points(track(1, [0], 0.0))
    s = isbi.score_isbi(points(track(9, [0], dist)), gt)
    assert (s["tp"] == 1) is matches
    assert s["config"]["d_x_y"] == pytest.approx(min(dist, EPS))


def test_beyond_the_gate_every_distance_looks_the_same_to_alpha():
    gt = points(track(1, [0, 1], 0.0))
    far = isbi.score_isbi(points(track(9, [0, 1], 50.0)), gt)
    further = isbi.score_isbi(points(track(9, [0, 1], 5000.0)), gt)
    assert far["alpha"] == further["alpha"] == 0.0
    assert far["tp"] == further["tp"] == 0


def test_epsilon_is_a_parameter_only_so_the_boundary_can_be_tested():
    gt = points(track(1, [0], 0.0))
    pred = points(track(9, [0], 7.0))
    assert isbi.score_isbi(pred, gt)["tp"] == 0
    assert isbi.score_isbi(pred, gt, epsilon_px=10.0)["tp"] == 1
    with pytest.raises(ValueError, match="positive"):
        isbi.score_isbi(pred, gt, epsilon_px=0.0)


# --------------------------------------------------------------------------- #
# 4. the cost-matrix reduction is exact, not a heuristic
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("seed", range(12))
def test_the_reduced_matrix_gives_the_same_optimum_as_the_full_one(seed):
    """`_pairing_cost` drops candidate columns that can never beat a dummy.
    Checked here against the unreduced |X| x (|Y| + |X|) matrix on random
    scenes with overlapping, abutting and far-away tracks."""
    rng = np.random.default_rng(seed)
    gt_tracks, pred_tracks = [], []
    for i in range(rng.integers(2, 6)):
        t0 = int(rng.integers(0, 8))
        n = int(rng.integers(2, 8))
        gt_tracks.append(track(i, range(t0, t0 + n), float(rng.uniform(0, 40))))
    for j in range(rng.integers(1, 8)):
        t0 = int(rng.integers(0, 12))
        n = int(rng.integers(1, 8))
        pred_tracks.append(track(100 + j, range(t0, t0 + n), float(rng.uniform(0, 40))))
    gt, pred = points(*gt_tracks), points(*pred_tracks)
    assert isbi.score_isbi(pred, gt)["config"]["d_x_y"] == pytest.approx(
        brute_force_d(gt, pred)
    )


@pytest.mark.parametrize("seed", range(40))
def test_the_optimum_matches_brute_force_enumeration_of_every_assignment(seed):
    """Stronger than the matrix check above: this does not use Munkres at
    all. Every injective assignment of truth tracks to candidates-or-dummy is
    enumerated and the cheapest taken, so it checks the solver as well as the
    matrix fed to it. Kept to tiny scenes because the enumeration is factorial.
    """
    rng = np.random.default_rng(1000 + seed)
    gt_tracks = [
        track(i, range(int(rng.integers(0, 4)), int(rng.integers(4, 7))),
              float(rng.integers(0, 12)))
        for i in range(int(rng.integers(1, 4)))
    ]
    pred_tracks = [
        track(100 + j, range(int(rng.integers(0, 4)), int(rng.integers(4, 7))),
              float(rng.integers(0, 12)))
        for j in range(int(rng.integers(1, 4)))
    ]
    gt_pts, pred_pts = points(*gt_tracks), points(*pred_tracks)

    gt_t = isbi._tracks(gt_pts, label="gt")
    cand_t = isbi._tracks(pred_pts, label="pred")
    best = None
    # None stands for "take a dummy"; there are always enough dummies.
    for combo in itertools.product([None, *range(len(cand_t))], repeat=len(gt_t)):
        used = [c for c in combo if c is not None]
        if len(set(used)) != len(used):
            continue  # a candidate may be selected at most once
        total = sum(
            EPS * a["span"] if c is None
            else isbi._pair_distance(a, cand_t[c], EPS)
            for a, c in zip(gt_t, combo)
        )
        best = total if best is None else min(best, total)

    assert isbi.score_isbi(pred_pts, gt_pts)["config"]["d_x_y"] == pytest.approx(best)


def test_a_greedy_solver_really_would_differ_on_the_trap():
    """Guards the trap fixture itself: if the scene ever stopped punishing
    greedy, the fixture would pass for the wrong reason."""
    gt = points(track(1, [0], 0.0), track(2, [0], 3.0))
    pred = points(track(8, [0], 1.0), track(9, [0], -2.0))
    gt_t, cand_t = isbi._tracks(gt, label="g"), isbi._tracks(pred, label="p")
    taken, greedy = set(), 0.0
    for a in gt_t:
        options = [(isbi._pair_distance(a, b, EPS), j)
                   for j, b in enumerate(cand_t) if j not in taken]
        options.append((EPS * a["span"], -1))  # -1 stands for a dummy
        cost, j = min(options)
        j = None if j < 0 else j
        greedy += cost
        if j is not None:
            taken.add(j)
    assert greedy == pytest.approx(6.0)
    assert isbi.score_isbi(pred, gt)["config"]["d_x_y"] == pytest.approx(4.0)


def test_a_candidate_that_never_overlaps_is_pure_false_positive():
    gt = points(track(1, range(5), 0.0))
    pred = points(track(9, range(20, 25), 0.0))  # disjoint in time
    s = isbi.score_isbi(pred, gt)
    assert s["alpha"] == 0.0
    assert (s["tp"], s["fp"]) == (0, 5)
    assert (s["tp_theta"], s["fp_theta"]) == (0, 1)
    assert s["beta"] == 0.0


def test_beta_falls_below_alpha_exactly_when_something_is_spurious():
    gt = points(track(1, range(5), 0.0))
    clean = isbi.score_isbi(points(track(9, range(5), 0.0)), gt)
    noisy = isbi.score_isbi(
        points(track(9, range(5), 0.0), track(10, range(5), 300.0)), gt
    )
    assert clean["beta"] == clean["alpha"] == 1.0
    assert noisy["alpha"] == 1.0 and noisy["beta"] < 1.0
    # beta = (25 - 0) / (25 + 5*5) = 0.5
    assert noisy["beta"] == pytest.approx(0.5)


# --------------------------------------------------------------------------- #
# 5. invariances
# --------------------------------------------------------------------------- #


def test_track_ids_and_row_order_do_not_change_the_score():
    gt = points(track(1, range(6), 0.0), track(2, range(6), 30.0))
    pred = points(track(7, range(6), 0.4), track(8, range(6), 30.4))
    base = isbi.score_isbi(pred, gt)

    relabelled = pred.replace({"track_id": {7: 999, 8: 3}})
    shuffled = relabelled.sample(frac=1.0, random_state=0).reset_index(drop=True)
    for variant in (relabelled, shuffled):
        s = isbi.score_isbi(variant, gt)
        assert s["alpha"] == pytest.approx(base["alpha"])
        assert (s["tp"], s["fn"], s["fp"]) == (base["tp"], base["fn"], base["fp"])
        assert s["rmse_px"] == pytest.approx(base["rmse_px"])


def test_scoring_is_deterministic_across_repeated_runs():
    rng = np.random.default_rng(7)
    gt = points(*[track(i, range(10), float(i * 9)) for i in range(6)])
    pred = points(*[
        track(50 + i, range(10), float(i * 9) + rng.normal(0, 2)) for i in range(6)
    ])
    first = isbi.score_isbi(pred, gt)
    for _ in range(3):
        assert isbi.score_isbi(pred, gt) == first


def test_an_exact_tie_resolves_toward_the_dummy():
    """Five exact hits (0 cost) followed by five invented positions (5 eps)
    costs 25 — exactly what the 5-position dummy costs. The optimal pairing is
    genuinely not unique, and the two branches disagree loudly:

        select the candidate -> TP = 5, FP =  5
        select the dummy     -> TP = 0, FP = 10

    The spec does not say. The evaluator takes the dummy, so this does too;
    the total cost is identical either way, so the solution stays optimal.
    """
    gt = points(track(1, range(5), 0.0))
    pred = points(track(9, range(10), 0.0))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(25.0)
    assert s["config"]["d_x_y"] == pytest.approx(brute_force_d(gt, pred))
    assert (s["tp_theta"], s["fp_theta"]) == (0, 1)
    assert (s["tp"], s["fn"], s["fp"]) == (0, 5, 10)


def test_the_tie_breaker_sends_an_equal_cost_pairing_back_to_the_dummy():
    """`_demote_ties` directly, since whether the solver needs its help is an
    implementation detail of scipy. Row 0 is on real column 0 at cost 4 while
    its dummy also costs 4; row 1's real column is strictly cheaper and must be
    left alone."""
    cost = np.array([[4.0, 9.0, 4.0, 4.0],
                     [3.0, 9.0, 7.0, 7.0]])  # cols 0-1 real, 2-3 dummy
    chosen = {0: 0, 1: 3}
    assert isbi._demote_ties(cost, chosen, n_real=2) == 1
    assert chosen[0] >= 2, "row 0 tied its dummy and should have been demoted"
    assert chosen[1] == 3, "row 1 was already on a dummy"


def test_a_strictly_cheaper_pairing_is_never_demoted():
    cost = np.array([[1.0, 9.0, 4.0, 4.0]])
    chosen = {0: 0}
    assert isbi._demote_ties(cost, chosen, n_real=2) == 0
    assert chosen == {0: 0}


def test_a_wholly_nonmatching_subset_track_is_spurious_not_a_true_positive():
    """The end-to-end form of the rule above. The candidate sits on the same
    three frames as the truth but 6 px away, so every position is outside the
    gate: cost = 5*3 = 15, exactly the dummy's 15. Promoting it would report
    TP_theta = 1 off zero matching positions."""
    gt = points(track(1, [0, 1, 2], 0.0))
    pred = points(track(9, [0, 1, 2], 6.0))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(15.0)
    assert s["alpha"] == 0.0
    assert (s["tp"], s["tp_theta"]) == (0, 0)
    assert (s["fp"], s["fp_theta"]) == (3, 1)


def test_a_greedy_row_wise_solver_would_get_this_wrong():
    """The global-assignment trap. One frame; truths at x=0 and x=3,
    candidates at x=1 and x=-2.

        costs   c(0)=1  c(-2)=2 | dummy 5
                c(0)=2  c(-2)=5 | dummy 5

    Greedy takes row 0's cheapest (1) and strands row 1 on 5, total 6. The
    optimum crosses: 2 + 2 = 4, so alpha = 1 - 4/10 = 0.6 and both match.
    """
    gt = points(track(1, [0], 0.0), track(2, [0], 3.0))
    pred = points(track(8, [0], 1.0), track(9, [0], -2.0))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(4.0)
    assert s["config"]["d_x_empty"] == pytest.approx(10.0)
    assert s["alpha"] == pytest.approx(0.6) and s["beta"] == pytest.approx(0.6)
    assert (s["tp"], s["fn"], s["fp"]) == (2, 0, 0)


def test_one_candidate_cannot_be_paired_with_two_truths():
    """Truths at x=0 and x=1 in the same frame, one candidate at x=0. If the
    candidate could be reused, d would be 0 + 1 = 1. It cannot, so the second
    truth takes a dummy and d = 0 + 5 = 5, alpha = 1 - 5/10 = 0.5."""
    gt = points(track(1, [0], 0.0), track(2, [0], 1.0))
    pred = points(track(9, [0], 0.0))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(5.0)
    assert s["alpha"] == pytest.approx(0.5)
    assert (s["tp_theta"], s["fn_theta"], s["fp_theta"]) == (1, 1, 0)


def test_a_long_overhang_loses_to_the_dummy_outright():
    """Truth exists only at t=2; the candidate is exactly right there but also
    runs at t=0 and t=1. cost = 0 + 5*2 = 10 against a dummy's 5, so the dummy
    wins outright — this is not a tie, and the candidate becomes spurious.
    An implementation that costs only the overlap would select it."""
    gt = points(track(1, [2], 0.0))
    pred = points(track(9, [0, 1, 2], 0.0))
    s = isbi.score_isbi(pred, gt)
    assert s["config"]["d_x_y"] == pytest.approx(5.0)
    assert s["alpha"] == 0.0 and s["beta"] == 0.0
    assert (s["tp"], s["fn"], s["fp"]) == (0, 1, 3)
    assert (s["tp_theta"], s["fn_theta"], s["fp_theta"]) == (0, 1, 1)


def test_duplicating_every_predicted_track_leaves_alpha_alone_and_ruins_beta():
    """The metamorphic control: a tracker that emits everything twice has found
    exactly as much and invented exactly as much again."""
    gt = points(track(1, range(6), 0.0), track(2, range(6), 40.0))
    pred = points(track(7, range(6), 0.0), track(8, range(6), 40.0))
    dup = points(pred, pred.assign(track_id=pred["track_id"] + 100))
    base, doubled = isbi.score_isbi(pred, gt), isbi.score_isbi(dup, gt)
    assert doubled["alpha"] == pytest.approx(base["alpha"]) == 1.0
    assert doubled["beta"] < base["beta"]
    assert doubled["jsc"] < base["jsc"]
    assert doubled["jsc_theta"] == pytest.approx(0.5)


def test_a_common_translation_or_frame_shift_changes_nothing():
    gt = points(track(1, range(6), 0.0), track(2, range(6), 40.0))
    pred = points(track(7, range(6), 1.0), track(8, range(6), 41.0))
    base = isbi.score_isbi(pred, gt)
    for shift in ({"x_px": 17.5}, {"y_px": -3.25}):
        col, by = next(iter(shift.items()))
        s = isbi.score_isbi(pred.assign(**{col: pred[col] + by}),
                            gt.assign(**{col: gt[col] + by}))
        assert s == base
    s = isbi.score_isbi(pred.assign(frame=pred["frame"] + 50),
                        gt.assign(frame=gt["frame"] + 50))
    assert s == base


def test_no_tie_is_reported_when_the_optimum_is_unique():
    gt = points(track(1, range(5), 0.0))
    s = isbi.score_isbi(points(track(9, range(5), 0.1)), gt)
    assert s["ties_demoted_to_dummy"] == 0


# --------------------------------------------------------------------------- #
# 6. malformed input is refused, never quietly scored
# --------------------------------------------------------------------------- #


def test_a_nan_position_is_refused_rather_than_gated_to_epsilon():
    """np.minimum(nan, eps) is nan, which would poison alpha silently — and a
    CTC-style truth with NaN coordinates is a real thing in this registry."""
    gt = points(track(1, [0, 1], 0.0))
    bad = points(track(9, [0, 1], [0.0, np.nan]))
    with pytest.raises(ValueError, match="NaN"):
        isbi.score_isbi(bad, gt)


def test_two_positions_in_one_frame_is_not_a_track():
    gt = points(track(1, [0, 1], 0.0))
    dup = pd.DataFrame({"track_id": [9, 9], "frame": [0, 0],
                        "x_px": [1.0, 2.0], "y_px": [0.0, 0.0]})
    with pytest.raises(ValueError, match="same frame"):
        isbi.score_isbi(dup, gt)


def test_missing_columns_name_what_is_missing():
    gt = points(track(1, [0], 0.0))
    with pytest.raises(ValueError, match="y_px"):
        isbi.score_isbi(pd.DataFrame({"track_id": [1], "frame": [0], "x_px": [0.0]}), gt)


def test_a_z_column_is_used_when_present():
    """The spec is 3D; the microtubule scenario is 2D. Both must work."""
    gt = pd.DataFrame({"track_id": [1, 1], "frame": [0, 1],
                       "x_px": [0.0, 0.0], "y_px": [0.0, 0.0], "z_px": [0.0, 0.0]})
    near = gt.copy()
    near["z_px"] = 1.0
    far = gt.copy()
    far["z_px"] = 9.0
    assert isbi.score_isbi(near, gt)["tp"] == 2
    assert isbi.score_isbi(far, gt)["tp"] == 0


# --------------------------------------------------------------------------- #
# 7. the result says what it is
# --------------------------------------------------------------------------- #


def test_every_result_carries_the_parity_statement():
    """Agreeing with the evaluator is not the same as being a leaderboard
    score, and the difference must travel with every number."""
    gt = points(track(1, [0], 0.0))
    s = isbi.score_isbi(gt.copy(), gt)
    assert s["schema"] == isbi.SCHEMA_ISBI
    assert "not a leaderboard score" in s["parity"]
    assert "different realization" in s["parity"]
    assert "RMSE" in s["parity"], "the unchecked measures must be named"


def test_all_fourteen_measures_are_present():
    gt = points(track(1, range(3), 0.0))
    s = isbi.score_isbi(points(track(9, range(3), 0.5)), gt)
    for key in ("alpha", "beta", "tp", "fn", "fp", "jsc",
                "tp_theta", "fn_theta", "fp_theta", "jsc_theta",
                "rmse_px", "min_error_px", "max_error_px", "sd_error_px"):
        assert s[key] is not None, key

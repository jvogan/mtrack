"""Tests for mtrack.link.

The headline assertions are numerical: a known constant velocity must come back
out in µm/min, and the motion-model tracker must beat the Brownian one on a
crossing case that is constructed so the Brownian cost provably prefers the wrong
answer.
"""

from __future__ import annotations

import math
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from _synthetic import (  # noqa: E402
    crossing_pair,
    detections_from_truth,
    gaussian_spot,
    moving_spots_movie,
)

from mtrack.detect import detect_spots  # noqa: E402
from mtrack.link import (  # noqa: E402
    _solve_lap,
    filter_tracks,
    link,
    speed_to_px_per_frame,
    suggest_max_distance_px,
    track_statistics,
)
from mtrack.types import POINT_COLUMNS, Calibration, Movie  # noqa: E402

CALIB = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")


def _truth_speed_um_min(vy: float, vx: float, calib: Calibration = CALIB) -> float:
    """The exact speed a spot moving (vy, vx) px/frame has, in µm/min."""
    return float(np.hypot(vy, vx)) * calib.pixel_size_um * 60.0 / calib.frame_interval_s


# --------------------------------------------------------------------------
# unit conversions
# --------------------------------------------------------------------------


def test_speed_to_px_per_frame_numeric():
    """The worked example from the docstring, to the digit."""
    calib = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")
    assert abs(speed_to_px_per_frame(20.0, calib) - 6.230529) < 1e-5

    # 1 µm/min, 60 s frames, 1 µm pixels -> exactly 1 px/frame.
    unit = Calibration(pixel_size_um=1.0, frame_interval_s=60.0, source="user")
    assert abs(speed_to_px_per_frame(1.0, unit) - 1.0) < 1e-12

    # Halving the pixel size doubles the pixel displacement.
    fine = Calibration(pixel_size_um=0.5, frame_interval_s=60.0, source="user")
    assert abs(speed_to_px_per_frame(1.0, fine) - 2.0) < 1e-12
    # Halving the frame interval halves it.
    fast = Calibration(pixel_size_um=1.0, frame_interval_s=30.0, source="user")
    assert abs(speed_to_px_per_frame(1.0, fast) - 0.5) < 1e-12


def test_speed_conversion_rejects_assumed_calibration():
    try:
        speed_to_px_per_frame(20.0, Calibration())
    except ValueError as exc:
        assert "calibration source is assumed" in str(exc)
    else:
        raise AssertionError("fallback calibration must not produce a physical gate")


def test_link_numeric_controls_reject_bool_and_string_coercion():
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user")
    det = pd.DataFrame(
        {
            "frame": [0, 1],
            "det_id": [0, 1],
            "y_px": [0.0, 1.0],
            "x_px": [0.0, 0.0],
        }
    )
    cases = (
        (lambda: speed_to_px_per_frame(True, calib), "speed_um_min"),
        (lambda: speed_to_px_per_frame("20", calib), "speed_um_min"),
        (lambda: suggest_max_distance_px(det, percentile="50"), "percentile"),
        (lambda: suggest_max_distance_px(det, safety=True), "safety"),
        (lambda: link(det, calib, max_distance_px="5"), "max_distance_px"),
        (lambda: link(det, calib, velocity_alpha=True), "velocity_alpha"),
        (lambda: link(det, calib, max_gap_frames="2"), "max_gap_frames"),
        (
            lambda: link(det, calib, gap_max_speed_um_min=False),
            "gap_max_speed_um_min",
        ),
    )
    for call, field in cases:
        try:
            call()
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(f"{field} accepted bool/string coercion")

    points = link(
        det,
        calib,
        max_distance_px=np.float64(5),
        velocity_alpha=np.float64(0.5),
        max_gap_frames=np.int64(0),
    )
    assert len(points) == 2


def test_suggest_gate_rejects_malformed_geometry_without_coercion():
    base = pd.DataFrame(
        {
            "frame": [0, 1],
            "y_px": [0.0, 1.0],
            "x_px": [0.0, 0.0],
        }
    )
    cases = (
        (base.assign(frame=[False, True]), "safe finite integer"),
        (base.assign(frame=["0", "1"]), "safe finite integer"),
        (base.assign(frame=[0.0, 1.5]), "safe finite integer"),
        (base.assign(frame=[0, -1]), "non-negative"),
        (base.assign(y_px=["0", "1"]), "finite number"),
        (base.assign(x_px=[False, True]), "finite number"),
        (base.assign(y_px=[0.0, np.nan]), "finite number"),
        (base.assign(x_px=[0.0, np.inf]), "finite number"),
        (base.drop(columns="x_px"), "missing required columns"),
    )
    for broken, message in cases:
        try:
            suggest_max_distance_px(broken)
        except ValueError as exc:
            assert message in str(exc), (message, str(exc))
        else:
            raise AssertionError(
                "suggest_max_distance_px accepted malformed geometry: "
                f"{broken.to_dict('list')}"
            )

    valid = pd.DataFrame(
        {
            "frame": np.array([0.0, 1.0], dtype=np.float64),
            "y_px": np.array([0, 1], dtype=np.int64),
            "x_px": np.array([0.0, 0.0], dtype=np.float32),
        }
    )
    low, low_diag = suggest_max_distance_px(valid, percentile=0)
    high, high_diag = suggest_max_distance_px(valid, percentile=100)
    assert low == high == 2.5
    assert low_diag["percentile"] == 0.0
    assert high_diag["percentile"] == 100.0


def test_calibration_round_trip_is_exact():
    """px/frame -> µm/min -> px/frame must be the identity."""
    calib = Calibration(pixel_size_um=0.065, frame_interval_s=0.5, source="user")
    for px_per_frame in (0.3, 1.0, 6.25, 20.0):
        um_min = calib.speed_px_per_frame_to_um_min(px_per_frame)
        assert abs(speed_to_px_per_frame(um_min, calib) - px_per_frame) < 1e-9


# --------------------------------------------------------------------------
# the LAP core
# --------------------------------------------------------------------------


def test_solve_lap_prefers_link_when_cheaper():
    """The 1x1 case: link iff c < d + b. Guards the lower-right dummy block."""
    # alt_cost 5 each -> birth+death = 10. A link costing 4 must win.
    assert _solve_lap(np.array([[4.0]]), 5.0)[0] == 0
    # A link costing 11 must lose.
    assert _solve_lap(np.array([[11.0]]), 5.0)[0] == -1


def test_solve_lap_is_globally_optimal_not_greedy():
    """A case where the greedy first choice is wrong.

    Row 0's cheapest column is 0 (cost 1), but taking it forces row 1 into an
    expensive link. The global optimum pairs 0->1 and 1->0.
    """
    cost = np.array([[1.0, 2.0], [1.1, 90.0]])
    got = _solve_lap(cost, 1000.0)
    assert list(got) == [1, 0], got
    greedy_total = cost[0, 0] + cost[1, 1]
    optimal_total = cost[0, 1] + cost[1, 0]
    assert optimal_total < greedy_total


def test_solve_lap_respects_gates_and_shapes():
    """Forbidden (inf) entries are never chosen, and empty inputs are handled."""
    cost = np.array([[np.inf, 3.0], [2.0, np.inf]])
    assert list(_solve_lap(cost, 100.0)) == [1, 0]
    # Everything gated out -> everything dies.
    assert list(_solve_lap(np.full((3, 2), np.inf), 10.0)) == [-1, -1, -1]
    assert list(_solve_lap(np.zeros((0, 4)), 1.0)) == []
    assert list(_solve_lap(np.zeros((3, 0)), 1.0)) == [-1, -1, -1]


# --------------------------------------------------------------------------
# constant velocity recovery
# --------------------------------------------------------------------------


def test_recovers_known_constant_velocity():
    """The headline number: a known velocity must come back in µm/min."""
    n_frames, n_spots = 20, 5
    vy, vx = 0.7, 1.4
    frames, truth = moving_spots_movie(n_frames=n_frames, velocity=(vy, vx), seed=1)
    movie = Movie(frames=frames, calib=CALIB)
    det = detect_spots(movie, sigma_px=1.5)
    assert len(det) == n_frames * n_spots, len(det)

    expected = _truth_speed_um_min(vy, vx)
    for method in ("lap_motion", "lap_brownian", "trackpy"):
        points = link(det, CALIB, max_distance_px=6.0, method=method)
        assert tuple(points.columns) == POINT_COLUMNS
        n_tracks = points["track_id"].nunique()
        assert n_tracks == n_spots, f"{method}: {n_tracks} tracks, expected {n_spots}"

        stats = track_statistics(points, CALIB)
        # Every track must span the whole movie.
        assert (stats["n_points"] + stats["n_gaps"] == n_frames).all(), stats[
            ["track_id", "n_points", "n_gaps"]
        ].to_dict("records")

        speeds = stats["mean_speed_um_min"].to_numpy()
        rel = abs(float(np.mean(speeds)) - expected) / expected
        assert rel < 0.05, (
            f"{method}: mean speed {np.mean(speeds):.3f} um/min vs truth "
            f"{expected:.3f} ({rel:.1%} off)"
        )
        # Straight, ballistic motion.
        assert stats["straightness"].min() > 0.95, stats["straightness"].min()
        assert abs(float(stats["msd_alpha"].mean()) - 2.0) < 0.2, stats["msd_alpha"].mean()

        # Direction: atan2(dy, dx) of the true velocity.
        expected_dir = np.arctan2(vy, vx)
        assert np.allclose(stats["direction_rad"].to_numpy(), expected_dir, atol=0.1)


def test_track_statistics_geometry_is_self_consistent():
    frames, truth = moving_spots_movie(n_frames=15, seed=2)
    det = detections_from_truth(truth)
    points = link(det, CALIB, max_distance_px=6.0)
    stats = track_statistics(points, CALIB)

    assert (stats["path_length_um"] >= stats["displacement_um"] - 1e-9).all()
    assert ((stats["straightness"] > 0) & (stats["straightness"] <= 1.0 + 1e-9)).all()
    # duration = (end - start) * frame_interval
    expected = (stats["end_frame"] - stats["start_frame"]) * CALIB.frame_interval_s
    assert np.allclose(stats["duration_s"], expected)
    # mean_speed = path_length / duration, in µm/min
    expected_speed = stats["path_length_um"] / stats["duration_s"] * 60.0
    assert np.allclose(stats["mean_speed_um_min"], expected_speed)
    # Noise-free straight motion is perfectly straight.
    assert stats["straightness"].min() > 0.999


# --------------------------------------------------------------------------
# the crossing case: motion model versus Brownian
# --------------------------------------------------------------------------


def _identity_purity(points: pd.DataFrame, separation_px: float) -> float:
    """Fraction of points in tracks that never jump between the two lanes.

    The two true particles travel on parallel lines ``separation_px`` apart, so a
    track that switches lanes has swapped identity.
    """
    clean = 0
    for _, group in points.groupby("track_id"):
        ys = group.sort_values("frame")["y_px"].to_numpy()
        if ys.size < 2 or np.abs(np.diff(ys)).max() < separation_px / 2:
            clean += len(group)
    return clean / len(points)


def test_motion_model_beats_brownian_on_crossing_tracks():
    """The whole point of ``lap_motion``.

    Two comets cross in opposite directions 4 px apart at 9 px/frame. At the
    crossing the swapped pairing costs 2*4^2 = 32 and the correct one
    2*9^2 = 162, so a Brownian cost *must* choose wrong and a constant-velocity
    prediction *must* choose right. Asserting both directions makes this a real
    comparison rather than a one-sided claim.
    """
    speed, separation = 9.0, 4.0
    _, truth = crossing_pair(n_frames=10, speed_px=speed, separation_px=separation)
    det = detections_from_truth({t: list(v) for t, v in truth.items()})

    results = {}
    for method in ("lap_brownian", "lap_motion", "trackpy"):
        points = link(det, CALIB, max_distance_px=12.0, max_gap_frames=0, method=method)
        stats = track_statistics(points, CALIB)
        results[method] = {
            "purity": _identity_purity(points, separation),
            "straightness": float(stats["straightness"].mean()),
            "n_tracks": int(points["track_id"].nunique()),
        }

    motion, brownian = results["lap_motion"], results["lap_brownian"]
    print(f"    crossing: {results}")

    # Both must find two tracks; the difference is whether the identities held.
    assert motion["n_tracks"] == 2, results
    assert brownian["n_tracks"] == 2, results

    # The motion model gets it exactly right.
    assert motion["purity"] == 1.0, results
    assert motion["straightness"] > 0.99, results
    # Brownian gets it exactly wrong -- it swaps at the crossing.
    assert brownian["purity"] < 0.5, results
    assert brownian["straightness"] < 0.5, results
    # And the improvement is large, not marginal.
    assert motion["straightness"] > brownian["straightness"] + 0.4, results

    # Recovered speed: only the motion model's is right.
    points = link(det, CALIB, max_distance_px=12.0, max_gap_frames=0, method="lap_motion")
    stats = track_statistics(points, CALIB)
    expected = speed * CALIB.pixel_size_um * 60.0 / CALIB.frame_interval_s
    assert abs(float(stats["mean_speed_um_min"].mean()) - expected) < 0.05 * expected, (
        stats["mean_speed_um_min"].tolist(), expected
    )


def test_motion_model_beats_brownian_end_to_end():
    """The same conclusion through the real detector, not just on coordinates."""
    speed, separation = 9.0, 4.0
    shape = (80, 90)
    n_frames = 10
    _, truth = crossing_pair(n_frames=n_frames, shape=shape, speed_px=speed,
                             separation_px=separation)
    rng = np.random.default_rng(11)
    frames = np.empty((n_frames, *shape), dtype=np.float32)
    for t in range(n_frames):
        image = np.full(shape, 100.0)
        for y, x in truth[t]:
            image += gaussian_spot(shape, y, x, 1.3, 1.3, 0.0, 500.0)
        frames[t] = image + rng.normal(0.0, 8.0, shape)
    movie = Movie(frames=frames, calib=CALIB)
    det = detect_spots(movie, sigma_px=1.3, min_separation_px=3.0)

    purity = {}
    for method in ("lap_brownian", "lap_motion"):
        points = link(det, CALIB, max_distance_px=12.0, max_gap_frames=0, method=method)
        purity[method] = _identity_purity(points, separation)
    print(f"    crossing (end-to-end) purity: {purity}")
    assert purity["lap_motion"] > purity["lap_brownian"] + 0.4, purity
    assert purity["lap_motion"] == 1.0, purity


def test_angle_penalty_can_be_disabled():
    """angle_penalty=0 must still work and still use prediction."""
    _, truth = crossing_pair(n_frames=10, speed_px=9.0, separation_px=4.0)
    det = detections_from_truth({t: list(v) for t, v in truth.items()})
    points = link(
        det, CALIB, max_distance_px=12.0, max_gap_frames=0,
        method="lap_motion", angle_penalty=0.0,
    )
    assert _identity_purity(points, 4.0) == 1.0


# --------------------------------------------------------------------------
# gap closing
# --------------------------------------------------------------------------


def test_gap_closing_bridges_missing_frames():
    """Blanking two frames of one spot must be repaired by gap closing."""
    n_frames = 20
    shape = (80, 80)
    blanked = (8, 9)
    rng = np.random.default_rng(4)
    frames = np.empty((n_frames, *shape), dtype=np.float32)
    for t in range(n_frames):
        image = np.full(shape, 100.0)
        if t not in blanked:
            image += gaussian_spot(shape, 20 + 1.5 * t, 20 + 1.0 * t, 1.5, 1.5, 0.0, 500.0)
        image += gaussian_spot(shape, 62.0, 62.0, 1.5, 1.5, 0.0, 500.0)
        frames[t] = image + rng.normal(0.0, 8.0, shape)
    movie = Movie(frames=frames, calib=CALIB)
    det = detect_spots(movie, sigma_px=1.5)

    # Without gap closing the moving spot is two separate tracks.
    no_gap = link(det, CALIB, max_distance_px=6.0, max_gap_frames=0)
    assert no_gap["track_id"].nunique() == 3, no_gap["track_id"].nunique()
    assert not no_gap["gap"].any()

    # With it, they rejoin, and the filled points are marked.
    closed, params = link(
        det, CALIB, max_distance_px=6.0, max_gap_frames=2, return_params=True
    )
    assert closed["track_id"].nunique() == 2, closed["track_id"].nunique()
    assert params["n_gaps_closed"] == 1, params
    gap_rows = closed[closed["gap"]]
    assert len(gap_rows) == 2, gap_rows
    assert set(gap_rows["frame"]) == set(blanked), gap_rows["frame"].tolist()
    assert (gap_rows["det_id"] == -1).all()

    # Interpolated positions must sit on the true trajectory.
    for _, row in gap_rows.iterrows():
        t = int(row["frame"])
        assert abs(row["y_px"] - (20 + 1.5 * t)) < 0.5, row.to_dict()
        assert abs(row["x_px"] - (20 + 1.0 * t)) < 0.5, row.to_dict()

    # Real detections are never marked as gaps.
    assert (closed.loc[~closed["gap"], "det_id"] >= 0).all()


def test_max_gap_frames_is_respected():
    """A 3-frame hole must not be bridged when only 2 are allowed."""
    truth = {}
    for t in range(16):
        if t in (6, 7, 8):
            truth[t] = [(60.0, 60.0)]
            continue
        truth[t] = [(10.0 + 1.0 * t, 10.0 + 1.0 * t), (60.0, 60.0)]
    det = detections_from_truth(truth)
    two = link(det, CALIB, max_distance_px=5.0, max_gap_frames=2, return_params=True)[1]
    three = link(det, CALIB, max_distance_px=5.0, max_gap_frames=3, return_params=True)[1]
    assert two["n_gaps_closed"] == 0, two
    assert three["n_gaps_closed"] == 1, three


# --------------------------------------------------------------------------
# gate selection
# --------------------------------------------------------------------------


def test_auto_max_distance_is_sane():
    """The auto gate must exceed the true step but stay near it."""
    vy, vx = 0.7, 1.4
    true_step = float(np.hypot(vy, vx))
    frames, truth = moving_spots_movie(n_frames=15, velocity=(vy, vx), seed=6)
    det = detections_from_truth(truth)
    gate, diag = suggest_max_distance_px(det)
    assert gate > true_step, (gate, true_step)
    assert gate < 10 * true_step, (gate, true_step)
    assert diag["n_samples"] > 0
    assert "median_within_frame_spacing_px" in diag

    # And it must actually link the movie correctly.
    points = link(det, CALIB)
    assert points["track_id"].nunique() == len(truth[0])


def test_auto_gate_uses_the_median_not_a_high_percentile():
    """Regression guard for the gate that doubled the reported growth rate.

    Detections without a true partner in the next frame contribute the distance
    to some unrelated particle, which is large and unbounded, so high
    percentiles of the nearest-neighbour distribution measure the contamination
    rather than the motion. Using the 95th percentile produced a 51 px gate on
    real synthetic data — 165 µm/min — and doubled the recovered growth rate.
    """
    vy, vx = 0.6, 1.2
    true_step = float(np.hypot(vy, vx))
    frames, truth = moving_spots_movie(n_frames=20, velocity=(vy, vx), seed=21)
    det = detections_from_truth(truth)

    # Add unpartnered detections: present in one frame only, far from everything.
    orphans = []
    next_id = int(det["det_id"].max()) + 1
    for frame in range(0, 20, 2):
        orphans.append({"frame": frame, "det_id": next_id, "y_px": 5.0 + frame,
                        "x_px": 120.0, "intensity": 50.0, "snr": 5.0,
                        "sigma_px": 1.5, "angle_rad": np.nan, "elongation": np.nan})
        next_id += 1
    det = pd.concat([det, pd.DataFrame(orphans)], ignore_index=True)

    gate, diag = suggest_max_distance_px(det, calib=CALIB)
    assert gate > true_step, (gate, true_step)
    assert gate < 6 * true_step, (
        f"gate {gate:.1f} px is more than 6x the true step {true_step:.2f} px; "
        "the estimator is being dragged by unpartnered detections"
    )
    # The tail of the displacement distribution is much larger than its median.
    assert diag["nn_displacement_p95_px"] > 3 * diag["nn_displacement_p50_px"]


def test_auto_gate_is_clamped_to_biology():
    """A statistic can be wrong; a physical bound cannot."""
    # Sparse, fast-moving, mutually distant points make the NN estimate large.
    rows = []
    det_id = 0
    for frame in range(6):
        for k in range(4):
            rows.append({"frame": frame, "det_id": det_id,
                         "y_px": 20.0 + 60 * k + 30.0 * frame, "x_px": 20.0 + 25.0 * frame})
            det_id += 1
    det = pd.DataFrame(rows)

    slow = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")
    gate, diag = suggest_max_distance_px(det, calib=slow, max_speed_um_min=60.0)
    limit = speed_to_px_per_frame(60.0, slow)
    assert gate <= limit + 1e-9, (gate, limit)
    assert diag["source"] == "clamped_to_biology", diag
    assert "clamp_reason" in diag and "um/min" in diag["clamp_reason"]
    assert diag["unclamped_px"] > gate

    # Without a calibration there is nothing to clamp against, so it must not.
    ungated, undiag = suggest_max_distance_px(det, calib=None)
    assert undiag["source"] == "nearest_neighbour_percentile"
    assert ungated > gate

    # Positive fallback numbers are not a calibration. They must behave like
    # no calibration, while recording why the physical clamp was skipped.
    assumed, assumed_diag = suggest_max_distance_px(det, calib=Calibration())
    assert abs(assumed - ungated) < 1e-12
    assert assumed_diag["physical_limit_px"] is None
    assert assumed_diag["max_speed_um_min"] is None
    assert assumed_diag["physical_calibration_available"] is False
    assert "assumed" in assumed_diag["physical_clamp_skipped_reason"]


def test_carry_columns_makes_per_detection_measurements_reachable():
    """A plus-end estimate is useless if linking drops it.

    ``tip_y_px``/``tip_x_px`` live on the detections table, but dynamics and
    scoring both read ``Result.points``. Without carry-through the best
    plus-end measurement in the package cannot be reached from the linked
    output at all.
    """
    truth = {t: [(10.0 + 1.0 * t, 10.0)] for t in range(10)}
    truth = {t: v + [(60.0, 60.0)] for t, v in truth.items()}
    del truth[4]  # force a gap on both tracks
    det = detections_from_truth(truth)
    det["tip_y_px"] = det["y_px"] + 1.5
    det["tip_x_px"] = det["x_px"]
    det["comet_length_px"] = 4.0

    plain = link(det, CALIB, max_distance_px=6.0, max_gap_frames=2)
    assert tuple(plain.columns) == POINT_COLUMNS, "default output must be unchanged"

    carried = link(
        det, CALIB, max_distance_px=6.0, max_gap_frames=2,
        carry_columns=["tip_y_px", "tip_x_px", "comet_length_px"],
    )
    # POINT_COLUMNS first, extras appended.
    assert tuple(carried.columns[: len(POINT_COLUMNS)]) == POINT_COLUMNS
    assert set(carried.columns) - set(POINT_COLUMNS) == {
        "tip_y_px", "tip_x_px", "comet_length_px"
    }
    real = carried[~carried["gap"]]
    assert np.allclose(real["tip_y_px"], real["y_px"] + 1.5)
    # Gap points have no detection behind them, so a value there would be
    # fabricated. Same rule the CSV writer applies to intensity/snr.
    gaps = carried[carried["gap"]]
    assert len(gaps) > 0, "this fixture must produce gap points"
    assert gaps[["tip_y_px", "tip_x_px", "comet_length_px"]].isna().all().all()

    try:
        link(det, CALIB, max_distance_px=6.0, carry_columns=["nope"])
    except ValueError as exc:
        assert "nope" in str(exc)
    else:
        raise AssertionError("an unknown carry column must raise")


def test_link_records_the_contract_key_for_qc():
    """qc.assess reads the gate out of params; the contract calls it
    linking_distance_px."""
    det = detections_from_truth(moving_spots_movie(n_frames=8, seed=22)[1])
    _, params = link(det, CALIB, max_distance_px=6.0, return_params=True)
    assert params["linking_distance_px"] == 6.0
    assert params["max_distance_px"] == 6.0          # legacy alias kept
    assert abs(params["linking_distance_um"] - 6.0 * CALIB.pixel_size_um) < 1e-9
    assert params["implied_max_speed_um_min"] > 0


def test_gap_closing_rejects_a_direction_reversal():
    """Two comets travelling opposite ways must not be stitched across a gap.

    Distance alone cannot separate this case: the wrong continuation is *closer*
    than the right one would be, which is exactly how a distance-only gate
    over-merges and inflates the growth rate.
    """
    rows = []
    det_id = 0

    def add(frame, y, x):
        nonlocal det_id
        rows.append({"frame": frame, "det_id": det_id, "y_px": y, "x_px": x})
        det_id += 1

    # A travels +x and stops at frame 3 at x=35. B appears at frame 5 at x=25 —
    # *behind* where A stopped — and continues in -x. The implied displacement
    # across the gap is -10 px, a full reversal of A's +5/frame heading, so the
    # direction gate must reject it while a distance-only gate happily accepts
    # (10 px is well inside the 12 px budget).
    for f in range(4):
        add(f, 50.0, 20.0 + 5.0 * f)          # A: 20, 25, 30, 35  (heading +x)
    for f in range(5, 10):
        add(f, 50.0, 25.0 - 5.0 * (f - 5))    # B: 25, 20, 15, 10, 5 (heading -x)
    det = pd.DataFrame(rows)

    joined = link(det, CALIB, max_distance_px=12.0, max_gap_frames=2,
                  gap_max_angle_rad=math.pi, return_params=True)[1]
    split = link(det, CALIB, max_distance_px=12.0, max_gap_frames=2,
                 gap_max_angle_rad=math.pi / 3, return_params=True)[1]
    assert joined["n_gaps_closed"] == 1, "without a direction gate these merge"
    assert split["n_gaps_closed"] == 0, "the direction gate must reject a reversal"


def test_gap_closing_rejects_an_impossible_implied_speed():
    """A long gap must not buy a proportionally longer jump without limit."""
    rows = []
    det_id = 0

    def add(frame, y, x):
        nonlocal det_id
        rows.append({"frame": frame, "det_id": det_id, "y_px": y, "x_px": x})
        det_id += 1

    for f in range(3):
        add(f, 50.0, 20.0 + 2.0 * f)
    # Resumes 3 frames later, 30 px away: same heading, but ~10 px/frame.
    for f in range(6, 10):
        add(f, 50.0, 56.0 + 2.0 * (f - 6))
    det = pd.DataFrame(rows)

    fast = link(det, CALIB, max_distance_px=15.0, max_gap_frames=3,
                gap_max_speed_um_min=200.0, return_params=True)[1]
    slow = link(det, CALIB, max_distance_px=15.0, max_gap_frames=3,
                gap_max_speed_um_min=20.0, return_params=True)[1]
    assert fast["n_gaps_closed"] == 1, "a generous speed limit should allow it"
    assert slow["n_gaps_closed"] == 0, "20 um/min cannot cover that distance"


def test_max_speed_um_min_sets_the_gate():
    frames, truth = moving_spots_movie(n_frames=10, seed=7)
    det = detections_from_truth(truth)
    _, params = link(det, CALIB, max_speed_um_min=20.0, return_params=True)
    assert params["gate_source"] == "max_speed_um_min"
    assert abs(params["max_distance_px"] - 6.230529) < 1e-4
    assert abs(params["max_distance_um"] - 6.230529 * CALIB.pixel_size_um) < 1e-6

    # A gate far too tight for the motion must fragment the tracks.
    _, tight = link(det, CALIB, max_speed_um_min=0.2, max_gap_frames=0, return_params=True)
    _, loose = link(det, CALIB, max_speed_um_min=20.0, max_gap_frames=0, return_params=True)
    assert tight["n_tracks"] > loose["n_tracks"], (tight["n_tracks"], loose["n_tracks"])


#: One pixel per frame at exactly 1 µm/min, so a declared speed limit and the
#: pixel gate it implies are the same easy number and every assertion below can
#: be read without arithmetic.
UNIT_GATE_CALIB = Calibration(
    pixel_size_um=1.0, frame_interval_s=60.0, source="user"
)


def _accelerating_detections(n: int) -> pd.DataFrame:
    """One spot on the x axis whose step grows by 1 px every frame.

    Steps are 1, 2, 3, ... px. Only the first is inside a 1 px gate, but each
    one is exactly what a constant-velocity predictor extrapolating the previous
    step would... not quite predict: the residual is 1 px every time. That is
    the whole trap. A gate applied to the residual sees 1 px forever while the
    object accelerates away without limit.
    """
    xs, x, v = [0.0], 0.0, 0.0
    for _ in range(n - 1):
        v += 1.0
        x += v
        xs.append(x)
    return pd.DataFrame(
        {
            "frame": range(n),
            "det_id": range(n),
            "y_px": [0.0] * n,
            "x_px": xs,
        }
    )


def _longest_step_px(points: pd.DataFrame) -> float:
    """The largest single-frame displacement anywhere in a linked table."""
    worst = 0.0
    for _, group in points.sort_values("frame").groupby("track_id"):
        if len(group) < 2:
            continue
        steps = np.hypot(np.diff(group["y_px"]), np.diff(group["x_px"]))
        worst = max(worst, float(steps.max()))
    return worst


def test_a_motion_prediction_cannot_licence_a_step_past_the_hard_gate():
    """``max_speed_um_min`` is a physical claim, not a hint to the cost function.

    The motion model's job is to choose among plausible assignments. The gate's
    job is to exclude the impossible. Scoring the prediction residual and then
    gating *that* number merges the two, and the gate stops meaning what its
    name says: an object that accelerates stays near its own extrapolation, so
    it passes a residual gate while covering any distance at all.

    Existing coverage missed this because the max-speed tests use constant
    velocity. A gate too tight for such a track rejects its very first step, so
    no predictor is ever built and the residual never diverges from the
    displacement — the two quantities this test separates.
    """
    det = _accelerating_detections(4)
    points, params = link(
        det,
        UNIT_GATE_CALIB,
        max_speed_um_min=1.0,
        method="lap_motion",
        velocity_alpha=1.0,
        max_gap_frames=0,
        return_params=True,
    )
    assert params["max_distance_px"] == 1.0, params

    # The physical statement: nothing moved further in one frame than the gate.
    assert _longest_step_px(points) <= 1.0 + 1e-9, points.to_dict("records")

    # And therefore no reported speed exceeds the declared biological limit.
    stats = track_statistics(points, UNIT_GATE_CALIB)
    speeds = stats["mean_speed_um_min"].to_numpy(dtype=float)
    assert np.nanmax(speeds) <= 1.0 + 1e-9, stats.to_dict("records")

    # The Brownian tracker has no predictor and so was never fooled. Agreeing
    # with it here is the cross-check that the gate, not the cost, decided.
    brownian = link(
        det,
        UNIT_GATE_CALIB,
        max_speed_um_min=1.0,
        method="lap_brownian",
        max_gap_frames=0,
    )
    assert (
        points.groupby("track_id").size().tolist()
        == brownian.groupby("track_id").size().tolist()
        == [2, 1, 1]
    ), points.groupby("track_id").size().tolist()


def test_the_declared_speed_limit_holds_under_repeated_acceleration():
    """The breach must not compound, which is what makes it unbounded.

    Every extra frame of acceleration adds another step the residual gate waves
    through, so the overshoot grows with track length rather than settling at
    some tolerable constant: 2.0x the declared limit at four points, 3.5x at
    seven, 5.0x at ten, and so on without limit.
    """
    for n_frames in (4, 7, 10):
        det = _accelerating_detections(n_frames)
        points = link(
            det,
            UNIT_GATE_CALIB,
            max_speed_um_min=1.0,
            method="lap_motion",
            velocity_alpha=1.0,
            max_gap_frames=0,
        )
        assert _longest_step_px(points) <= 1.0 + 1e-9, (
            n_frames,
            points.to_dict("records"),
        )
        speeds = track_statistics(points, UNIT_GATE_CALIB)[
            "mean_speed_um_min"
        ].to_numpy(dtype=float)
        assert np.nanmax(speeds) <= 1.0 + 1e-9, (n_frames, speeds)


def test_max_speed_needs_calibration():
    det = detections_from_truth(moving_spots_movie(n_frames=4)[1])
    for detections in (det, det.iloc[:0]):
        for calib, source in ((None, "missing"), (Calibration(), "assumed")):
            try:
                link(detections, calib, max_speed_um_min=20.0)
            except ValueError as exc:
                message = str(exc)
                assert f"calibration source is {source}" in message
                assert "use max_distance_px for a pixel-unit gate" in message
            else:
                raise AssertionError(
                    "max_speed_um_min without measured calibration should raise"
                )


def test_assumed_calibration_keeps_linking_in_pixel_units():
    det = detections_from_truth(moving_spots_movie(n_frames=8)[1])
    _, params = link(det, Calibration(), return_params=True)
    assert params["physical_calibration_available"] is False
    assert "assumed" in params["physical_gate_skipped_reason"]
    assert "max_distance_um" not in params
    assert "implied_max_speed_um_min" not in params
    assert "gap_max_speed_um_min" not in params
    assert "gap_max_speed_px_per_frame" not in params
    assert "assumed" in params["gap_speed_gate_skipped_reason"]


# --------------------------------------------------------------------------
# filtering
# --------------------------------------------------------------------------


def test_filter_tracks_by_length_and_displacement():
    truth = {}
    for t in range(12):
        pts = [(10.0 + t, 10.0)]           # 12 frames, moving
        if t < 3:
            pts.append((50.0 + t, 50.0))   # 3 frames only
        pts.append((70.0, 70.0))           # 12 frames, stationary
        truth[t] = pts
    det = detections_from_truth(truth)
    points = link(det, CALIB, max_distance_px=4.0, max_gap_frames=0)
    assert points["track_id"].nunique() == 3

    kept = filter_tracks(points, min_length_frames=5)
    assert kept["track_id"].nunique() == 2, kept.groupby("track_id").size().to_dict()
    # Renumbered densely.
    assert sorted(kept["track_id"].unique()) == [0, 1]

    moving = filter_tracks(points, min_length_frames=5, min_displacement_px=3.0)
    assert moving["track_id"].nunique() == 1, moving.groupby("track_id").size().to_dict()

    unnumbered = filter_tracks(points, min_length_frames=5, renumber=False)
    assert len(unnumbered["track_id"].unique()) == 2

    assert filter_tracks(points, min_length_frames=1000).empty


def test_filter_track_controls_reject_coercion_and_nonfinite_values():
    points = pd.DataFrame(
        {
            "track_id": [7, 7],
            "frame": [0, 1],
            "y_px": [0.0, 1.0],
            "x_px": [0.0, 0.0],
            "det_id": [0, 1],
            "gap": [False, False],
        }
    )
    for kwargs, field in (
        ({"min_length_frames": 0}, "min_length_frames"),
        ({"min_length_frames": 1.5}, "min_length_frames"),
        ({"min_length_frames": True}, "min_length_frames"),
        ({"min_length_frames": "1"}, "min_length_frames"),
        ({"min_displacement_px": -1.0}, "min_displacement_px"),
        ({"min_displacement_px": float("nan")}, "min_displacement_px"),
        ({"min_displacement_px": float("inf")}, "min_displacement_px"),
        ({"min_displacement_px": "0"}, "min_displacement_px"),
        ({"renumber": "false"}, "renumber"),
    ):
        try:
            filter_tracks(points, **kwargs)
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(f"filter_tracks accepted invalid {field}: {kwargs}")

    kept = filter_tracks(
        points,
        min_length_frames=np.int64(1),
        min_displacement_px=np.float64(0.0),
        renumber=np.bool_(False),
    )
    assert kept["track_id"].tolist() == [7, 7]


def test_filter_tracks_displacement_is_independent_of_input_row_order():
    points = pd.DataFrame(
        {
            "track_id": [0, 0, 0],
            "frame": [0, 1, 2],
            "y_px": [0.0, 0.0, 0.0],
            "x_px": [0.0, 10.0, 1.0],
            "det_id": [0, 1, 2],
            "gap": [False, False, False],
        }
    )
    shuffled = points.iloc[[1, 0, 2]].reset_index(drop=True)

    expected = filter_tracks(
        points, min_length_frames=1, min_displacement_px=2.0
    )
    actual = filter_tracks(
        shuffled, min_length_frames=1, min_displacement_px=2.0
    )

    assert expected.empty
    assert actual.empty


def test_gap_fills_do_not_satisfy_the_real_observation_minimum():
    """Interpolation extends a path but contributes no detection evidence."""
    points = pd.DataFrame(
        {
            "track_id": [0] * 5,
            "frame": [0, 1, 2, 3, 4],
            "y_px": [10.0] * 5,
            "x_px": [0.0, 1.0, 2.0, 3.0, 4.0],
            "det_id": [0, -1, 1, -1, 2],
            "gap": [False, True, False, True, False],
        }
    )
    assert filter_tracks(points, min_length_frames=5).empty
    kept = filter_tracks(points, min_length_frames=3)
    assert len(kept) == 5, "surviving tracks retain visible gap coordinates"
    stats = track_statistics(kept, CALIB).iloc[0]
    assert stats["n_points"] == 3
    assert stats["n_gaps"] == 2


def _points_with_gap_fill(
    real: list[tuple[int, float, float]], fills: list[tuple[int, float, float]]
) -> pd.DataFrame:
    """One track's point table from explicit real and interpolated rows."""
    rows = [(f, y, x, i, False) for i, (f, y, x) in enumerate(real)]
    rows += [(f, y, x, -1, True) for (f, y, x) in fills]
    out = pd.DataFrame(rows, columns=["frame", "y_px", "x_px", "det_id", "gap"])
    out.insert(0, "track_id", 0)
    return out.sort_values("frame", ignore_index=True)


def test_speed_sd_is_measured_between_real_detections_only():
    """A variability statistic must not be made confident by invented data.

    Gap filling writes one constant velocity into every missing frame. Counting
    those rows as independent observations repeats a single fabricated number
    once per missing frame, which drags the spread towards zero — the estimate
    looks *more* certain exactly where the evidence is thinnest.

    Detections at frames 0, 1 and 9 give two observed intervals, at 1.000 and
    1.125 µm/min. Their sample standard deviation is 0.75/6/sqrt(2). Counting
    the seven interpolated rows instead yields nine steps, eight of them copies
    of the same 1.125, and reports 0.0417 — well under half the real scatter.
    """
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=6.0, source="user")
    det = pd.DataFrame(
        {
            "frame": [0, 1, 9],
            "det_id": [0, 1, 2],
            "y_px": [0.0, 0.0, 0.0],
            "x_px": [0.0, 1.0, 10.0],
        }
    )
    points = link(det, calib, max_distance_px=5.0, max_gap_frames=7)
    assert int(points["gap"].sum()) == 7, points.to_dict("records")

    stats = track_statistics(points, calib).iloc[0]
    assert stats["n_points"] == 3 and stats["n_gaps"] == 7, stats.to_dict()

    expected = float(np.std([1.0, 1.125], ddof=1))
    assert abs(float(stats["speed_sd_um_min"]) - expected) < 1e-12, stats["speed_sd_um_min"]
    # Named explicitly so the shrunken value can never come back unnoticed.
    assert abs(float(stats["speed_sd_um_min"]) - 0.0416667) > 1e-3, (
        "speed_sd counted interpolated rows as observations"
    )

    # mean_speed_um_min is path over elapsed time and the fill is collinear, so
    # it is unaffected. Asserted here so a future "fix" does not disturb it.
    assert abs(float(stats["mean_speed_um_min"]) - 10.0 / 9.0) < 1e-12, stats["mean_speed_um_min"]


def test_msd_alpha_is_computed_from_real_detections_only():
    """Interpolated points are exactly ballistic, so they cannot be evidence.

    A linear fill is perfectly straight and perfectly evenly spaced, which is
    the literal definition of ``alpha == 2``. Feeding it to the MSD fit
    manufactures the very conclusion the exponent exists to test — that the
    particle moves directionally rather than diffusing.
    """
    # Four real detections padded to twelve rows. The contract makes msd_alpha
    # null below five points, and `n_points` is the count that excludes fills.
    real = [(0, 0.0, 0.0), (1, 0.0, 2.0), (10, 0.0, 20.0), (11, 0.0, 22.0)]
    fills = [(f, 0.0, 2.0 + 2.0 * (f - 1)) for f in range(2, 10)]
    stats = track_statistics(_points_with_gap_fill(real, fills), CALIB).iloc[0]
    assert stats["n_points"] == 4 and stats["n_gaps"] == 8, stats.to_dict()
    assert math.isnan(float(stats["msd_alpha"])), (
        "four detections cannot support an MSD exponent, whatever the row count"
    )

    # With enough real detections the exponent is reportable, and moving the
    # interpolated coordinates must not move it. Bending the fill off the
    # straight line is not something gap closing does; it is the cheapest way to
    # prove the fit never read those rows.
    rng = np.random.default_rng(3)
    observed = [
        (f, float(rng.normal(0, 1)), float(f) + float(rng.normal(0, 1)))
        for f in list(range(0, 8)) + list(range(16, 24))
    ]
    (_, y0, x0), (_, y1, x1) = observed[7], observed[8]
    straight = [
        (f, y0 + (y1 - y0) * (f - 7) / 9, x0 + (x1 - x0) * (f - 7) / 9)
        for f in range(8, 16)
    ]
    bent = [(f, y + 5.0, x - 4.0) for (f, y, x) in straight]

    on_line = track_statistics(_points_with_gap_fill(observed, straight), CALIB).iloc[0]
    off_line = track_statistics(_points_with_gap_fill(observed, bent), CALIB).iloc[0]
    assert on_line["n_points"] == 16 and on_line["n_gaps"] == 8, on_line.to_dict()
    for field in ("msd_alpha", "speed_sd_um_min"):
        value = float(on_line[field])
        assert math.isfinite(value), (field, value)
        assert value == float(off_line[field]), (
            f"{field} changed when only the interpolated coordinates changed"
        )


def test_empty_inputs_are_handled():
    empty = pd.DataFrame(
        {c: pd.Series(dtype="float64") for c in
         ("frame", "det_id", "y_px", "x_px")}
    )
    points, params = link(empty, CALIB, max_distance_px=5.0, return_params=True)
    assert points.empty
    assert tuple(points.columns) == POINT_COLUMNS
    assert params["n_tracks"] == 0
    assert track_statistics(points, CALIB).empty
    assert filter_tracks(points).empty


def test_single_frame_yields_single_point_tracks():
    det = detections_from_truth({0: [(10.0, 10.0), (30.0, 30.0)]})
    points = link(det, CALIB, max_distance_px=5.0)
    assert points["track_id"].nunique() == 2
    assert len(points) == 2
    stats = track_statistics(points, CALIB)
    # A one-point track has no speed and no MSD exponent; those must be NaN,
    # not zero, which would silently pull down a population mean.
    assert stats["duration_s"].eq(0).all()
    assert stats["mean_speed_um_min"].isna().all()
    assert stats["msd_alpha"].isna().all()


def test_bad_arguments_raise():
    det = detections_from_truth(moving_spots_movie(n_frames=4)[1])
    for kwargs, needle in (
        ({"method": "telepathy"}, "telepathy"),
        ({"velocity_alpha": 0.0}, "velocity_alpha"),
        ({"velocity_alpha": 1.5}, "velocity_alpha"),
        ({"max_distance_px": -1.0}, "positive"),
    ):
        try:
            link(det, CALIB, **kwargs)
        except ValueError as exc:
            assert needle in str(exc), (kwargs, str(exc))
        else:
            raise AssertionError(f"link({kwargs}) should have raised")

    empty = det.iloc[:0]
    for detections in (det, empty):
        for bad in (-1.0, 0.0, np.nan, np.inf):
            for name in ("max_distance_px", "max_speed_um_min"):
                try:
                    link(detections, CALIB, **{name: bad})
                except ValueError as exc:
                    assert "positive finite" in str(exc), (name, bad, str(exc))
                else:
                    raise AssertionError(
                        f"{name}={bad!r} must fail for empty and nonempty input"
                    )
        for kwargs, needle in (
            ({"max_gap_frames": -1}, "non-negative integer"),
            ({"max_gap_frames": 1.5}, "non-negative integer"),
            ({"gap_max_speed_um_min": -1.0}, "non-negative finite"),
            ({"gap_cost_power": 0.0}, "positive finite"),
        ):
            try:
                link(detections, CALIB, **kwargs)
            except ValueError as exc:
                assert needle in str(exc), (kwargs, str(exc))
            else:
                raise AssertionError(f"link({kwargs}) should have raised")

    try:
        link(pd.DataFrame({"frame": [0]}), CALIB, max_distance_px=5.0)
    except ValueError as exc:
        assert "missing required columns" in str(exc)
    else:
        raise AssertionError("link with missing columns should have raised")


def test_non_integral_frames_are_not_silently_truncated():
    """A cast is not a measurement.

    Frames 0.9 and 1.1 are 0.2 frames apart. Cast to int64 they become 0 and 1,
    the two detections link into a single two-frame track, and the elapsed time —
    and therefore the speed — is computed from a frame separation the cast
    invented. NaN is worse: it casts to the int64 minimum. Both must be refused,
    naming the value, rather than truncated.
    """
    def _detections(frames):
        return pd.DataFrame(
            {
                "frame": frames,
                "det_id": np.arange(len(frames)),
                "y_px": np.full(len(frames), 10.0),
                "x_px": 10.0 + np.arange(len(frames), dtype=float),
            }
        )

    for frames, needle in (
        ([0.9, 1.1], "0.9"),
        ([0.0, np.nan], "nan"),
        ([0.0, np.inf], "inf"),
    ):
        try:
            link(_detections(frames), CALIB, max_distance_px=5.0, max_gap_frames=0)
        except ValueError as exc:
            assert "whole frame numbers" in str(exc), str(exc)
            assert needle in str(exc), (frames, str(exc))
        else:
            raise AssertionError(f"frames {frames!r} should have been refused")

    # Integral values in a float column are ordinary and must still be accepted.
    points = link(_detections([0.0, 1.0]), CALIB, max_distance_px=5.0)
    assert points["track_id"].nunique() == 1
    assert list(points["frame"]) == [0, 1]


def test_detection_identifiers_and_coordinates_are_validated_before_linking():
    base = pd.DataFrame(
        {
            "frame": [0, 1],
            "det_id": [0, 1],
            "y_px": [10.0, 10.0],
            "x_px": [10.0, 11.0],
        }
    )
    cases = (
        ("frame", [False, True], "whole frame numbers"),
        ("frame", ["0", "1"], "whole frame numbers"),
        ("frame", [-1, 1], "whole frame numbers"),
        ("frame", [0, 2**53 + 1], "whole frame numbers"),
        ("det_id", [False, True], "finite whole identifiers"),
        ("det_id", ["0", "1"], "finite whole identifiers"),
        ("det_id", [-1, 1], "finite whole identifiers"),
        ("det_id", [0.0, 1.5], "finite whole identifiers"),
        ("det_id", [0, 2**53 + 1], "finite whole identifiers"),
        ("det_id", [0, 0], "unique across the movie"),
        ("y_px", ["10", "11"], "finite coordinates"),
        ("x_px", [False, True], "finite coordinates"),
        ("y_px", [10.0, np.nan], "finite coordinates"),
        ("x_px", [10.0, np.inf], "finite coordinates"),
    )
    for column, values, message in cases:
        broken = base.copy()
        broken[column] = values
        try:
            link(broken, CALIB, max_distance_px=5.0)
        except ValueError as exc:
            assert message in str(exc), (column, values, str(exc))
        else:
            raise AssertionError(f"link accepted invalid {column}: {values!r}")


def test_point_consumers_reject_malformed_scientific_rows():
    base = pd.DataFrame(
        {
            "track_id": [0, 0, 0],
            "frame": [0, 1, 2],
            "y_px": [0.0, 1.0, 2.0],
            "x_px": [0.0, 0.0, 0.0],
            "det_id": [0, 1, 2],
            "gap": [False, False, False],
        }
    )
    cases = (
        (base.assign(frame=[0, 0, 1]), "duplicate frame"),
        (base.assign(frame=[0.5, 1.5, 2.5]), "safe finite integer"),
        (base.assign(track_id=[False, False, False]), "safe finite integer"),
        (base.assign(y_px=[0.0, np.nan, 2.0]), "finite number"),
        (base.assign(gap=["False", "False", "False"]), "gap must be a boolean"),
    )
    for broken, message in cases:
        for consumer in (
            lambda table: filter_tracks(table, min_length_frames=1),
            lambda table: track_statistics(table, CALIB),
        ):
            try:
                consumer(broken)
            except ValueError as exc:
                assert message in str(exc), (message, str(exc))
            else:
                raise AssertionError(
                    f"{consumer} accepted malformed rows: {broken.to_dict('list')}"
                )

    integral_float_frames = base.assign(frame=[0.0, 1.0, 2.0])
    assert len(filter_tracks(integral_float_frames, min_length_frames=1)) == 3
    assert track_statistics(integral_float_frames, CALIB).iloc[0]["n_points"] == 3


def test_five_contiguous_real_points_support_msd_alpha():
    points = pd.DataFrame(
        {
            "track_id": [0] * 5,
            "frame": np.arange(5),
            "y_px": np.zeros(5),
            "x_px": np.arange(5, dtype=float),
            "det_id": np.arange(5),
            "gap": np.zeros(5, dtype=bool),
        }
    )
    stats = track_statistics(points, CALIB).iloc[0]
    assert stats["n_points"] == 5
    assert abs(float(stats["msd_alpha"]) - 2.0) < 1e-12


def test_determinism():
    """Same input, same params, same output — byte for byte."""
    frames, truth = moving_spots_movie(n_frames=12, seed=8)
    det = detections_from_truth(truth)
    first = link(det, CALIB, max_distance_px=6.0)
    second = link(det, CALIB, max_distance_px=6.0)
    assert first.equals(second)


# --------------------------------------------------------------------------

if __name__ == "__main__":
    import traceback

    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failures = 0
    for fn in tests:
        try:
            fn()
        except Exception:
            failures += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
        else:
            print(f"ok   {fn.__name__}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    sys.exit(1 if failures else 0)

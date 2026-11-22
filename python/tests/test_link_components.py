"""Exactness tests for component-wise gap-closing assignments.

These tests keep a dense reference construction of the pre-optimisation gap
problem. Production code must never call it: its purpose is to prove that the
sparse candidate builder preserves every gate, every cost, and the global LAP
objective on small fixtures where materialising all pairs is safe.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from mtrack.link import (
    GAP_COST_POWER,
    GAP_MAX_ANGLE_RAD,
    _MIN_DIRECTED_SPEED_PX,
    _Segment,
    _chain_segments,
    _gap_closing_edges,
    _points_from_chains,
    _solve_lap,
    _solve_sparse_lap_components,
    track_statistics,
)
from mtrack.types import Calibration


CALIB = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")


def _dense_gap_problem(
    segments: list[_Segment],
    *,
    max_distance_px: float,
    max_gap_frames: int,
    use_motion: bool,
    alt_cost_factor: float,
    max_angle_rad: float = GAP_MAX_ANGLE_RAD,
    max_speed_px_per_frame: float | None = None,
    cost_power: float = GAP_COST_POWER,
) -> tuple[np.ndarray, float]:
    """The original dense gap-cost construction, retained only as an oracle."""
    n = len(segments)
    end_frame = np.array([s.frames[-1] for s in segments])
    start_frame = np.array([s.frames[0] for s in segments])
    end_pos = np.array([[s.ys[-1], s.xs[-1]] for s in segments], dtype=float)
    start_pos = np.array([[s.ys[0], s.xs[0]] for s in segments], dtype=float)
    vel = np.array([[s.vy, s.vx] for s in segments], dtype=float)
    has_vel = np.array([s.n_points >= 2 for s in segments])

    dt = start_frame[None, :] - end_frame[:, None]
    allowed = (dt >= 2) & (dt <= max_gap_frames + 1)
    np.fill_diagonal(allowed, False)
    dt_f = dt.astype(float)

    if use_motion:
        predicted = (
            end_pos[:, None, :]
            + vel[:, None, :]
            * np.where(has_vel, 1.0, 0.0)[:, None, None]
            * dt_f[:, :, None]
        )
        gate = float(max_distance_px) * dt_f
    else:
        predicted = np.broadcast_to(end_pos[:, None, :], (n, n, 2))
        gate = float(max_distance_px) * np.sqrt(np.maximum(dt_f, 1.0))

    diff = predicted - start_pos[None, :, :]
    dist_sq = np.einsum("ijk,ijk->ij", diff, diff)
    allowed &= dist_sq <= gate ** 2

    if max_speed_px_per_frame is not None and max_speed_px_per_frame > 0:
        raw = start_pos[None, :, :] - end_pos[:, None, :]
        raw_dist = np.sqrt(np.einsum("ijk,ijk->ij", raw, raw))
        implied = raw_dist / np.maximum(dt_f, 1.0)
        allowed &= implied <= float(max_speed_px_per_frame)

    if max_angle_rad is not None and max_angle_rad < math.pi:
        step = start_pos[None, :, :] - end_pos[:, None, :]
        step_mag = np.sqrt(np.einsum("ijk,ijk->ij", step, step))
        vel_mag = np.hypot(vel[:, 0], vel[:, 1])[:, None]
        with np.errstate(divide="ignore", invalid="ignore"):
            cos_delta = (
                vel[:, None, 0] * step[:, :, 0]
                + vel[:, None, 1] * step[:, :, 1]
            ) / (vel_mag * step_mag)
        cos_delta = np.where(np.isfinite(cos_delta), cos_delta, 1.0)
        testable = (
            has_vel[:, None]
            & (vel_mag > _MIN_DIRECTED_SPEED_PX)
            & (step_mag > _MIN_DIRECTED_SPEED_PX)
        )
        allowed &= ~testable | (cos_delta >= math.cos(max_angle_rad))

        with np.errstate(divide="ignore", invalid="ignore"):
            cos_head = (
                vel[:, None, 0] * vel[None, :, 0]
                + vel[:, None, 1] * vel[None, :, 1]
            ) / (vel_mag * vel_mag.T)
        cos_head = np.where(np.isfinite(cos_head), cos_head, 1.0)
        both_directed = (
            has_vel[:, None]
            & has_vel[None, :]
            & (vel_mag > _MIN_DIRECTED_SPEED_PX)
            & (vel_mag.T > _MIN_DIRECTED_SPEED_PX)
        )
        allowed &= ~both_directed | (cos_head >= math.cos(max_angle_rad))

    scaled = dist_sq * np.power(np.maximum(dt_f, 1.0), float(cost_power))
    cost = np.where(allowed, scaled, np.inf)
    if not allowed.any():
        return cost, 0.0
    scaled_gate = (gate ** 2) * np.power(
        np.maximum(dt_f, 1.0), float(cost_power)
    )
    alt_cost = float(alt_cost_factor) * float(scaled_gate[allowed].max())
    return cost, alt_cost


def _assignment_objective(
    assignment: np.ndarray, cost: np.ndarray, alt_cost: float
) -> float:
    """Cost after projecting the augmented Jaqaman LAP onto real links."""
    matched_rows = np.flatnonzero(assignment >= 0)
    selected = [
        float(cost[row, int(assignment[row])])
        for row in matched_rows
    ]
    unmatched_vertices = (
        cost.shape[0] + cost.shape[1] - 2 * len(matched_rows)
    )
    return math.fsum(selected + [float(alt_cost)] * unmatched_vertices)


def _segment(
    frames: list[int],
    *,
    y: float,
    x: float,
    vy: float,
    vx: float,
    first_det_id: int,
) -> _Segment:
    seg = _Segment(first_det_id, frames[0], y, x)
    for offset, frame in enumerate(frames[1:], start=1):
        seg.extend(
            first_det_id + offset,
            frame,
            y + vy * offset,
            x + vx * offset,
            alpha=1.0,
        )
    return seg


def _multi_component_segments() -> list[_Segment]:
    # The first two trajectories form one 2x2 candidate component, the third
    # trajectory forms a separate 1x1 component, and the last segment is
    # isolated. Correct continuations have zero residual; cross-lane links are
    # possible but costlier.
    return [
        _segment([0, 1], y=0.0, x=0.0, vy=0.0, vx=1.0, first_det_id=0),
        _segment([0, 1], y=4.0, x=0.0, vy=0.0, vx=1.0, first_det_id=10),
        _segment([0, 1], y=100.0, x=0.0, vy=0.0, vx=1.0, first_det_id=20),
        _segment([4, 5], y=0.0, x=4.0, vy=0.0, vx=1.0, first_det_id=30),
        _segment([4, 5], y=4.0, x=4.0, vy=0.0, vx=1.0, first_det_id=40),
        _segment([4, 5], y=100.0, x=4.0, vy=0.0, vx=1.0, first_det_id=50),
        _segment([10, 11], y=200.0, x=0.0, vy=0.0, vx=1.0, first_det_id=60),
    ]


def test_sparse_candidate_builder_matches_every_dense_cost_exactly():
    """A forbidden pair becoming finite, or one valid edge dropping, is red."""
    segments = _multi_component_segments()
    kwargs = {
        "max_distance_px": 2.0,
        "max_gap_frames": 2,
        "use_motion": True,
        "alt_cost_factor": 0.55,
        "max_angle_rad": math.pi / 3,
        "max_speed_px_per_frame": 3.0,
        "cost_power": 1.5,
    }
    dense, dense_alt = _dense_gap_problem(segments, **kwargs)
    rows, cols, costs, sparse_alt = _gap_closing_edges(segments, **kwargs)
    reconstructed = np.full(dense.shape, np.inf, dtype=np.float64)
    reconstructed[rows, cols] = costs

    assert np.array_equal(reconstructed, dense)
    assert sparse_alt == dense_alt


def test_sparse_candidate_builder_matches_dense_random_problems_exactly():
    """Exercise both motion models, every gap length, and optional gates."""
    rng = np.random.default_rng(77)
    for trial in range(30):
        segments: list[_Segment] = []
        det_id = 0
        for _ in range(20):
            start = int(rng.integers(0, 12))
            length = int(rng.integers(1, 5))
            seg = _Segment(
                det_id,
                start,
                float(rng.normal() * 20),
                float(rng.normal() * 20),
            )
            det_id += 1
            for offset in range(1, length):
                seg.extend(
                    det_id,
                    start + offset,
                    seg.ys[-1] + float(rng.normal()),
                    seg.xs[-1] + float(rng.normal()),
                    alpha=0.65,
                )
                det_id += 1
            segments.append(seg)

        kwargs = {
            "max_distance_px": 4.3,
            "max_gap_frames": 3,
            "use_motion": bool(trial % 2),
            "alt_cost_factor": 0.55,
            "max_angle_rad": math.pi if trial % 3 == 0 else math.pi / 3,
            "max_speed_px_per_frame": None if trial % 5 == 0 else 5.1,
            "cost_power": 1.5,
        }
        dense, dense_alt = _dense_gap_problem(segments, **kwargs)
        rows, cols, costs, sparse_alt = _gap_closing_edges(segments, **kwargs)
        reconstructed = np.full(dense.shape, np.inf, dtype=np.float64)
        reconstructed[rows, cols] = costs

        assert np.array_equal(reconstructed, dense), f"trial {trial}"
        assert sparse_alt == dense_alt, f"trial {trial}"


def test_component_solution_preserves_assignment_cost_points_and_stats_exactly():
    segments = _multi_component_segments()
    kwargs = {
        "max_distance_px": 2.0,
        "max_gap_frames": 2,
        "use_motion": True,
        "alt_cost_factor": 0.55,
        "max_angle_rad": math.pi / 3,
        "max_speed_px_per_frame": 3.0,
        "cost_power": 1.5,
    }
    dense_cost, alt_cost = _dense_gap_problem(segments, **kwargs)
    dense_assignment = _solve_lap(dense_cost, alt_cost)
    rows, cols, costs, sparse_alt = _gap_closing_edges(segments, **kwargs)
    component_assignment = _solve_sparse_lap_components(
        len(segments), len(segments), rows, cols, costs, sparse_alt
    )

    assert _assignment_objective(
        component_assignment, dense_cost, alt_cost
    ) == _assignment_objective(dense_assignment, dense_cost, alt_cost)
    # This fixture has a unique optimum, so identity must match as well as cost.
    assert np.array_equal(component_assignment, dense_assignment)

    dense_points = _points_from_chains(
        segments, _chain_segments(segments, dense_assignment)
    )
    component_points = _points_from_chains(
        segments, _chain_segments(segments, component_assignment)
    )
    pd.testing.assert_frame_equal(
        component_points, dense_points, check_exact=True
    )
    pd.testing.assert_frame_equal(
        track_statistics(component_points, CALIB),
        track_statistics(dense_points, CALIB),
        check_exact=True,
    )


def test_component_factorisation_matches_dense_optimum_with_integer_ties():
    """Tied optima may choose different edges; their total cost may not move."""
    rng = np.random.default_rng(20260726)
    differing_assignments = 0
    for _ in range(100):
        dense = np.full((8, 7), np.inf)
        # Two disconnected finite-edge blocks plus an isolated row and column.
        dense[0:3, 0:2] = rng.integers(0, 4, size=(3, 2))
        dense[3:7, 2:6] = rng.integers(0, 4, size=(4, 4))
        dense[3:7, 2:6][rng.random((4, 4)) < 0.25] = np.inf
        rows, cols = np.nonzero(np.isfinite(dense))
        costs = dense[rows, cols]
        alt_cost = 3.0

        dense_assignment = _solve_lap(dense, alt_cost)
        component_assignment = _solve_sparse_lap_components(
            dense.shape[0],
            dense.shape[1],
            rows[::-1],
            cols[::-1],
            costs[::-1],
            alt_cost,
        )
        if not np.array_equal(component_assignment, dense_assignment):
            differing_assignments += 1
        assert _assignment_objective(
            component_assignment, dense, alt_cost
        ) == _assignment_objective(dense_assignment, dense, alt_cost)

    # This seeded tie-heavy corpus must exercise the trap rather than merely
    # discuss it: decomposition does select a different equal-cost optimum.
    assert differing_assignments > 0


def test_component_solver_keeps_zero_dummy_block_link_threshold():
    """Would fail if the lower-right block reused transposed link costs.

    Correct topology: link cost 6 is cheaper than death + birth = 8.
    Incorrect transposed topology charges the link twice (12) and rejects it.
    """
    cost = np.array([[6.0]])
    alt_cost = 4.0
    assert _solve_lap(cost, alt_cost).tolist() == [0]
    assert _solve_sparse_lap_components(
        1,
        1,
        np.array([0]),
        np.array([0]),
        np.array([6.0]),
        alt_cost,
    ).tolist() == [0]

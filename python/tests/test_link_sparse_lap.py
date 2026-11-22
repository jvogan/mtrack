"""Large gap-closing components are solved without the dense augmented matrix.

The nocodazole demo movie (10 s per frame) built one gap-closing component whose
dense matrix took 4.6 GB and a cubic solve that never finished. The sparse solver
must reach the same optimum as the dense one, and a movie with too many possible
links must be refused in bounded time with a plain sentence.
"""

from __future__ import annotations

import numpy as np
import pytest

from mtrack import link as linkmod


def _objective(assignment, cost, alt):
    n, m = cost.shape
    linked = assignment >= 0
    total = float(cost[np.flatnonzero(linked), assignment[linked]].sum())
    return total + alt * ((n - linked.sum()) + (m - linked.sum()))


@pytest.mark.parametrize("seed", range(12))
def test_the_sparse_solver_reaches_the_dense_optimum(seed) -> None:
    rng = np.random.default_rng(seed)
    n, m = int(rng.integers(1, 40)), int(rng.integers(1, 40))
    density = rng.uniform(0.05, 0.6)
    cost = np.where(rng.random((n, m)) < density, rng.uniform(0.0, 10.0, (n, m)), np.inf)
    alt = float(rng.uniform(1.0, 8.0))
    dense = linkmod._solve_lap(cost, alt)
    rr, cc = np.nonzero(np.isfinite(cost))
    sparse = linkmod._solve_sparse_lap(n, m, rr, cc, cost[rr, cc], alt)
    assert np.all(np.isfinite(cost[np.flatnonzero(sparse >= 0), sparse[sparse >= 0]]))
    assert len(set(sparse[sparse >= 0].tolist())) == int((sparse >= 0).sum())
    assert _objective(sparse, cost, alt) == pytest.approx(_objective(dense, cost, alt), abs=1e-9)


def test_components_above_the_dense_size_use_the_sparse_solver(monkeypatch) -> None:
    rng = np.random.default_rng(7)
    n = 60
    cost = np.where(rng.random((n, n)) < 0.1, rng.uniform(0.0, 5.0, (n, n)), np.inf)
    rr, cc = np.nonzero(np.isfinite(cost))
    dense = linkmod._solve_sparse_lap_components(n, n, rr, cc, cost[rr, cc], 3.0)
    calls = []
    real = linkmod._solve_sparse_lap
    monkeypatch.setattr(linkmod, "DENSE_LAP_MAX_SIZE", 0)
    monkeypatch.setattr(linkmod, "_solve_sparse_lap", lambda *a: calls.append(1) or real(*a))
    sparse = linkmod._solve_sparse_lap_components(n, n, rr, cc, cost[rr, cc], 3.0)
    assert calls
    assert _objective(sparse, cost, 3.0) == pytest.approx(_objective(dense, cost, 3.0), abs=1e-9)


def test_too_many_possible_links_is_refused_while_counting(monkeypatch) -> None:
    # 5 coincident pieces, 4 candidate links, cap 1. The
    # refusal comes from inside the edge builder, before all are built.
    monkeypatch.setattr(linkmod, "GAP_CLOSING_MAX_EDGES", 1)
    segments = [linkmod._Segment(i, 2 * i, 0.0, 0.0) for i in range(5)]
    with pytest.raises(linkmod.TooManySpotsToLink, match="^Too many spots to link: over 1 possible"):
        linkmod._close_gaps(segments, 5.0, 1, False, 1.05)
    monkeypatch.setattr(linkmod, "GAP_CLOSING_MAX_EDGES", 4)
    linkmod._close_gaps(segments, 5.0, 1, False, 1.05)


def test_tiny_distinct_costs_keep_their_order() -> None:
    # A +1 shift rounded 1e-17 and 2e-17 to one weight.
    cost = np.array([[1e-17, 2e-17], [2e-17, 9e-17]])
    rr, cc = np.nonzero(np.isfinite(cost))
    sparse = linkmod._solve_sparse_lap(2, 2, rr, cc, cost[rr, cc], 1.0)
    dense = linkmod._solve_lap(cost, 1.0)
    assert _objective(sparse, cost, 1.0) == _objective(dense, cost, 1.0)
    assert sparse.tolist() == [1, 0]

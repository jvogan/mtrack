"""The union boundary of a multi-polygon region is built once, from nearby edges.

``boundary_distance`` removes edges that touching polygons share. Comparing
every edge with every edge of every other polygon costs about 4 * n * n
collinearity tests for two n-vertex polygons, and rebuilding it on every call
multiplies that again. The work is counted here as calls to the cross product
the collinearity test uses, so the bound does not depend on wall-clock time.
"""

from __future__ import annotations

import math

import numpy as np

from mtrack import types
from mtrack.types import AnalysisRegion


def _disc_halves(n: int, r: float = 100.0, cy: float = 150.0, cx: float = 150.0):
    angles = np.linspace(0.0, math.pi, n, endpoint=True)
    top = [(round(cy - r * math.sin(t), 6), round(cx + r * math.cos(t), 6)) for t in angles]
    bottom = [(round(cy + r * math.sin(t), 6), round(cx - r * math.cos(t), 6)) for t in angles]
    return [top, bottom]


def _counting(monkeypatch, name):
    calls = {"n": 0}
    original = getattr(types, name)

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(types, name, wrapper)
    return calls


def test_two_512_vertex_halves_cost_nearby_edges_only_and_build_once(monkeypatch) -> None:
    region = AnalysisRegion(polygons=_disc_halves(512), shapes=["polygon", "polygon"])
    builds = _counting(monkeypatch, "_roi_union_boundary")
    crosses = _counting(monkeypatch, "_roi_cross")
    ys, xs = np.array([150.0, 60.0, 149.0]), np.array([150.0, 150.0, 51.0])
    first = region.boundary_distance(ys, xs)
    for _ in range(3):
        assert region.boundary_distance(ys, xs).tobytes() == first.tobytes()
    assert builds["n"] == 1
    # Every edge against every edge of the other half would be
    # 2 * 512 * 512 pairs, two cross products each: 1,048,576 calls.
    # The prefilter limits the cross products to nearby edges around the two
    # ends of the shared diameter.
    assert crosses["n"] <= 1024, crosses["n"]
    # The shared diameter is not boundary: the centre lies on it, yet is about
    # 100 px from the polygonal arc (the chords cut 5e-4 px inside the circle).
    assert 99.999 < first[0] <= 100.0


def test_polygons_apart_test_no_edge_pairs(monkeypatch) -> None:
    square = [(0.0, 0.0), (0.0, 50.0), (50.0, 50.0), (50.0, 0.0)]
    far = [(60.0, 60.0), (60.0, 120.0), (120.0, 120.0), (120.0, 60.0)]
    region = AnalysisRegion(polygons=[square, far], shapes=["polygon", "polygon"])
    crosses = _counting(monkeypatch, "_roi_cross")
    assert region.boundary_distance(25.0, 49.0)[0] == 1.0
    assert crosses["n"] == 0


def test_the_cache_does_not_change_equality_hash_or_record() -> None:
    polygons = _disc_halves(16)
    used = AnalysisRegion(polygons=polygons, shapes=["polygon", "polygon"])
    fresh = AnalysisRegion(polygons=polygons, shapes=["polygon", "polygon"])
    used.boundary_distance(150.0, 150.0)
    assert used == fresh
    assert hash(used) == hash(fresh)
    assert used.to_record() == fresh.to_record()
    assert AnalysisRegion.from_record(used.to_record()) == fresh

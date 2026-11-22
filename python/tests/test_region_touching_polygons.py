"""A region drawn as touching polygons behaves like the same area drawn as one.

The region is the union of its polygons, and touching polygons are allowed. An
edge two polygons share has region on both sides, so a comet ending beside it
has not left the region: the shared edge is not region boundary.
"""

from __future__ import annotations

import numpy as np
import pytest

from mtrack import cli, dynamics, synth
from mtrack.types import AnalysisRegion


def _grid(y0: float, x0: float, y1: float, x1: float, step: float = 0.5):
    ys, xs = np.mgrid[y0:y1 + step / 2:step, x0:x1 + step / 2:step]
    return ys.ravel(), xs.ravel()


@pytest.mark.parametrize(
    ("pieces", "whole"),
    [
        # A rectangle cut in two along y = 15.
        ([(0, 0, 15, 40), (15, 0, 30, 40)], (0, 0, 30, 40)),
        # A square cut along its diagonal, the two halves wound in opposite senses.
        (
            [[(0, 0), (0, 20), (20, 20)], [(0, 0), (20, 0), (20, 20)]],
            (0, 0, 20, 20),
        ),
        # A T: the stem shares only the middle of the bar's lower edge, so the
        # bar keeps the two outer stretches of that edge as boundary.
        (
            [(0, 0, 10, 30), (10, 10, 25, 20)],
            [(0, 0), (0, 30), (10, 30), (10, 20), (25, 20), (25, 10), (10, 10), (10, 0)],
        ),
    ],
    ids=["halves", "diagonal", "tee"],
)
def test_touching_polygons_measure_distance_to_the_union_boundary(pieces, whole) -> None:
    split = AnalysisRegion.from_spec(pieces)
    single = AnalysisRegion.from_spec(whole)
    ys, xs = _grid(-3, -3, 33, 43)
    assert split.contains(ys, xs).tolist() == single.contains(ys, xs).tolist()
    np.testing.assert_allclose(
        split.boundary_distance(ys, xs), single.boundary_distance(ys, xs), atol=1e-9
    )
    # Away from the outline, nowhere inside is within boundary_px of the seam.
    inside = single.contains(ys, xs) & (single.boundary_distance(ys, xs) > 5.0)
    assert inside.any()
    assert not split.left_region_mask(ys[inside], xs[inside]).any()


def test_a_point_on_the_seam_is_as_far_from_the_boundary_as_in_the_whole() -> None:
    split = AnalysisRegion.from_spec([(0, 0, 15, 40), (15, 0, 30, 40)])
    assert split.boundary_distance(15.0, 20.0)[0] == pytest.approx(15.0)
    assert split.boundary_distance(15.0, 3.0)[0] == pytest.approx(3.0)
    assert not split.left_region(15.0, 20.0)
    # The T keeps the bar's lower edge where the stem does not cover it.
    tee = AnalysisRegion.from_spec([(0, 0, 10, 30), (10, 10, 25, 20)])
    assert tee.boundary_distance(9.0, 5.0)[0] == pytest.approx(1.0)
    # Over the stem the nearest boundary is the stem's corner, not the edge.
    assert tee.boundary_distance(7.0, 15.0)[0] == pytest.approx(np.sqrt(34.0))


def test_a_partly_shared_edge_keeps_its_exposed_part_as_boundary() -> None:
    # B's top edge covers x 0..50 of A's bottom edge (y = 100), not all of it.
    region = AnalysisRegion.from_spec([(0, 0, 100, 100), (100, 0, 150, 50)])
    assert region.boundary_distance(100.0, 25.0)[0] == pytest.approx(25.0)
    assert region.boundary_distance(98.0, 75.0)[0] == pytest.approx(2.0)
    assert region.boundary_distance(50.0, 50.0)[0] == pytest.approx(50.0)


def test_a_seam_vertex_rounded_to_six_decimals_still_lies_on_the_seam() -> None:
    # A 30 x 30 square cut along the line x = y / 3. One piece has an extra seam
    # vertex at y = 10, where x = 3.3333... is written to six decimals, so its
    # two seam edges are not exactly collinear with the other piece's edge.
    split = AnalysisRegion.from_spec(
        [
            [(0, 0), (0, 30), (30, 30), (30, 10), (10, 3.333334)],
            [(0, 0), (30, 10), (30, 0)],
        ]
    )
    for y in (3.0, 15.0, 27.0):
        x = y / 3.0
        expected = min(y, x, 30.0 - y, 30.0 - x)
        assert split.boundary_distance(y, x)[0] == pytest.approx(expected, abs=1e-5)


def test_polygons_meeting_at_a_corner_or_apart_keep_every_edge() -> None:
    corner = AnalysisRegion.from_spec([(0, 0, 10, 10), (10, 10, 20, 20)])
    apart = AnalysisRegion.from_spec([(0, 0, 10, 10), (0, 12, 10, 22)])
    assert corner.boundary_distance(9.0, 5.0)[0] == pytest.approx(1.0)
    assert corner.boundary_distance(11.0, 15.0)[0] == pytest.approx(1.0)
    assert apart.boundary_distance(5.0, 9.5)[0] == pytest.approx(0.5)
    assert apart.boundary_distance(5.0, 12.5)[0] == pytest.approx(0.5)


def test_one_rectangle_and_its_two_halves_give_the_same_catastrophe_estimates() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=40)
    height, width = movie.shape_yx
    y0, x0, y1, x1 = 20, 20, height - 20, width - 20
    ym = (y0 + y1) // 2
    one = AnalysisRegion.from_spec((y0, x0, y1, x1))
    two = AnalysisRegion.from_spec([(y0, x0, ym, x1), (ym, x0, y1, x1)])
    result = cli.track(movie)
    args = (result.points, result.track_stats, result.segments, result.calib)
    common = dict(comet_mode=True, n_frames=movie.n_frames, shape_yx=movie.shape_yx)
    a = dynamics.compute_summary(*args, **common, analysis_region=one.to_record())
    b = dynamics.compute_summary(*args, **common, analysis_region=two.to_record())
    # The comparison is not vacuous: comets do end at, and grow through, the
    # outer boundary band.
    assert a["dynamics"]["catastrophe"]["terminations"]["region_boundary"] > 0
    assert a["dynamics"]["time_growth_region_boundary_band_min"] > 0
    assert b["dynamics"]["catastrophe"] == a["dynamics"]["catastrophe"]
    for key in (
        "time_growth_for_fcat_min",
        "time_growth_region_boundary_band_min",
        "length_grown_region_boundary_band_um",
    ):
        assert b["dynamics"][key] == a["dynamics"][key], key
    assert b["catastrophe_freq_per_min"] == a["catastrophe_freq_per_min"]


def test_a_box_counts_the_same_pixels_in_either_vertex_order() -> None:
    """A centre on an edge must not fall in or out by the order the vertices were given in."""
    from mtrack import events

    box = [(5, 5), (5, 15), (12, 15), (12, 5)]
    orders = [box, box[::-1], box[1:] + box[:1], box[::-1][2:] + box[::-1][:2]]
    masks = [events.polygon_mask(order, 20, 20) for order in orders]
    assert [int(m.sum()) for m in masks] == [77] * len(orders)
    for mask in masks[1:]:
        assert np.array_equal(mask, masks[0])

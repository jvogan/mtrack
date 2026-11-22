"""A point placed by curation on a region result must lie inside the region.

Checked only against the image bounds, a ``new_track``, ``add_point`` or
``move_point`` outside the region would put into the non-rejected track count
and the path speeds what the analysis excluded. The boundary counts as inside, as it does for
``AnalysisRegion.contains``.
"""

from __future__ import annotations

import pytest

from mtrack import curation
from mtrack.types import AnalysisRegion

from test_curation import _straight_result  # noqa: E402

PERSON = {"kind": "human", "name": "A Curator"}
ASSISTANT = {"kind": "assistant", "name": "Claude"}
T0 = "2026-11-13T09:00:00Z"
# Rows 0 to 100 of the 128 x 128 field; the four fixture tracks lie inside.
REGION = AnalysisRegion(
    polygons=(((0.0, 0.0), (0.0, 127.0), (100.0, 127.0), (100.0, 0.0)),),
    shapes=("polygon",),
)


def _region_result():
    result = _straight_result()
    result.params = dict(result.params, roi=REGION.to_record())
    return result


def _add(result, log, op, author=PERSON):
    return curation.add_operations(result, log, [op], author=author, at=T0)


def _outside_message(index_text, y, x):
    return (
        f"{index_text}: ({y}, {x}) lies outside the analysis region in "
        "params.roi, and this result describes only that region. Place the "
        "point inside the region (its boundary counts as inside)."
    )


@pytest.mark.parametrize("author", [PERSON, ASSISTANT])
def test_a_new_track_outside_the_region_is_refused(author):
    result = _region_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    with pytest.raises(curation.CurationEditError) as caught:
        _add(result, log, {"op": "new_track", "frame": 2, "y_px": 110.0, "x_px": 60.0}, author)
    assert str(caught.value) == _outside_message(
        "operations[0] (new_track 4)", 110.0, 60.0
    )


def test_a_move_outside_the_region_is_refused_and_one_onto_the_boundary_is_not():
    result = _region_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    with pytest.raises(curation.CurationEditError) as caught:
        _add(result, log, {"op": "move_point", "track_id": 3, "frame": 5, "y_px": 100.4, "x_px": 30.0})
    assert str(caught.value) == _outside_message(
        "operations[0] (move_point track 3)", 100.4, 30.0
    )
    edit = _add(result, log, {"op": "move_point", "track_id": 3, "frame": 5, "y_px": 100.0, "x_px": 30.0})
    assert edit.added[0]["y_px"] == 100.0


def test_an_added_point_outside_the_region_is_refused():
    result = _region_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    gap = _add(result, log, {"op": "delete_point", "track_id": 3, "frame": 11}).document
    with pytest.raises(curation.CurationEditError) as caught:
        _add(result, gap, {"op": "add_point", "track_id": 3, "frame": 11, "y_px": 120.0, "x_px": 48.0})
    assert str(caught.value) == _outside_message(
        "operations[0] (add_point track 3)", 120.0, 48.0
    )
    inside = _add(result, gap, {"op": "add_point", "track_id": 3, "frame": 11, "y_px": 95.0, "x_px": 48.0})
    assert inside.added[0]["frame"] == 11


def test_two_shapes_are_tested_as_a_union_not_as_their_bounding_box():
    result = _straight_result()
    # Columns 0-40 and 60-100 of rows 0-127; the gap between them is outside.
    two = AnalysisRegion(
        polygons=(
            ((0.0, 0.0), (0.0, 40.0), (127.0, 40.0), (127.0, 0.0)),
            ((0.0, 60.0), (0.0, 100.0), (127.0, 100.0), (127.0, 60.0)),
        ),
        shapes=("polygon", "polygon"),
    )
    result.params = dict(result.params, roi=two.to_record())
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    with pytest.raises(curation.CurationEditError, match="outside the analysis region"):
        _add(result, log, {"op": "new_track", "frame": 2, "y_px": 20.0, "x_px": 50.0})
    with pytest.raises(curation.CurationEditError, match="outside the analysis region"):
        _add(result, log, {"op": "new_track", "frame": 2, "y_px": 20.0, "x_px": 40.0001})
    # 40.00004 is written as 40.0, on the boundary, so it is checked as 40.0.
    edit = _add(result, log, {"op": "new_track", "frame": 2, "y_px": 20.0, "x_px": 40.00004})
    assert edit.added[0]["x_px"] == 40.0


def test_a_whole_field_result_still_accepts_any_point_in_the_image():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = _add(result, log, {"op": "new_track", "frame": 2, "y_px": 110.0, "x_px": 60.0})
    assert edit.added[0]["y_px"] == 110.0

"""A curated result reopened as the base keeps the provenance of placed points.

If ``_base_state`` reset every base point's source to "unchanged", the second
pass's curated result would have no ``point_provenance`` for a point the first
pass moved, and ``to_groundtruth`` would export that display-pixel coordinate
as source-resolution ground truth, which it refused after the first pass.
"""

from __future__ import annotations

import pytest

from mtrack import curation
from mtrack.io import read_result, write_result

from test_curation import _straight_result  # noqa: E402

PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
T1 = "2026-11-13T09:01:00Z"


def _reopen(tmp_path, result, log):
    path = tmp_path / "round1.result.json"
    write_result(curation.apply_curation(result, log), path)
    return read_result(path)


def _round_two(reopened, track_id):
    log = curation.new_curation(reopened, curator="A Curator", created_at=T1)
    return curation.add_operations(
        reopened, log, [{"op": "verify_track", "track_id": track_id}], author=PERSON, at=T1
    ).document


def test_a_point_moved_in_an_earlier_pass_keeps_its_provenance_and_blocks_ground_truth(tmp_path):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    first = curation.add_operations(
        result,
        log,
        [
            {"op": "move_point", "track_id": 1, "frame": 3, "y_px": 40.0, "x_px": 26.0},
            {"op": "verify_track", "track_id": 1},
        ],
        author=PERSON,
        at=T0,
    ).document
    with pytest.raises(ValueError, match="source-resolution ground-truth export is unavailable"):
        curation.to_groundtruth(result, first)

    reopened = _reopen(tmp_path, result, first)
    second = _round_two(reopened, 2)
    curated = curation.apply_curation(reopened, second)
    records = curated.params["curation"]["point_provenance"]
    assert [(r["track_id"], r["frame"], r["point_source"]) for r in records] == [
        (1, 3, "manual_raw")
    ]
    assert records[0]["source_resolution_groundtruth_eligible"] is False
    assert records[0]["invalidated_measurements"] == []
    assert curated.qc["curation"]["source_resolution_groundtruth_eligible"] is False
    with pytest.raises(ValueError) as caught:
        curation.to_groundtruth(reopened, second)
    assert "in an earlier curation pass (first: track 1, frame 3, manual_raw)" in str(
        caught.value
    )

    # Deleting the moved point removes the only reason to refuse.
    deleted = curation.add_operations(
        reopened,
        second,
        [
            {"op": "delete_point", "track_id": 1, "frame": 3},
            {"op": "verify_track", "track_id": 1},
        ],
        author=PERSON,
        at=T1,
    ).document
    assert "point_provenance" not in curation.apply_curation(reopened, deleted).params["curation"]
    gt = curation.to_groundtruth(reopened, deleted)
    assert 3 not in set(gt.points[gt.points["track_id"] == 1]["frame"])


def test_a_track_created_in_an_earlier_pass_blocks_ground_truth_when_verified_later(tmp_path):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    first = curation.add_operations(
        result,
        log,
        [
            {"op": "new_track", "frame": 2, "y_px": 110.0, "x_px": 60.0},
            {"op": "add_point", "track_id": 4, "frame": 3, "y_px": 110.5, "x_px": 63.0},
        ],
        author=PERSON,
        at=T0,
    ).document
    reopened = _reopen(tmp_path, result, first)
    second = _round_two(reopened, 4)
    records = curation.apply_curation(reopened, second).params["curation"]["point_provenance"]
    assert [(r["track_id"], r["frame"]) for r in records] == [(4, 2), (4, 3)]
    with pytest.raises(ValueError, match="track 4, frame 2, manual_raw"):
        curation.to_groundtruth(reopened, second)


def test_a_reopened_result_with_no_placed_point_still_exports(tmp_path):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    first = curation.add_operations(
        result, log, [{"op": "verify_track", "track_id": 1}], author=PERSON, at=T0
    ).document
    reopened = _reopen(tmp_path, result, first)
    gt = curation.to_groundtruth(reopened, _round_two(reopened, 2))
    assert sorted(gt.points["track_id"].unique()) == [1, 2]

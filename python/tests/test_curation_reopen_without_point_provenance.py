"""A reopened result that counts placed points but cannot name them.

mtrack 0.1.0 counted added and moved points in ``qc.curation`` but did not
write ``params.curation.point_provenance``. Reopened, such a result showed its
hand-placed points as unchanged detections, and ground-truth export accepted
them. Export now refuses while the base's own record counts placed points it
cannot identify, and the refusal survives another pass. A base curated without
placing any point, and a tracker's own result, still export.
"""

from __future__ import annotations

import pytest

from mtrack import curation
from mtrack.io import read_result, write_result

from test_curation import _straight_result  # noqa: E402

PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
T1 = "2026-11-13T09:01:00Z"


def _reopen(tmp_path, result, ops, name, legacy=True):
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = curation.add_operations(result, log, ops, author=PERSON, at=T0).document
    path = tmp_path / name
    write_result(curation.apply_curation(result, log), path)
    reopened = read_result(path)
    if legacy:
        # What a result curated by 0.1.0 carries: the counts, but neither the
        # point list nor the scope keys that every later writer adds.
        for key in ("point_provenance", "scientific_summary_scope", "qc_scope"):
            reopened.params["curation"].pop(key, None)
    return reopened


def _status_only(result, track_id=0):
    log = curation.new_curation(result, curator="A Curator", created_at=T1)
    return curation.add_operations(
        result, log, [{"op": "verify_track", "track_id": track_id}], author=PERSON, at=T1
    ).document


MOVE_AND_VERIFY = [
    {"op": "move_point", "track_id": 1, "frame": 3, "y_px": 38.0, "x_px": 24.0},
    {"op": "verify_track", "track_id": 1},
]


def test_export_refuses_a_base_that_counts_placed_points_it_cannot_name(tmp_path):
    base = _reopen(tmp_path, _straight_result(), MOVE_AND_VERIFY, "v1.json")
    log = _status_only(base)
    with pytest.raises(ValueError, match="curated before mtrack recorded which points"):
        curation.to_groundtruth(base, log)
    curated = curation.apply_curation(base, log)
    assert curated.qc["curation"]["source_resolution_groundtruth_eligible"] is False

    # Another pass over that result does not clear the refusal.
    path = tmp_path / "v2.json"
    write_result(curated, path)
    second = read_result(path)
    with pytest.raises(ValueError, match="curated before mtrack recorded which points"):
        curation.to_groundtruth(second, _status_only(second, 3))


def test_a_base_curated_without_placing_a_point_still_exports(tmp_path):
    base = _reopen(
        tmp_path, _straight_result(), [{"op": "reject_track", "track_id": 2}], "v1.json"
    )
    log = _status_only(base)
    truth = curation.to_groundtruth(base, log)
    assert sorted(truth.points["track_id"].unique()) == [0]
    curated = curation.apply_curation(base, log)
    assert curated.qc["curation"]["source_resolution_groundtruth_eligible"] is True


def test_a_current_pass_whose_placed_point_was_deleted_still_exports(tmp_path):
    base = _reopen(
        tmp_path,
        _straight_result(),
        [
            {"op": "move_point", "track_id": 1, "frame": 3, "y_px": 38.0, "x_px": 24.0},
            {"op": "delete_point", "track_id": 1, "frame": 3},
        ],
        "v1.json",
        legacy=False,
    )
    assert base.qc["curation"]["n_points_moved"] == 1
    assert "point_provenance" not in base.params["curation"]
    truth = curation.to_groundtruth(base, _status_only(base))
    assert sorted(truth.points["track_id"].unique()) == [0]


def test_a_trackers_own_result_is_untouched():
    result = _straight_result()
    truth = curation.to_groundtruth(result, _status_only(result))
    assert sorted(truth.points["track_id"].unique()) == [0]


def test_a_carried_point_on_an_unreviewed_track_still_blocks_export(tmp_path):
    # The moved point is on track 2, which nobody verifies; track 1 is verified.
    base = _reopen(
        tmp_path,
        _straight_result(),
        [
            {"op": "move_point", "track_id": 2, "frame": 3, "y_px": 62.0, "x_px": 24.0},
            {"op": "verify_track", "track_id": 1},
        ],
        "v1.json",
        legacy=False,
    )
    with pytest.raises(ValueError, match="in an earlier curation pass"):
        curation.to_groundtruth(base, _status_only(base))

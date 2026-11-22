"""Two id-minting operations in one ``add_operations`` call get distinct ids.

With the in-request id set
not updated, the second split or ``new_track`` of one request took the id the
first had just minted and the call failed with an internal error. No test sent
two id-minting operations in one call.
"""

from __future__ import annotations

from mtrack import curation

from test_curation import _straight_result  # noqa: E402

PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"


def test_two_splits_in_one_request_mint_two_ids():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        result,
        log,
        [
            {"op": "split_track", "track_id": 0, "at_frame": 6},
            {"op": "split_track", "track_id": 2, "at_frame": 6},
        ],
        author=PERSON,
        at=T0,
    )
    assert [op["new_track_id"] for op in edit.added] == [4, 5]


def test_two_new_tracks_in_one_request_mint_two_ids():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        result,
        log,
        [
            {"op": "new_track", "frame": 2, "y_px": 105.0, "x_px": 30.0},
            {"op": "new_track", "frame": 2, "y_px": 115.0, "x_px": 30.0},
        ],
        author=PERSON,
        at=T0,
    )
    assert [op["new_track_id"] for op in edit.added] == [4, 5]

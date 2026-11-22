"""The ``human_curated`` message says which per-track statistics were recomputed.

It must not say "Per-track statistics were recomputed from the curated
points" for a status-only log, whose ``params.curation.statistics_provenance``
lists every track as preserved and none as recomputed.
"""

from __future__ import annotations

from mtrack import curation

from test_curation import _straight_result  # noqa: E402

PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"


def _message(ops, drop_rejected=False):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(result, log, ops, author=PERSON, at=T0)
    curated = curation.apply_curation(result, edit.document, drop_rejected=drop_rejected)
    provenance = curated.params["curation"]["statistics_provenance"]
    message = next(f.message for f in curated.flags if f.code == "human_curated")
    return message, provenance


def test_a_status_only_log_says_the_statistics_are_the_source_results():
    message, provenance = _message([{"op": "reject_track", "track_id": 1}])
    assert provenance["recomputed_track_ids"] == []
    assert len(provenance["preserved_source_track_ids"]) == 4
    assert "recomputed" not in message
    assert (
        "Per-track statistics are the source result's for every track in this "
        "table;"
    ) in message


def test_a_geometry_edit_names_how_many_tracks_were_recomputed():
    message, provenance = _message(
        [
            {"op": "move_point", "track_id": 1, "frame": 5, "y_px": 39.0, "x_px": 30.0},
            {"op": "reject_track", "track_id": 2},
        ]
    )
    assert provenance["recomputed_track_ids"] == [1]
    assert (
        "Per-track statistics were recomputed for the 1 track(s) whose points "
        "changed or that had none in the source result, and kept from the "
        "source result for the other 3;"
    ) in message


def test_an_edited_track_that_is_gone_is_not_described_as_unchanged():
    # The moved track is rejected and dropped, so nothing in the table was
    # recomputed, but an operation did change a track's points.
    message, provenance = _message(
        [
            {"op": "move_point", "track_id": 1, "frame": 5, "y_px": 39.0, "x_px": 30.0},
            {"op": "reject_track", "track_id": 1},
        ],
        drop_rejected=True,
    )
    assert provenance["recomputed_track_ids"] == []
    assert "no operation changed" not in message
    assert (
        "Per-track statistics are the source result's for every track in this "
        "table;"
    ) in message

"""Refuse assistant operations that reverse a person's verdict or delete a track's last
point. Check ``restore_track``, ``unverify_track``, ``verify_track`` on a
human-rejected track, ``reject_track`` on a human-verified track and last-point
``delete_point``.
"""

from __future__ import annotations

import pytest

from mtrack import curation
from mtrack.io import read_result, write_result

from test_curation import N_FRAMES, _straight_result  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
T1 = "2026-11-13T09:01:00Z"
T2 = "2026-11-13T09:02:00Z"
TID = 1

OVERRIDES = {
    "verify_track": ("unverify_track", "reject_track"),
    "reject_track": ("restore_track", "verify_track"),
}


def _judged(tmp_path, verdict, how, author=PERSON):
    """``(base result, log)`` in which track 1 carries ``verdict``."""
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        result, log, [{"op": verdict, "track_id": TID}], author=author, at=T0
    )
    if how == "log":
        return result, edit.document
    path = tmp_path / "curated.v1.json"
    write_result(curation.apply_curation(result, edit.document), path)
    reopened = read_result(path)
    return reopened, curation.new_curation(reopened, curator="A Curator", created_at=T1)


def _measured(result, log):
    curated = curation.apply_curation(result, log)
    stats = curated.track_stats.set_index("track_id")
    return (
        str(stats.loc[TID, "status"]) if TID in stats.index else "gone",
        curation.replay(result, log).review_sets()["needs_human_review_track_ids"],
        int(curated.summary["curation_scopes"]["non_rejected"]["n_tracks"]),
    )


@pytest.mark.parametrize("how", ["log", "seeded"])
@pytest.mark.parametrize(
    "verdict,op",
    [(verdict, op) for verdict, ops in OVERRIDES.items() for op in ops],
)
def test_an_assistant_cannot_reverse_a_persons_verdict(tmp_path, how, verdict, op):
    result, log = _judged(tmp_path, verdict, how)
    before = _measured(result, log)
    status = "verified" if verdict == "verify_track" else "rejected"
    assert before[0] == status

    with pytest.raises(curation.CurationEditError) as caught:
        curation.add_operations(
            result, log, [{"op": op, "track_id": TID}], author=ASSISTANT, at=T2
        )
    assert str(caught.value) == (
        f"operations[0] ({op} track {TID}): track {TID} is {status} by a person, "
        "and an assistant may not reverse a person's verdict. Ask the person to "
        "make this change in the viewer."
    )
    # The refusal appends nothing, so the measurements stay the person's.
    assert _measured(result, log) == before


@pytest.mark.parametrize("how", ["log", "seeded"])
@pytest.mark.parametrize(
    "verdict,op",
    [(verdict, op) for verdict, ops in OVERRIDES.items() for op in ops],
)
def test_a_person_still_reverses_a_persons_verdict(tmp_path, how, verdict, op):
    result, log = _judged(tmp_path, verdict, how)
    edit = curation.add_operations(
        result, log, [{"op": op, "track_id": TID}], author=PERSON, at=T2
    )
    expected = {
        "unverify_track": "unreviewed",
        "restore_track": "unreviewed",
        "reject_track": "rejected",
        "verify_track": "verified",
    }[op]
    status, pending, _ = _measured(result, edit.document)
    assert status == expected
    assert pending == []


@pytest.mark.parametrize("how", ["log", "seeded"])
def test_an_assistant_may_withdraw_its_own_rejection(tmp_path, how):
    result, log = _judged(tmp_path, "reject_track", how, author=ASSISTANT)
    assert _measured(result, log)[1] == [TID]
    restored = curation.add_operations(
        result, log, [{"op": "restore_track", "track_id": TID}], author=ASSISTANT, at=T2
    )
    assert _measured(result, restored.document) == ("unreviewed", [], 4)
    proposed = curation.add_operations(
        result, log, [{"op": "verify_track", "track_id": TID}], author=ASSISTANT, at=T2
    )
    # A proposal over the assistant's own rejection still waits for a person.
    assert _measured(result, proposed.document) == ("unreviewed", [TID], 4)


@pytest.mark.parametrize("how", ["log", "seeded"])
def test_an_assistant_may_withdraw_its_own_proposal(tmp_path, how):
    result, log = _judged(tmp_path, "verify_track", how, author=ASSISTANT)
    assert _measured(result, log) == ("unreviewed", [TID], 4)
    edit = curation.add_operations(
        result, log, [{"op": "unverify_track", "track_id": TID}], author=ASSISTANT, at=T2
    )
    assert _measured(result, edit.document) == ("unreviewed", [], 4)
    rejected = curation.add_operations(
        result, log, [{"op": "reject_track", "track_id": TID}], author=ASSISTANT, at=T2
    )
    assert _measured(result, rejected.document) == ("rejected", [TID], 3)


def test_an_assistant_still_judges_a_track_no_person_judged():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    for op, status, n in (("verify_track", "unreviewed", 4), ("reject_track", "rejected", 3)):
        edit = curation.add_operations(
            result, log, [{"op": op, "track_id": TID}], author=ASSISTANT, at=T1
        )
        assert _measured(result, edit.document) == (status, [TID], n)


@pytest.mark.parametrize("verdict", [None, "verify_track", "reject_track"])
def test_an_assistant_cannot_delete_a_tracks_last_point(tmp_path, verdict):
    if verdict is None:
        result = _straight_result()
        log = curation.new_curation(result, curator="A Curator", created_at=T0)
    else:
        result, log = _judged(tmp_path, verdict, "log")
    before = _measured(result, log)
    every_point = [
        {"op": "delete_point", "track_id": TID, "frame": f} for f in range(N_FRAMES)
    ]
    with pytest.raises(curation.CurationEditError) as caught:
        curation.add_operations(result, log, every_point, author=ASSISTANT, at=T2)
    assert caught.value.index == N_FRAMES - 1
    assert str(caught.value) == (
        f"operations[{N_FRAMES - 1}] (delete_point track {TID}): frame "
        f"{N_FRAMES - 1} is the last point of track {TID}, and deleting it would "
        "remove the track with nothing left for a person to review. "
        + (
            "It is already rejected, which keeps it out of the measurements."
            if verdict == "reject_track"
            else "Use reject_track instead."
        )
    )
    assert _measured(result, log) == before
    # Every point but the last is an ordinary edit that waits for a person.
    edit = curation.add_operations(result, log, every_point[:-1], author=ASSISTANT, at=T2)
    status, pending, _ = _measured(result, edit.document)
    assert status in ("unreviewed", "rejected") and pending == [TID]


def test_an_assistant_cannot_delete_the_one_point_of_a_track_it_created():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    made = curation.add_operations(
        result, log, [{"op": "new_track", "frame": 2, "y_px": 100.0, "x_px": 60.0}],
        author=ASSISTANT, at=T1,
    )
    new_id = made.added[0]["new_track_id"]
    with pytest.raises(curation.CurationEditError, match="Use reject_track instead"):
        curation.add_operations(
            result, made.document,
            [{"op": "delete_point", "track_id": new_id, "frame": 2}],
            author=ASSISTANT, at=T2,
        )


def test_a_person_may_still_delete_a_tracks_last_point():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    every_point = [
        {"op": "delete_point", "track_id": TID, "frame": f} for f in range(N_FRAMES)
    ]
    edit = curation.add_operations(result, log, every_point, author=PERSON, at=T1)
    assert _measured(result, edit.document) == ("gone", [], 3)

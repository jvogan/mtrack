"""An assistant may not lift a person's rejection in two steps.

Replay makes a merged track's rejection the assistant's when an assistant
merges a track a person rejected with one no person rejected. A later
``restore_track`` or ``verify_track`` by the assistant was then accepted,
which put the points the person rejected back into the measurements.
``add_operations`` now refuses that merge. Replay is unchanged, so a
hand-written log that holds such a merge still loads.

A person's own merge of their rejection with an assistant's rejection also
gives replay's verdict to the assistant; authoring still treats it as the
person's. The other two-step routes are pinned here too: a split keeps the
person's rejection on both halves; an assistant's geometry edit on a track a person
verified drops the verification but leaves the track waiting for a person.
"""

from __future__ import annotations

import pytest

from mtrack import cli, curation
from mtrack.io import read_result, write_result

from test_curation import _straight_result  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
T1 = "2026-11-13T09:01:00Z"


def _add(result, log, ops, author):
    return curation.add_operations(result, log, ops, author=author, at=T0).document


def _split_and_reject(tmp_path=None):
    """Track 1 holds frames 0-5 and is rejected by a person; track 4 holds 6-11."""
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(result, log, [{"op": "split_track", "track_id": 1, "at_frame": 6}], PERSON)
    log = _add(result, log, [{"op": "reject_track", "track_id": 1}], PERSON)
    if tmp_path is None:
        return result, log
    path = tmp_path / "curated.v1.json"
    write_result(curation.apply_curation(result, log), path)
    reopened = read_result(path)
    return reopened, curation.new_curation(reopened, curator="A Curator", created_at=T1)


def _n_measured(result, log):
    curated = curation.apply_curation(result, log)
    return int(curated.summary["curation_scopes"]["non_rejected"]["n_tracks"])


@pytest.mark.parametrize("reopened", [False, True], ids=["log", "reopened"])
@pytest.mark.parametrize("into, other", [(1, 4), (4, 1)])
def test_an_assistant_merge_of_a_persons_rejection_with_another_track_is_refused(
    tmp_path, reopened, into, other
):
    result, log = _split_and_reject(tmp_path if reopened else None)
    before = _n_measured(result, log)
    with pytest.raises(curation.CurationEditError) as caught:
        _add(result, log, [{"op": "merge_tracks", "track_id": into, "from_track_id": other}], ASSISTANT)
    assert str(caught.value) == (
        f"operations[0] (merge_tracks track {into}): track 1 is rejected by a "
        f"person and track 4 is not, so the merged track's rejection would "
        f"become an assistant's, and an assistant may not take over a person's "
        f"verdict. Ask the person to make this merge in the viewer."
    )
    assert _n_measured(result, log) == before


@pytest.mark.parametrize("then", ["restore_track", "verify_track"])
def test_merge_then_restore_in_one_request_appends_nothing(then):
    result, log = _split_and_reject()
    with pytest.raises(curation.CurationEditError, match="take over a person's verdict"):
        _add(
            result,
            log,
            [
                {"op": "merge_tracks", "track_id": 1, "from_track_id": 4},
                {"op": then, "track_id": 1},
            ],
            ASSISTANT,
        )


def test_an_assistant_rejection_of_the_other_track_does_not_open_the_merge():
    result, log = _split_and_reject()
    log = _add(result, log, [{"op": "reject_track", "track_id": 4}], ASSISTANT)
    with pytest.raises(curation.CurationEditError, match="take over a person's verdict"):
        _add(result, log, [{"op": "merge_tracks", "track_id": 1, "from_track_id": 4}], ASSISTANT)


def test_a_new_track_merged_into_a_persons_rejection_is_refused():
    result, log = _split_and_reject()
    log = _add(result, log, [{"op": "delete_point", "track_id": 4, "frame": 8}], PERSON)
    log = _add(result, log, [{"op": "new_track", "frame": 8, "y_px": 40.0, "x_px": 39.0}], ASSISTANT)
    new_id = max(curation.replay(result, log).tracks)
    with pytest.raises(curation.CurationEditError, match="take over a person's verdict"):
        _add(result, log, [{"op": "merge_tracks", "track_id": 1, "from_track_id": new_id}], ASSISTANT)


def test_merging_two_tracks_a_person_rejected_keeps_the_persons_rejection():
    result, log = _split_and_reject()
    log = _add(result, log, [{"op": "reject_track", "track_id": 4}], PERSON)
    log = _add(result, log, [{"op": "merge_tracks", "track_id": 4, "from_track_id": 1}], ASSISTANT)
    with pytest.raises(curation.CurationEditError, match="may not reverse a person's verdict"):
        _add(result, log, [{"op": "restore_track", "track_id": 4}], ASSISTANT)


def test_a_persons_own_merge_is_unchanged_and_replay_still_loads_the_assistant_merge():
    result, log = _split_and_reject()
    merged = _add(result, log, [{"op": "merge_tracks", "track_id": 1, "from_track_id": 4}], PERSON)
    assert curation.replay(result, merged).status_of(1) == "rejected"
    # The same merge written by hand with an assistant author still replays.
    by_hand = dict(merged)
    by_hand["operations"] = [dict(op) for op in merged["operations"]]
    by_hand["operations"][-1]["author"] = dict(ASSISTANT)
    state = curation.replay(result, by_hand)
    assert state.problems == []
    assert state.status_of(1) == "rejected"


@pytest.mark.parametrize("then", ["restore_track", "verify_track", "split_then_restore"])
def test_a_persons_merge_with_an_assistant_rejection_stays_the_persons(then):
    # Replay gives the merged rejection to the assistant, because one input
    # was the assistant's; the person's rejection inside it still holds.
    result, log = _split_and_reject()
    log = _add(result, log, [{"op": "reject_track", "track_id": 4}], ASSISTANT)
    log = _add(result, log, [{"op": "merge_tracks", "track_id": 1, "from_track_id": 4}], PERSON)
    state = curation.replay(result, log)
    assert state.status_of(1) == "rejected"
    assert state.verdict_author[1] == "assistant"
    if then == "split_then_restore":
        log = _add(result, log, [{"op": "split_track", "track_id": 1, "at_frame": 6}], ASSISTANT)
        ops = [{"op": "restore_track", "track_id": max(curation.replay(result, log).tracks)}]
    else:
        ops = [{"op": then, "track_id": 1}]
    with pytest.raises(curation.CurationEditError, match="may not reverse a person's verdict"):
        _add(result, log, ops, ASSISTANT)
    # The person can still lift it.
    restored = _add(result, log, [{"op": "restore_track", "track_id": 1}], PERSON)
    assert curation.replay(result, restored).status_of(1) == "unreviewed"


def test_a_split_keeps_the_persons_rejection_on_both_halves():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(result, log, [{"op": "reject_track", "track_id": 1}], PERSON)
    log = _add(result, log, [{"op": "split_track", "track_id": 1, "at_frame": 6}], ASSISTANT)
    for half in (1, 4):
        with pytest.raises(curation.CurationEditError, match="may not reverse a person's verdict"):
            _add(result, log, [{"op": "restore_track", "track_id": half}], ASSISTANT)


def test_an_assistant_edit_of_a_verified_track_leaves_it_waiting_for_a_person():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(result, log, [{"op": "verify_track", "track_id": 1}], PERSON)
    log = _add(
        result, log, [{"op": "move_point", "track_id": 1, "frame": 3, "y_px": 37.0, "x_px": 24.0}], ASSISTANT
    )
    log = _add(result, log, [{"op": "reject_track", "track_id": 1}], ASSISTANT)
    for step in (log, _add(result, log, [{"op": "restore_track", "track_id": 1}], ASSISTANT)):
        pending = curation.replay(result, step).review_sets()["needs_human_review_track_ids"]
        assert pending == [1]


def test_apply_curation_prints_the_verdict_counts_the_result_carries(tmp_path, capsys):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    log = _add(result, log, [{"op": "reject_track", "track_id": 1}], PERSON)
    log = _add(result, log, [{"op": "verify_track", "track_id": 2}], ASSISTANT)
    # A writer that ignores the operation's author records the proposal.
    log = dict(log, track_status={"1": "rejected", "2": "verified"})
    result_path, log_path, out_path = (
        tmp_path / "base.json",
        tmp_path / "edits.json",
        tmp_path / "curated.json",
    )
    write_result(result, result_path)
    curation.write_curation(log, log_path)
    assert cli.main(
        ["apply-curation", str(result_path), str(log_path), "-o", str(out_path), "--permissive"]
    ) == 0
    printed = capsys.readouterr().out
    written = read_result(out_path).qc["curation"]
    assert written["n_verified"] == 0
    assert "tracks verified:" not in printed
    assert "  tracks rejected: 1\n" in printed

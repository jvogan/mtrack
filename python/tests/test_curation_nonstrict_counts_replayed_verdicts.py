"""Non-strict replay counts the verdicts the operations produce.

Counted from the log's stored ``track_status`` map instead, an assistant's
proposal that a writer recorded as "verified" would be reported in
``human_curated`` as "1 track(s) are verified by a person" while the replay
leaves that track unreviewed. The result also says when the map disagrees.
"""

from __future__ import annotations

import copy

import pytest

from mtrack import curation

from test_curation import _straight_result  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"


def _proposal_recorded_as_verified():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        result,
        log,
        [{"op": "reject_track", "track_id": 1}],
        author=PERSON,
        at=T0,
    )
    edit = curation.add_operations(
        result,
        edit.document,
        [{"op": "verify_track", "track_id": 2}],
        author=ASSISTANT,
        at=T0,
    )
    doc = copy.deepcopy(edit.document)
    assert doc["track_status"] == {"1": "rejected"}
    # A writer that ignores the operation's author records the proposal.
    doc["track_status"] = {"1": "rejected", "2": "verified"}
    return result, doc


def test_nonstrict_replay_counts_the_replayed_verdicts_not_the_declared_map():
    result, doc = _proposal_recorded_as_verified()
    with pytest.raises(ValueError, match="does not match the verdicts"):
        curation.apply_curation(result, doc)

    curated = curation.apply_curation(result, doc, strict=False)
    status = curated.track_stats.set_index("track_id")["status"]
    assert status[2] == "unreviewed"
    assert curated.qc["curation"]["n_verified"] == 0
    assert curated.qc["curation"]["n_rejected"] == 1
    message = next(f.message for f in curated.flags if f.code == "human_curated")
    assert "0 track(s) are verified by a person and 1 are rejected" in message

    inconsistent = [f for f in curated.flags if f.code == "curation_log_inconsistent"]
    assert len(inconsistent) == 1
    assert inconsistent[0].level == "warn"
    assert inconsistent[0].message == (
        "The log's track verdicts disagree with its steps; check the log before "
        "using them. "
        "The log's track_status map disagrees with the verdicts its operations "
        "produce (declared but not replayed: {2: 'verified'}; replayed but not "
        "declared: {}). The statuses and verdict counts here come from the "
        "operations."
    )


@pytest.mark.parametrize("strict", [True, False])
def test_a_persons_verification_counts_on_both_paths(strict):
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(
        result, log, [{"op": "verify_track", "track_id": 2}], author=PERSON, at=T0
    )
    curated = curation.apply_curation(result, edit.document, strict=strict)
    assert curated.qc["curation"]["n_verified"] == 1


def test_a_consistent_log_raises_no_inconsistency_under_nonstrict_replay():
    result, doc = _proposal_recorded_as_verified()
    doc["track_status"] = {"1": "rejected"}
    curated = curation.apply_curation(result, doc, strict=False)
    assert "curation_log_inconsistent" not in [f.code for f in curated.flags]
    assert curated.qc["curation"]["n_rejected"] == 1

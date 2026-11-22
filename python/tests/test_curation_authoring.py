"""An assistant can author operations on a person's request. Its verification is a
proposal and does not enter ground truth. Its rejection excludes the track from
measurements while it awaits a person's decision. Geometry edits require a fresh human
verification.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mtrack import curation, viewer
from mtrack.io import read_result, write_result
from mtrack.link import track_statistics
from mtrack.regions import assign_regions

from test_curation import (  # noqa: E402 - shared fixtures, same directory
    VIEWER_LOG,
    _nonoverlapping_two_track_result,
    _straight_result,
)

REPO = Path(__file__).resolve().parents[2]
ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "Jane Doe"}
T0 = "2026-11-11T09:00:00Z"
T1 = "2026-11-11T09:01:00Z"
T2 = "2026-11-11T09:02:00Z"


def _new_log(result=None, curator="Jane Doe"):
    result = result if result is not None else _straight_result()
    return curation.new_curation(result, curator=curator, created_at=T0)


def _by_assistant(result, log, *ops, at=T1, **kw):
    return curation.add_operations(result, log, list(ops), author=ASSISTANT, at=at, **kw)


def _by_person(result, log, *ops, at=T2, **kw):
    return curation.add_operations(result, log, list(ops), author=PERSON, at=at, **kw)


def _status(result, log, track_id):
    curated = curation.apply_curation(result, log)
    row = curated.track_stats[curated.track_stats["track_id"] == track_id]
    return str(row["status"].iloc[0])


# --------------------------------------------------------------------------
# backward compatibility
# --------------------------------------------------------------------------


def test_a_log_without_authors_reads_as_the_curators_and_keeps_its_provenance_shape():
    result = _straight_result()
    summary = curation.curation_summary(VIEWER_LOG)
    assert summary["n_operations_human"] == len(VIEWER_LOG["operations"])
    assert summary["n_operations_assistant"] == 0

    curated = curation.apply_curation(result, VIEWER_LOG)
    assert "authorship" not in curated.params["curation"]
    assert "rejected_by_assistant_unconfirmed" not in curated.summary["curation_scopes"]
    assert curated.qc["curation"]["n_needs_human_review"] == 0
    codes = [flag.code for flag in curated.flags]
    assert curation.ASSISTANT_REVIEW_FLAG not in codes
    message = next(f.message for f in curated.flags if f.code == "human_curated")
    assert message.split(". ", 1)[1].startswith(
        "5 manual curation operation(s) were replayed onto this result "
        "(1 track(s) verified, 1 rejected). Per-track statistics"
    )
    cover = curation.coverage(curated)
    assert "verdict_population" not in cover
    assert not cover["note"].endswith("awaits a person.")


def test_a_curated_fixture_reopened_as_a_base_carries_no_assistant_state():
    base = read_result(REPO / "connector" / "fixtures" / "curated-unknown-count.v1.json")
    state = curation._base_state(base)
    assert state.verdict_author == {}
    assert not state.assistant_proposed and not state.assistant_changed

    first = int(base.points["track_id"].min())
    log = curation.new_curation(base, curator="Jane Doe", created_at=T0)
    edit = _by_assistant(base, log, {"op": "reject_track", "track_id": first})
    curated = curation.apply_curation(base, edit.document)
    authorship = curated.params["curation"]["authorship"]
    assert authorship["assistant_rejected_unconfirmed_track_ids"] == [first]


def test_new_curation_matches_the_viewer_document_shape():
    log = _new_log()
    assert list(log) == [
        "schema",
        "mtrack_version",
        "created_at",
        "curator",
        "source_result",
        "operations",
        "track_status",
        "summary",
    ]
    assert log["created_at"] == T0
    with pytest.raises(ValueError, match="UTC ISO-8601"):
        curation.new_curation(_straight_result(), created_at="11/11/2026")


def test_validate_accepts_an_author_and_a_selection_record():
    log = deepcopy(VIEWER_LOG)
    log["operations"][0]["author"] = {"kind": "assistant", "name": "Claude"}
    log["operations"][0]["selection"] = {
        "batch": 1,
        "criterion": "frame_span_below",
        "parameters": {"frames": 5},
        "observed": {"frame_span": 3},
    }
    curation.validate_curation(log)


@pytest.mark.parametrize(
    "author,match",
    [
        ("Claude", "must be an object"),
        ({"kind": "assistant"}, "author.name"),
        ({"kind": "robot", "name": "R2"}, "author.kind"),
        ({"kind": "assistant", "name": "  "}, "author.name"),
        ({"kind": "assistant", "name": "x" * 201}, "limit is 200"),
        ({"kind": "assistant", "name": "Claude", "model": "x"}, "unknown key"),
    ],
    ids=["string", "no-name", "bad-kind", "blank-name", "long-name", "extra-key"],
)
def test_validate_refuses_an_author_it_cannot_attribute(author, match):
    log = deepcopy(VIEWER_LOG)
    log["operations"][0]["author"] = author
    with pytest.raises(ValueError, match=match):
        curation.validate_curation(log)


@pytest.mark.parametrize(
    "selection,match",
    [
        ([1], "must be an object"),
        ({"batch": 0, "criterion": "c", "parameters": {}}, "batch"),
        ({"batch": True, "criterion": "c", "parameters": {}}, "batch"),
        ({"batch": 1, "parameters": {}}, "criterion"),
        ({"batch": 1, "criterion": "c"}, "parameters"),
        ({"batch": 1, "criterion": "c", "parameters": []}, "must be an object"),
        ({"batch": 1, "criterion": "c", "parameters": {"a": [[1]]}}, "flat list"),
        ({"batch": 1, "criterion": "c", "parameters": {"a": float("nan")}}, "finite"),
        ({"batch": 1, "criterion": "c", "parameters": {}, "why": "x"}, "unknown key"),
    ],
    ids=[
        "list",
        "batch-zero",
        "batch-bool",
        "no-criterion",
        "no-parameters",
        "parameters-list",
        "nested-list",
        "nan",
        "extra-key",
    ],
)
def test_validate_refuses_a_malformed_selection_record(selection, match):
    log = deepcopy(VIEWER_LOG)
    log["operations"][0]["selection"] = selection
    with pytest.raises(ValueError, match=match):
        curation.validate_curation(log)


# --------------------------------------------------------------------------
# the rule: an assistant's edit is never a person's review
# --------------------------------------------------------------------------


def test_an_assistant_verification_is_a_proposal_and_stays_out_of_ground_truth():
    result = _straight_result()
    edit = _by_assistant(result, _new_log(), {"op": "verify_track", "track_id": 2})
    assert edit.document["track_status"] == {}
    assert edit.review["assistant_proposed_track_ids"] == [2]
    assert _status(result, edit.document, 2) == curation.STATUS_UNREVIEWED

    gt = curation.to_groundtruth(result, edit.document)
    assert gt.points.empty
    assert gt.params["n_assistant_proposed_excluded"] == 1
    assert gt.params["coverage"]["n_assistant_proposed"] == 1
    assert gt.params["coverage"]["verdict_population"] == "human_verdicts"
    document = curation.groundtruth_to_dict(gt)
    assert document["provenance"]["curation"]["authorship"][
        "assistant_proposed_track_ids"
    ] == [2]


def test_a_person_verifying_an_assistant_proposal_makes_it_ground_truth():
    result = _straight_result()
    proposed = _by_assistant(result, _new_log(), {"op": "verify_track", "track_id": 2})
    confirmed = _by_person(result, proposed.document, {"op": "verify_track", "track_id": 2})
    assert confirmed.review["needs_human_review_track_ids"] == []
    gt = curation.to_groundtruth(result, confirmed.document)
    assert sorted(gt.points["track_id"].unique()) == [2]
    assert gt.params["n_assistant_proposed_excluded"] == 0


@pytest.mark.parametrize(
    "change,changed_ids",
    [
        ({"op": "delete_point", "track_id": 2, "frame": 11}, [2]),
        ({"op": "split_track", "track_id": 2, "at_frame": 6}, [2, 4]),
    ],
    ids=["delete_point", "split_track"],
)
def test_an_assistant_change_undoes_a_persons_verification_until_they_verify_again(
    change, changed_ids
):
    result = _straight_result()
    verified = _by_person(result, _new_log(), {"op": "verify_track", "track_id": 2}, at=T1)
    assert sorted(curation.to_groundtruth(result, verified.document).points["track_id"].unique()) == [2]

    changed = _by_assistant(result, verified.document, change, at=T2)
    assert changed.review["assistant_changed_unreviewed_track_ids"] == changed_ids
    gt = curation.to_groundtruth(result, changed.document)
    assert gt.points.empty, "a person verified the trajectory before the change"
    assert gt.params["n_assistant_changed_excluded"] == len(changed_ids)

    reverified = curation.add_operations(
        result,
        changed.document,
        [{"op": "verify_track", "track_id": 2}],
        author=PERSON,
        at="2026-11-11T09:03:00Z",
    )
    assert 2 not in reverified.review["needs_human_review_track_ids"]
    assert 2 in set(curation.to_groundtruth(result, reverified.document).points["track_id"])


def test_an_assistant_merge_leaves_the_joined_track_for_a_person_to_verify():
    result = _nonoverlapping_two_track_result()
    log = _new_log(result)
    verified = _by_person(
        result, log, {"op": "verify_track", "track_id": 0}, {"op": "verify_track", "track_id": 1}, at=T1
    )
    merged = _by_assistant(
        result, verified.document, {"op": "merge_tracks", "track_id": 0, "from_track_id": 1}, at=T2
    )
    assert merged.review["assistant_changed_unreviewed_track_ids"] == [0]
    assert curation.to_groundtruth(result, merged.document).points.empty


def test_assistant_point_placement_is_never_exportable_as_ground_truth():
    result = _straight_result()
    edit = _by_assistant(
        result, _new_log(), {"op": "move_point", "track_id": 2, "frame": 3, "y_px": 62.0, "x_px": 24.5}
    )
    (op,) = edit.added
    assert op["point_source"] == "manual_raw"
    with pytest.raises(ValueError, match="source-resolution ground-truth export"):
        curation.to_groundtruth(result, edit.document)


def test_an_assistant_rejection_removes_the_track_and_says_so_until_a_person_confirms():
    result = _straight_result()
    edit = _by_assistant(result, _new_log(), {"op": "reject_track", "track_id": 1})
    curated = curation.apply_curation(result, edit.document)

    scopes = curated.summary["curation_scopes"]
    assert scopes["non_rejected"]["n_tracks"] == 3
    assert scopes["rejected_by_assistant_unconfirmed"]["n_tracks"] == 1
    assert curated.qc["curation"]["n_rejected_by_assistant_unconfirmed"] == 1
    assert curated.params["curation"]["authorship"][
        "assistant_rejected_unconfirmed_track_ids"
    ] == [1]
    flags = {flag.code: flag for flag in curated.flags}
    assert flags[curation.ASSISTANT_REVIEW_FLAG].level == "warn"
    assert "1 by an assistant" in flags["human_curated"].message
    cover = curation.coverage(curated)
    assert cover["n_rejected"] == 0 and cover["n_rejected_by_assistant_unconfirmed"] == 1
    assert cover["n_unreviewed"] == 4

    confirmed = _by_person(result, edit.document, {"op": "reject_track", "track_id": 1})
    curated = curation.apply_curation(result, confirmed.document)
    assert curation.ASSISTANT_REVIEW_FLAG not in {flag.code for flag in curated.flags}
    assert curated.qc["curation"]["n_rejected_by_assistant_unconfirmed"] == 0
    cover = curation.coverage(curated)
    assert cover["n_rejected"] == 1 and cover["n_unreviewed"] == 3
    assert cover["note"].endswith("no assistant decision on these tracks awaits a person.")


def test_a_complete_review_needs_a_person_behind_every_verdict():
    result = _straight_result()
    assistant = _by_assistant(
        result,
        _new_log(),
        {"op": "reject_track", "track_id": 0},
        {"op": "verify_track", "track_id": 1},
    )
    person = _by_person(
        result,
        assistant.document,
        {"op": "verify_track", "track_id": 2},
        {"op": "verify_track", "track_id": 3},
    )
    cover = curation.to_groundtruth(result, person.document).params["coverage"]
    assert cover["complete"] is False
    assert cover["n_unreviewed"] == 2

    confirmed = curation.add_operations(
        result,
        person.document,
        [{"op": "reject_track", "track_id": 0}, {"op": "verify_track", "track_id": 1}],
        author=PERSON,
        at="2026-11-11T09:03:00Z",
    )
    cover = curation.to_groundtruth(result, confirmed.document).params["coverage"]
    assert cover["complete"] is True
    assert (cover["n_verified"], cover["n_rejected"], cover["n_unreviewed"]) == (3, 1, 0)


def test_a_person_restoring_an_assistant_rejection_clears_it():
    result = _straight_result()
    rejected = _by_assistant(result, _new_log(), {"op": "reject_track", "track_id": 1})
    restored = _by_person(result, rejected.document, {"op": "restore_track", "track_id": 1})
    assert restored.review["needs_human_review_track_ids"] == []
    assert _status(result, restored.document, 1) == curation.STATUS_UNREVIEWED


def test_an_assistant_merge_that_spreads_a_rejection_is_attributed_to_the_assistant():
    result = _nonoverlapping_two_track_result()
    rejected = _by_person(result, _new_log(result), {"op": "reject_track", "track_id": 0}, at=T1)
    # add_operations refuses this merge, because the assistant could then lift
    # the person's rejection; replay of a log that holds it still attributes
    # the spread rejection to the assistant.
    with pytest.raises(curation.CurationEditError, match="take over a person's verdict"):
        _by_assistant(
            result, rejected.document, {"op": "merge_tracks", "track_id": 0, "from_track_id": 1}, at=T2
        )
    merged = _by_person(
        result, rejected.document, {"op": "merge_tracks", "track_id": 0, "from_track_id": 1}, at=T2
    ).document
    merged["operations"][-1]["author"] = {"kind": "assistant", "name": "Claude"}
    review = curation.replay(result, merged).review_sets()
    assert review["assistant_rejected_unconfirmed_track_ids"] == [0]


def test_an_assistant_rejection_survives_reopening_the_curated_result(tmp_path):
    result = _straight_result()
    edit = _by_assistant(result, _new_log(), {"op": "reject_track", "track_id": 1})
    path = tmp_path / "curated.json"
    write_result(curation.apply_curation(result, edit.document), path)
    reopened = read_result(path)

    second = curation.new_curation(reopened, curator="Jane Doe", created_at=T0)
    curated = curation.apply_curation(reopened, second)
    assert curated.params["curation"]["authorship"][
        "assistant_rejected_unconfirmed_track_ids"
    ] == [1]
    codes = [flag.code for flag in curated.flags]
    assert codes.count(curation.ASSISTANT_REVIEW_FLAG) == 1
    assert curation.needs_review(reopened, second)[
        "assistant_rejected_unconfirmed_track_ids"
    ] == [1]


def test_agreement_compares_human_verdicts_and_says_so():
    result = _straight_result()
    person = _by_person(result, _new_log(), {"op": "reject_track", "track_id": 1})
    assistant = _by_assistant(
        result,
        _new_log(),
        {"op": "reject_track", "track_id": 1},
        {"op": "verify_track", "track_id": 2},
    )
    report = curation.agreement(result, person.document, assistant.document)
    verdicts = report["verdicts"]
    assert verdicts["verdict_population"] == "human_verdicts"
    assert verdicts["n_assistant_verdicts_excluded"] == {"a": 0, "b": 2}
    assert verdicts["n_rated_by_both"] == 0
    assert report["note"].endswith("(0 in log a, 2 in log b).")

    plain = curation.agreement(result, person.document, person.document)
    assert "verdict_population" not in plain["verdicts"]


def test_a_viewer_that_ignores_authors_cannot_launder_a_proposal_through_the_status_map():
    result = _straight_result()
    edit = _by_assistant(result, _new_log(), {"op": "verify_track", "track_id": 2})
    resaved = deepcopy(edit.document)
    resaved["track_status"] = {"2": "verified"}
    with pytest.raises(ValueError, match=r"Track\(s\) \[2\] were verified only by an assistant"):
        curation.apply_curation(result, resaved)


# --------------------------------------------------------------------------
# authoring refusals
# --------------------------------------------------------------------------


def _refused(result, log, entry, match, *, author=ASSISTANT, index=0, **kw):
    with pytest.raises(curation.CurationEditError, match=match) as caught:
        curation.add_operations(result, log, [entry], author=author, at=T1, **kw)
    assert caught.value.index == index
    return caught.value


@pytest.mark.parametrize(
    "entry,match",
    [
        ({"op": "approve_track", "track_id": 1}, "unknown op 'approve_track'"),
        ({"op": "reject_track"}, "missing 'track_id'"),
        ({"op": "reject_track", "track_id": 1.7}, "not a whole number"),
        ({"op": "reject_track", "track_id": True}, "not a whole number"),
        ({"op": "reject_track", "track_id": 9}, r"track 9 does not exist.*Current track ids: 0, 1, 2, 3"),
        ({"op": "reject_track", "track_id": 1, "reason": "short"}, "unknown key"),
        ({"op": "add_point", "track_id": 1, "frame": 0, "y_px": 1, "x_px": 1,
          "point_source": "manual_snapped_to_source_pixels"}, "writes itself"),
        ({"op": "reject_track", "track_id": 1, "at": T0}, "writes itself"),
        ({"op": "reject_track", "track_id": 1, "author": PERSON}, "writes itself"),
        ({"op": "restore_track", "track_id": 1}, "is not rejected"),
        ({"op": "unverify_track", "track_id": 1}, "neither verified nor proposed"),
        ({"op": "split_track", "track_id": 0, "at_frame": 0}, "at or before the track's first frame"),
        ({"op": "split_track", "track_id": 0, "at_frame": 12}, "after the track's last frame"),
        ({"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 3}, "Omit new_track_id to take 4"),
        ({"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": -2}, "negative"),
        ({"op": "merge_tracks", "track_id": 0, "from_track_id": 0}, "merged with itself"),
        ({"op": "merge_tracks", "track_id": 0, "from_track_id": 1}, "overlap in time"),
        ({"op": "merge_tracks", "track_id": 0, "from_track_id": 7}, "track 7 does not exist"),
        ({"op": "delete_point", "track_id": 0, "frame": 40}, "no point at frame 40"),
        ({"op": "add_point", "track_id": 0, "frame": 12, "y_px": 5, "x_px": 5}, "outside the movie"),
        ({"op": "add_point", "track_id": 0, "frame": 3, "y_px": 5, "x_px": 5}, "already has a point"),
        ({"op": "move_point", "track_id": 0, "frame": 3, "y_px": 128.0, "x_px": 5}, r"outside the image \(0 to 127 px\)"),
        ({"op": "move_point", "track_id": 0, "frame": 3, "y_px": -0.5, "x_px": 5}, "outside the image"),
        ({"op": "move_point", "track_id": 0, "frame": 3, "y_px": float("nan"), "x_px": 5}, "not a finite pixel coordinate"),
        ({"op": "move_point", "track_id": 0, "frame": 3, "x_px": 5}, "missing 'y_px'"),
        ({"op": "move_point", "track_id": 0, "frame": 3, "y_px": 13.5, "x_px": 24.0}, "would not change it"),
        ({"op": "move_point", "track_id": 0, "frame": 40, "y_px": 5, "x_px": 5}, "no point at frame 40"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_each_request_the_viewer_would_refuse_is_refused_with_its_reason(entry, match):
    _refused(_straight_result(), _new_log(), entry, match)


@pytest.mark.parametrize(
    "first,second,author,match",
    [
        ("reject_track", "reject_track", ASSISTANT, "already rejected by an assistant"),
        ("reject_track", "reject_track", PERSON, r"already rejected$"),
        ("verify_track", "verify_track", PERSON, r"already verified$"),
    ],
)
def test_a_verdict_operation_that_changes_nothing_is_refused(first, second, author, match):
    result = _straight_result()
    log = curation.add_operations(
        result, _new_log(), [{"op": first, "track_id": 1}], author=author, at=T1
    ).document
    _refused(result, log, {"op": second, "track_id": 1}, match, author=author)


def test_an_assistant_cannot_add_its_verification_to_a_persons():
    result = _straight_result()
    log = _by_person(result, _new_log(), {"op": "verify_track", "track_id": 1}).document
    _refused(result, log, {"op": "verify_track", "track_id": 1}, "already verified by a person")
    proposed = _by_assistant(result, _new_log(), {"op": "verify_track", "track_id": 1}).document
    _refused(result, proposed, {"op": "verify_track", "track_id": 1}, "already proposed")


def test_a_split_cannot_reuse_an_id_a_merge_consumed():
    result = _nonoverlapping_two_track_result()
    merged = _by_person(
        result, _new_log(result), {"op": "merge_tracks", "track_id": 0, "from_track_id": 1}
    ).document
    _refused(
        result,
        merged,
        {"op": "split_track", "track_id": 0, "at_frame": 4, "new_track_id": 1},
        "existed earlier",
    )
    edit = _by_assistant(result, merged, {"op": "split_track", "track_id": 0, "at_frame": 4})
    assert edit.added[0]["new_track_id"] == 2


def test_operations_are_checked_in_order_against_the_log_so_far():
    result = _straight_result()
    deletes = [{"op": "delete_point", "track_id": 0, "frame": f} for f in range(1, 12)]
    with pytest.raises(curation.CurationEditError, match="has one point") as caught:
        curation.add_operations(
            result,
            _new_log(),
            deletes + [{"op": "split_track", "track_id": 0, "at_frame": 5}],
            author=ASSISTANT,
            at=T1,
        )
    assert caught.value.index == 11


@pytest.mark.parametrize(
    "kwargs,operations,match",
    [
        ({"author": {"kind": "robot", "name": "R"}}, [{"op": "reject_track", "track_id": 1}], "author.kind"),
        ({"author": ASSISTANT, "at": "now"}, [{"op": "reject_track", "track_id": 1}], "UTC ISO-8601"),
        ({"author": ASSISTANT, "at": "2026-02-30T00:00:00Z"}, [{"op": "reject_track", "track_id": 1}], "real date"),
        ({"author": ASSISTANT}, [], "nothing to append"),
        ({"author": ASSISTANT}, {"op": "reject_track", "track_id": 1}, "must be a list"),
        ({"author": ASSISTANT}, ["reject 1"], "is not an object"),
    ],
    ids=["author", "at-format", "at-date", "empty", "not-list", "not-object"],
)
def test_a_malformed_request_is_refused_whole(kwargs, operations, match):
    with pytest.raises(curation.CurationEditError, match=match):
        curation.add_operations(_straight_result(), _new_log(), operations, **kwargs)


def test_a_log_for_another_result_or_an_inconsistent_log_is_not_extended():
    result = _straight_result()
    other = _straight_result(n_tracks=3)
    with pytest.raises(curation.CurationEditError, match="does not match the tracking result"):
        _by_assistant(result, _new_log(other), {"op": "reject_track", "track_id": 1})

    unidentified = _new_log()
    unidentified["source_result"]["result_id"] = None
    with pytest.raises(curation.CurationEditError, match="has no result_id"):
        _by_assistant(result, unidentified, {"op": "reject_track", "track_id": 1})

    broken = _new_log()
    broken["operations"] = [{"op": "reject_track", "track_id": 40, "at": T0}]
    with pytest.raises(curation.CurationEditError, match="do not apply"):
        _by_assistant(result, broken, {"op": "reject_track", "track_id": 1})

    hand_set = _new_log()
    hand_set["track_status"] = {"2": "verified"}
    with pytest.raises(curation.CurationEditError, match="track_status does not match"):
        _by_assistant(result, hand_set, {"op": "reject_track", "track_id": 1})


# --------------------------------------------------------------------------
# append-only, determinism, replay equivalence
# --------------------------------------------------------------------------


def test_extending_a_viewer_log_preserves_every_earlier_operation_and_field():
    result = _straight_result()
    before = deepcopy(VIEWER_LOG)
    edit = _by_assistant(result, VIEWER_LOG, {"op": "reject_track", "track_id": 3})
    assert VIEWER_LOG == before, "the input document was modified"
    document = edit.document
    n = len(before["operations"])
    assert document["operations"][:n] == before["operations"]
    assert document["operations"][n:] == list(edit.added)
    for key in ("schema", "mtrack_version", "created_at", "curator", "source_result"):
        assert document[key] == before[key]
    assert document["summary"]["n_operations_undone"] == 2
    assert document["summary"]["n_operations"] == n + 1
    assert all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in document["summary"].values()
    ), "the connector's save validator accepts numbers only in summary"
    curation.apply_curation(result, document)


def test_the_same_request_writes_the_same_bytes(tmp_path):
    result = _straight_result()
    request = [
        {"op": "reject_track", "track_id": 1},
        {"op": "split_track", "track_id": 0, "at_frame": 6},
        {"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5},
        {"op": "reject_track", "select": {"criterion": "frame_span_below", "parameters": {"frames": 7}}},
    ]
    paths = []
    for name in ("a.json", "b.json"):
        edit = curation.add_operations(result, _new_log(), deepcopy(request), author=ASSISTANT, at=T1)
        paths.append(curation.write_curation(edit.document, tmp_path / name))
    assert paths[0].read_bytes() == paths[1].read_bytes()


def test_without_a_fixed_time_only_the_timestamps_differ():
    result = _straight_result()
    request = [{"op": "reject_track", "track_id": 1}, {"op": "verify_track", "track_id": 2}]

    def stripped(document):
        document = deepcopy(document)
        document.pop("created_at")
        for op in document["operations"]:
            op.pop("at")
        return document

    first = curation.add_operations(result, curation.new_curation(result), request, author=ASSISTANT)
    second = curation.add_operations(result, curation.new_curation(result), request, author=ASSISTANT)
    assert stripped(first.document) == stripped(second.document)


def test_an_authored_log_replays_exactly_like_the_same_operations_written_by_hand():
    result = _straight_result()
    edit = _by_assistant(
        result,
        _new_log(),
        {"op": "reject_track", "track_id": 1},
        {"op": "split_track", "track_id": 0, "at_frame": 6},
        {"op": "delete_point", "track_id": 3, "frame": 11},
        {"op": "move_point", "track_id": 2, "frame": 3, "y_px": 61.9, "x_px": 24.2},
        {"op": "add_point", "track_id": 4, "frame": 5, "y_px": 14.0, "x_px": 30.0},
    )
    author = dict(ASSISTANT)
    by_hand = _new_log()
    by_hand["operations"] = [
        {"op": "reject_track", "track_id": 1, "at": T1, "author": author},
        {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 4,
         "at": T1, "author": author},
        {"op": "delete_point", "track_id": 3, "frame": 11, "y_px": 89.5, "x_px": 48.0,
         "at": T1, "author": author},
        {"op": "move_point", "track_id": 2, "frame": 3, "from_y_px": 61.5,
         "from_x_px": 24.0, "y_px": 61.9, "x_px": 24.2, "moved_px": 0.4472,
         "point_source": "manual_raw", "at": T1, "author": author},
        {"op": "add_point", "track_id": 4, "frame": 5, "y_px": 14.0, "x_px": 30.0,
         "raw_y_px": 14.0, "raw_x_px": 30.0, "snapped": False,
         "snap_distance_px": 0.0, "point_source": "manual_raw", "at": T1,
         "author": author},
    ]
    by_hand["track_status"] = {"1": "rejected"}
    assert edit.document["operations"] == by_hand["operations"]

    authored = curation.apply_curation(result, edit.document)
    written = curation.apply_curation(result, by_hand)
    pd.testing.assert_frame_equal(authored.points, written.points)
    pd.testing.assert_frame_equal(authored.track_stats, written.track_stats)
    assert authored.params["curation"]["authorship"] == written.params["curation"]["authorship"]


# --------------------------------------------------------------------------
# selections
# --------------------------------------------------------------------------


def test_a_selection_becomes_explicit_operations_that_record_their_criterion():
    result = _straight_result()
    split = _by_person(result, _new_log(), {"op": "split_track", "track_id": 0, "at_frame": 9}, at=T1)
    preview = curation.select_tracks(result, split.document, "frame_span_below", frames=5)
    assert preview["track_ids"] == [4]
    assert preview["observed"] == {"4": {"frame_span": 3}}

    edit = _by_assistant(
        result, split.document, {"op": "reject_track", "select": preview["select"]}, at=T2
    )
    (op,) = edit.added
    assert op == {
        "op": "reject_track",
        "track_id": 4,
        "at": T2,
        "author": ASSISTANT,
        "selection": {
            "batch": 1,
            "criterion": "frame_span_below",
            "parameters": {"frames": 5},
            "observed": {"frame_span": 3},
        },
    }
    again = _by_assistant(
        result,
        edit.document,
        {"op": "verify_track", "select": {"criterion": "n_points_below", "parameters": {"points": 12}}},
        at="2026-11-11T09:03:00Z",
    )
    assert {op["selection"]["batch"] for op in again.added} == {2}
    assert [op["track_id"] for op in again.added] == [0]
    assert again.skipped == (
        "verify_track track 4 (selection batch 2): track 4 is rejected, and a "
        "selection does not lift a rejection",
    )


@pytest.mark.parametrize(
    "verdict,op",
    [("verify_track", "reject_track"), ("reject_track", "restore_track"), ("verify_track", "unverify_track")],
)
def test_an_assistant_selection_does_not_override_a_persons_verdict(verdict, op):
    result = _straight_result()
    decided = _by_person(result, _new_log(), {"op": verdict, "track_id": 2}, at=T1)
    status = "verified" if verdict == "verify_track" else "rejected"
    request = {"op": op, "select": {"criterion": "n_points_below", "parameters": {"points": 13}}}
    try:
        edit = _by_assistant(result, decided.document, request, at=T2)
    except curation.CurationEditError as exc:
        # restore and unverify have nothing else to act on.
        assert str(exc).startswith("nothing to append: ")
        added, notes = [], str(exc)
    else:
        added, notes = [op["track_id"] for op in edit.added], " ".join(edit.skipped)
    assert 2 not in added
    assert (
        f"track 2 carries a person's verdict ({status}), and an assistant's "
        "selection does not override it"
    ) in notes
    # An explicit request is refused too: an assistant may not reverse a
    # person's verdict.
    with pytest.raises(curation.CurationEditError, match="may not reverse a person's verdict"):
        _by_assistant(result, decided.document, {"op": op, "track_id": 2}, at=T2)


def test_a_persons_selection_may_reject_tracks_they_verified():
    result = _straight_result()
    verified = _by_person(result, _new_log(), {"op": "verify_track", "track_id": 2}, at=T1)
    edit = _by_person(
        result,
        verified.document,
        {"op": "reject_track", "select": {"criterion": "n_points_below", "parameters": {"points": 13}}},
    )
    assert [op["track_id"] for op in edit.added] == [0, 1, 2, 3]
    assert edit.review["needs_human_review_track_ids"] == []


def test_a_selection_skips_tracks_already_in_the_requested_state():
    result = _straight_result()
    rejected = _by_person(result, _new_log(), {"op": "reject_track", "track_id": 2}, at=T1)
    edit = _by_assistant(
        result,
        rejected.document,
        {"op": "reject_track", "select": {"criterion": "n_points_below", "parameters": {"points": 13}}},
    )
    assert [op["track_id"] for op in edit.added] == [0, 1, 3]
    assert edit.skipped == (
        "reject_track track 2 (selection batch 1): track 2 is already rejected",
    )


def test_a_stale_preview_is_refused():
    result = _straight_result()
    preview = curation.select_tracks(result, _new_log(), "frame_span_below", frames=7)
    assert preview["track_ids"] == []
    split = _by_person(result, _new_log(), {"op": "split_track", "track_id": 0, "at_frame": 6}, at=T1)
    _refused(
        result,
        split.document,
        {"op": "reject_track", "select": preview["select"]},
        "now matches tracks 0, 4, not the expected none",
    )


def test_a_qc_selection_reads_the_named_check_and_skips_edited_tracks():
    result = _straight_result()
    result.qc["path_speed_unreliable_track_ids"] = [1, 3]
    moved = _by_person(
        result,
        _new_log(result),
        {"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5},
        at=T1,
    )
    preview = curation.select_tracks(
        result, moved.document, "qc_track_list", check="path_speed_unreliable_track_ids"
    )
    assert preview["track_ids"] == [1]
    assert preview["not_evaluated_track_ids"] == [3]
    edit = _by_assistant(result, moved.document, {"op": "reject_track", "select": preview["select"]}, at=T2)
    assert edit.added[0]["selection"]["parameters"] == {"check": "path_speed_unreliable_track_ids"}
    assert "observed" not in edit.added[0]["selection"]


def test_a_region_selection_reads_the_report_for_this_result():
    result = _straight_result()
    labels = np.zeros((result.source.height_px, result.source.width_px), dtype=np.int32)
    labels[0:30, :] = 1    # track 0 (y 12-17.5) lies inside region 1
    labels[50:80, :] = 2   # track 2 (y 60-65.5) lies inside region 2
    report = assign_regions(result, labels)
    log = _new_log()

    inside = curation.select_tracks(result, log, "region_membership", regions=report, membership="inside", region_ids=[1])
    assert inside["track_ids"] == [0]
    outside = curation.select_tracks(result, log, "region_membership", regions=report, membership="outside")
    assert outside["track_ids"] == [1, 3]
    assert outside["parameters"]["region_ids"] == [1, 2]
    assert outside["parameters"]["regions_report_id"] == report["report_id"]

    edit = _by_assistant(result, log, {"op": "reject_track", "select": outside["select"]}, regions=report)
    assert [op["selection"]["observed"]["region_status"] for op in edit.added] == ["unassigned", "unassigned"]

    other = assign_regions(_straight_result(n_tracks=3), labels)
    _refused(
        result,
        log,
        {"op": "reject_track", "select": {"criterion": "region_membership", "parameters": {"membership": "inside"}}},
        "its track ids would name other tracks",
        regions=other,
    )


@pytest.mark.parametrize(
    "entry,author,match",
    [
        ({"op": "reject_track", "select": {"criterion": "longest", "parameters": {}}}, ASSISTANT, "unknown criterion"),
        ({"op": "reject_track", "select": {"criterion": "frame_span_below", "parameters": {"frame": 5}}}, ASSISTANT, "missing frames; unknown frame"),
        ({"op": "reject_track", "select": {"criterion": "frame_span_below", "parameters": {"frames": 0}}}, ASSISTANT, ">= 1"),
        ({"op": "split_track", "select": {"criterion": "frame_span_below", "parameters": {"frames": 5}}}, ASSISTANT, "cannot be applied by selection"),
        ({"op": "verify_track", "select": {"criterion": "frame_span_below", "parameters": {"frames": 5}}}, PERSON, "a criterion does not review tracks"),
        ({"op": "reject_track", "track_id": 1, "select": {}}, ASSISTANT, "has exactly 'op' and 'select'"),
        ({"op": "reject_track", "select": {"criterion": "qc_track_list", "parameters": {"check": "low_snr"}}}, ASSISTANT, "not a per-track QC list"),
        ({"op": "reject_track", "select": {"criterion": "qc_track_list", "parameters": {"check": "path_speed_unreliable_track_ids"}}}, ASSISTANT, "has no path_speed_unreliable_track_ids list"),
        ({"op": "reject_track", "select": {"criterion": "region_membership", "parameters": {"membership": "inside"}}}, ASSISTANT, "needs the mtrack.regions.v1 report"),
        ({"op": "reject_track", "select": {"criterion": "frame_span_below", "parameters": {"frames": 5}, "expect_track_ids": "3"}}, ASSISTANT, "must be a list"),
    ],
    ids=["criterion", "parameter-name", "parameter-value", "op", "human-verify", "track-id", "qc-name", "qc-absent", "no-regions", "expect"],
)
def test_each_malformed_selection_is_refused_with_its_reason(entry, author, match):
    _refused(_straight_result(), _new_log(), entry, match, author=author)


# --------------------------------------------------------------------------
# named helpers
# --------------------------------------------------------------------------


def test_the_named_helpers_write_the_same_operations_as_the_general_entry_point():
    result = _nonoverlapping_two_track_result()
    log = _new_log(result)
    merged = curation.merge_tracks(result, log, 1, 0, author=ASSISTANT, at=T1)
    assert merged.added[0]["track_id"] == 0, "the earlier track keeps its id, as in the viewer"
    assert merged.added[0]["from_track_id"] == 1

    result = _straight_result()
    log = _new_log()
    calls = [
        (curation.reject_tracks, (result, log, [1, 3])),
        (curation.verify_tracks, (result, log, 2)),
        (curation.split_track, (result, log, 0, 6)),
        (curation.delete_point, (result, log, 3, 11)),
        (curation.add_point, (result, log, 0, 0, 12.0, 15.0)),
        (curation.move_point, (result, log, 2, 3, 61.9, 24.2)),
    ]
    for helper, args in calls[:4]:
        edit = helper(*args, author=ASSISTANT, at=T1)
        assert edit.added and all(op["author"] == ASSISTANT for op in edit.added)
    with pytest.raises(curation.CurationEditError, match="already has a point"):
        calls[4][0](*calls[4][1], author=ASSISTANT, at=T1)
    edit = calls[5][0](*calls[5][1], author=ASSISTANT, at=T1)
    assert edit.added[0]["moved_px"] == 0.4472

    rejected = curation.reject_tracks(result, log, 1, author=ASSISTANT, at=T1).document
    restored = curation.restore_tracks(result, rejected, [1], author=PERSON, at=T2)
    assert restored.review["needs_human_review_track_ids"] == []
    proposed = curation.verify_tracks(result, log, [2], author=ASSISTANT, at=T1).document
    declined = curation.unverify_tracks(result, proposed, [2], author=PERSON, at=T2)
    assert declined.review["assistant_proposed_track_ids"] == []


@pytest.mark.parametrize(
    "frame_shift,y_shift,expected,absent",
    [
        # 10 missing frames, a 53 px jump: 15.5 µm/min, sideways to the heading.
        (10, 30.0, ["10 frames are missing across the join (over 5)", "off track 0's heading"],
         "plausibility ceiling"),
        # Adjacent frames, a 103 px jump in 2 s: about 330 µm/min.
        (0, 80.0, ["above the 60 µm/min plausibility ceiling", "off track 0's heading"],
         "frames are missing"),
    ],
    ids=["gap", "speed"],
)
def test_a_merge_reports_the_viewers_plausibility_warnings_without_refusing(
    frame_shift, y_shift, expected, absent
):
    result = _nonoverlapping_two_track_result()
    later = result.points["track_id"] == 1
    result.points.loc[later, "frame"] += frame_shift
    result.points.loc[later, "y_px"] += y_shift
    result.source.n_frames = int(result.points["frame"].max()) + 1
    result.track_stats = track_statistics(result.points, result.calib)
    edit = _by_assistant(
        result, _new_log(result), {"op": "merge_tracks", "track_id": 0, "from_track_id": 1}
    )
    assert edit.added, "a warning never refuses a merge"
    text = " ".join(edit.warnings)
    for phrase in expected:
        assert phrase in text
    assert absent not in text
    assert all(warning.startswith("merge of tracks 0 and 1: ") for warning in edit.warnings)


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------


def _cli_inputs(tmp_path, operations):
    result = _straight_result()
    result_path = tmp_path / "tracking.json"
    write_result(result, result_path)
    ops_path = tmp_path / "ops.json"
    ops_path.write_text(json.dumps(operations), encoding="utf-8")
    return result_path, ops_path


def _cli(argv, capsys):
    code = curation.main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_the_command_line_starts_a_log_extends_it_and_reports_what_needs_review(tmp_path, capsys):
    result_path, ops_path = _cli_inputs(
        tmp_path, [{"op": "reject_track", "track_id": 1}, {"op": "verify_track", "track_id": 2}]
    )
    first = tmp_path / "log1.json"
    code, report, _ = _cli(
        ["add-ops", "--result", str(result_path), "--ops", str(ops_path),
         "--author-name", "Claude", "--author-kind", "assistant",
         "--curator", "Jane Doe", "--at", T1, "--output", str(first)],
        capsys,
    )
    assert code == 0
    assert report["schema"] == "mtrack.curation.add_ops.v1"
    assert report["status"] == "written"
    assert report["n_operations_added"] == 2
    assert report["needs_human_review"]["n_tracks"] == 2
    assert report["track_status_counts"] == {"verified": 0, "rejected": 1, "unreviewed": 3}
    log1 = curation.read_curation(first)
    assert log1["curator"] == "Jane Doe" and log1["created_at"] == T1

    more = tmp_path / "more.json"
    more.write_text(json.dumps([{"op": "verify_track", "track_id": 2}]), encoding="utf-8")
    second = tmp_path / "log2.json"
    code, report, _ = _cli(
        ["add-ops", "--result", str(result_path), "--log", str(first), "--ops", str(more),
         "--author-name", "Jane Doe", "--author-kind", "human", "--at", T2,
         "--output", str(second)],
        capsys,
    )
    assert code == 0
    assert report["n_operations_before"] == 2 and report["n_operations_after"] == 3
    log2 = curation.read_curation(second)
    assert log2["operations"][:2] == log1["operations"]

    code, review, _ = _cli(["review", "--result", str(result_path), "--log", str(second)], capsys)
    assert code == 0
    assert review["schema"] == "mtrack.curation.review.v1"
    assert review["assistant_rejected_unconfirmed_track_ids"] == [1]
    assert review["assistant_proposed_track_ids"] == []


def test_the_command_line_is_byte_reproducible(tmp_path, capsys):
    result_path, ops_path = _cli_inputs(tmp_path, [{"op": "reject_track", "track_id": 1}])
    outputs = []
    for name in ("a.json", "b.json"):
        out = tmp_path / name
        code, _, _ = _cli(
            ["add-ops", "--result", str(result_path), "--ops", str(ops_path),
             "--author-name", "Claude", "--author-kind", "assistant", "--at", T1,
             "--output", str(out)],
            capsys,
        )
        assert code == 0
        outputs.append(out.read_bytes())
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("target", ["--log", "--ops", "--result"])
def test_the_command_line_never_writes_over_an_input(tmp_path, capsys, target):
    result_path, ops_path = _cli_inputs(tmp_path, [{"op": "reject_track", "track_id": 1}])
    log_path = tmp_path / "log.json"
    curation.write_curation(curation.new_curation(read_result(result_path), created_at=T0), log_path)
    paths = {"--log": log_path, "--ops": ops_path, "--result": result_path}
    before = paths[target].read_bytes()
    code, report, err = _cli(
        ["add-ops", "--result", str(result_path), "--log", str(log_path), "--ops", str(ops_path),
         "--author-name", "Claude", "--author-kind", "assistant", "--overwrite",
         "--output", str(paths[target])],
        capsys,
    )
    assert code == 2
    assert report["status"] == "refused"
    assert f"same file as {target}" in report["error"]
    assert err.startswith("error: ")
    assert paths[target].read_bytes() == before


def test_the_command_line_refuses_an_existing_output_and_names_the_bad_operation(tmp_path, capsys):
    result_path, ops_path = _cli_inputs(
        tmp_path, [{"op": "reject_track", "track_id": 1}, {"op": "reject_track", "track_id": 99}]
    )
    out = tmp_path / "log.json"
    code, report, _ = _cli(
        ["add-ops", "--result", str(result_path), "--ops", str(ops_path),
         "--author-name", "Claude", "--author-kind", "assistant", "--output", str(out)],
        capsys,
    )
    assert code == 2
    assert report["operation_index"] == 1
    assert "track 99 does not exist" in report["error"]
    assert not out.exists()

    out.write_text("{}", encoding="utf-8")
    code, report, _ = _cli(
        ["add-ops", "--result", str(result_path), "--ops", str(ops_path),
         "--author-name", "Claude", "--author-kind", "assistant", "--output", str(out)],
        capsys,
    )
    assert code == 2 and "already exists" in report["error"]
    assert out.read_text(encoding="utf-8") == "{}"


def test_select_previews_the_tracks_a_criterion_matches_and_add_ops_applies_them(tmp_path, capsys):
    result_path, _ = _cli_inputs(tmp_path, [])
    log_path = tmp_path / "split.json"
    result = read_result(result_path)
    edit = _by_person(result, _new_log(result), {"op": "split_track", "track_id": 0, "at_frame": 9})
    curation.write_curation(edit.document, log_path)
    code, preview, _ = _cli(
        ["select", "--result", str(result_path), "--log", str(log_path),
         "--criterion", "frame_span_below", "--parameters", '{"frames": 5}'],
        capsys,
    )
    assert code == 0
    assert preview["schema"] == "mtrack.curation.select.v1" and preview["status"] == "ok"
    assert preview["n_tracks_considered"] == 5
    assert preview["n_matched"] == 1
    [match] = preview["matched"]
    assert preview["select"] == {
        "criterion": "frame_span_below", "parameters": {"frames": 5},
        "expect_track_ids": [match["track_id"]],
    }
    assert match["observed"]["frame_span"] < 5
    assert preview["not_evaluated"] == [] and preview["truncated"] is False
    assert "skipped" in preview["note"]
    # The same preview from the library, and the select object applies exactly it.
    direct = curation.select_tracks(result, edit.document, "frame_span_below", frames=5)
    assert direct["select"] == preview["select"]
    applied = _by_assistant(result, edit.document, {"op": "reject_track", "select": preview["select"]})
    assert _status(result, applied.document, match["track_id"]) == "rejected"


def test_select_without_a_log_reads_the_tracks_as_tracked(tmp_path, capsys):
    result_path, _ = _cli_inputs(tmp_path, [])
    code, preview, _ = _cli(
        ["select", "--result", str(result_path), "--criterion", "n_points_below",
         "--parameters", '{"points": 1000}'],
        capsys,
    )
    assert code == 0
    assert preview["n_matched"] == preview["n_tracks_considered"] == 4
    assert all(set(entry["observed"]) == {"n_points"} for entry in preview["matched"])


def test_select_lists_the_tracks_it_could_not_evaluate_with_the_reason(tmp_path, capsys):
    result = _straight_result()
    result.qc["path_speed_unreliable_track_ids"] = [1, 3]
    result_path = tmp_path / "tracking.json"
    write_result(result, result_path)
    result = read_result(result_path)
    log_path = tmp_path / "moved.json"
    moved = _by_person(
        result, _new_log(result),
        {"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5},
    )
    curation.write_curation(moved.document, log_path)
    code, preview, _ = _cli(
        ["select", "--result", str(result_path), "--log", str(log_path),
         "--criterion", "qc_track_list", "--parameters", '{"check": "path_speed_unreliable_track_ids"}'],
        capsys,
    )
    assert code == 0
    assert [entry["track_id"] for entry in preview["matched"]] == [1]
    assert preview["n_not_evaluated"] == 1
    assert preview["not_evaluated"][0]["track_id"] == 3
    assert "no longer describes it" in preview["not_evaluated"][0]["reason"]
    assert preview["select"]["expect_track_ids"] == [1]


@pytest.mark.parametrize(
    "criterion, parameters, match",
    [
        ("frame_span_below", '{"frame": 5}', "takes parameters frames"),
        ("frame_span_below", "[5]", "must be a JSON object"),
        ("frame_span_below", "{frames: 5}", "is not JSON"),
        ("frame_span_below", '{"regions": 1}', "which no criterion takes"),
        ("tracks_i_dislike", "{}", "unknown criterion"),
        ("region_membership", '{"membership": "inside"}', "regions"),
    ],
)
def test_select_refuses_like_the_other_commands(tmp_path, capsys, criterion, parameters, match):
    result_path, _ = _cli_inputs(tmp_path, [])
    code, report, err = _cli(
        ["select", "--result", str(result_path), "--criterion", criterion,
         "--parameters", parameters],
        capsys,
    )
    assert code == 2
    assert report["schema"] == "mtrack.curation.select.v1"
    assert report["status"] == "refused" and report["operation_index"] is None
    assert match in report["error"]
    assert err.startswith("error: ")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["ops.json", "tracking.json"]


def test_python_dash_m_runs_the_command(tmp_path):
    result_path, ops_path = _cli_inputs(tmp_path, [{"op": "reject_track", "track_id": 1}])
    out = tmp_path / "log.json"
    completed = subprocess.run(
        [sys.executable, "-m", "mtrack.curation", "add-ops", "--result", str(result_path),
         "--ops", str(ops_path), "--author-name", "Claude", "--author-kind", "assistant",
         "--at", T1, "--output", str(out)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(REPO / "python" / "src")},
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["n_operations_added"] == 1
    assert curation.read_curation(out)["operations"][0]["author"] == ASSISTANT


# --------------------------------------------------------------------------
# the viewer's resume path
# --------------------------------------------------------------------------


def _node() -> str:
    found = shutil.which("node")
    if found is None:
        pytest.skip("node is required to run the viewer's curation module")
    return found


_VIEWER_SCRIPT = r"""
import { buildModel } from './viewer/src/model.js';
import { createCuration } from './viewer/src/curate.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const { bundle, doc, edits } = JSON.parse(text);
const model = buildModel(bundle);
const cur = createCuration(model, { now: () => '2026-11-11T10:00:00Z' });
const out = {};
if (doc) {
  out.load = cur.loadDoc(doc);
} else {
  for (const [name, ...args] of edits) cur[name](...args);
}
out.doc = cur.doc('Jane Doe');
out.status = Object.fromEntries(model.tracks.map((t) => [String(t.id), t.status]));
process.stdout.write(JSON.stringify(out));
"""


def _run_viewer(result, *, doc=None, edits=None) -> dict:
    bundle = viewer.build_bundle(result, movie=False, include_detections=False)
    completed = subprocess.run(
        [_node(), "--input-type=module", "--eval", _VIEWER_SCRIPT],
        cwd=REPO,
        input=json.dumps({"bundle": bundle, "doc": doc, "edits": edits}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_the_viewer_loads_an_authored_log_and_keeps_its_authors_when_it_saves():
    result = _straight_result()
    edit = _by_assistant(
        result,
        _new_log(),
        {"op": "reject_track", "track_id": 1},
        {"op": "verify_track", "track_id": 2},
        {"op": "split_track", "track_id": 0, "at_frame": 6},
        {"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5},
        {"op": "reject_track", "select": {"criterion": "frame_span_below", "parameters": {"frames": 7}}},
    )
    out = _run_viewer(result, doc=edit.document)
    assert out["load"]["ok"], out["load"]
    assert out["load"]["problems"] == []
    assert out["doc"]["operations"] == edit.document["operations"]

    # Every track without an assistant proposal carries the same verdict in
    # both replays. A proposal is where a viewer that ignores authors differs;
    # its re-saved log must then be refused, never read as human review.
    python_status = {
        str(tid): curation.STATUS_UNREVIEWED for tid in range(5)
    } | edit.document["track_status"]
    proposed = {str(tid) for tid in edit.review["assistant_proposed_track_ids"]}
    for tid, value in out["status"].items():
        if tid not in proposed:
            assert value == python_status[tid], tid
    if out["doc"]["track_status"] == edit.document["track_status"]:
        curation.apply_curation(result, out["doc"])
    else:
        assert {tid for tid in out["status"] if out["status"][tid] != python_status[tid]} == proposed
        with pytest.raises(ValueError, match="verified only by an assistant"):
            curation.apply_curation(result, out["doc"])


def test_a_log_the_viewer_wrote_can_be_extended_by_an_assistant():
    result = _straight_result()
    out = _run_viewer(
        result,
        edits=[["toggleReject", 1], ["splitTrack", 0, 6], ["toggleVerify", 2]],
    )
    viewer_log = out["doc"]
    curation.apply_curation(result, viewer_log)
    edit = _by_assistant(
        result,
        viewer_log,
        {"op": "reject_track", "track_id": 3},
        {"op": "merge_tracks", "track_id": 0, "from_track_id": 4},
        at="2026-11-11T10:05:00Z",
    )
    assert edit.document["operations"][:3] == viewer_log["operations"]
    curated = curation.apply_curation(result, edit.document)
    assert curated.params["curation"]["authorship"]["authors"] == [
        {"kind": "assistant", "name": "Claude", "n_operations": 2},
        {"kind": "human", "name": "Jane Doe", "n_operations": 3},
    ]
    reloaded = _run_viewer(result, doc=edit.document)
    assert reloaded["load"]["ok"], reloaded["load"]
    assert reloaded["doc"]["operations"] == edit.document["operations"]

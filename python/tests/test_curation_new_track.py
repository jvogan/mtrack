"""A curator adds the comet the tracker missed: the ``new_track`` operation.

``new_track`` creates a track with one curator-placed point; ``add_point``
then extends it frame by frame. These tests pin what that track is and is not:

- its points carry no detection (``det_id = -1``, ``gap = false``, null
  photometry) and the curated result lists it in
  ``params.curation.created_track_ids``;
- every later operation applies to it as to any other track;
- its id follows the split rule and never reuses an id the result or the log
  has named;
- its position is checked against the frame range and the image as an
  ``add_point`` position is;
- created by an assistant, it waits for a person, and coverage counts it as
  unreviewed until a person verifies it;
- summaries recompute over it like any curated track, with no special case;
- the viewer's ``curate.js`` replays it as Python does, and what the viewer
  saves Python applies to the same points.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from mtrack import curation, viewer
from mtrack.io import read_result, result_to_dict, write_result

from test_curation import N_FRAMES, _straight_result  # noqa: E402 - shared fixture
from test_viewer_authorship import _assert_python_agrees, _run_viewer  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "Jane Doe"}
T0 = "2026-11-12T09:00:00Z"
T1 = "2026-11-12T09:01:00Z"
T2 = "2026-11-12T09:02:00Z"
T3 = "2026-11-12T09:03:00Z"

#: A comet the fixture's tracker never proposed: well clear of the four
#: tracked comets (rows 12-90), moving 2 px a frame along x.
MISSED_Y = 110.0


def _missed_x(frame: int) -> float:
    return 20.0 + 2.0 * frame


def _new_log(result):
    return curation.new_curation(result, curator="Jane Doe", created_at=T0)


def _trace(result, log, first, last, *, author=None, at=T1, new_track_id=None):
    """Create the missed track at ``first`` and extend it to ``last``."""
    created = curation.new_track(
        result, log, first, MISSED_Y, _missed_x(first),
        new_track_id=new_track_id, author=author, at=at,
    )
    tid = created.added[0]["new_track_id"]
    if last == first:
        return tid, created.document
    extended = curation.add_operations(
        result,
        created.document,
        [
            {"op": "add_point", "track_id": tid, "frame": f, "y_px": MISSED_Y, "x_px": _missed_x(f)}
            for f in range(first + 1, last + 1)
        ],
        author=author,
        at=at,
    )
    return tid, extended.document


def _points(curated, tid):
    return curated.points[curated.points["track_id"] == tid].sort_values("frame")


def _status(curated, tid):
    row = curated.track_stats[curated.track_stats["track_id"] == tid]
    return str(row["status"].iloc[0])


# --------------------------------------------------------------------------
# what a created track is
# --------------------------------------------------------------------------


def test_new_track_creates_one_curator_placed_point_and_says_it_was_created():
    result = _straight_result()
    edit = curation.new_track(result, _new_log(result), 3, MISSED_Y, _missed_x(3), at=T1)
    op = edit.added[0]
    # One above every id the result has, as a split would choose.
    assert op == {
        "op": "new_track", "new_track_id": 4, "frame": 3,
        "y_px": MISSED_Y, "x_px": _missed_x(3),
        "raw_y_px": MISSED_Y, "raw_x_px": _missed_x(3),
        "snapped": False, "snap_distance_px": 0.0,
        "point_source": "manual_raw", "at": T1,
    }
    assert "track_id" not in op
    assert edit.affected_track_ids == (4,)

    curated = curation.apply_curation(result, edit.document)
    points = _points(curated, 4)
    assert points[["frame", "y_px", "x_px", "det_id", "gap"]].to_dict("records") == [
        {"frame": 3, "y_px": MISSED_Y, "x_px": _missed_x(3), "det_id": -1, "gap": False}
    ]
    assert _status(curated, 4) == curation.STATUS_UNREVIEWED
    params = curated.params["curation"]
    assert params["created_track_ids"] == [4]
    assert {"track_id": 4, "frame": 3, "point_source": "manual_raw"}.items() <= next(
        record for record in params["point_provenance"] if record["track_id"] == 4
    ).items()
    assert curated.qc["curation"]["n_tracks_created"] == 1
    # Its one point is counted as a created track, not as an added point.
    assert curated.qc["curation"]["n_points_added"] == 0
    assert edit.document["summary"]["n_tracks_created"] == 1
    assert edit.document["summary"]["n_tracks_after"] == 5
    assert "authorship" not in params, "a person's new track needs no assistant record"


def test_a_human_only_log_without_new_track_keeps_its_provenance_shape():
    result = _straight_result()
    log = curation.reject_tracks(result, _new_log(result), [1], at=T1).document
    params = curation.apply_curation(result, log).params["curation"]
    assert "created_track_ids" not in params


def test_a_created_track_extends_frame_by_frame_and_its_statistics_are_recomputed():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 7)
    curated = curation.apply_curation(result, log)
    points = _points(curated, tid)
    assert points["frame"].tolist() == [2, 3, 4, 5, 6, 7]
    assert (points["det_id"] == -1).all() and not points["gap"].any()
    row = curated.track_stats[curated.track_stats["track_id"] == tid].iloc[0]
    assert int(row["n_points"]) == 6
    # 2 px/frame at 0.107 um/px and 2 s/frame.
    assert row["mean_speed_um_min"] == pytest.approx(2.0 * 0.107 / 2.0 * 60.0)
    assert tid in curated.params["curation"]["statistics_provenance"]["recomputed_track_ids"]
    assert curated.params["curation"]["created_track_ids"] == [tid]
    assert len(curated.params["curation"]["point_provenance"]) == 6


# --------------------------------------------------------------------------
# every later operation applies to it
# --------------------------------------------------------------------------


def test_a_created_track_can_be_verified_unverified_rejected_and_restored():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 6)
    verified = curation.verify_tracks(result, log, [tid], at=T2).document
    assert _status(curation.apply_curation(result, verified), tid) == curation.STATUS_VERIFIED
    assert verified["track_status"] == {str(tid): "verified"}
    unverified = curation.unverify_tracks(result, verified, [tid], at=T3).document
    assert _status(curation.apply_curation(result, unverified), tid) == curation.STATUS_UNREVIEWED
    rejected = curation.reject_tracks(result, log, [tid], at=T2).document
    curated = curation.apply_curation(result, rejected)
    assert _status(curated, tid) == curation.STATUS_REJECTED
    # Rejected tracks leave the measurements and stay in the audit tables.
    assert curated.summary["curation_scopes"]["non_rejected"]["n_tracks"] == 4
    assert curated.summary["curation_scopes"]["all_proposals"]["n_tracks"] == 5
    restored = curation.restore_tracks(result, rejected, [tid], at=T3).document
    assert _status(curation.apply_curation(result, restored), tid) == curation.STATUS_UNREVIEWED


def test_moving_or_deleting_a_point_on_a_created_track_returns_it_to_unreviewed():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 6)
    log = curation.verify_tracks(result, log, [tid], at=T2).document
    moved = curation.move_point(result, log, tid, 4, MISSED_Y + 1.0, _missed_x(4), at=T3).document
    assert _status(curation.apply_curation(result, moved), tid) == curation.STATUS_UNREVIEWED
    deleted = curation.delete_point(result, log, tid, 6, at=T3).document
    curated = curation.apply_curation(result, deleted)
    assert _status(curated, tid) == curation.STATUS_UNREVIEWED
    assert _points(curated, tid)["frame"].tolist() == [2, 3, 4, 5]


def test_deleting_the_only_point_removes_the_created_track():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 5, 5)
    log = curation.delete_point(result, log, tid, 5, at=T2).document
    curated = curation.apply_curation(result, log)
    assert tid not in set(curated.points["track_id"])
    # The log still created a track, so the list is present and empty.
    assert curated.params["curation"]["created_track_ids"] == []
    assert curated.qc["curation"]["n_tracks_created"] == 1


def test_splitting_a_created_track_gives_two_created_tracks():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 8)
    edit = curation.split_track(result, log, tid, 5, at=T2)
    tail = edit.added[0]["new_track_id"]
    assert tail == tid + 1
    curated = curation.apply_curation(result, edit.document)
    assert _points(curated, tid)["frame"].tolist() == [2, 3, 4]
    assert _points(curated, tail)["frame"].tolist() == [5, 6, 7, 8]
    assert curated.params["curation"]["created_track_ids"] == [tid, tail]


def test_merging_two_created_tracks_keeps_one_created_track():
    result = _straight_result()
    first, log = _trace(result, _new_log(result), 1, 3)
    second = curation.new_track(result, log, 6, MISSED_Y, _missed_x(6), at=T2)
    second_id = second.added[0]["new_track_id"]
    assert second_id == first + 1
    log = curation.add_point(result, second.document, second_id, 7, MISSED_Y, _missed_x(7), at=T2).document
    merged = curation.merge_tracks(result, log, first, second_id, at=T3)
    assert merged.document["operations"][-1]["track_id"] == first
    curated = curation.apply_curation(result, merged.document)
    assert _points(curated, first)["frame"].tolist() == [1, 2, 3, 6, 7]
    assert second_id not in set(curated.points["track_id"])
    assert curated.params["curation"]["created_track_ids"] == [first]


def test_merging_a_created_track_into_a_tracked_one_leaves_no_created_track():
    result = _straight_result()
    # Track 0 has every frame, so free frames 9-11 first and place the missed
    # stretch there.
    log = _new_log(result)
    log = curation.add_operations(
        result, log,
        [{"op": "delete_point", "track_id": 0, "frame": f} for f in (9, 10, 11)],
        at=T1,
    ).document
    created = curation.new_track(result, log, 9, 16.5, 42.0, at=T2)
    tid = created.added[0]["new_track_id"]
    merged = curation.merge_tracks(result, created.document, 0, tid, at=T3)
    curated = curation.apply_curation(result, merged.document)
    assert _points(curated, 0)["frame"].tolist() == list(range(0, 10))
    # The union has a tracker proposal behind it; its hand-placed point is in
    # point_provenance.
    assert curated.params["curation"]["created_track_ids"] == []
    assert any(
        record["track_id"] == 0 and record["frame"] == 9
        for record in curated.params["curation"]["point_provenance"]
    )


# --------------------------------------------------------------------------
# the id and the position are checked
# --------------------------------------------------------------------------


@pytest.mark.parametrize("taken", [0, 3])
def test_a_new_track_id_a_tracked_track_uses_is_refused(taken):
    result = _straight_result()
    with pytest.raises(curation.CurationEditError, match=f"new_track_id {taken} names a track"):
        curation.new_track(result, _new_log(result), 2, MISSED_Y, 30.0, new_track_id=taken, at=T1)


def test_a_new_track_id_the_log_used_earlier_is_refused_even_after_the_track_is_gone():
    result = _straight_result()
    split = curation.split_track(result, _new_log(result), 0, 6, at=T1)
    tail = split.added[0]["new_track_id"]
    merged = curation.merge_tracks(result, split.document, 0, tail, at=T2).document
    with pytest.raises(curation.CurationEditError, match=f"new_track_id {tail} names a track"):
        curation.new_track(result, merged, 2, MISSED_Y, 30.0, new_track_id=tail, at=T3)
    # The default skips it.
    edit = curation.new_track(result, merged, 2, MISSED_Y, 30.0, at=T3)
    assert edit.added[0]["new_track_id"] == tail + 1


def test_a_negative_new_track_id_is_refused():
    result = _straight_result()
    with pytest.raises(curation.CurationEditError, match="negative"):
        curation.new_track(result, _new_log(result), 2, MISSED_Y, 30.0, new_track_id=-2, at=T1)


def test_a_hand_written_collision_is_a_replay_problem_not_a_new_track():
    result = _straight_result()
    log = _new_log(result)
    log["operations"] = [{
        "op": "new_track", "new_track_id": 2, "frame": 3, "y_px": MISSED_Y, "x_px": 30.0,
        "point_source": "manual_raw", "at": T1,
    }]
    state = curation.replay(result, log)
    assert state.problems == ["new_track: track id 2 is already taken"]
    assert len(state.tracks[2].frames) == N_FRAMES
    with pytest.raises(curation.CurationEditError, match="already taken"):
        curation.add_point(result, log, 2, 3, MISSED_Y, 30.0, at=T2)
    curated = curation.apply_curation(result, log, strict=False)
    assert "curation_log_inconsistent" in {flag.code for flag in curated.flags}


@pytest.mark.parametrize(
    ("frame", "y_px", "x_px", "match"),
    [
        (-1, MISSED_Y, 30.0, "outside the movie"),
        (N_FRAMES, MISSED_Y, 30.0, "outside the movie"),
        (2, -0.5, 30.0, "y_px=-0.5, outside the image"),
        (2, 127.5, 30.0, "y_px=127.5, outside the image"),
        (2, MISSED_Y, 128.0, "x_px=128.0, outside the image"),
        (2, MISSED_Y, float("nan"), "not a finite pixel coordinate"),
        (2, True, 30.0, "not a finite pixel coordinate"),
        (2.5, MISSED_Y, 30.0, "not a whole number"),
    ],
)
def test_a_position_outside_the_movie_is_refused_as_for_add_point(frame, y_px, x_px, match):
    result = _straight_result()
    log = _new_log(result)
    with pytest.raises(curation.CurationEditError, match=match):
        curation.new_track(result, log, frame, y_px, x_px, at=T1)
    # add_point refuses the same position with the same words.
    with pytest.raises(curation.CurationEditError, match=match):
        curation.add_operations(
            result, curation.delete_point(result, log, 0, 2, at=T1).document,
            [{"op": "add_point", "track_id": 0, "frame": frame, "y_px": y_px, "x_px": x_px}],
            at=T2,
        )


def test_the_api_writes_the_fields_a_person_never_types():
    result = _straight_result()
    for key, value in (("point_source", "manual_snapped_to_source_pixels"), ("snapped", True),
                       ("at", T1), ("author", ASSISTANT)):
        with pytest.raises(curation.CurationEditError, match="authoring API writes"):
            curation.add_operations(
                result, _new_log(result),
                [{"op": "new_track", "frame": 2, "y_px": MISSED_Y, "x_px": 30.0, key: value}],
                at=T1,
            )
    with pytest.raises(curation.CurationEditError, match=r"unknown key\(s\) track_id"):
        curation.add_operations(
            result, _new_log(result),
            [{"op": "new_track", "track_id": 9, "frame": 2, "y_px": MISSED_Y, "x_px": 30.0}],
            at=T1,
        )


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"track_id": 4}, "has a track_id"),
        ({"new_track_id": None}, "missing required field 'new_track_id'"),
        ({"new_track_id": 4.5}, "new_track_id=4.5, which is not a whole number"),
        ({"frame": True}, "frame=True, which is not a whole number"),
        ({"y_px": float("nan")}, "not a finite pixel coordinate"),
        ({"point_source": "made_up"}, "unknown point_source"),
    ],
)
def test_validation_refuses_a_malformed_new_track(patch, match):
    result = _straight_result()
    log = curation.new_track(result, _new_log(result), 3, MISSED_Y, 30.0, at=T1).document
    log["operations"][0].update(patch)
    with pytest.raises(ValueError, match=match):
        curation.validate_curation(log)


# --------------------------------------------------------------------------
# who made it
# --------------------------------------------------------------------------


def test_an_assistant_track_is_a_proposal_until_a_person_verifies_it():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 6, author=ASSISTANT)
    review = curation.needs_review(result, log)
    assert review["assistant_changed_unreviewed_track_ids"] == [tid]
    assert review["needs_human_review_track_ids"] == [tid]
    curated = curation.apply_curation(result, log)
    assert _status(curated, tid) == curation.STATUS_UNREVIEWED
    assert curated.params["curation"]["authorship"]["assistant_changed_unreviewed_track_ids"] == [tid]
    assert curation.ASSISTANT_REVIEW_FLAG in {flag.code for flag in curated.flags}
    block = curation.coverage(curated)
    assert block["verdict_population"] == "human_verdicts"
    assert block["n_assistant_changed_unreviewed"] == 1

    # An assistant verification is only a proposal; a person's verifies it.
    proposed = curation.verify_tracks(result, log, [tid], author=ASSISTANT, at=T2).document
    assert _status(curation.apply_curation(result, proposed), tid) == curation.STATUS_UNREVIEWED
    confirmed = curation.verify_tracks(result, log, [tid], author=PERSON, at=T2).document
    curated = curation.apply_curation(result, confirmed)
    assert _status(curated, tid) == curation.STATUS_VERIFIED
    assert curation.needs_review(result, confirmed)["needs_human_review_track_ids"] == []
    assert curation.ASSISTANT_REVIEW_FLAG not in {flag.code for flag in curated.flags}


def test_a_person_extending_an_assistant_track_does_not_confirm_it():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 3, author=ASSISTANT)
    log = curation.add_point(result, log, tid, 4, MISSED_Y, _missed_x(4), author=PERSON, at=T2).document
    assert curation.needs_review(result, log)["needs_human_review_track_ids"] == [tid]


def test_agreement_does_not_compare_verdicts_by_a_minted_id():
    """Two curators who each create a track mint the same id for different
    comets, so their verdicts on that id compare nothing."""
    result = _straight_result()
    a = curation.verify_tracks(
        result, curation.new_track(result, _new_log(result), 2, MISSED_Y, 30.0, at=T1).document,
        [4], at=T2,
    ).document
    b = curation.reject_tracks(
        result, curation.new_track(result, _new_log(result), 2, 120.0, 100.0, at=T1).document,
        [4], at=T2,
    ).document
    report = curation.agreement(result, a, b)
    assert report["verdicts"]["n_tracks_structurally_changed"] == 1
    assert report["verdicts"]["n_tracks_comparable"] == 4
    assert report["verdicts"]["n_rated_by_both"] == 0


def test_ground_truth_refuses_a_created_track_placed_from_display_pixels():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 4)
    log = curation.verify_tracks(result, log, [tid], at=T2).document
    assert curation.curation_summary(log)["source_resolution_groundtruth_eligible"] is False
    with pytest.raises(ValueError, match="track was created, from display pixels"):
        curation.to_groundtruth(result, log)


# --------------------------------------------------------------------------
# replay, summaries, command line
# --------------------------------------------------------------------------


def test_replay_is_deterministic_apart_from_generated_at():
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 9, author=ASSISTANT)
    log = curation.split_track(result, log, tid, 6, at=T2).document
    log = curation.verify_tracks(result, log, [tid], author=PERSON, at=T3).document

    def text():
        doc = result_to_dict(curation.apply_curation(result, log))
        doc.pop("generated_at")
        return json.dumps(doc, sort_keys=True, allow_nan=True)

    assert text() == text()
    again = curation.add_operations(result, _new_log(result), [
        {"op": "new_track", "frame": 2, "y_px": MISSED_Y, "x_px": _missed_x(2)},
    ], author=ASSISTANT, at=T1)
    first = curation.new_track(result, _new_log(result), 2, MISSED_Y, _missed_x(2),
                               author=ASSISTANT, at=T1)
    assert json.dumps(again.document) == json.dumps(first.document)


def test_summaries_include_a_created_track_once_it_is_long_enough():
    """No special case: a one-point track has no speed, so the median ignores
    it; once traced it moves the median like any other track."""
    result = _straight_result(n_tracks=1)
    base_speed = float(result.track_stats["mean_speed_um_min"].iloc[0])
    created_speed = 2.0 * 0.107 / 2.0 * 60.0

    tid, single = _trace(result, _new_log(result), 2, 2)
    curated = curation.apply_curation(result, single)
    assert curated.summary["n_tracks"] == 2
    row = curated.track_stats[curated.track_stats["track_id"] == tid].iloc[0]
    assert int(row["n_points"]) == 1 and not np.isfinite(row["mean_speed_um_min"])
    assert curated.summary["median_path_speed_um_min"] == pytest.approx(base_speed)

    tid, traced = _trace(result, _new_log(result), 2, 8)
    curated = curation.apply_curation(result, traced)
    assert curated.summary["n_tracks"] == 2
    assert curated.summary["median_path_speed_um_min"] == pytest.approx(
        (base_speed + created_speed) / 2.0
    )
    assert curated.summary["curation_scopes"]["non_rejected"]["n_points"] == N_FRAMES + 7
    rejected = curation.reject_tracks(result, traced, [tid], at=T2).document
    curated = curation.apply_curation(result, rejected)
    assert curated.summary["median_path_speed_um_min"] == pytest.approx(base_speed)


def test_a_reopened_curated_result_still_lists_the_created_track(tmp_path):
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 5, author=ASSISTANT)
    path = tmp_path / "curated.json"
    write_result(curation.apply_curation(result, log), path)
    base = read_result(path)
    reopened = curation.new_curation(base, curator="Jane Doe", created_at=T0)
    state = curation.replay(base, reopened)
    assert state.created == {tid}
    assert state.review_sets()["assistant_changed_unreviewed_track_ids"] == [tid]
    verified = curation.verify_tracks(base, reopened, [tid], author=PERSON, at=T2).document
    curated = curation.apply_curation(base, verified)
    assert curated.params["curation"]["created_track_ids"] == [tid]
    assert _status(curated, tid) == curation.STATUS_VERIFIED


def test_the_command_line_creates_and_extends_a_track(tmp_path, capsys):
    result = _straight_result()
    result_path = tmp_path / "tracking.json"
    write_result(result, result_path)
    ops_path = tmp_path / "ops.json"
    ops_path.write_text(json.dumps([
        {"op": "new_track", "new_track_id": 7, "frame": 2, "y_px": MISSED_Y, "x_px": _missed_x(2)},
        {"op": "add_point", "track_id": 7, "frame": 3, "y_px": MISSED_Y, "x_px": _missed_x(3)},
    ]), encoding="utf-8")
    output = tmp_path / "log.json"
    code = curation.main([
        "add-ops", "--result", str(result_path), "--ops", str(ops_path),
        "--author-name", "Claude", "--author-kind", "assistant",
        "--curator", "Jane Doe", "--at", T1, "--output", str(output),
    ])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["status"] == "written"
    assert report["tracks_affected"] == [7]
    assert report["operations_added"][0] == {
        "op": "new_track", "new_track_id": 7, "frame": 2,
        "y_px": MISSED_Y, "x_px": _missed_x(2), "raw_y_px": MISSED_Y, "raw_x_px": _missed_x(2),
        "snapped": False, "snap_distance_px": 0.0, "point_source": "manual_raw",
        "author_kind": "assistant",
    }
    assert report["needs_human_review"]["assistant_changed_unreviewed_track_ids"] == [7]
    log = curation.read_curation(output)
    assert log["summary"]["n_tracks_created"] == 1

    ops_path.write_text(json.dumps([
        {"op": "new_track", "new_track_id": 7, "frame": 2, "y_px": MISSED_Y, "x_px": 30.0},
    ]), encoding="utf-8")
    code = curation.main([
        "add-ops", "--result", str(result_path), "--log", str(output), "--ops", str(ops_path),
        "--author-name", "Claude", "--author-kind", "assistant",
        "--at", T2, "--output", str(tmp_path / "again.json"),
    ])
    refused = json.loads(capsys.readouterr().out)
    assert code == 2 and refused["status"] == "refused" and refused["operation_index"] == 0
    assert "new_track_id 7 names a track" in refused["error"]
    assert not (tmp_path / "again.json").exists()


# --------------------------------------------------------------------------
# the viewer agrees
# --------------------------------------------------------------------------

_TRACKS_SCRIPT = r"""
import { buildModel } from './viewer/src/model.js';
import { createCuration } from './viewer/src/curate.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const { bundle, actions } = JSON.parse(text);
const model = buildModel(bundle);
const cur = createCuration(model, { now: () => '2026-11-12T10:00:00Z' });
const steps = [];
for (const [name, ...args] of actions) {
  const value = cur[name](...args);
  steps.push(value === undefined ? null : value);
}
const tracks = model.tracks.map((t) => ({
  id: t.id, created: !!t.created, edited: !!t.edited, status: t.status,
  frames: Array.from(t.frames), ys: Array.from(t.ys), xs: Array.from(t.xs),
  detIds: Array.from(t.detIds), gaps: Array.from(t.gaps).map(Boolean),
}));
process.stdout.write(JSON.stringify({ steps, doc: cur.doc('Jane Doe'), tracks }));
"""


def _node() -> str:
    found = shutil.which("node")
    if found is None:
        pytest.skip("node is required to run the viewer's curation module")
    return found


def _viewer_session(result, actions):
    bundle = viewer.build_bundle(result, movie=False, include_detections=False)
    completed = subprocess.run(
        [_node(), "--input-type=module", "--eval", _TRACKS_SCRIPT],
        cwd=REPO,
        input=json.dumps({"bundle": bundle, "actions": actions}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _assert_same_tracks(out, curated):
    created = set(curated.params["curation"].get("created_track_ids", []))
    python_ids = sorted(int(t) for t in curated.points["track_id"].unique())
    assert [t["id"] for t in sorted(out["tracks"], key=lambda t: t["id"])] == python_ids
    for track in out["tracks"]:
        points = _points(curated, track["id"])
        assert track["frames"] == points["frame"].tolist(), track["id"]
        assert track["ys"] == pytest.approx(points["y_px"].tolist(), abs=1e-9)
        assert track["xs"] == pytest.approx(points["x_px"].tolist(), abs=1e-9)
        assert track["detIds"] == points["det_id"].tolist()
        assert track["gaps"] == points["gap"].tolist()
        assert track["created"] == (track["id"] in created), track["id"]
        assert track["status"] == _status(curated, track["id"])


def test_the_viewer_creates_traces_undoes_and_redoes_and_python_applies_what_it_saves():
    result = _straight_result()
    actions = [
        ["newTrack", 2, MISSED_Y, _missed_x(2)],
        ["addPoint", 4, 3, MISSED_Y, _missed_x(3)],
        ["addPoint", 4, 4, MISSED_Y, _missed_x(4)],
        ["addPoint", 4, 5, MISSED_Y, _missed_x(5)],
        ["undo"],
        ["undo"],
        ["redo"],
        # A second track, undone: its id is free again, as after a split.
        ["newTrack", 9, 120.0, 100.0],
        ["undo"],
        ["newTrack", 8, 120.0, 100.0],
        ["splitTrack", 4, 4],
        ["toggleVerify", 4],
        # Refused, and nothing is written: outside the image and the movie.
        ["newTrack", 3, 128.0, 10.0],
        ["newTrack", N_FRAMES, 10.0, 10.0],
    ]
    out = _viewer_session(result, actions)
    steps = out["steps"]
    assert steps[0]["ok"] and steps[0]["newTrackId"] == 4
    assert steps[0]["op"]["op"] == "new_track" and "track_id" not in steps[0]["op"]
    assert steps[7]["newTrackId"] == 5 and steps[9]["newTrackId"] == 5
    assert steps[10]["newTrackId"] == 6
    assert not steps[12]["ok"] and "outside the movie" in steps[12]["reason"]
    assert not steps[13]["ok"] and "outside the movie" in steps[13]["reason"]

    saved = out["doc"]
    assert [op["op"] for op in saved["operations"]] == [
        "new_track", "add_point", "add_point", "new_track", "split_track", "verify_track",
    ]
    assert saved["summary"]["n_tracks_created"] == 2
    assert saved["summary"]["n_operations_undone"] == 3
    assert saved["summary"]["source_resolution_groundtruth_eligible"] is False

    curated = curation.apply_curation(result, saved)  # strict
    assert curated.params["curation"]["created_track_ids"] == [4, 5, 6]
    _assert_same_tracks(out, curated)
    assert _points(curated, 4)["frame"].tolist() == [2, 3]
    assert _points(curated, 6)["frame"].tolist() == [4]
    # Python extends what the viewer saved without disagreeing about ids.
    extended = curation.new_track(result, saved, 1, 60.0, 100.0, at=T1)
    assert extended.added[0]["new_track_id"] == 7


@pytest.mark.parametrize("author", [None, ASSISTANT])
def test_the_viewer_replays_a_python_authored_new_track_as_python_does(author):
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 8, author=author)
    log = curation.split_track(result, log, tid, 6, author=author, at=T2).document
    out = _run_viewer(result, doc=log)
    assert out["load"]["ok"], out["load"]
    assert out["doc"]["operations"] == log["operations"]
    assert out["doc"]["track_status"] == log["track_status"]
    state = _assert_python_agrees(result, out)
    assert state.created == {tid, tid + 1}
    expected_waiting = [tid, tid + 1] if author else []
    assert out["review"]["needs_human_review_track_ids"] == expected_waiting
    if author:
        confirmed = _run_viewer(result, doc=log, actions=[["confirm", tid], ["confirm", tid + 1]])
        assert all(step["ok"] for step in confirmed["steps"])
        assert confirmed["review"]["needs_human_review_track_ids"] == []
        _assert_python_agrees(result, confirmed)


def test_the_viewer_shows_a_reopened_results_created_track(tmp_path):
    result = _straight_result()
    tid, log = _trace(result, _new_log(result), 2, 5)
    path = tmp_path / "curated.json"
    write_result(curation.apply_curation(result, log), path)
    base = read_result(path)
    out = _viewer_session(base, [["toggleVerify", tid]])
    curated = curation.apply_curation(base, out["doc"])
    assert curated.params["curation"]["created_track_ids"] == [tid]
    _assert_same_tracks(out, curated)


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"track_id": 4}, "has a track_id"),
        ({"new_track_id": 4.5}, "new_track_id=4.5"),
        ({"frame": N_FRAMES}, "outside the movie"),
        ({"x_px": 128.0}, "outside the movie"),
    ],
)
def test_the_viewer_refuses_a_new_track_it_cannot_replay(patch, match):
    result = _straight_result()
    log = curation.new_track(result, _new_log(result), 3, MISSED_Y, 30.0, at=T1).document
    log["operations"][0].update(patch)
    out = _run_viewer(result, doc=log)
    assert not out["load"]["ok"]
    assert match in out["load"]["reason"]


def test_the_two_coverage_notes_still_match_word_for_word():
    """The note changed with this operation; both copies changed together."""
    result = _straight_result()
    js = (REPO / "viewer" / "src" / "curate.js").read_text(encoding="utf-8")
    flat_js = " ".join(js.split()).replace("' + '", "").replace("' +'", "")
    everything = curation.verify_tracks(result, _new_log(result), [0, 1, 2, 3], at=T1).document
    note = curation.coverage(curation.apply_curation(result, everything))["note"]
    assert note in flat_js
    assert "traced it as a new track" in note

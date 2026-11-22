"""The viewer and Python agree on who reviewed what.

``python/tests/test_curation_authoring.py`` pins the Python rules: an
assistant's ``verify_track`` is a proposal, an assistant's ``reject_track``
stays unconfirmed until a person rejects or restores the track, and a track an
assistant changed awaits a person's verification. These tests hand logs the
assistant wrote through ``add_operations`` to the viewer's own modules
(``viewer/src/model.js`` and ``viewer/src/curate.js``), let a person confirm or
decline there, and feed the document the viewer saves back to Python's strict
replay. Both sides must reach the same verdicts, the same pending decisions,
the same summary counts, the same coverage block and the same ground truth.

Before the viewer read ``author``, it re-saved an assistant proposal as a
person's verification and ``apply_curation`` refused the file.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from mtrack import curation, viewer
from mtrack.io import read_result, write_result

from test_curation import _straight_result  # noqa: E402 - shared fixture, same directory

REPO = Path(__file__).resolve().parents[2]
ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "Jane Doe"}
T0 = "2026-11-11T09:00:00Z"
T1 = "2026-11-11T09:01:00Z"
T2 = "2026-11-11T09:02:00Z"

REVIEW_KEYS = (
    "assistant_proposed_track_ids",
    "assistant_rejected_unconfirmed_track_ids",
    "assistant_changed_unreviewed_track_ids",
    "needs_human_review_track_ids",
)


def _node() -> str:
    found = shutil.which("node")
    if found is None:
        pytest.skip("node is required to run the viewer's curation module")
    return found


_VIEWER_SCRIPT = r"""
import { buildModel } from './viewer/src/model.js';
import { createCuration, groundTruthDoc } from './viewer/src/curate.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const { bundle, doc, actions } = JSON.parse(text);
const model = buildModel(bundle);
const cur = createCuration(model, { now: () => '2026-11-11T10:00:00Z' });
const out = { steps: [] };
if (doc) out.load = cur.loadDoc(doc);
out.reviewOnLoad = cur.review;
for (const [name, ...args] of actions || []) {
  const value = cur[name](...args);
  out.steps.push(value === undefined ? null : value);
}
out.doc = cur.doc('Jane Doe');
out.review = cur.review;
out.marks = Object.fromEntries(model.tracks.map((t) => [String(t.id), t.review]));
try {
  out.groundtruth = groundTruthDoc(model, out.doc);
} catch (error) {
  out.groundtruthError = String(error && error.message ? error.message : error);
}
process.stdout.write(JSON.stringify(out));
"""


def _run_viewer(result, *, doc=None, actions=None) -> dict:
    bundle = viewer.build_bundle(result, movie=False, include_detections=False)
    completed = subprocess.run(
        [_node(), "--input-type=module", "--eval", _VIEWER_SCRIPT],
        cwd=REPO,
        input=json.dumps({"bundle": bundle, "doc": doc, "actions": actions}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _new_log(result):
    return curation.new_curation(result, curator="Jane Doe", created_at=T0)


def _by_assistant(result, log, *ops):
    return curation.add_operations(result, log, list(ops), author=ASSISTANT, at=T1)


def _by_person(result, log, *ops):
    return curation.add_operations(result, log, list(ops), author=PERSON, at=T2)


def _assert_python_agrees(result, out) -> curation.CurationState:
    """The saved document replays strictly and every derived count matches."""
    saved = out["doc"]
    # Strict replay cross-checks the saved track_status map against its own.
    curated = curation.apply_curation(result, saved)
    state = curation.replay(result, saved)
    review = state.review_sets()
    assert out["review"] == review
    for tid, mark in out["marks"].items():
        expected = {
            "proposed": int(tid) in review["assistant_proposed_track_ids"],
            "rejected": int(tid) in review["assistant_rejected_unconfirmed_track_ids"],
            "changed": int(tid) in review["assistant_changed_unreviewed_track_ids"],
        }
        assert (mark or {"proposed": False, "rejected": False, "changed": False}) == expected, tid
    n_before = int(result.points["track_id"].nunique())
    python_summary = curation._document_summary(saved, state, n_before)
    for key, value in python_summary.items():
        assert saved["summary"][key] == value, key

    try:
        expected_gt = curation.groundtruth_to_dict(curation.to_groundtruth(result, saved))
    except ValueError as error:
        assert "display pixels" in str(error)
        assert "groundtruth" not in out
        assert "display pixels" in out["groundtruthError"]
        return state
    viewer_gt = out["groundtruth"]
    assert viewer_gt["coverage"] == expected_gt["coverage"]
    expected_authorship = expected_gt["provenance"]["curation"].get("authorship")
    assert viewer_gt["provenance"]["curation"].get("authorship") == expected_authorship
    assert [
        (track["id"], track["points"]) for track in viewer_gt["tracks"]
    ] == [(track["id"], track["points"]) for track in expected_gt["tracks"]]
    # The reader accepts what the viewer wrote, and keeps the authorship.
    reread = curation.groundtruth_to_dict(curation.read_groundtruth(viewer_gt))
    assert reread["provenance"]["curation"].get("authorship") == expected_authorship
    assert curated.params["curation"].get("authorship") == expected_authorship
    return state


# --------------------------------------------------------------------------
# each assistant operation, loaded and saved unchanged
# --------------------------------------------------------------------------


def _assistant_cases(result):
    first = result.points[result.points["track_id"] == 2].sort_values("frame").iloc[-1]
    return {
        "proposal": [{"op": "verify_track", "track_id": 2}],
        "rejection": [{"op": "reject_track", "track_id": 1}],
        "split": [{"op": "split_track", "track_id": 0, "at_frame": 6}],
        "merge_after_split": [
            {"op": "split_track", "track_id": 0, "at_frame": 6},
            {"op": "merge_tracks", "track_id": 0, "from_track_id": 4},
        ],
        "move": [{"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5}],
        "delete": [{"op": "delete_point", "track_id": 2, "frame": int(first["frame"])}],
        "delete_then_add": [
            {"op": "delete_point", "track_id": 2, "frame": int(first["frame"])},
            {
                "op": "add_point",
                "track_id": 2,
                "frame": int(first["frame"]),
                "y_px": float(first["y_px"]) + 0.5,
                "x_px": float(first["x_px"]),
            },
        ],
        "selection_batch": [
            {"op": "split_track", "track_id": 0, "at_frame": 6},
            {
                "op": "reject_track",
                "select": {"criterion": "frame_span_below", "parameters": {"frames": 7}},
            },
        ],
    }


@pytest.mark.parametrize(
    "case",
    ["proposal", "rejection", "split", "merge_after_split", "move", "delete",
     "delete_then_add", "selection_batch"],
)
def test_the_viewer_replays_each_assistant_operation_as_python_does(case):
    result = _straight_result()
    edit = _by_assistant(result, _new_log(result), *_assistant_cases(result)[case])
    out = _run_viewer(result, doc=edit.document)
    assert out["load"]["ok"], out["load"]
    assert out["load"]["nAssistant"] == len(edit.document["operations"])
    assert out["load"]["assistantNames"] == ["Claude"]
    assert out["load"]["nNeedsReview"] == len(edit.review["needs_human_review_track_ids"])
    assert out["doc"]["operations"] == edit.document["operations"]
    assert out["doc"]["track_status"] == edit.document["track_status"]
    _assert_python_agrees(result, out)


def test_a_proposal_never_reaches_ground_truth_until_a_person_confirms_it():
    result = _straight_result()
    edit = _by_assistant(result, _new_log(result), {"op": "verify_track", "track_id": 2})
    before = _run_viewer(result, doc=edit.document)
    assert before["doc"]["track_status"] == {}
    assert before["groundtruth"]["tracks"] == []
    assert before["groundtruth"]["coverage"]["verdict_population"] == "human_verdicts"
    assert before["groundtruth"]["coverage"]["n_assistant_proposed"] == 1

    after = _run_viewer(result, doc=edit.document, actions=[["confirm", 2]])
    step = after["steps"][0]
    assert step["ok"] and step["decision"] == "proposal"
    assert step["op"]["op"] == "verify_track" and "author" not in step["op"]
    assert after["doc"]["track_status"] == {"2": "verified"}
    assert [t["id"] for t in after["groundtruth"]["tracks"]] == [2]
    _assert_python_agrees(result, after)


@pytest.mark.parametrize(
    ("action", "expected_op", "expected_status"),
    [("confirm", "reject_track", {"1": "rejected"}), ("decline", "restore_track", {})],
)
def test_a_person_confirms_or_declines_an_assistant_rejection(action, expected_op, expected_status):
    result = _straight_result()
    edit = _by_assistant(result, _new_log(result), {"op": "reject_track", "track_id": 1})
    out = _run_viewer(result, doc=edit.document, actions=[[action, 1]])
    assert out["reviewOnLoad"]["assistant_rejected_unconfirmed_track_ids"] == [1]
    assert out["steps"][0]["op"]["op"] == expected_op
    assert out["doc"]["track_status"] == expected_status
    assert out["review"]["needs_human_review_track_ids"] == []
    state = _assert_python_agrees(result, out)
    assert state.verdict_author.get(1) == (
        curation.AUTHOR_HUMAN if action == "confirm" else None
    )


def test_a_person_declines_a_proposal_and_cannot_decline_a_change_in_one_step():
    result = _straight_result()
    edit = _by_assistant(
        result,
        _new_log(result),
        {"op": "verify_track", "track_id": 2},
        {"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5},
    )
    out = _run_viewer(result, doc=edit.document, actions=[["decline", 2], ["decline", 3]])
    assert out["steps"][0]["op"]["op"] == "unverify_track"
    assert not out["steps"][1]["ok"] and out["steps"][1]["decision"] == "change"
    assert out["review"]["needs_human_review_track_ids"] == [3]
    _assert_python_agrees(result, out)


def test_the_toggles_settle_an_assistant_decision_instead_of_doing_nothing():
    result = _straight_result()
    edit = _by_assistant(
        result,
        _new_log(result),
        {"op": "reject_track", "track_id": 1},
        {"op": "verify_track", "track_id": 2},
    )
    # Check authorship when the requested status already matches.
    out = _run_viewer(
        result,
        doc=edit.document,
        actions=[["setStatus", 1, "rejected"], ["setStatus", 2, "unreviewed"]],
    )
    assert [step["op"] for step in out["steps"]] == ["reject_track", "unverify_track"]
    assert out["review"]["needs_human_review_track_ids"] == []
    _assert_python_agrees(result, out)


def test_mixed_authors_split_merge_and_verify_agree_with_python():
    result = _straight_result()
    log = _by_person(result, _new_log(result), {"op": "verify_track", "track_id": 3}).document
    log = _by_assistant(
        result,
        log,
        {"op": "move_point", "track_id": 3, "frame": 4, "y_px": 86.5, "x_px": 27.5},
        {"op": "verify_track", "track_id": 3},
        {"op": "reject_track", "track_id": 1},
        {"op": "split_track", "track_id": 1, "at_frame": 5},
    ).document
    log = _by_person(result, log, {"op": "split_track", "track_id": 0, "at_frame": 6}).document
    log = _by_assistant(result, log, {"op": "merge_tracks", "track_id": 0, "from_track_id": 5}).document
    out = _run_viewer(
        result,
        doc=log,
        actions=[["confirm", 3], ["confirm", 4], ["decline", 1], ["undo"], ["undo"], ["redo"]],
    )
    assert out["load"]["ok"], out["load"]
    assert out["steps"][0]["decision"] == "proposal"
    # Undo and redo walk back across a person's confirmation of an assistant edit.
    assert out["steps"][3]["op"] == "restore_track"
    assert out["steps"][4]["op"] == "reject_track"
    assert out["steps"][5]["op"] == "reject_track"
    _assert_python_agrees(result, out)


def test_a_curated_result_reopened_as_the_base_keeps_the_assistant_decisions(tmp_path):
    result = _straight_result()
    edit = _by_assistant(
        result,
        _new_log(result),
        {"op": "reject_track", "track_id": 1},
        {"op": "verify_track", "track_id": 2},
        {"op": "split_track", "track_id": 0, "at_frame": 6},
    )
    path = tmp_path / "curated.json"
    write_result(curation.apply_curation(result, edit.document), path)
    base = read_result(path)
    expected = curation.needs_review(base, curation.new_curation(base, created_at=T0))

    out = _run_viewer(base)
    assert out["reviewOnLoad"] == curation.replay(
        base, curation.new_curation(base, created_at=T0)
    ).review_sets()
    assert out["review"]["needs_human_review_track_ids"] == expected[
        "needs_human_review_track_ids"
    ]
    # No operation yet, and still an authorship block: the base carries it.
    assert out["groundtruth"]["provenance"]["curation"]["authorship"][
        "needs_human_review_track_ids"
    ] == expected["needs_human_review_track_ids"]

    confirmed = _run_viewer(base, actions=[["confirm", 1], ["confirm", 2], ["confirm", 0]])
    assert all(step["ok"] for step in confirmed["steps"])
    assert confirmed["review"]["needs_human_review_track_ids"] == [4]
    _assert_python_agrees(base, confirmed)


@pytest.mark.parametrize(
    ("author", "match"),
    [
        ({"kind": "robot", "name": "R2"}, "author.kind"),
        ({"kind": "assistant", "name": " "}, "author.name"),
        ({"kind": "assistant", "name": "C", "model": "x"}, "unknown key"),
        ("Claude", "author must be an object"),
    ],
)
def test_the_viewer_refuses_an_author_python_refuses(author, match):
    result = _straight_result()
    log = _by_assistant(result, _new_log(result), {"op": "reject_track", "track_id": 1}).document
    log["operations"][0]["author"] = author
    with pytest.raises(ValueError):
        curation.validate_curation(log)
    out = _run_viewer(result, doc=log)
    assert not out["load"]["ok"]
    assert match in out["load"]["reason"]


@pytest.mark.parametrize(
    ("selection", "match"),
    [
        ({"batch": 0, "criterion": "c", "parameters": {}}, "selection.batch"),
        ({"batch": 1, "criterion": "", "parameters": {}}, "selection.criterion"),
        ({"batch": 1, "criterion": "c"}, "'parameters'"),
        ({"batch": 1, "criterion": "c", "parameters": {"x": {"y": 1}}}, "selection.parameters"),
        ({"batch": 1, "criterion": "c", "parameters": {"x": [[1]]}}, "selection.parameters"),
        ({"batch": 1, "criterion": "c", "parameters": {}, "extra": 1}, "unknown key"),
    ],
)
def test_the_viewer_refuses_a_selection_python_refuses(selection, match):
    result = _straight_result()
    log = _by_assistant(result, _new_log(result), {"op": "reject_track", "track_id": 1}).document
    log["operations"][0]["selection"] = selection
    with pytest.raises(ValueError):
        curation.validate_curation(log)
    out = _run_viewer(result, doc=log)
    assert not out["load"]["ok"]
    assert match in out["load"]["reason"]


def test_a_person_only_log_keeps_its_ground_truth_shape():
    result = _straight_result()
    out = _run_viewer(result, actions=[["toggleVerify", 2], ["toggleReject", 1]])
    assert "authorship" not in out["groundtruth"]["provenance"]["curation"]
    assert "verdict_population" not in out["groundtruth"]["coverage"]
    assert out["doc"]["summary"]["n_operations_assistant"] == 0
    _assert_python_agrees(result, out)

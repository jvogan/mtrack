"""An assistant's edit stays listed for a person until a person judges the track.

Three cases no earlier test isolated:

- an assistant's ``new_track`` with no further point;
- a person's split of a track an assistant changed: both halves hold the
  assistant's work;
- a person's merge of a track an assistant changed into another track.
"""

from __future__ import annotations

from mtrack import curation

from test_curation import _nonoverlapping_two_track_result, _straight_result  # noqa: E402

ASSISTANT = {"kind": "assistant", "name": "Claude"}
PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"
T1 = "2026-11-13T09:01:00Z"
T2 = "2026-11-13T09:02:00Z"


def _flag_codes(result, log):
    return [f.code for f in curation.apply_curation(result, log).flags]


def test_an_assistants_one_point_track_waits_for_a_person():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    made = curation.new_track(result, log, 2, 110.0, 30.0, author=ASSISTANT, at=T1)
    assert made.added[0]["new_track_id"] == 4
    assert made.review["needs_human_review_track_ids"] == [4]
    assert made.review["assistant_changed_unreviewed_track_ids"] == [4]
    assert curation.ASSISTANT_REVIEW_FLAG in _flag_codes(result, made.document)
    # A person adding a point does not confirm the assistant's track.
    extended = curation.add_point(
        result, made.document, 4, 3, 110.5, 33.0, author=PERSON, at=T2
    )
    assert extended.review["needs_human_review_track_ids"] == [4]


def test_a_persons_split_of_an_assistant_edited_track_keeps_both_halves_pending():
    result = _straight_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    moved = curation.move_point(result, log, 2, 3, 62.0, 24.0, author=ASSISTANT, at=T1)
    assert moved.review["needs_human_review_track_ids"] == [2]
    split = curation.split_track(result, moved.document, 2, 6, author=PERSON, at=T2)
    assert split.added[0]["new_track_id"] == 4
    assert split.review["needs_human_review_track_ids"] == [2, 4]
    assert split.review["assistant_changed_unreviewed_track_ids"] == [2, 4]


def test_a_persons_merge_of_an_assistant_edited_track_keeps_the_union_pending():
    result = _nonoverlapping_two_track_result()
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    points = result.points[result.points["track_id"] == 1]
    frame = int(points["frame"].iloc[1])
    y = float(points["y_px"].iloc[1])
    x = float(points["x_px"].iloc[1])
    moved = curation.move_point(result, log, 1, frame, y + 0.5, x, author=ASSISTANT, at=T1)
    assert moved.review["needs_human_review_track_ids"] == [1]
    merged = curation.merge_tracks(result, moved.document, 0, 1, author=PERSON, at=T2)
    assert merged.review["needs_human_review_track_ids"] == [0]
    assert merged.review["assistant_changed_unreviewed_track_ids"] == [0]

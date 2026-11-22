"""Manual curation: replay, provenance, and the road to real ground truth.

The load-bearing test in this file is
:func:`test_curated_groundtruth_scores_the_original_result`. It is the whole
point of the feature: a human curates a real movie's tracks, exports the
verified ones as ``mtrack.groundtruth.v1``, and ``mtrack.validate.score`` scores
against them exactly as it scores against a synthetic movie. If that round trip
works, this project can be validated on real data, which no public annotated
EB-comet dataset currently allows.

Everything else here defends the property that makes such a dataset usable:
**the curated tracks are derived from the log, never stored**, so a reviewer can
always ask what a human changed and get a true answer.
"""

from __future__ import annotations

import json
import math
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from mtrack import curation, validate
from mtrack.io import (
    _document_result_identity,
    read_result,
    result_identity,
    result_to_dict,
)
from mtrack.link import track_statistics
from mtrack.types import (
    COMET_MEASUREMENT_COLUMNS,
    DETECTION_COLUMNS,
    POINT_COLUMNS,
    SEGMENT_COLUMNS,
    Calibration,
    Result,
    SourceMeta,
)
from mtrack.validate import score

PIXEL_SIZE_UM = 0.107
FRAME_INTERVAL_S = 2.0
N_FRAMES = 12
N_TRACKS = 4

MERGE_STATUS_PARITY = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "viewer"
        / "fixtures"
        / "curation-merge-status-parity.json"
    ).read_text(encoding="utf-8")
)["cases"]


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


def _straight_result(n_tracks: int = N_TRACKS, n_frames: int = N_FRAMES) -> Result:
    """Four straight, well-separated comets moving at ~9.8 um/min.

    Deliberately synthetic and trivial: these tests are about the curation
    bookkeeping, and a tracking failure in the fixture would make a curation
    bug look like a scoring bug.
    """
    calib = Calibration(
        pixel_size_um=PIXEL_SIZE_UM,
        frame_interval_s=FRAME_INTERVAL_S,
        source="metadata",
    )
    prows: list[dict] = []
    drows: list[dict] = []
    det_id = 0
    for tid in range(n_tracks):
        y0 = 12.0 + 24.0 * tid
        for f in range(n_frames):
            y = y0 + 0.5 * f
            x = 15.0 + 3.0 * f
            prows.append(
                {
                    "track_id": tid,
                    "frame": f,
                    "y_px": y,
                    "x_px": x,
                    "det_id": det_id,
                    "gap": False,
                }
            )
            drows.append(
                {
                    "frame": f,
                    "det_id": det_id,
                    "y_px": y,
                    "x_px": x,
                    "intensity": 500.0 + tid,
                    "snr": 8.0,
                    "sigma_px": 1.5,
                    "angle_rad": np.nan,
                    "elongation": np.nan,
                }
            )
            det_id += 1

    points = pd.DataFrame(prows, columns=list(POINT_COLUMNS))
    detections = pd.DataFrame(drows, columns=list(DETECTION_COLUMNS))
    source = SourceMeta(
        filename="fixture.tif",
        sha256="0" * 64,
        n_frames=n_frames,
        height_px=max(128, int(math.ceil(12.0 + 24.0 * (n_tracks - 1) + 0.5 * (n_frames - 1) + 1))),
        width_px=128,
        dtype="uint16",
    )
    return Result(
        generated_at="2026-07-24T13:19:00Z",
        source=source,
        calib=calib,
        params={"detect": {"method": "fixture"}},
        detections=detections,
        points=points,
        track_stats=track_statistics(points, calib),
        summary={"n_tracks": n_tracks},
        qc={"mean_snr": 8.0},
    )


def _log(
    *ops: dict,
    curator: str | None = "A. Curator",
    result: Result | None = None,
) -> dict:
    """A curation document wrapping ``ops``, with a consistent status map.

    The status map is *derived* here rather than hand-written, exactly as the
    viewer derives it, so these tests never accidentally assert against a
    hand-maintained duplicate of the thing under test.
    """
    stamped = []
    for i, op in enumerate(ops):
        entry = dict(op)
        entry.setdefault("at", f"2026-07-24T12:{i:02d}:00Z")
        stamped.append(entry)
    fixture_result = result if result is not None else _straight_result()
    doc = {
        "schema": curation.SCHEMA_CURATION,
        "created_at": "2026-07-24T12:00:00Z",
        "curator": curator,
        "source_result": {
            "filename": fixture_result.source.filename,
            "sha256": fixture_result.source.sha256,
            "result_id": result_identity(fixture_result),
            "generated_at": fixture_result.generated_at,
            "n_tracks": fixture_result.n_tracks,
        },
        "operations": stamped,
        "track_status": {},
        "summary": {},
    }
    state = curation.replay(fixture_result, doc)
    doc["track_status"] = {
        str(tid): st
        for tid, st in sorted(state.status.items())
        if st != curation.STATUS_UNREVIEWED
    }
    return doc


def _points_of(result: Result, track_id: int) -> pd.DataFrame:
    return result.points[result.points["track_id"] == track_id].sort_values("frame")


def _status_of(result: Result, track_id: int) -> str:
    row = result.track_stats[result.track_stats["track_id"] == track_id]
    assert not row.empty, f"track {track_id} is not in the curated result"
    return str(row["status"].iloc[0])


def _nonoverlapping_two_track_result() -> Result:
    result = _straight_result(n_tracks=2, n_frames=4)
    mask = result.points["track_id"] == 1
    result.points.loc[mask, "frame"] += 4
    result.detections.loc[result.detections["det_id"] >= 4, "frame"] += 4
    result.source.n_frames = 8
    result.track_stats = track_statistics(result.points, result.calib)
    return result


# --------------------------------------------------------------------------
# document validation
# --------------------------------------------------------------------------


def test_validate_rejects_a_foreign_document():
    with pytest.raises(ValueError, match="not an mtrack curation document"):
        curation.validate_curation({"schema": "something.else.v1", "operations": []})


def test_validate_rejects_an_unknown_major_version():
    with pytest.raises(ValueError, match="unsupported curation schema"):
        curation.validate_curation(
            {"schema": "mtrack.curation.v2", "operations": []}
        )


@pytest.mark.parametrize(
    "schema",
    [
        "mtrack.curation.anything.at.all.v1",
        "mtrack.curation.experimental.v1",
    ],
)
def test_validate_rejects_extra_components_in_the_schema_name(schema):
    """A ``.v1`` suffix does not make an invented schema compatible.

    The complete schema string identifies the replay contract. Accepting any
    name with familiar ends lets an unrelated document enter replay merely
    because its prefix and version happen to look right.
    """
    with pytest.raises(ValueError, match="unsupported curation schema"):
        curation.validate_curation({"schema": schema, "operations": []})


def test_validate_rejects_an_unknown_operation():
    doc = {
        "schema": curation.SCHEMA_CURATION,
        "operations": [{"op": "obliterate_track", "track_id": 1, "at": "x"}],
    }
    with pytest.raises(ValueError, match="unknown op 'obliterate_track'"):
        curation.validate_curation(doc)


def test_validate_requires_a_timestamp_on_every_operation():
    doc = {
        "schema": curation.SCHEMA_CURATION,
        "operations": [{"op": "reject_track", "track_id": 1}],
    }
    with pytest.raises(ValueError, match="no 'at' timestamp"):
        curation.validate_curation(doc)


def test_validate_requires_the_fields_an_operation_needs():
    doc = {
        "schema": curation.SCHEMA_CURATION,
        "operations": [{"op": "split_track", "track_id": 1, "at": "x"}],
    }
    with pytest.raises(ValueError, match="missing required field 'at_frame'"):
        curation.validate_curation(doc)


# Validate field types before replay. ``int(1.7)`` and ``int(True)`` both return 1, so
# integer coercion alone can apply an operation to a different track. Nonfinite coordinates
# also need explicit rejection.


def _one(*ops: dict) -> dict:
    """A document carrying ``ops`` verbatim, with no derived status map.

    Unlike :func:`_log` this does not replay what it is given, because replay
    validates on the way through and these tests need the document to reach
    :func:`validate_curation` intact.
    """
    stamped = []
    for i, op in enumerate(ops):
        entry = dict(op)
        entry.setdefault("at", f"2026-07-24T12:{i:02d}:00Z")
        stamped.append(entry)
    return {
        "schema": curation.SCHEMA_CURATION,
        "created_at": "2026-07-24T12:00:00Z",
        "curator": "A. Curator",
        # Validation accepts legacy provenance shapes. Strict replay tests use
        # `_log`, which includes the required content identity.
        "source_result": {
            "filename": "fixture.tif",
            "sha256": "0" * 64,
            "result_id": result_identity(_straight_result()),
            "generated_at": "2026-07-24T13:19:00Z",
        },
        "operations": stamped,
        "track_status": {},
        "summary": {},
    }


#: Every field replay reads through ``int()``, with an operation that is
#: otherwise complete so the failure can only be the field under test.
_INTEGER_FIELDS = (
    ({"op": "reject_track"}, "track_id"),
    ({"op": "verify_track"}, "track_id"),
    ({"op": "split_track", "new_track_id": 99}, "at_frame"),
    ({"op": "split_track", "at_frame": 6}, "new_track_id"),
    ({"op": "merge_tracks"}, "from_track_id"),
    ({"op": "delete_point"}, "frame"),
    ({"op": "add_point", "y_px": 13.5, "x_px": 24.0}, "frame"),
    ({"op": "move_point", "y_px": 13.5, "x_px": 24.0}, "frame"),
)

#: Values that either truncate silently or raise somewhere downstream, far from
#: the document that carried them.
_NOT_AN_INTEGER = (
    "not-an-int",
    1.7,
    None,
    True,
    "12",
    [1],
    {"a": 1},
    float("nan"),
    2**53,
    -(2**53),
)


@pytest.mark.parametrize("template,field", _INTEGER_FIELDS, ids=lambda v: str(v))
@pytest.mark.parametrize("bad", _NOT_AN_INTEGER, ids=repr)
def test_validate_refuses_a_non_integer_where_replay_needs_an_integer(
    template, field, bad
):
    op = {"track_id": 0, **template, field: bad}
    with pytest.raises(ValueError) as excinfo:
        curation.validate_curation(_one(op))
    message = str(excinfo.value)
    # Actionable means: which operation, which index, which field. A reader
    # holding a 400-operation log cannot fix "invalid literal for int()".
    assert "curation.operations[0]" in message, message
    assert template["op"] in message, message
    assert field in message, message
    if bad is not None:
        assert repr(bad) in message, message


@pytest.mark.parametrize("bad", [1.7, True], ids=repr)
def test_a_track_id_that_is_not_an_integer_never_becomes_track_one(bad):
    """Refuse both values before replay because Python converts both to 1."""
    result = _straight_result()
    doc = _one({"op": "reject_track", "track_id": bad})

    for call in (
        lambda: curation.validate_curation(doc),
        lambda: curation.replay(result, doc),
        lambda: curation.apply_curation(result, doc),
    ):
        with pytest.raises(ValueError) as excinfo:
            call()
        # The message must quote what the log said, not what int() made of it,
        # or the curator cannot tell which of their operations is wrong.
        assert repr(bad) in str(excinfo.value), str(excinfo.value)


#: Values ``float()`` either accepts and should not, or rejects far from here.
_NOT_A_COORDINATE = (
    "not-a-number",
    None,
    True,
    [1.0],
    float("nan"),
    float("inf"),
    float("-inf"),
)


@pytest.mark.parametrize("kind", ("add_point", "move_point"))
@pytest.mark.parametrize("field", ("y_px", "x_px"))
@pytest.mark.parametrize("bad", _NOT_A_COORDINATE, ids=repr)
def test_validate_refuses_a_coordinate_replay_cannot_place(kind, field, bad):
    op = {"op": kind, "track_id": 0, "frame": 3, "y_px": 13.5, "x_px": 24.0}
    op[field] = bad
    with pytest.raises(ValueError) as excinfo:
        curation.validate_curation(_one(op))
    message = str(excinfo.value)
    assert "curation.operations[0]" in message, message
    assert kind in message, message
    assert field in message, message


@pytest.mark.parametrize("bad", [float("nan"), float("inf")], ids=repr)
def test_a_non_finite_coordinate_never_becomes_a_curated_point(bad):
    """NaN is the dangerous one: it does not raise anywhere.

    ``float("nan")`` lands in the points table as a position, every statistic
    derived from that track inherits it, and the log looks like a log of a
    careful correction. So the document is refused, and the proof is that the
    curated points are all finite for every document that is not.
    """
    result = _straight_result()
    doc = _one(
        {
            "op": "move_point",
            "track_id": 2,
            "frame": 5,
            "from_y_px": 62.5,
            "from_x_px": 30.0,
            "y_px": bad,
            "x_px": 30.2,
        }
    )
    with pytest.raises(ValueError, match="y_px"):
        curation.apply_curation(result, doc)

    clean = curation.apply_curation(result, _log())
    assert np.isfinite(clean.points["y_px"].to_numpy()).all()


@pytest.mark.parametrize("bad", [True, float("nan"), "16.0", None], ids=repr)
def test_validate_refuses_a_move_whose_starting_point_is_not_a_number(bad):
    """``curation_summary`` subtracts ``from_y_px`` from ``y_px`` to report how
    far a human actually moved things — the figure that separates refinement
    from re-drawing the data. ``float(True)`` is 1.0, which invents a
    displacement; one NaN erases the median for the whole log; ``None`` raises a
    ``TypeError`` from inside the summary. The viewer writes these from track
    coordinates it has already established are finite (``curate.js`` ``round4``
    over ``model.js``'s finite-only point parse), so nothing real is refused.
    """
    doc = _one(
        {
            "op": "move_point",
            "track_id": 2,
            "frame": 5,
            "from_y_px": bad,
            "from_x_px": 30.0,
            "y_px": 62.9,
            "x_px": 30.2,
        }
    )
    with pytest.raises(ValueError, match="from_y_px"):
        curation.validate_curation(doc)
    with pytest.raises(ValueError, match="from_y_px"):
        curation.curation_summary(doc)


def test_validate_names_the_operation_that_is_wrong_and_not_the_first_one():
    doc = _one(
        {"op": "verify_track", "track_id": 0},
        {"op": "reject_track", "track_id": "1"},
        {"op": "verify_track", "track_id": 2},
    )
    with pytest.raises(ValueError, match=r"curation.operations\[1\]"):
        curation.validate_curation(doc)


def test_validate_refuses_a_track_status_key_that_does_not_name_a_track():
    """``apply_curation`` reads this map through ``int(k)`` to cross-check it
    against the verdicts the operations produce. A key it cannot read makes
    that cross-check — the thing standing between a hand-set "verified" and a
    silent edit — raise from somewhere that does not mention the map."""
    doc = _one({"op": "verify_track", "track_id": 0})
    doc["track_status"] = {"track two": curation.STATUS_VERIFIED}
    with pytest.raises(ValueError, match="track_status"):
        curation.validate_curation(doc)


@pytest.mark.parametrize("bad", [str(2**53), str(-(2**53))])
def test_validate_refuses_an_unsafe_track_status_integer_key(bad):
    doc = _one({"op": "verify_track", "track_id": 0})
    doc["track_status"] = {bad: curation.STATUS_VERIFIED}
    with pytest.raises(ValueError, match="track_status"):
        curation.validate_curation(doc)


def test_reading_a_log_whose_json_carries_nan_is_refused(tmp_path):
    """``write_curation`` passes ``allow_nan=False`` so this reader never emits
    one, but ``json.load`` accepts the non-standard ``NaN`` literal, so a file
    on disk can still carry it. The refusal has to be in the reader."""
    path = tmp_path / "nan.json"
    doc = _one(
        {
            "op": "add_point",
            "track_id": 0,
            "frame": 3,
            "y_px": "@nan@",
            "x_px": 24.0,
            "snapped": False,
        }
    )
    path.write_text(json.dumps(doc).replace('"@nan@"', "NaN"))
    with pytest.raises(ValueError, match="y_px"):
        curation.read_curation(path)


# The three tests below are guards against over-tightening rather than against
# the hole: each one passes before this validation existed and must keep
# passing after it, because each is a shape the viewer really writes.


def test_validate_enforces_the_type_of_an_id_and_not_its_range():
    """Type only, deliberately.

    Nothing establishes that a negative id or frame is impossible: ``det_id``
    uses -1 as a sentinel in this same module, ``model.js`` rounds a track id
    without requiring it be positive, and a click can land outside the image
    when the view is panned. A negative value also cannot be *misread* — replay
    reports "track -1 does not exist" in ``problems``, which is exactly the
    audit trail a truncated 1.7 did not leave.
    """
    doc = _one({"op": "delete_point", "track_id": -1, "frame": -3})
    curation.validate_curation(doc)
    state = curation.replay(_straight_result(), doc)
    assert any("-1" in p for p in state.problems), state.problems


def test_a_whole_number_coordinate_is_accepted_because_json_has_one_number_type():
    """``curate.js`` rounds coordinates with ``round4`` and ``JSON.stringify``
    writes a whole one without a decimal point, so ``y_px`` arrives here as an
    ``int`` whenever a click landed on a pixel centre. Demanding ``float``
    would refuse logs the viewer really writes."""
    doc = _one(
        {"op": "delete_point", "track_id": 0, "frame": 3, "y_px": 13.5, "x_px": 24.0},
        {
            "op": "add_point",
            "track_id": 0,
            "frame": 3,
            "y_px": 14,
            "x_px": 24,
            "raw_y_px": 14,
            "raw_x_px": 24,
            "snapped": False,
            "snap_distance_px": 0,
        },
    )
    curation.validate_curation(doc)
    curated = curation.apply_curation(_straight_result(), doc)
    added = _points_of(curated, 0).set_index("frame").loc[3]
    assert added["y_px"] == pytest.approx(14.0)
    assert added["x_px"] == pytest.approx(24.0)


def test_an_integral_float_id_is_accepted_because_it_replays_faithfully():
    """6.0 is not the shape the viewer writes, but ``int(6.0)`` is 6 and the log
    means 6, so refusing it would refuse a document this reader replays exactly.
    1.7 is refused because there is no track 1.7 to mean."""
    doc = _one(
        {"op": "split_track", "track_id": 0, "at_frame": 6.0, "new_track_id": 99.0}
    )
    curation.validate_curation(doc)
    state = curation.replay(_straight_result(), doc)
    assert sorted(state.tracks) == [0, 1, 2, 3, 99]
    assert state.problems == []


#: A log in the shape the viewer writes, exercising all nine operations. The
#: positive control for the validation above: a tightening that refuses this is
#: worse than the hole it closed.
_EVERY_OP = (
    {"op": "reject_track", "track_id": 1},
    {"op": "restore_track", "track_id": 1},
    {"op": "verify_track", "track_id": 1},
    {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 4},
    {"op": "merge_tracks", "track_id": 0, "from_track_id": 4},
    {"op": "delete_point", "track_id": 2, "frame": 5, "y_px": 62.5, "x_px": 30.0},
    {
        "op": "add_point",
        "track_id": 2,
        "frame": 5,
        "y_px": 62.9,
        "x_px": 30.2,
        "raw_y_px": 62.8,
        "raw_x_px": 30.4,
        "snapped": True,
        "snap_distance_px": 0.2236,
    },
    {
        "op": "move_point",
        "track_id": 3,
        "frame": 4,
        # The point being dragged sits at a whole pixel, and JSON has one number
        # type, so these two arrive as ``int`` — which is what the writer really
        # emits here, confirmed by running `curate.js` on this fixture.
        "from_y_px": 86,
        "from_x_px": 27,
        "y_px": 86.4,
        "x_px": 27.1,
        "moved_px": 0.4123,
    },
    {
        # A comet the tracker missed. No track_id: the op names the track it
        # creates, one above every id the result and the log have used.
        "op": "new_track",
        "new_track_id": 5,
        "frame": 7,
        "y_px": 110.5,
        "x_px": 40.25,
        "raw_y_px": 110.4,
        "raw_x_px": 40.0,
        "snapped": True,
        "snap_distance_px": 0.2693,
        "point_source": "manual_snapped_to_display_pixels",
    },
    {"op": "unverify_track", "track_id": 2},
    {"op": "reject_track", "track_id": 3},
)


def test_a_realistic_log_of_every_operation_still_validates_and_replays():
    """The positive control, pinned to literal expectations.

    Every operation in ``CURATION_OPS`` appears, carrying the fields and the
    types ``curate.js`` emits for them, and the curated points are asserted
    coordinate by coordinate against the fixture's own formula plus the three
    edits the log describes. If validation ever starts refusing a real log,
    this is what goes red.
    """
    assert {op["op"] for op in _EVERY_OP} == set(curation.CURATION_OPS)

    result = _straight_result()
    doc = _log(*_EVERY_OP)
    curation.validate_curation(doc)
    curated = curation.apply_curation(result, doc)

    # The split and the merge that undid it leave track 0 pristine, and track 4
    # does not survive its own absorption. Track 5 is the created one.
    assert sorted(set(curated.points["track_id"])) == [0, 1, 2, 3, 5]

    expected: list[tuple[int, int, float, float]] = []
    for tid in range(N_TRACKS):
        for f in range(N_FRAMES):
            y, x = 12.0 + 24.0 * tid + 0.5 * f, 15.0 + 3.0 * f
            if (tid, f) == (2, 5):
                y, x = 62.9, 30.2  # deleted, then hand-placed
            elif (tid, f) == (3, 4):
                y, x = 86.4, 27.1  # dragged
            expected.append((tid, f, y, x))
    expected.append((5, 7, 110.5, 40.25))  # created for a missed comet

    got = [
        (int(r.track_id), int(r.frame), float(r.y_px), float(r.x_px))
        for r in curated.points.itertuples()
    ]
    assert [g[:2] for g in got] == [e[:2] for e in expected]
    for g, e in zip(got, expected):
        assert g[2] == pytest.approx(e[2]), g
        assert g[3] == pytest.approx(e[3]), g

    # A hand-placed point is not a detection and is not an interpolated gap.
    placed = curated.points[
        (curated.points["track_id"] == 2) & (curated.points["frame"] == 5)
    ].iloc[0]
    assert int(placed["det_id"]) == -1
    assert not bool(placed["gap"])
    created = curated.points[curated.points["track_id"] == 5].iloc[0]
    assert int(created["det_id"]) == -1
    assert not bool(created["gap"])
    assert curated.params["curation"]["created_track_ids"] == [5]
    assert _status_of(curated, 5) == curation.STATUS_UNREVIEWED

    assert _status_of(curated, 1) == curation.STATUS_VERIFIED
    assert _status_of(curated, 3) == curation.STATUS_REJECTED
    assert _status_of(curated, 0) == curation.STATUS_UNREVIEWED
    assert _status_of(curated, 2) == curation.STATUS_UNREVIEWED

    summary = curation.curation_summary(doc)
    assert summary["n_operations"] == len(_EVERY_OP)
    assert summary["n_splits"] == 1
    assert summary["n_merges"] == 1
    assert summary["n_points_deleted"] == 1
    assert summary["n_points_added"] == 1
    assert summary["n_points_added_snapped"] == 1
    assert summary["n_points_moved"] == 1
    assert summary["n_tracks_created"] == 1
    # The move distance derives from `from_y_px` and `from_x_px`. Validate both source
    # coordinates.
    assert summary["point_move_px_median"] == pytest.approx(math.hypot(0.4, 0.1))
    assert curation.replay(result, doc).problems == []


def test_read_and_write_round_trip(tmp_path):
    doc = _log({"op": "verify_track", "track_id": 2})
    path = curation.write_curation(doc, tmp_path / "c.json")
    assert json.loads(path.read_text()) == doc
    assert curation.read_curation(path) == doc


def test_write_curation_preserves_existing_file_on_serialisation_failure(tmp_path):
    destination = tmp_path / "c.json"
    destination.write_text("existing audit")
    doc = _log({"op": "verify_track", "track_id": 2})
    doc["unsupported"] = object()

    with pytest.raises(TypeError):
        curation.write_curation(doc, destination)

    assert destination.read_text() == "existing audit"


# --------------------------------------------------------------------------
# verdicts
# --------------------------------------------------------------------------


def test_rejected_tracks_are_kept_and_marked_by_default():
    result = _straight_result()
    curated = curation.apply_curation(result, _log({"op": "reject_track", "track_id": 1}))

    # Nothing is deleted: the rejection has to stay auditable.
    assert set(curated.points["track_id"]) == set(range(N_TRACKS))
    assert _status_of(curated, 1) == curation.STATUS_REJECTED
    assert _status_of(curated, 0) == curation.STATUS_UNREVIEWED


def test_drop_rejected_removes_them_when_asked():
    result = _straight_result()
    curated = curation.apply_curation(
        result, _log({"op": "reject_track", "track_id": 1}), drop_rejected=True
    )
    assert set(curated.points["track_id"]) == {0, 2, 3}


def test_restore_undoes_a_rejection():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "reject_track", "track_id": 1},
            {"op": "restore_track", "track_id": 1},
        ),
    )
    assert _status_of(curated, 1) == curation.STATUS_UNREVIEWED


def test_editing_a_verified_track_returns_it_to_unreviewed():
    """"Verified" means a human affirmed *this* trajectory. Moving one of its
    points makes it a different trajectory, so the affirmation lapses."""
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "verify_track", "track_id": 2},
            {
                "op": "move_point",
                "track_id": 2,
                "frame": 5,
                "from_y_px": 62.5,
                "from_x_px": 30.0,
                "y_px": 63.0,
                "x_px": 30.2,
            },
        ),
    )
    assert _status_of(curated, 2) == curation.STATUS_UNREVIEWED


def test_editing_a_rejected_track_leaves_it_rejected():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "reject_track", "track_id": 2},
            {"op": "delete_point", "track_id": 2, "frame": 5},
        ),
    )
    assert _status_of(curated, 2) == curation.STATUS_REJECTED


def test_status_only_curation_preserves_point_measurements_and_source_statistics():
    """A verdict changes population membership and nothing scientific."""
    result = _straight_result()
    for offset, column in enumerate(COMET_MEASUREMENT_COLUMNS, start=1):
        values = np.arange(len(result.points), dtype=float) + offset / 10
        values[3] = np.nan
        result.points[column] = values
    result.points["comet_length_px"] = result.points[
        "comet_halfmax_extent_px"
    ]
    result.points["tip_direction_asymmetry"] = np.linspace(
        0.1, 0.9, len(result.points)
    )
    result.points.loc[result.points.index[3], "tip_direction_asymmetry"] = np.nan
    # A deliberately non-current row proves this path preserves rather than
    # silently migrating an imported/source estimator.
    result.track_stats["legacy_estimator_value"] = np.arange(
        len(result.track_stats), dtype=float
    ) + 900.25
    source_points = result.points.copy(deep=True)
    source_stats = result.track_stats.copy(deep=True)

    curated = curation.apply_curation(
        result, _log({"op": "verify_track", "track_id": 0}, result=result)
    )

    pd.testing.assert_frame_equal(curated.points, source_points)
    pd.testing.assert_frame_equal(
        curated.track_stats[list(source_stats.columns)],
        source_stats,
    )
    assert _status_of(curated, 0) == curation.STATUS_VERIFIED


def test_geometry_preserves_unchanged_measurements_and_nulls_moved_point():
    result = _straight_result()
    for offset, column in enumerate(COMET_MEASUREMENT_COLUMNS, start=1):
        result.points[column] = (
            np.arange(len(result.points), dtype=float) + offset / 10
        )
    result.points["comet_length_px"] = result.points[
        "comet_halfmax_extent_px"
    ]
    result.points["tip_direction_asymmetry"] = np.linspace(
        0.1, 0.9, len(result.points)
    )
    before = result.points.copy(deep=True)
    frame = 4
    moved = before[
        (before["track_id"] == 0) & (before["frame"] == frame)
    ].iloc[0]
    doc = _log(
        {
            "op": "move_point",
            "track_id": 0,
            "frame": frame,
            "from_y_px": float(moved["y_px"]),
            "from_x_px": float(moved["x_px"]),
            "y_px": float(moved["y_px"]) + 0.5,
            "x_px": float(moved["x_px"]) + 0.25,
            "point_source": "manual_raw",
        },
        result=result,
    )
    curated = curation.apply_curation(result, doc)
    after = curated.points.set_index(["track_id", "frame"])
    original = before.set_index(["track_id", "frame"])

    for key in original.index:
        for column in COMET_MEASUREMENT_COLUMNS:
            if key == (0, frame):
                assert pd.isna(after.loc[key, column])
            else:
                assert after.loc[key, column] == original.loc[key, column]
    provenance = curated.params["curation"]["point_provenance"]
    assert provenance == [
        {
            "track_id": 0,
            "frame": frame,
            "point_source": "manual_raw",
            "invalidated_measurements": list(COMET_MEASUREMENT_COLUMNS),
            "source_resolution_groundtruth_eligible": False,
        }
    ]


def test_display_derived_geometry_is_auditable_but_not_groundtruth():
    result = _straight_result()
    doc = _log(
        {
            "op": "move_point",
            "track_id": 0,
            "frame": 4,
            "from_y_px": 14.0,
            "from_x_px": 27.0,
            "y_px": 20.0,
            "x_px": 27.0,
            "point_source": "manual_snapped_to_display_pixels",
        },
        {"op": "verify_track", "track_id": 0},
        result=result,
    )
    curated = curation.apply_curation(result, doc)
    assert _points_of(curated, 0).set_index("frame").loc[4, "y_px"] == 20.0
    with pytest.raises(ValueError, match="display pixels"):
        curation.to_groundtruth(result, doc)


# --------------------------------------------------------------------------
# geometry operations
# --------------------------------------------------------------------------


def test_split_partitions_the_points_without_losing_any():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log({"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99}),
    )
    head = _points_of(curated, 0)
    tail = _points_of(curated, 99)
    assert list(head["frame"]) == list(range(0, 6))
    assert list(tail["frame"]) == list(range(6, N_FRAMES))
    assert len(head) + len(tail) == N_FRAMES
    # And the coordinates are untouched — a split moves nothing.
    original = _points_of(result, 0)
    rejoined = pd.concat([head, tail]).sort_values("frame")
    np.testing.assert_allclose(
        rejoined["y_px"].to_numpy(), original["y_px"].to_numpy()
    )


def test_split_returns_both_halves_to_unreviewed():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "verify_track", "track_id": 0},
            {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99},
        ),
    )
    assert _status_of(curated, 0) == curation.STATUS_UNREVIEWED
    assert _status_of(curated, 99) == curation.STATUS_UNREVIEWED


def test_split_of_a_rejected_track_rejects_both_halves():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "reject_track", "track_id": 0},
            {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99},
        ),
    )
    assert _status_of(curated, 0) == curation.STATUS_REJECTED
    assert _status_of(curated, 99) == curation.STATUS_REJECTED


def test_split_at_the_first_frame_is_refused_as_an_empty_half():
    result = _straight_result()
    doc = _log({"op": "split_track", "track_id": 0, "at_frame": 0, "new_track_id": 99})
    state = curation.replay(result, doc)
    assert 99 not in state.tracks
    assert any("empty half" in p for p in state.problems)


def test_merge_rejects_temporally_overlapping_tracks():
    """The hard gate. Tracks 0 and 1 both span frames 0-11, so joining them
    would put one comet in two places at the same instant."""
    result = _straight_result()
    doc = _log({"op": "merge_tracks", "track_id": 0, "from_track_id": 1})
    state = curation.replay(result, doc)

    assert 1 in state.tracks, "the overlapping merge must not have happened"
    assert len(state.tracks[0].frames) == N_FRAMES
    assert any("two places at once" in p for p in state.problems)


def test_merge_joins_two_halves_back_into_one_track():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99},
            {"op": "merge_tracks", "track_id": 0, "from_track_id": 99},
        ),
    )
    assert 99 not in set(curated.points["track_id"])
    merged = _points_of(curated, 0)
    assert list(merged["frame"]) == list(range(N_FRAMES))
    np.testing.assert_allclose(
        merged["y_px"].to_numpy(), _points_of(result, 0)["y_px"].to_numpy()
    )


@pytest.mark.parametrize(
    "case",
    MERGE_STATUS_PARITY,
    ids=lambda case: f"{case['into']}+{case['from']}",
)
def test_merge_status_truth_table_matches_shared_browser_fixture(case):
    result = _nonoverlapping_two_track_result()
    ops: list[dict[str, Any]] = []
    for track_id, status in ((0, case["into"]), (1, case["from"])):
        if status == curation.STATUS_VERIFIED:
            ops.append({"op": "verify_track", "track_id": track_id})
        elif status == curation.STATUS_REJECTED:
            ops.append({"op": "reject_track", "track_id": track_id})
    ops.append({"op": "merge_tracks", "track_id": 0, "from_track_id": 1})
    curated = curation.apply_curation(result, _log(*ops, result=result))

    assert 1 not in set(curated.track_stats["track_id"])
    assert _status_of(curated, 0) == case["merged"]


def test_split_then_merge_restores_the_original_statistics():
    """A round trip through the two structural operations is a no-op on the
    numbers, which is the check that neither one quietly drops a point."""
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "split_track", "track_id": 3, "at_frame": 4, "new_track_id": 77},
            {"op": "merge_tracks", "track_id": 3, "from_track_id": 77},
        ),
    )
    before = result.track_stats.set_index("track_id").loc[3]
    after = curated.track_stats.set_index("track_id").loc[3]
    for column in ("duration_s", "path_length_um", "mean_speed_um_min", "straightness"):
        assert after[column] == pytest.approx(before[column], rel=1e-9)


def test_delete_point_removes_exactly_one_point():
    result = _straight_result()
    curated = curation.apply_curation(
        result, _log({"op": "delete_point", "track_id": 2, "frame": 5})
    )
    frames = list(_points_of(curated, 2)["frame"])
    assert 5 not in frames
    assert len(frames) == N_FRAMES - 1


def test_deleting_the_last_point_removes_the_track():
    result = _straight_result(n_tracks=2, n_frames=1)
    doc = _log({"op": "delete_point", "track_id": 1, "frame": 0}, result=result)
    # The one-frame fixture differs from the module-level one, so build the
    # status map against the right base.
    state = curation.replay(result, doc)
    assert 1 not in state.tracks
    assert state.status.get(1) is None
    assert state.geometry_touched == {1}


def test_added_points_carry_no_photometry():
    """A hand-placed point has no detection behind it. Inventing an intensity
    for it — by joining a neighbour's, or by copying the track mean — would be
    a fabricated measurement in a file that claims to be ground truth."""
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "delete_point", "track_id": 1, "frame": 5},
            {
                "op": "add_point",
                "track_id": 1,
                "frame": 5,
                "y_px": 38.4,
                "x_px": 30.1,
                "raw_y_px": 38.9,
                "raw_x_px": 30.6,
                "snapped": True,
                "snap_distance_px": 0.707,
            },
        ),
    )
    added = _points_of(curated, 1).query("frame == 5").iloc[0]
    assert added["det_id"] == -1
    assert not bool(added["gap"]), "a hand-placed point is not an interpolated gap"
    assert added["y_px"] == pytest.approx(38.4)


def test_add_point_is_refused_when_the_frame_is_already_occupied():
    result = _straight_result()
    doc = _log(
        {
            "op": "add_point",
            "track_id": 1,
            "frame": 5,
            "y_px": 38.4,
            "x_px": 30.1,
            "snapped": False,
        }
    )
    state = curation.replay(result, doc)
    assert len(state.tracks[1].frames) == N_FRAMES
    assert any("already has a point at frame 5" in p for p in state.problems)


def test_move_point_changes_only_that_point():
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log(
            {
                "op": "move_point",
                "track_id": 3,
                "frame": 4,
                "from_y_px": 86.0,
                "from_x_px": 27.0,
                "y_px": 88.0,
                "x_px": 27.0,
            }
        ),
    )
    before = _points_of(result, 3).set_index("frame")
    after = _points_of(curated, 3).set_index("frame")
    assert after.loc[4, "y_px"] == pytest.approx(88.0)
    others = [f for f in range(N_FRAMES) if f != 4]
    np.testing.assert_allclose(
        after.loc[others, "y_px"].to_numpy(), before.loc[others, "y_px"].to_numpy()
    )


# --------------------------------------------------------------------------
# provenance guarantees
# --------------------------------------------------------------------------


def test_replay_is_deterministic():
    """Same result + same log = the same curated points, every time. This is
    what makes "store the log, derive the tracks" a safe design."""
    result = _straight_result()
    doc = _log(
        {"op": "reject_track", "track_id": 1},
        {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99},
        {"op": "delete_point", "track_id": 2, "frame": 5},
        {
            "op": "add_point",
            "track_id": 2,
            "frame": 5,
            "y_px": 60.1,
            "x_px": 30.4,
            "snapped": True,
            "snap_distance_px": 0.41,
        },
        {
            "op": "move_point",
            "track_id": 3,
            "frame": 4,
            "from_y_px": 86.0,
            "from_x_px": 27.0,
            "y_px": 86.4,
            "x_px": 27.1,
        },
        {"op": "verify_track", "track_id": 99},
    )
    first = curation.apply_curation(result, doc)
    second = curation.apply_curation(_straight_result(), doc)
    pd.testing.assert_frame_equal(first.points, second.points)
    pd.testing.assert_frame_equal(first.track_stats, second.track_stats)
    # And a fresh replay after one has already run does not accumulate state.
    third = curation.apply_curation(result, doc)
    pd.testing.assert_frame_equal(first.points, third.points)


def test_the_source_result_is_never_mutated():
    result = _straight_result()
    original = result.points.copy(deep=True)
    curation.apply_curation(
        result,
        _log(
            {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99},
            {
                "op": "move_point",
                "track_id": 3,
                "frame": 4,
                "from_y_px": 86.0,
                "from_x_px": 27.0,
                "y_px": 90.0,
                "x_px": 27.0,
            },
        ),
    )
    pd.testing.assert_frame_equal(result.points, original)


def test_truncating_the_log_is_undo():
    """Undo in the viewer pops the last operation and replays what remains.
    That is only sound if a truncated log gives exactly the state the shorter
    log gave in the first place — so assert it directly."""
    result = _straight_result()
    ops = [
        {"op": "verify_track", "track_id": 0},
        {"op": "split_track", "track_id": 1, "at_frame": 6, "new_track_id": 99},
        {"op": "reject_track", "track_id": 2},
        {"op": "delete_point", "track_id": 3, "frame": 7},
    ]
    prefixes = [
        curation.apply_curation(result, _log(*ops[:n])) for n in range(len(ops) + 1)
    ]
    # Walking the log backwards must land on exactly the earlier states.
    for n in range(len(ops), 0, -1):
        undone = curation.apply_curation(result, _log(*ops[: n - 1]))
        pd.testing.assert_frame_equal(undone.points, prefixes[n - 1].points)
        pd.testing.assert_frame_equal(
            undone.track_stats, prefixes[n - 1].track_stats
        )
    # Redo is re-appending, and must return to the state it came from.
    redone = curation.apply_curation(result, _log(*ops))
    pd.testing.assert_frame_equal(redone.points, prefixes[len(ops)].points)


def test_a_status_map_that_disagrees_with_the_log_is_rejected():
    """A hand-set "verified" with no operation behind it is precisely the
    silent edit the provenance log exists to catch."""
    result = _straight_result()
    doc = _log({"op": "reject_track", "track_id": 1})
    doc["track_status"]["3"] = curation.STATUS_VERIFIED  # nobody verified track 3

    with pytest.raises(ValueError, match="does not match the verdicts"):
        curation.apply_curation(result, doc)

    # ...and the escape hatch still lets a broken file be inspected.
    inspected = curation.apply_curation(result, doc, strict=False)
    assert _status_of(inspected, 3) == curation.STATUS_UNREVIEWED


def test_statistics_are_recomputed_not_carried_over():
    """After an edit, the tracker's numbers describe a trajectory that no
    longer exists. Halving a track must halve its duration."""
    result = _straight_result()
    curated = curation.apply_curation(
        result,
        _log({"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99}),
    )
    before = result.track_stats.set_index("track_id").loc[0, "duration_s"]
    head = curated.track_stats.set_index("track_id").loc[0, "duration_s"]
    assert before == pytest.approx((N_FRAMES - 1) * FRAME_INTERVAL_S)
    assert head == pytest.approx(5 * FRAME_INTERVAL_S)


def test_the_curated_result_announces_itself():
    result = _straight_result()
    curated = curation.apply_curation(
        result, _log({"op": "verify_track", "track_id": 0})
    )
    levels = {f.code: f.level for f in curated.flags}
    assert levels["human_curated"] == "info"
    assert curated.params["curation"]["curator"] == "A. Curator"
    assert curated.qc["curation"]["n_operations"] == 1


def test_apply_refuses_a_log_from_a_different_movie_even_when_ids_match():
    result = _straight_result()
    doc = _log({"op": "verify_track", "track_id": 0})
    doc["source_result"]["sha256"] = "f" * 64

    with pytest.raises(ValueError, match="source_result does not match"):
        curation.apply_curation(result, doc)
    with pytest.raises(ValueError, match="source_result does not match"):
        curation.to_groundtruth(result, doc)


def test_apply_refuses_a_track_count_that_contradicts_a_matching_identity():
    result = _straight_result()
    doc = _log({"op": "verify_track", "track_id": 0})
    doc["source_result"]["n_tracks"] = result.n_tracks + 1

    with pytest.raises(ValueError, match="n_tracks"):
        curation.apply_curation(result, doc)


def test_matching_content_identity_ignores_a_different_timestamp():
    result = _straight_result()
    doc = _log({"op": "verify_track", "track_id": 0})
    doc["source_result"]["generated_at"] = "2026-07-24T13:19:01Z"

    curated = curation.apply_curation(result, doc)

    assert _status_of(curated, 0) == curation.STATUS_VERIFIED


def test_apply_requires_a_result_identity_in_strict_mode():
    result = _straight_result()
    doc = _log()
    doc["source_result"] = {"filename": "fixture.tif", "n_tracks": N_TRACKS}

    with pytest.raises(ValueError, match="no result_id"):
        curation.apply_curation(result, doc)
    curation.apply_curation(result, doc, strict=False)

    # A sha alone no longer proves a run: it hashes the movie, so every
    # re-analysis of that movie carries the same one.
    doc["source_result"] = {"sha256": result.source.sha256, "n_tracks": N_TRACKS}
    with pytest.raises(ValueError, match="no result_id"):
        curation.apply_curation(result, doc)


def test_curated_qc_is_recomputed_from_the_curated_population():
    result = _straight_result(n_tracks=20)
    result.qc = {"n_tracks_analysed": 999, "verdict": "stale"}
    result.add_flag("warn", "low_snr", "stale tracker flag")
    doc = _log(
        {"op": "reject_track", "track_id": 18},
        {"op": "reject_track", "track_id": 19},
        result=result,
    )
    doc["track_status"] = {"18": "rejected", "19": "rejected"}

    curated = curation.apply_curation(result, doc, drop_rejected=True)

    assert curated.qc["n_tracks_analysed"] == 18
    assert curated.qc["curation"]["n_tracks_after"] == 18
    codes = {flag.code for flag in curated.flags}
    assert "few_tracks" in codes
    assert "low_snr" not in codes


def test_an_inconsistent_log_raises_a_warning_flag():
    result = _straight_result()
    doc = _log({"op": "delete_point", "track_id": 0, "frame": 999})
    curated = curation.apply_curation(result, doc)
    levels = {f.code: f.level for f in curated.flags}
    assert levels["curation_log_inconsistent"] == "warn"


def test_summary_reports_how_far_points_were_moved():
    """The number a reviewer actually needs: 0.3 px is refinement, 8 px is
    re-drawing the data."""
    doc = _log(
        {
            "op": "move_point",
            "track_id": 0,
            "frame": 3,
            "from_y_px": 0.0,
            "from_x_px": 0.0,
            "y_px": 3.0,
            "x_px": 4.0,
        },
        {
            "op": "move_point",
            "track_id": 1,
            "frame": 3,
            "from_y_px": 0.0,
            "from_x_px": 0.0,
            "y_px": 0.0,
            "x_px": 1.0,
        },
    )
    summary = curation.curation_summary(doc)
    assert summary["n_points_moved"] == 2
    assert summary["point_move_px_max"] == pytest.approx(5.0)
    assert summary["point_move_px_median"] == pytest.approx(3.0)


def test_summary_separates_snapped_from_raw_placements():
    doc = _log(
        {"op": "delete_point", "track_id": 0, "frame": 3},
        {
            "op": "add_point", "track_id": 0, "frame": 3,
            "y_px": 13.5, "x_px": 24.0, "snapped": True, "snap_distance_px": 0.4,
        },
        {"op": "delete_point", "track_id": 1, "frame": 4},
        {
            "op": "add_point", "track_id": 1, "frame": 4,
            "y_px": 38.0, "x_px": 27.0, "snapped": False, "snap_distance_px": 0.0,
        },
    )
    summary = curation.curation_summary(doc)
    assert summary["n_points_added"] == 2
    assert summary["n_points_added_snapped"] == 1
    assert summary["n_points_added_raw"] == 1


def test_summary_is_derived_from_the_log_not_read_from_the_file():
    doc = _log({"op": "verify_track", "track_id": 0})
    doc["summary"] = {"n_verified": 999, "n_operations": 4242}
    assert curation.curation_summary(doc)["n_operations"] == 1
    assert curation.curation_summary(doc)["n_verified"] == 1


# --------------------------------------------------------------------------
# ground truth
# --------------------------------------------------------------------------


def test_groundtruth_contains_only_verified_tracks():
    result = _straight_result()
    doc = _log(
        {"op": "verify_track", "track_id": 0},
        {"op": "verify_track", "track_id": 2},
        {"op": "reject_track", "track_id": 1},
        # track 3 is left untouched: "not yet reviewed" is not evidence.
    )
    gt = curation.to_groundtruth(result, doc)
    assert sorted(set(gt.points["track_id"])) == [0, 2]
    assert gt.n_tracks == 2
    assert gt.params["gt_position"] == "as_recorded"
    assert gt.params["provenance"] == "manual_curation"
    assert gt.seed == -1, "a human's judgement has no seed"


def test_groundtruth_is_empty_when_nothing_was_verified():
    result = _straight_result()
    gt = curation.to_groundtruth(result, _log({"op": "reject_track", "track_id": 1}))
    assert gt.points.empty
    assert gt.n_tracks == 0


def test_groundtruth_json_round_trip(tmp_path):
    result = _straight_result()
    result.source.z_reduction = "middle"
    result.source.axes_override = "TZYX"
    doc = _log(
        {"op": "verify_track", "track_id": 0},
        {"op": "verify_track", "track_id": 3},
        result=result,
    )
    gt = curation.to_groundtruth(result, doc)
    path = curation.write_groundtruth(gt, tmp_path / "gt.json")

    on_disk = json.loads(path.read_text())
    assert on_disk["schema"] == "mtrack.groundtruth.v1"
    assert [t["id"] for t in on_disk["tracks"]] == [0, 3]

    back = curation.read_groundtruth(path)
    pd.testing.assert_frame_equal(
        back.points.reset_index(drop=True),
        gt.points.reset_index(drop=True),
        check_dtype=False,
    )
    assert back.calib.pixel_size_um == pytest.approx(PIXEL_SIZE_UM)
    assert back.source.n_frames == N_FRAMES
    assert back.source.z_reduction == "middle"
    assert back.source.axes_override == "TZYX"
    assert curation.groundtruth_to_dict(back)["source"] == on_disk["source"]


@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("track_id", 1.9, "safe finite integer"),
        ("frame", 1.9, "safe finite integer"),
        ("y_px", "12.5", "finite number"),
        ("x_px", float("nan"), "finite number"),
    ],
)
def test_groundtruth_reader_rejects_coercive_or_nonfinite_points(
    field, bad_value, message
):
    """Malformed truth must fail instead of silently changing validation data."""
    result = _straight_result(n_tracks=1, n_frames=3)
    gt = curation.to_groundtruth(
        result,
        _log({"op": "verify_track", "track_id": 0}, result=result),
    )
    document = curation.groundtruth_to_dict(gt)
    if field == "track_id":
        document["tracks"][0]["id"] = bad_value
    else:
        document["tracks"][0]["points"][0][field] = bad_value

    with pytest.raises(ValueError, match=message):
        curation.read_groundtruth(document)


def test_groundtruth_reader_rejects_duplicate_tracks_and_point_frames():
    result = _straight_result(n_tracks=1, n_frames=3)
    gt = curation.to_groundtruth(
        result,
        _log({"op": "verify_track", "track_id": 0}, result=result),
    )
    document = curation.groundtruth_to_dict(gt)

    duplicate_track = deepcopy(document)
    duplicate_track["tracks"].append(deepcopy(duplicate_track["tracks"][0]))
    with pytest.raises(ValueError, match="duplicated"):
        curation.read_groundtruth(duplicate_track)

    duplicate_frame = deepcopy(document)
    duplicate_frame["tracks"][0]["points"][1]["frame"] = 0
    with pytest.raises(ValueError, match="strictly increasing"):
        curation.read_groundtruth(duplicate_frame)


def test_synth_reader_preserves_an_empty_curated_truth_audit_scope(tmp_path):
    """Zero verified tracks is still curated provenance, not simulator truth."""
    from mtrack import synth

    result = _straight_result(n_tracks=1, n_frames=3)
    gt = curation.to_groundtruth(
        result,
        _log({"op": "reject_track", "track_id": 0}, result=result),
    )
    path = curation.write_groundtruth(gt, tmp_path / "empty-curated.json")

    back = synth.read_groundtruth(path)
    assert back.points.empty
    assert back.params["provenance"] == "manual_curation"
    assert back.params["coverage"] == gt.params["coverage"]


def test_write_curated_groundtruth_preserves_existing_file_on_failure(tmp_path):
    gt = curation.to_groundtruth(
        _straight_result(), _log({"op": "verify_track", "track_id": 0})
    )
    destination = tmp_path / "gt.json"
    destination.write_text("existing ground truth")
    gt.params["coverage"] = object()

    with pytest.raises(ValueError, match="coverage"):
        curation.write_groundtruth(gt, destination)

    assert destination.read_text() == "existing ground truth"


def test_the_simulator_reader_also_reads_a_curated_ground_truth(tmp_path):
    """Both readers accept simulated and curated ground truth. Simulated points carry
    model measurements such as ``peak_*``, ``tip_*``, ``length_um`` and
    ``speed_um_min``. Curated points record the marked position and review provenance.
    """
    from mtrack import synth

    result = _straight_result()
    gt = curation.to_groundtruth(
        result,
        _log({"op": "verify_track", "track_id": 0}, result=result),
    )
    path = curation.write_groundtruth(gt, tmp_path / "curated_gt.json")

    via_synth = synth.read_groundtruth(path)
    pd.testing.assert_frame_equal(
        via_synth.points.reset_index(drop=True),
        curation.read_groundtruth(path).points.reset_index(drop=True),
        check_dtype=False,
    )
    # It stays a *curated* document: nothing invents the simulator's columns.
    for col in ("peak_y_px", "tip_x_px", "length_um", "speed_um_min"):
        assert col not in via_synth.points.columns
    assert via_synth.params["provenance"] == "manual_curation"

    # Identify a simulated document by the eight extras it stores per point and keep those
    # columns.
    _mv, sim = synth.simulate(
        n_frames=8, height_px=96, width_px=96, n_microtubules=2, seed=404
    )
    sim_path = synth.write_groundtruth(sim, tmp_path / "simulated_gt.json")
    assert synth._has_simulator_point_columns(json.loads(sim_path.read_text()))
    assert "tip_y_px" in synth.read_groundtruth(sim_path).points.columns


def test_groundtruth_keeps_the_gap_flag_and_drops_det_id(tmp_path):
    """A verified track can contain points the linker interpolated. The human
    affirmed the trajectory, not the measurement, so the distinction survives
    into the file — while ``det_id`` does not, because a truth point is a
    reference position, not a detection of the thing being scored."""
    result = _straight_result()
    result.points.loc[result.points["frame"] == 5, "gap"] = True
    result.points.loc[result.points["frame"] == 5, "det_id"] = -1
    result.track_stats["n_points"] = N_FRAMES - 1
    result.track_stats["n_gaps"] = 1

    gt = curation.to_groundtruth(
        result,
        _log({"op": "verify_track", "track_id": 0}, result=result),
    )
    assert set(gt.points["det_id"]) == {-1}
    assert bool(gt.points.set_index("frame").loc[5, "gap"])

    doc = curation.groundtruth_to_dict(gt)
    points = doc["tracks"][0]["points"]
    assert points[5]["gap"] is True
    assert "gap" not in points[4], "the flag is written only when it is true"
    assert "det_id" not in points[5]

    back = curation.read_groundtruth(curation.write_groundtruth(gt, tmp_path / "g.json"))
    pd.testing.assert_frame_equal(
        back.points.reset_index(drop=True),
        gt.points.reset_index(drop=True),
        check_dtype=False,
    )


def test_coverage_marks_a_partial_curation_incomplete():
    """The difference between a ground truth and a spot check, stated in the
    file rather than in a note beside it."""
    result = _straight_result()
    gt = curation.to_groundtruth(
        result,
        _log(
            {"op": "verify_track", "track_id": 0},
            {"op": "reject_track", "track_id": 1},
            # tracks 2 and 3 never reviewed
        ),
    )
    cov = gt.params["coverage"]
    assert cov["complete"] is False
    assert cov["n_verified"] == 1
    assert cov["n_rejected"] == 1
    assert cov["n_unreviewed"] == 2
    # Tracks 2 and 3 span every frame, so no frame is fully reviewed.
    assert cov["fully_reviewed_frames"] == []
    assert cov["fully_reviewed_frame_count"] == 0
    assert "PRECISION is only meaningful" in cov["note"]


def test_coverage_marks_an_exhaustive_curation_complete():
    result = _straight_result()
    gt = curation.to_groundtruth(
        result,
        _log(*[
            {"op": "verify_track" if t % 2 == 0 else "reject_track", "track_id": t}
            for t in range(N_TRACKS)
        ]),
    )
    cov = gt.params["coverage"]
    assert cov["complete"] is True
    assert cov["n_unreviewed"] == 0
    assert cov["fully_reviewed_frames"] == [[0, N_FRAMES - 1]]
    assert cov["fully_reviewed_frame_count"] == N_FRAMES
    assert "whole movie" in cov["note"]


def test_coverage_reports_the_frames_that_are_actually_reviewable():
    """The case that motivates the whole block: a curator works through the
    first stretch of the movie exhaustively and stops. Precision is an error
    rate over that stretch and nowhere else, and the file has to say which."""
    result = _straight_result(n_tracks=2, n_frames=20)
    # Track 0 spans 0-19 and is verified; track 1 is cut down to frames 12-19
    # and left unreviewed, so frames 0-11 are exhaustively judged.
    ops = [{"op": "verify_track", "track_id": 0}]
    ops += [{"op": "delete_point", "track_id": 1, "frame": f} for f in range(12)]
    doc = {
        "schema": curation.SCHEMA_CURATION,
        "created_at": "2026-07-24T12:00:00Z",
        "curator": None,
        "source_result": {
            "sha256": "0" * 64,
            "result_id": result_identity(result),
            "generated_at": result.generated_at,
            "n_tracks": 2,
        },
        "operations": [dict(o, at=f"2026-07-24T12:00:{i:02d}Z") for i, o in enumerate(ops)],
        "track_status": {"0": curation.STATUS_VERIFIED},
        "summary": {},
    }
    gt = curation.to_groundtruth(result, doc)
    cov = gt.params["coverage"]
    assert cov["complete"] is False
    assert cov["fully_reviewed_frames"] == [[0, 11]]
    assert cov["fully_reviewed_frame_count"] == 12
    assert cov["movie_frame_range"] == [0, 19]


def test_coverage_survives_the_json_round_trip(tmp_path):
    result = _straight_result()
    gt = curation.to_groundtruth(result, _log({"op": "verify_track", "track_id": 0}))
    back = curation.read_groundtruth(
        curation.write_groundtruth(gt, tmp_path / "gt.json")
    )
    assert back.params["coverage"] == gt.params["coverage"]


def test_a_groundtruth_without_coverage_reads_as_unknown_not_complete(tmp_path):
    """An older file must not be mistaken for an exhaustively curated one — the
    absence of the block is missing information, not a clean bill of health."""
    result = _straight_result()
    gt = curation.to_groundtruth(result, _log({"op": "verify_track", "track_id": 0}))
    doc = curation.groundtruth_to_dict(gt)
    doc.pop("coverage")
    path = tmp_path / "old.json"
    path.write_text(json.dumps(doc))
    assert curation.read_groundtruth(path).params["coverage"] is None


def test_the_scorer_restricts_precision_to_the_reviewed_frames():
    """Writing the caveat into the file is not enough — the scorer has to read it.

    Before this, ``coverage()`` emitted a correct statement that precision is
    only an error rate inside ``fully_reviewed_frames``, and ``score()`` went on
    returning a whole-movie precision that counted every unreviewed comet as a
    false positive. A caveat the scorer ignores is a note beside the number, and
    notes beside numbers do not survive being copied into a paper.

    Setup: 20 frames. Track 0 is verified across all 20. Track 1 appears only at
    frame 12 and is never reviewed — so frames 0-11 are exhaustively judged and
    12-19 are not. Its late arrival is a property of the *result*, not a curation
    op: a ``delete_point`` would itself be a verdict, which would make those
    points genuine false positives and defeat the point of the fixture.

    Scoring the original result against this truth, track 1's eight points are
    unmatched. Unrestricted that reads as precision 0.71; over the frames
    somebody actually reviewed it is 1.0. The first number is a curation gap
    wearing a tracker's clothes.
    """
    full = _straight_result(n_tracks=2, n_frames=20)
    late = (full.points["track_id"] == 1) & (full.points["frame"] < 12)
    points = full.points.loc[~late].reset_index(drop=True)
    keep_ids = set(points["det_id"])
    detections = full.detections[full.detections["det_id"].isin(keep_ids)].reset_index(drop=True)
    result = Result(
        # Keep the fixture timestamp stable; result_id identifies the content.
        generated_at=full.generated_at,
        source=full.source, calib=full.calib, detections=detections, points=points,
        track_stats=track_statistics(points, full.calib), segments=full.segments,
        flags=full.flags, params=full.params,
    )
    assert int((points["track_id"] == 1).sum()) == 8

    doc = _log({"op": "verify_track", "track_id": 0}, result=result)
    doc["track_status"] = {"0": curation.STATUS_VERIFIED}
    gt = curation.to_groundtruth(result, doc)
    sc = score(result, gt, match_radius_px=2.0)
    det = sc["detection"]

    assert det["precision_scope"] == "fully_reviewed_frames"
    assert sc["precision_scope"] == "fully_reviewed_frames", "the flat alias must carry it too"
    assert det["n_reviewed_frames"] == 12
    # Inside the reviewed stretch every prediction is a verified comet.
    assert det["precision"] == pytest.approx(1.0)
    # Unrestricted, the unreviewed track's 8 points read as false positives.
    assert det["precision_whole_movie"] < det["precision"]
    # F1 must not silently mix a whole-movie recall with a restricted precision.
    assert np.isnan(det["f1"])
    assert "never reviewed" in det["precision_note"]


def test_a_complete_curation_leaves_precision_alone():
    """The restriction must fire only when there is something to restrict."""
    result = _straight_result(n_tracks=2, n_frames=12)
    doc = _log(
        {"op": "verify_track", "track_id": 0},
        {"op": "verify_track", "track_id": 1},
        result=result,
    )
    gt = curation.to_groundtruth(result, doc)
    assert gt.params["coverage"]["complete"] is True
    sc = score(result, gt, match_radius_px=2.0)
    assert sc["detection"]["precision_scope"] == "whole_movie"
    assert "precision_whole_movie" not in sc["detection"]
    assert np.isfinite(sc["detection"]["f1"])


def test_read_groundtruth_rejects_a_foreign_schema(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"schema": "mtrack.result.v1"}))
    with pytest.raises(ValueError, match="expected schema"):
        curation.read_groundtruth(path)


def test_curated_groundtruth_scores_the_original_result():
    """**The acceptance test for the whole feature.**

    A human curates a result: verifies three tracks, rejects one, and corrects
    a single mislocalised point by a known 2.0 px. Exporting the verified
    tracks as ``mtrack.groundtruth.v1`` and scoring the *original, uncurated*
    result against it must (a) work at all, and (b) recover exactly the
    correction the human made — one point wrong by 2.0 px and nothing else.

    If this passes, a curated real movie is scoreable by the same code path as
    a synthetic one, which is the only route this project has to real-data
    validation.
    """
    result = _straight_result()
    moved_track, moved_frame, shift_px = 0, 4, 2.0
    original_y = float(
        _points_of(result, moved_track).set_index("frame").loc[moved_frame, "y_px"]
    )

    doc = _log(
        {"op": "verify_track", "track_id": 0},
        {"op": "verify_track", "track_id": 2},
        {"op": "verify_track", "track_id": 3},
        {"op": "reject_track", "track_id": 1},
        {
            "op": "move_point",
            "track_id": moved_track,
            "frame": moved_frame,
            "from_y_px": original_y,
            "from_x_px": 15.0 + 3.0 * moved_frame,
            "y_px": original_y + shift_px,
            "x_px": 15.0 + 3.0 * moved_frame,
            "moved_px": shift_px,
            # This unit test models a correction made against a
            # full-resolution source patch, not the self-contained viewer's
            # display sprite. Display-derived edits are tested separately and
            # fail closed at the ground-truth boundary.
            "point_source": "manual_snapped_to_source_pixels",
        },
        # The correction lapses track 0's verification, so re-affirm it — this
        # is the real workflow, and it must survive the round trip.
        {"op": "verify_track", "track_id": moved_track},
    )

    gt = curation.to_groundtruth(result, doc)
    assert sorted(set(gt.points["track_id"])) == [0, 2, 3]

    report = score(result, gt, match_radius_px=3.0)

    # Every ground-truth track is fully and exclusively covered: the rejected
    # track is simply absent from the truth, and an extra prediction is not a
    # missed one.
    assert report["recall"] == pytest.approx(1.0)
    assert report["target_effectiveness"] == pytest.approx(1.0)

    # Purity and precision are both below 1, by exactly the rejected track's
    # share. That is the correct behaviour and worth pinning: a human deciding
    # a track is spurious means the tracker emitted something the ground truth
    # says should not be there, and the score has to charge it for that.
    n_pred = report["counts"]["n_pred_points"]
    n_gt = report["counts"]["n_gt_points"]
    assert n_gt == 3 * N_FRAMES
    assert n_pred == N_TRACKS * N_FRAMES
    assert report["precision"] == pytest.approx(n_gt / n_pred)
    assert report["track_purity"] == pytest.approx(3 / N_TRACKS)

    # And the human's 2.0 px correction is the only localisation error there
    # is: one point off by 2.0, the other 35 exact.
    expected_rmse = np.sqrt(shift_px**2 / n_gt)
    assert report["localisation_rmse_px"] == pytest.approx(expected_rmse, rel=1e-6)


def test_groundtruth_scores_perfectly_against_its_own_curated_result():
    """The curated result and the ground truth derived from it agree exactly —
    a sanity floor that catches an off-by-one in the replay."""
    result = _straight_result()
    doc = _log(
        {"op": "verify_track", "track_id": 1},
        {"op": "verify_track", "track_id": 2},
        {"op": "reject_track", "track_id": 0},
        {"op": "reject_track", "track_id": 3},
    )
    curated = curation.apply_curation(result, doc, drop_rejected=True)
    gt = curation.to_groundtruth(result, doc)

    report = score(curated, gt, match_radius_px=3.0)
    assert report["recall"] == pytest.approx(1.0)
    assert report["precision"] == pytest.approx(1.0)
    assert report["f1"] == pytest.approx(1.0)
    assert report["localisation_rmse_px"] == pytest.approx(0.0, abs=1e-9)
    assert report["mota"] == pytest.approx(1.0)
    assert report["idf1"] == pytest.approx(1.0)


def test_groundtruth_from_json_scores_the_same_as_in_memory(tmp_path):
    """The viewer downloads JSON, not a Python object. The file has to be
    worth the same as the object, or the browser half of this feature is
    decorative."""
    result = _straight_result()
    doc = _log(
        {"op": "verify_track", "track_id": 0},
        {"op": "verify_track", "track_id": 2},
    )
    gt = curation.to_groundtruth(result, doc)
    path = curation.write_groundtruth(gt, tmp_path / "gt.json")
    from_disk = curation.read_groundtruth(path)

    a = score(result, gt, match_radius_px=3.0)
    b = score(result, from_disk, match_radius_px=3.0)
    # nan_ok because this curation verifies 2 of 4 tracks, so f1 is deliberately
    # NaN on both sides — see `test_the_scorer_restricts_precision_to_the_reviewed_frames`.
    # "The file is worth the same as the object" has to include agreeing on which
    # numbers are unavailable.
    for key in ("recall", "precision", "f1", "localisation_rmse_px", "mota", "idf1"):
        assert a[key] == pytest.approx(b[key], nan_ok=True), key
    # Here all four tracks span all frames and two are unreviewed, so no frame is
    # free of them and there is no region over which precision is an error rate.
    # NaN is the honest answer; what this test asserts is that the file and the
    # object agree on it.
    assert a["precision_scope"] == b["precision_scope"] == "no_fully_reviewed_frames"


def test_curated_groundtruth_refuses_the_tip_convention():
    """A human clicking a comet head has not measured a plus end. Asking for
    the tip convention must fail loudly rather than return the comet position
    relabelled — that offset is a real ~0.75 px and silently mislabelling it
    would corrupt every score computed against the file."""
    result = _straight_result()
    gt = curation.to_groundtruth(result, _log({"op": "verify_track", "track_id": 0}))
    with pytest.raises(ValueError, match="no 'tip_y_px' column"):
        score(result, gt, position="tip")


# --------------------------------------------------------------------------
# the viewer writes what this module reads
# --------------------------------------------------------------------------


def test_viewer_groundtruth_provenance_survives_python_round_trip():
    """Read the viewer's exact ``groundTruthDoc()`` shape and preserve its attribution
    under ``provenance.curation``.
    """
    expected_curation = {
        "schema": "mtrack.curation.v1",
        "curator": "Dr. Ada Curator",
        "created_at": "2026-07-24T13:20:11Z",
        "n_operations": 2,
        "source_result": {
            "filename": "fixture.tif",
            "sha256": "0" * 64,
            "result_id": "sha256:2d31910ee1143b9907d8afa4cabd353b7789411d49dbee191e2a651e09cb904a",
            "generated_at": "2026-07-24T13:19:00Z",
            "n_tracks": 4,
        },
    }
    viewer_doc = {
        "schema": "mtrack.groundtruth.v1",
        "source": {
            "filename": "fixture.tif",
            "path": "/data/fixture.tif",
            "sha256": "0" * 64,
            "n_frames": 12,
            "height_px": 96,
            "width_px": 96,
            "dtype": "float32",
            "channel": 0,
            "pixel_size_um": PIXEL_SIZE_UM,
            "frame_interval_s": FRAME_INTERVAL_S,
            "calibration_source": "user",
        },
        "seed": None,
        "gt_position": "as_recorded",
        "coverage": {
            "complete": False,
            "n_tracks_curated": 4,
            "n_verified": 1,
            "n_rejected": 1,
            "n_unreviewed": 2,
            "movie_frame_range": [0, 11],
            "fully_reviewed_frames": [],
            "fully_reviewed_frame_count": 0,
            "note": (
                "2 of 4 track(s) were never reviewed. Recall is still an error "
                "rate over the whole movie, but PRECISION is only meaningful "
                "inside fully_reviewed_frames (0 of 12 frames) — elsewhere an "
                "unmatched prediction may simply be a comet nobody looked at."
            ),
        },
        "provenance": {
            "kind": "manual_curation",
            "curation": expected_curation,
        },
        "tracks": [
            {
                "id": 2,
                "points": [
                    {"frame": 3, "y_px": 61.9, "x_px": 24.2},
                    {"frame": 4, "y_px": 63.0, "x_px": 25.0, "gap": True},
                ],
                "segments": [
                    {
                        "kind": "growth",
                        "start_frame": 3,
                        "end_frame": 4,
                        "speed_um_min": 8.576,
                    }
                ],
            }
        ],
    }

    round_tripped = curation.groundtruth_to_dict(
        curation.read_groundtruth(viewer_doc)
    )
    assert round_tripped["provenance"]["kind"] == "manual_curation"
    assert round_tripped["provenance"]["curation"] == expected_curation
    assert (
        round_tripped["provenance"]["curation"]["curator"]
        == "Dr. Ada Curator"
    )


#: Captured verbatim from the browser: this is the document
#: ``viewer/src/curate.js`` downloaded after a Playwright session performed a
#: reject, a verify, a split, a point move and a point delete against the
#: ``_straight_result`` fixture. Committed inline rather than as a file so the
#: two implementations of the replay stay pinned to each other without a
#: fixture that can drift out of sight.
#:
#: One field is not pinned: ``source_result.result_id``. It is a digest of the
#: fixture's result content, so it changes whenever a field is added to a
#: result, and a pinned copy then failed replay with "source_result does not
#: match the tracking result". It is computed here from the same fixture, so
#: this test and the modules that import ``VIEWER_LOG`` follow the fixture.
VIEWER_LOG = {
    "schema": "mtrack.curation.v1",
    "mtrack_version": "0.1.1",
    "created_at": "2026-07-24T13:20:11Z",
    "curator": "playwright",
    "source_result": {
        "filename": "fixture.tif",
        "sha256": "0" * 64,
        "result_id": result_identity(_straight_result()),
        "generated_at": "2026-07-24T13:19:00Z",
        "n_tracks": 4,
    },
    "operations": [
        {"op": "reject_track", "track_id": 1, "at": "2026-07-24T13:20:01Z"},
        {
            "op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 4,
            "at": "2026-07-24T13:20:02Z",
        },
        {
            "op": "move_point", "track_id": 2, "frame": 3,
            "from_y_px": 61.5, "from_x_px": 24.0,
            "y_px": 61.9, "x_px": 24.2, "moved_px": 0.4472,
            "at": "2026-07-24T13:20:03Z",
        },
        {
            "op": "delete_point", "track_id": 3, "frame": 11,
            "y_px": 89.5, "x_px": 48.0,
            "at": "2026-07-24T13:20:04Z",
        },
        {"op": "verify_track", "track_id": 2, "at": "2026-07-24T13:20:05Z"},
    ],
    "track_status": {"1": "rejected", "2": "verified"},
    "summary": {
        "n_operations": 5,
        "n_operations_undone": 2,
        "n_verified": 1,
        "n_rejected": 1,
    },
}


def test_a_log_written_by_the_viewer_replays_here():
    result = _straight_result()
    curated = curation.apply_curation(result, VIEWER_LOG)

    # The split created track 4 and partitioned track 0.
    assert list(_points_of(curated, 0)["frame"]) == list(range(6))
    assert list(_points_of(curated, 4)["frame"]) == list(range(6, N_FRAMES))
    # The move landed where the log says it did.
    moved = _points_of(curated, 2).set_index("frame").loc[3]
    assert moved["y_px"] == pytest.approx(61.9)
    assert moved["x_px"] == pytest.approx(24.2)
    # The delete removed the last frame of track 3.
    assert 11 not in list(_points_of(curated, 3)["frame"])
    # And the verdicts match the map the viewer wrote, which is what `strict`
    # already checked by not raising above.
    assert _status_of(curated, 1) == curation.STATUS_REJECTED
    assert _status_of(curated, 2) == curation.STATUS_VERIFIED
    assert _status_of(curated, 0) == curation.STATUS_UNREVIEWED
    assert "result_id: model.resultId || null" in _js_source()


def test_the_viewers_undo_count_survives_into_the_summary():
    """Undo removes an operation from the log, which is right — the log records
    what was done, not what was attempted. But the *count* of undone operations
    is kept, so a reader can see the session was iterative rather than assume
    the curator was infallible."""
    assert curation.curation_summary(VIEWER_LOG)["n_operations_undone"] == 2


def test_new_curation_is_a_valid_empty_document():
    result = _straight_result()
    doc = curation.new_curation(result, curator="nobody")
    curation.validate_curation(doc)
    assert doc["source_result"]["n_tracks"] == N_TRACKS
    assert doc["source_result"]["result_id"] == result_identity(result)
    curated = curation.apply_curation(result, doc)
    pd.testing.assert_frame_equal(
        curated.points.reset_index(drop=True),
        result.points.reset_index(drop=True),
        check_dtype=False,
    )
    assert set(curated.track_stats["status"]) == {curation.STATUS_UNREVIEWED}


def test_geometry_curation_withholds_stale_segments_instead_of_refitting_old_bounds():
    """A split changes the trajectory and invalidates every inherited phase."""
    result = _straight_result()
    result.segments = pd.DataFrame(
        [
            {
                "track_id": 0, "segment_index": 0, "kind": "growth",
                "start_frame": 0, "end_frame": 4, "duration_s": 8.0,
                "length_um": 1.3, "speed_um_min": 9.8, "r2": 0.99,
            },
            {
                "track_id": 0, "segment_index": 1, "kind": "growth",
                "start_frame": 7, "end_frame": 11, "duration_s": 8.0,
                "length_um": 1.3, "speed_um_min": 9.8, "r2": 0.99,
            },
        ],
        columns=list(SEGMENT_COLUMNS),
    )
    curated = curation.apply_curation(
        result,
        _log(
            {"op": "split_track", "track_id": 0, "at_frame": 6, "new_track_id": 99},
            result=result,
        ),
    )
    assert curated.segments.empty
    assert curated.summary["growth_rate_um_min"] is None
    assert curated.summary["dynamics"]["status"] == "stale_after_geometry_curation"
    assert curated.params["dynamics"]["stale_after_geometry_curation"] is True
    assert "dynamics_stale_after_curation" in {f.code for f in curated.flags}


def test_curation_does_not_recompute_dynamics_with_assumed_calibration():
    result = _straight_result()
    result.calib = Calibration()
    result.segments = pd.DataFrame(
        [
            {
                "track_id": 0,
                "segment_index": 0,
                "kind": "growth",
                "start_frame": 0,
                "end_frame": 4,
                "duration_s": 4.0,
                "length_um": 0.4,
                "speed_um_min": 6.0,
                "r2": 0.99,
            }
        ],
        columns=list(SEGMENT_COLUMNS),
    )
    curated = curation.apply_curation(
        result, _log(result=result)
    )
    assert len(curated.segments) == 1, "status-only curation preserves audit phases"
    assert (
        curated.params["curation"]["scientific_summary_status"]
        == "skipped_no_calibration"
    )
    assert curated.summary["growth_rate_um_min"] is None
    assert curated.summary["dynamics"]["status"] == "skipped"
    assert "dynamics_skipped_no_calibration" in {
        flag.code for flag in curated.flags
    }


def _result_with_four_dynamics_segments() -> Result:
    """A result whose last proposal is an extreme scientific outlier."""
    result = _straight_result()
    outlier = result.points["track_id"] == 3
    frames = result.points.loc[outlier, "frame"].to_numpy(dtype=float)
    result.points.loc[outlier, "x_px"] = 15.0 + 300.0 * frames
    gap_outlier = outlier & (result.points["frame"] > 0)
    result.points.loc[gap_outlier, "gap"] = True
    result.points.loc[gap_outlier, "det_id"] = -1
    result.source.width_px = 4096
    result.track_stats = track_statistics(result.points, result.calib)
    rows = []
    for tid, speed in enumerate((9.0, 10.0, 11.0, 900.0)):
        rows.append(
            {
                "track_id": tid,
                "segment_index": 0,
                "kind": "growth",
                "start_frame": 0,
                "end_frame": N_FRAMES - 1,
                "duration_s": (N_FRAMES - 1) * FRAME_INTERVAL_S,
                "length_um": speed * ((N_FRAMES - 1) * FRAME_INTERVAL_S) / 60.0,
                "speed_um_min": speed,
                "r2": 0.99,
                "backward": False,
            }
        )
    result.segments = pd.DataFrame(
        rows, columns=list(SEGMENT_COLUMNS) + ["backward"]
    )
    dynamics_meta = {
        "method": "optimal_partition",
        "projection": "pca",
        "orient": "first_phase",
        "coordinate_source_used": "centroid",
        "comet_mode": False,
        "min_segment_frames": 3,
        "min_phase_intervals": 2,
        "n_tracks_segmented": 4,
        "n_backward_segments": 0,
        "n_backward_gaps": 0,
        "n_forward_gaps": 0,
    }
    result.segments.attrs["mtrack_dynamics"] = dynamics_meta
    result.params["dynamics"] = dict(dynamics_meta)
    return result


def test_rejected_extreme_outlier_remains_auditable_but_not_scientific():
    result = _result_with_four_dynamics_segments()
    raw_stats = result.track_stats.copy(deep=True)
    expected_path_median = float(
        result.track_stats.loc[
            result.track_stats["track_id"] != 3, "mean_speed_um_min"
        ].median()
    )
    curated = curation.apply_curation(
        result, _log({"op": "reject_track", "track_id": 3}, result=result)
    )

    assert set(curated.points["track_id"]) == {0, 1, 2, 3}
    assert set(curated.track_stats["track_id"]) == {0, 1, 2, 3}
    assert set(curated.segments["track_id"]) == {0, 1, 2, 3}
    assert _status_of(curated, 3) == curation.STATUS_REJECTED
    assert curated.summary["n_tracks"] == 3
    assert curated.summary["growth_rate_um_min"]["median"] == pytest.approx(10.0)
    assert curated.summary["growth_rate_um_min"]["n_tracks_contributing"] == 3
    assert curated.summary["median_path_speed_um_min"] == pytest.approx(
        expected_path_median
    )
    assert curated.summary["median_speed_um_min"] == pytest.approx(
        expected_path_median
    )
    pd.testing.assert_frame_equal(
        curated.track_stats[list(raw_stats.columns)].reset_index(drop=True),
        raw_stats.reset_index(drop=True),
        check_exact=True,
    )
    assert curated.qc["n_tracks_in_points"] == 3
    assert curated.qc["fraction_gap_points"] == pytest.approx(0.0)
    path_report = curated.qc["path_speed_report"]
    assert path_report["population_scope"] == "non_rejected"
    assert path_report["n_tracks_considered"] == 3
    assert path_report["n_tracks_eligible"] == 3
    assert path_report["n_tracks_excluded"] == 0
    assert path_report["n_tracks_unavailable"] == 0
    assert path_report["raw_median_um_min"] == pytest.approx(expected_path_median)
    assert path_report["reportable_median_um_min"] == pytest.approx(
        expected_path_median
    )
    assert curated.qc["median_speed_um_min"] == pytest.approx(
        path_report["reportable_median_um_min"]
    )

    scopes = curated.summary["curation_scopes"]
    assert scopes["default_scientific_scope"] == "non_rejected"
    assert scopes["default_qc_scope"] == "non_rejected"
    assert scopes["all_proposals"]["n_tracks"] == 4
    assert scopes["non_rejected"]["n_tracks"] == 3
    assert scopes["verified_only"]["n_tracks"] == 0


def test_status_only_curation_preserves_segments_and_metadata_exactly():
    result = _result_with_four_dynamics_segments()
    original = result.segments.copy(deep=True)
    original.attrs = deepcopy(result.segments.attrs)
    curated = curation.apply_curation(
        result, _log({"op": "verify_track", "track_id": 0}, result=result)
    )

    pd.testing.assert_frame_equal(curated.segments, original, check_exact=True)
    assert curated.segments.attrs == original.attrs
    assert curated.params["dynamics"].get("status") != "skipped"


def test_status_only_recuration_cannot_clear_an_existing_stale_dynamics_state():
    result = _result_with_four_dynamics_segments()
    stale = curation.apply_curation(
        result,
        _log(
            {
                "op": "move_point",
                "track_id": 0,
                "frame": 5,
                "y_px": 99.0,
                "x_px": 30.0,
            },
            result=result,
        ),
    )
    reopened = curation.apply_curation(
        stale,
        _log({"op": "verify_track", "track_id": 0}, result=stale),
    )

    assert reopened.segments.empty
    assert reopened.summary["dynamics"]["status"] == "stale_after_geometry_curation"
    assert reopened.params["dynamics"]["stale_after_geometry_curation"] is True
    assert reopened.params["dynamics"]["method"] == "optimal_partition"
    assert "dynamics_stale_after_curation" in {f.code for f in reopened.flags}


def test_moving_an_interpolated_gap_makes_it_a_manual_observation():
    result = _straight_result()
    mask = (result.points["track_id"] == 0) & (result.points["frame"] == 5)
    result.points.loc[mask, "gap"] = True
    result.points.loc[mask, "det_id"] = -1
    result.track_stats = track_statistics(result.points, result.calib)
    curated = curation.apply_curation(
        result,
        _log(
            {
                "op": "move_point",
                "track_id": 0,
                "frame": 5,
                "y_px": 15.25,
                "x_px": 30.5,
                "from_y_px": 14.5,
                "from_x_px": 30.0,
                "snapped": True,
            },
            result=result,
        ),
    )
    moved = _points_of(curated, 0).set_index("frame").loc[5]
    assert not bool(moved["gap"])
    assert int(moved["det_id"]) == -1


# ── inter-curator agreement ─────────────────────────────────────────────────
#
# The error bar on a curated dataset. Every other test here measures a tracker
# against one human; these measure the humans against each other, because a
# ground truth two experts place 2 px apart cannot support a 100 nm accuracy
# claim no matter how well the tracker scores against it.


def test_two_identical_curations_agree_perfectly():
    result = _straight_result()
    ops = [{"op": "verify_track", "track_id": t} for t in (0, 1)]
    ops += [{"op": "reject_track", "track_id": t} for t in (2, 3)]
    doc_a = _log(*ops, curator="alice")
    doc_b = _log(*ops, curator="bob")
    r = curation.agreement(result, doc_a, doc_b)

    v = r["verdicts"]
    assert v["n_tracks_comparable"] == N_TRACKS
    assert v["n_rated_by_both"] == N_TRACKS
    assert v["raw_agreement"] == pytest.approx(1.0)
    # Both verdicts are used on both sides, so kappa is defined and maximal.
    assert v["cohen_kappa"] == pytest.approx(1.0)
    assert v["matrix"] == {"rejected/rejected": 2, "verified/verified": 2}

    p = r["positions"]
    assert p["n_points_matched"] == 2 * N_FRAMES        # the two verified tracks
    assert p["n_points_only_a"] == 0 and p["n_points_only_b"] == 0
    assert p["median_distance_px"] == pytest.approx(0.0)
    assert p["max_distance_px"] == pytest.approx(0.0)
    assert r["curator_a"] == "alice" and r["curator_b"] == "bob"


def test_a_moved_point_shows_up_as_the_distance_it_was_moved():
    """The measurement has to recover a disagreement of known size, or it is not
    measuring the disagreement."""
    result = _straight_result()
    moved = _points_of(result, 0).iloc[4]
    move = {
        "op": "move_point",
        "track_id": 0,
        "frame": int(moved["frame"]),
        "y_px": float(moved["y_px"]) + 1.25,
        "x_px": float(moved["x_px"]),
        "from_y_px": float(moved["y_px"]),
        "from_x_px": float(moved["x_px"]),
        "snapped": False,
    }
    verify_all = [{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)]
    doc_a = _log(move, *verify_all, curator="alice")
    doc_b = _log(*verify_all, curator="bob")

    p = curation.agreement(result, doc_a, doc_b)["positions"]
    assert p["n_points_matched"] == N_TRACKS * N_FRAMES
    assert p["median_distance_px"] == pytest.approx(0.0)
    assert p["max_distance_px"] == pytest.approx(1.25)
    assert p["max_distance_nm"] == pytest.approx(1.25 * PIXEL_SIZE_UM * 1000)


def test_agreement_with_unknown_pixel_size_reports_pixels_only():
    result = _straight_result()
    result.calib = Calibration()
    verify_all = [
        {"op": "verify_track", "track_id": t} for t in range(N_TRACKS)
    ]
    doc_a = _log(*verify_all, curator="alice", result=result)
    doc_b = _log(*verify_all, curator="bob", result=result)
    report = curation.agreement(result, doc_a, doc_b)
    positions = report["positions"]
    assert positions["median_distance_px"] == pytest.approx(0.0)
    assert positions["median_distance_nm"] is None
    assert positions["p95_distance_nm"] is None
    assert positions["max_distance_nm"] is None
    assert positions["pixel_size_calibration"] in {"assumed", "unknown"}
    assert "Physical inter-curator distances are unavailable" in report["note"]


def test_a_point_only_one_curator_kept_is_counted_not_averaged():
    """Averaging an unmatched point into a distance would hide a disagreement
    about *existence* inside a plausible-looking median."""
    result = _straight_result()
    verify_all = [{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)]
    doc_a = _log(*verify_all, curator="alice")
    doc_b = _log(
        {"op": "delete_point", "track_id": 0, "frame": 6},
        *verify_all,
        curator="bob",
    )

    p = curation.agreement(result, doc_a, doc_b)["positions"]
    assert p["n_points_only_a"] == 1, "alice kept a point bob deleted"
    assert p["n_points_only_b"] == 0
    assert p["median_distance_px"] == pytest.approx(0.0)
    assert "kept by only one curator" in curation.agreement(result, doc_a, doc_b)["note"]


def test_kappa_is_nan_under_unanimity_rather_than_1():
    """Two curators who verify everything agree perfectly and carry no evidence
    about their agreement: with one category occupied, expected agreement is 1
    and kappa is 0/0. Reporting 1.0 would claim the strongest possible evidence
    from a dataset containing none."""
    result = _straight_result()
    ops = [{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)]
    r = curation.agreement(result, _log(*ops), _log(*ops))

    v = r["verdicts"]
    assert v["raw_agreement"] == pytest.approx(1.0)
    assert math.isnan(v["cohen_kappa"])
    assert "unanimity, not evidence of skill" in v["kappa_note"]


def test_kappa_near_zero_names_the_curator_with_no_marginal_variance():
    """The reading that looks like a broken statistic and is not: 75% raw
    agreement with kappa 0, because one curator never rejected anything."""
    result = _straight_result()
    doc_a = _log(*[{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)],
                 curator="alice")
    doc_b = _log(
        *[{"op": "verify_track", "track_id": t} for t in range(N_TRACKS - 1)],
        {"op": "reject_track", "track_id": N_TRACKS - 1},
        curator="bob",
    )

    v = curation.agreement(result, doc_a, doc_b)["verdicts"]
    assert v["raw_agreement"] == pytest.approx(0.75)
    assert v["cohen_kappa"] == pytest.approx(0.0)
    assert "curator a marked every track verified" in v["kappa_note"]
    assert "raw_agreement" in v["kappa_note"], "the note must point somewhere useful"


def test_a_split_makes_track_ids_incomparable():
    """A split invents an id and a merge consumes one, so after either, an id no
    longer denotes what it denoted in the pristine result. Two curators can both
    mint the same new id for different objects."""
    result = _straight_result()
    verify_all = [{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)]
    doc_a = _log(
        {"op": "split_track", "track_id": 1, "at_frame": 6, "new_track_id": 99},
        *verify_all,
        curator="alice",
    )
    doc_b = _log(*verify_all, curator="bob")

    r = curation.agreement(result, doc_a, doc_b)
    v = r["verdicts"]
    assert v["n_tracks_in_result"] == N_TRACKS
    assert v["n_tracks_comparable"] == N_TRACKS - 1, "track 1 is no longer the same object"
    assert v["n_tracks_structurally_changed"] == 2, "the original and the new id"

    # The split leaves the *tail* (id 99) unreviewed, because a split returns
    # both halves to unreviewed and `verify_all` names only the original ids. So
    # frames 6-11 carry an unjudged track for alice and fall outside the scope —
    # 24 points, not 48. That is the coverage rule doing its job, not a defect:
    # in those frames an unmatched point could be the half nobody re-checked.
    assert r["positions"]["scope_frame_ranges"] == [[0, 5]]
    assert r["positions"]["n_points_matched"] == N_TRACKS * 6

    # Verify the tail too and the whole movie is back in scope, which is the
    # point worth pinning: geometric matching does not care that a track changed
    # id, only that the points are still there.
    doc_a2 = _log(
        {"op": "split_track", "track_id": 1, "at_frame": 6, "new_track_id": 99},
        *verify_all,
        {"op": "verify_track", "track_id": 99},
        curator="alice",
    )
    p2 = curation.agreement(result, doc_a2, doc_b)["positions"]
    assert p2["scope_frame_count"] == N_FRAMES
    assert p2["n_points_matched"] == N_TRACKS * N_FRAMES
    assert p2["max_distance_px"] == pytest.approx(0.0)


def test_positions_are_compared_only_where_both_curators_finished():
    """Outside the frames both curators completed, an unmatched point may be a
    comet one of them had not reached. Counting that as disagreement measures
    pace, not judgement — the same reason `coverage` exists."""
    result = _straight_result()
    doc_a = _log(*[{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)],
                 curator="alice")
    doc_b = _log({"op": "verify_track", "track_id": 0}, curator="bob")  # stopped early

    r = curation.agreement(result, doc_a, doc_b)
    assert r["coverage_a"]["complete"] is True
    assert r["coverage_b"]["complete"] is False
    # Every frame carries one of bob's unreviewed tracks, so nothing is in scope.
    assert r["positions"]["scope_frame_ranges"] == []
    assert r["positions"]["scope_frame_count"] == 0
    assert r["positions"]["n_points_matched"] == 0
    assert "finished no frame in common" in r["note"]


def test_agreement_survives_json():
    """It is a report, and a report that cannot be written to disk is a report
    that gets retyped by hand."""
    result = _straight_result()
    ops = [{"op": "verify_track", "track_id": t} for t in (0, 1)]
    ops += [{"op": "reject_track", "track_id": t} for t in (2, 3)]
    r = curation.agreement(result, _log(*ops, curator="a"), _log(*ops, curator="b"))
    text = json.dumps(validate.json_safe(r), allow_nan=False)
    assert json.loads(text)["verdicts"]["cohen_kappa"] == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# The coverage note ships twice, and it shipped a falsehood twice
# --------------------------------------------------------------------------- #

VIEWER_CURATE_JS = (
    Path(__file__).resolve().parents[2] / "viewer" / "src" / "curate.js"
)

#: These forbidden assertions would imply complete truth coverage from a verdict on every
#: proposal. Curated recall depends on which missed tracks the curator traces.
RETIRED_CLAIMS = (
    "precision and recall are both error rates over the whole movie",
    "precision and recall \nare both error rates over the whole movie",
    "Recall is still an error rate over the whole movie",
)


def _js_source() -> str:
    return VIEWER_CURATE_JS.read_text()


def _notes_from_python() -> list[str]:
    """The note in both branches: everything reviewed, and not."""
    result = _straight_result()
    everything = [{"op": "verify_track", "track_id": t} for t in range(N_TRACKS)]
    full = curation.coverage(
        curation.apply_curation(result, _log(*everything)), n_frames=N_FRAMES
    )
    partial = curation.coverage(
        curation.apply_curation(result, _log(everything[0])), n_frames=N_FRAMES
    )
    assert full["complete"] and not partial["complete"], "fixture no longer covers both"
    return [full["note"], partial["note"]]


@pytest.mark.parametrize("claim", RETIRED_CLAIMS)
def test_the_retired_recall_claim_is_gone_from_both_implementations(claim):
    """It said completeness made recall an error rate over the whole movie. It
    does not, and cannot: curation only corrects what the tracker proposed."""
    flat = " ".join(claim.split())
    for note in _notes_from_python():
        assert flat not in " ".join(note.split()), f"still in curation.py: {flat!r}"
    js = " ".join(_js_source().split()).replace("' + '", "").replace("' +'", "")
    assert flat not in js, f"still in curate.js: {flat!r}"


def test_both_implementations_say_precision_is_the_one_completeness_buys():
    notes = _notes_from_python()
    js = " ".join(_js_source().split()).replace("' + '", "").replace("' +'", "")
    for phrase in (
        "PRECISION is an error rate over the whole movie",
        "RECALL is not",
        "Synthetic validation remains the only unbiased recall",
    ):
        assert phrase in notes[0], f"missing from curation.py complete note: {phrase!r}"
        assert phrase in js, f"missing from curate.js: {phrase!r}"


def test_the_partial_note_denies_recall_everywhere_not_just_outside_review():
    """The subtle half. Restricting *precision* to reviewed frames is right and
    was already right; the bug was implying recall is fine outside them."""
    partial = _notes_from_python()[1]
    assert "PRECISION is only meaningful inside fully_reviewed_frames" in partial
    assert "RECALL is not an unbiased error rate anywhere" in partial
    js = " ".join(_js_source().split()).replace("' + '", "").replace("' +'", "")
    assert "RECALL is not an unbiased error rate anywhere" in js


def test_both_implementations_point_at_the_document_that_was_always_right():
    js = " ".join(_js_source().split())
    for note in _notes_from_python():
        assert "docs/CURATION.md" in note
    assert "docs/CURATION.md" in js


def test_recuration_tells_dynamics_how_big_the_frame_was(monkeypatch):
    """The same unwired argument as in the pipeline, one recompute later.

    Curation has no ``Movie`` in hand, so the frame size has to come from the
    recorded source metadata. Without it every field-edge exit is recounted as a
    catastrophe, and the curated result disagrees with the original run for a
    reason that has nothing to do with what the curator did.
    """
    from mtrack import dynamics

    seen: dict = {}
    real = dynamics.compute_summary

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(dynamics, "compute_summary", spy)
    curation.apply_curation(_straight_result(), _log())

    assert seen["shape_yx"] == (128, 128)
    assert seen["n_frames"] == N_FRAMES


def test_same_second_shifted_result_is_rejected_by_content_identity():
    """The digest rejects changed coordinates when weaker fields all match."""
    other_run = _straight_result()
    other_run.points["x_px"] = other_run.points["x_px"] + 37.0

    doc = _log({"op": "verify_track", "track_id": 1, "timestamp": "2026-07-24T13:20:00Z"})
    other_run.result_id = doc["source_result"]["result_id"]

    with pytest.raises(ValueError, match="result_id"):
        curation.apply_curation(other_run, doc, strict=True)


def test_pre_path_redaction_curation_identity_replays_but_mutation_does_not(
    tmp_path,
):
    """The source-metadata migration must not orphan an existing curation log.

    Pre-migration v1 identity included the absolute path and omitted the three
    axis-provenance fields. A current reader sanitises both when it re-emits the
    result. Strict replay accepts that one recomputed legacy spelling, while a
    changed coordinate still matches neither spelling and is refused.
    """
    original = _straight_result()
    legacy_document = result_to_dict(original, include_detections=False)
    legacy_document["source"]["path"] = "/old-workstation/private/movie.tif"
    for field in ("raw_axes", "effective_axes", "axis_interpretation_source"):
        legacy_document["source"].pop(field, None)
    legacy_id = _document_result_identity(legacy_document)
    legacy_document["result_id"] = legacy_id
    path = tmp_path / "legacy-result.json"
    path.write_text(json.dumps(legacy_document))

    loaded = read_result(path)
    assert loaded.result_id != legacy_id, "reader did not sanitise the legacy id"
    log = _log(result=loaded)
    log["source_result"]["result_id"] = legacy_id
    replay_state = curation.replay(loaded, log)
    assert replay_state.problems == []
    assert set(replay_state.tracks) == set(loaded.points["track_id"])
    replayed = curation.apply_curation(loaded, log, strict=True)
    pd.testing.assert_frame_equal(replayed.points, loaded.points)

    loaded.points.loc[loaded.points.index[0], "x_px"] += 0.25
    with pytest.raises(ValueError, match="result_id"):
        curation.apply_curation(loaded, log, strict=True)


def test_a_matching_result_identity_applies():
    result = _straight_result()
    doc = _log({"op": "verify_track", "track_id": 1, "timestamp": "2026-07-24T13:20:00Z"})
    doc["source_result"] = {
        "sha256": result.source.sha256,
        "result_id": result_identity(result),
        "generated_at": result.generated_at,
        "n_tracks": result.n_tracks,
    }
    out = curation.apply_curation(result, doc, strict=True)
    assert _status_of(out, 1) == "verified"

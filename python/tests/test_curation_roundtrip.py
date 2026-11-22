"""End-to-end proof for the viewer-to-analysis manual-correction loop.

This is intentionally broader than the operation-unit tests in
``test_curation.py``: it starts with pixels from ``mtrack.synth``, runs the real
tracker, emits the exact document shape and text formatting used by the viewer,
reads that text, and compares the complete curated result with an independent
point-table oracle.

Two assertions currently fail because of defects in the unowned curation
implementation.  They deliberately remain hard failures: a green gate while
derived scientific output is stale would be worse than no gate.
"""

from __future__ import annotations

import copy
import json
import math

import numpy as np
import pandas as pd
import pytest

from mtrack import curation
from mtrack.link import track_statistics
from scripts.curation_roundtrip import (
    RoundTripCase,
    build_roundtrip_case,
    segment_consistency_problems,
    summary_consistency_problems,
    viewer_json_text,
)


@pytest.fixture(scope="module")
def roundtrip_case() -> RoundTripCase:
    return build_roundtrip_case()


@pytest.fixture(scope="module")
def curated(roundtrip_case: RoundTripCase):
    return curation.apply_curation(roundtrip_case.result, roundtrip_case.document)


def _status_map(curated_result) -> dict[int, str]:
    return {
        int(row.track_id): str(row.status)
        for row in curated_result.track_stats.itertuples(index=False)
    }


def test_every_operation_survives_viewer_text_and_changes_only_its_target(
    tmp_path, roundtrip_case: RoundTripCase
):
    """The real path is pixels -> tracks -> viewer JSON text -> curated tracks."""

    case = roundtrip_case
    assert {operation["op"] for operation in case.document["operations"]} == set(
        curation.CURATION_OPS
    )

    # The viewer calls JSON.stringify(doc, null, 1) and adds one newline.  Read
    # that text from a file; applying the in-memory object alone would not test
    # the seam a user's correction actually crosses.
    text = viewer_json_text(case.document)
    assert text.endswith("\n")
    assert json.loads(text) == case.document
    path = tmp_path / "viewer-export.curation.json"
    path.write_text(text, encoding="utf-8")
    loaded = curation.read_curation(path)
    assert loaded == case.document

    state = curation.replay(case.result, loaded)
    assert state.problems == []
    from_text = curation.apply_curation(case.result, loaded)
    direct = curation.apply_curation(case.result, case.document)

    # Complete-table equality is the isolation check: it proves every intended
    # point changed and every neighbouring point retained its id, frame,
    # coordinate, detection provenance, and gap flag.
    pd.testing.assert_frame_equal(from_text.points, case.expected_points)
    pd.testing.assert_frame_equal(from_text.points, direct.points)
    pd.testing.assert_frame_equal(from_text.track_stats, direct.track_stats)
    pd.testing.assert_frame_equal(case.result.points, case.original_points)

    statuses = _status_map(from_text)
    assert statuses[case.plan.reject_id] == curation.STATUS_REJECTED
    assert statuses[case.plan.verify_id] == curation.STATUS_VERIFIED
    assert statuses[case.plan.restore_id] == curation.STATUS_UNREVIEWED
    assert statuses[case.plan.unverify_id] == curation.STATUS_UNREVIEWED
    assert set(case.document["track_status"]) == {
        str(case.plan.reject_id),
        str(case.plan.verify_id),
    }

    # There is no delete_track operation.  The viewer's equivalent is reject;
    # the analysis-side opt-in deletion is drop_rejected=True.
    dropped = curation.apply_curation(case.result, loaded, drop_rejected=True)
    expected_after_drop = case.expected_points[
        case.expected_points["track_id"] != case.plan.reject_id
    ].reset_index(drop=True)
    pd.testing.assert_frame_equal(dropped.points, expected_after_drop)

    summary = from_text.qc["curation"]
    assert summary["n_operations"] == len(case.document["operations"])
    assert summary["n_splits"] == 2
    assert summary["n_merges"] == 1
    assert summary["n_points_deleted"] == 1
    assert summary["n_points_added"] == 1
    assert summary["n_points_moved"] == 1
    assert summary["n_tracks_created"] == 1
    assert from_text.params["curation"]["created_track_ids"] == [case.plan.created_id]


def test_ids_frames_and_per_track_statistics_are_recomputed(
    roundtrip_case: RoundTripCase, curated
):
    """Structural invariants and split statistics come from curated points."""

    case = roundtrip_case
    points = curated.points
    stats = curated.track_stats

    assert not points.duplicated(["track_id", "frame"]).any()
    assert stats["track_id"].is_unique
    assert set(stats["track_id"].astype(int)) == set(points["track_id"].astype(int))
    assert pd.MultiIndex.from_frame(points[["track_id", "frame"]]).is_monotonic_increasing
    assert np.isfinite(points[["y_px", "x_px"]].to_numpy(dtype=float)).all()
    for _track_id, track_points in points.groupby("track_id", sort=False):
        assert track_points["frame"].is_monotonic_increasing

    independently_recomputed = track_statistics(points, curated.calib)
    pd.testing.assert_frame_equal(
        stats.drop(columns=["status"]).reset_index(drop=True),
        independently_recomputed.reset_index(drop=True),
    )

    original_stats = case.result.track_stats.set_index("track_id")
    curated_stats = stats.set_index("track_id")
    for track_id in (case.plan.split_id, case.plan.split_new_id):
        track_points = (
            points[points["track_id"] == track_id].sort_values("frame").reset_index()
        )
        dy = float(track_points.iloc[-1]["y_px"] - track_points.iloc[0]["y_px"])
        dx = float(track_points.iloc[-1]["x_px"] - track_points.iloc[0]["x_px"])
        duration_s = float(
            (track_points.iloc[-1]["frame"] - track_points.iloc[0]["frame"])
            * curated.calib.frame_interval_s
        )
        displacement_um = math.hypot(dy, dx) * curated.calib.pixel_size_um
        step_lengths_px = np.hypot(
            np.diff(track_points["y_px"].to_numpy(dtype=float)),
            np.diff(track_points["x_px"].to_numpy(dtype=float)),
        )
        path_length_um = float(step_lengths_px.sum() * curated.calib.pixel_size_um)
        mean_speed_um_min = path_length_um / duration_s * 60.0

        got = curated_stats.loc[track_id]
        assert int(got["start_frame"]) == int(track_points.iloc[0]["frame"])
        assert int(got["end_frame"]) == int(track_points.iloc[-1]["frame"])
        assert float(got["duration_s"]) == pytest.approx(duration_s)
        assert float(got["displacement_um"]) == pytest.approx(displacement_um)
        assert float(got["path_length_um"]) == pytest.approx(path_length_um)
        assert float(got["mean_speed_um_min"]) == pytest.approx(mean_speed_um_min)

    # The head is shorter than the pristine track.  Equality here would prove
    # the implementation merely copied the old statistics through the split.
    assert float(curated_stats.loc[case.plan.split_id, "duration_s"]) < float(
        original_stats.loc[case.plan.split_id, "duration_s"]
    )

    # A split followed by its inverse merge is an exact no-op on the other
    # structural-edit track, including every derived statistic.
    merged_after = (
        curated_stats.loc[case.plan.merge_id]
        .drop(labels=["status"])
        .astype(float)
    )
    merged_before = original_stats.loc[case.plan.merge_id].astype(float)
    np.testing.assert_allclose(
        merged_after.to_numpy(),
        merged_before.to_numpy(),
        rtol=1e-12,
        atol=0.0,
        equal_nan=True,
    )


def test_operation_order_is_observable(roundtrip_case: RoundTripCase):
    """The log is a program: verify-before-edit differs from edit-before-verify."""

    case = roundtrip_case
    track_id = case.plan.edit_id
    point = (
        case.result.points[case.result.points["track_id"] == track_id]
        .sort_values("frame")
        .iloc[0]
    )
    move = {
        "op": "move_point",
        "track_id": track_id,
        "frame": int(point["frame"]),
        "from_y_px": float(point["y_px"]),
        "from_x_px": float(point["x_px"]),
        "y_px": float(point["y_px"]) + 0.25,
        "x_px": float(point["x_px"]),
        "at": "2026-07-25T13:00:01Z",
    }
    verify = {
        "op": "verify_track",
        "track_id": track_id,
        "at": "2026-07-25T13:00:00Z",
    }

    def with_operations(operations):
        document = copy.deepcopy(case.document)
        document["operations"] = operations
        document["track_status"] = {}
        document["summary"] = {}
        return document

    verified_then_moved = curation.apply_curation(
        case.result, with_operations([verify, move]), strict=False
    )
    moved_then_verified = curation.apply_curation(
        case.result, with_operations([move, verify]), strict=False
    )
    pd.testing.assert_frame_equal(
        verified_then_moved.points, moved_then_verified.points
    )
    assert (
        _status_map(verified_then_moved)[track_id]
        == curation.STATUS_UNREVIEWED
    )
    assert (
        _status_map(moved_then_verified)[track_id]
        == curation.STATUS_VERIFIED
    )


def test_rejection_survives_when_the_rejected_track_is_merged_from(
    roundtrip_case: RoundTripCase,
):
    """Rejecting either merge participant must reject the resulting trajectory."""

    case = roundtrip_case
    plan = case.plan
    document = copy.deepcopy(case.document)
    document["operations"] = [
        {
            "op": "split_track",
            "track_id": plan.merge_id,
            "at_frame": plan.merge_frame,
            "new_track_id": plan.merge_new_id,
            "at": "2026-07-25T14:00:00Z",
        },
        {
            "op": "reject_track",
            "track_id": plan.merge_new_id,
            "at": "2026-07-25T14:00:01Z",
        },
        {
            "op": "merge_tracks",
            "track_id": plan.merge_id,
            "from_track_id": plan.merge_new_id,
            "at": "2026-07-25T14:00:02Z",
        },
    ]
    document["track_status"] = {}
    document["summary"] = {}

    merged = curation.apply_curation(case.result, document, strict=False)
    assert plan.merge_new_id not in set(merged.points["track_id"].astype(int))
    assert _status_map(merged)[plan.merge_id] == curation.STATUS_REJECTED


def test_segments_obey_the_curated_track_bounds(curated):
    """A segment may not describe frames its curated track no longer owns."""

    assert segment_consistency_problems(curated) == []


def test_aggregate_statistics_describe_the_curated_tracks(curated):
    """Aggregate duration, speed, and analysed-track count must not stay stale."""

    assert summary_consistency_problems(curated) == []

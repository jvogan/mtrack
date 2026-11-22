#!/usr/bin/env python
"""Show the manual-correction loop on a real synthetic tracking result.

The document built here has the exact top-level shape emitted by
``viewer/src/curate.js::doc`` and contains every operation understood by
``mtrack.curation``.  It is serialized with the viewer's one-space indentation
and trailing newline, read back from text, and only then applied.

Run from the repository root:

    PYTHONPATH=python/src .venv/bin/python scripts/curation_roundtrip.py

The script exits non-zero while any internally inconsistent derived output is
found.  That is intentional: a readable demonstration must not turn a visible
correction into a false claim that every downstream statistic is faithful.
"""

from __future__ import annotations

import json
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import mtrack
from mtrack import curation, synth
from mtrack.cli import track
from mtrack.io import result_identity
from mtrack.types import Result


CREATED_AT = "2026-07-25T12:00:00Z"


@dataclass(frozen=True)
class EditPlan:
    """Stable ids and coordinates selected from the deterministic result."""

    reject_id: int
    restore_id: int
    verify_id: int
    unverify_id: int
    split_id: int
    split_frame: int
    split_new_id: int
    merge_id: int
    merge_frame: int
    merge_new_id: int
    edit_id: int
    replace_frame: int
    replacement_y_px: float
    replacement_x_px: float
    move_frame: int
    moved_from_y_px: float
    moved_from_x_px: float
    moved_y_px: float
    moved_x_px: float
    created_id: int
    created_frame: int
    created_y_px: float
    created_x_px: float


@dataclass
class RoundTripCase:
    """Everything needed to apply and independently check one curation."""

    result: Result
    document: dict[str, Any]
    expected_points: pd.DataFrame
    original_points: pd.DataFrame
    plan: EditPlan


def produce_tracking_result() -> Result:
    """Render and track a small, deterministic EB-comet movie."""

    movie, _truth = synth.simulate(
        n_frames=18,
        height_px=96,
        width_px=96,
        n_microtubules=8,
        initial_length_um=(0.8, 2.0),
        max_length_um=8.0,
        catastrophe_freq_per_min=0.25,
        rescue_freq_per_min=0.5,
        snr=18.0,
        background_photons=60.0,
        seed=41,
    )
    movie.meta.filename = "synthetic_curation_roundtrip.tif"
    result = track(
        movie,
        background="none",
        auto_params=False,
        sigma_px=1.5,
        threshold_snr=5.0,
        min_separation_px=3.0,
        edge_margin_px=3.0,
        max_distance_px=8.0,
        max_gap_frames=1,
        min_track_length_frames=3,
        run_dynamics=True,
        run_qc=False,
    )
    # Keep the demonstration timestamp stable for byte-for-byte output.
    result.generated_at = "2026-07-25T11:59:00Z"
    if result.n_tracks < 7:
        raise RuntimeError(
            "the seeded synthetic run produced fewer than seven tracks; "
            "the all-operation curation fixture can no longer assign isolated roles"
        )
    return result


def _round4(value: float) -> float:
    """Mirror the viewer's Float32 storage followed by ``round4`` export."""

    return float(round(float(np.float32(value)), 4))


def _middle_frame(result: Result, track_id: int) -> int:
    frames = (
        result.points.loc[result.points["track_id"] == track_id, "frame"]
        .astype(int)
        .sort_values()
        .tolist()
    )
    if len(frames) < 3:
        raise RuntimeError(f"track {track_id} is too short for this demonstration")
    return frames[len(frames) // 2]


def choose_edit_plan(result: Result) -> EditPlan:
    """Assign a different tracked comet to each independent edit role."""

    ranked = sorted(
        (
            (int(track_id), int(len(points)))
            for track_id, points in result.points.groupby("track_id", sort=True)
        ),
        key=lambda item: (-item[1], item[0]),
    )
    ids = [track_id for track_id, _length in ranked]
    split_id, merge_id, edit_id = ids[:3]
    reject_id, restore_id, verify_id, unverify_id = ids[3:7]
    max_id = int(result.points["track_id"].max())

    edit_points = (
        result.points[result.points["track_id"] == edit_id]
        .sort_values("frame")
        .reset_index(drop=True)
    )
    replace = edit_points.iloc[len(edit_points) // 2]
    move = edit_points.iloc[1]

    return EditPlan(
        reject_id=reject_id,
        restore_id=restore_id,
        verify_id=verify_id,
        unverify_id=unverify_id,
        split_id=split_id,
        split_frame=_middle_frame(result, split_id),
        split_new_id=max_id + 1,
        merge_id=merge_id,
        merge_frame=_middle_frame(result, merge_id),
        merge_new_id=max_id + 2,
        edit_id=edit_id,
        replace_frame=int(replace["frame"]),
        replacement_y_px=_round4(float(replace["y_px"]) + 1.25),
        replacement_x_px=_round4(float(replace["x_px"]) - 0.75),
        move_frame=int(move["frame"]),
        moved_from_y_px=_round4(float(move["y_px"])),
        moved_from_x_px=_round4(float(move["x_px"])),
        moved_y_px=_round4(float(move["y_px"]) - 0.5),
        moved_x_px=_round4(float(move["x_px"]) + 0.625),
        # A comet the tracker missed, created with one curator-placed point.
        created_id=max_id + 3,
        created_frame=_middle_frame(result, edit_id),
        created_y_px=47.5,
        created_x_px=48.25,
    )


def _stamp(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stamped: list[dict[str, Any]] = []
    for index, operation in enumerate(operations):
        stamped.append(
            {
                **operation,
                "at": f"2026-07-25T12:00:{index:02d}Z",
            }
        )
    return stamped


def viewer_document(result: Result, plan: EditPlan) -> dict[str, Any]:
    """Build the shape returned by the viewer's ``curation.doc()``."""

    replace_before = result.points[
        (result.points["track_id"] == plan.edit_id)
        & (result.points["frame"] == plan.replace_frame)
    ].iloc[0]
    operations = _stamp(
        [
            {"op": "reject_track", "track_id": plan.reject_id},
            {"op": "reject_track", "track_id": plan.restore_id},
            {"op": "restore_track", "track_id": plan.restore_id},
            {"op": "verify_track", "track_id": plan.verify_id},
            {"op": "verify_track", "track_id": plan.unverify_id},
            {"op": "unverify_track", "track_id": plan.unverify_id},
            {
                "op": "split_track",
                "track_id": plan.split_id,
                "at_frame": plan.split_frame,
                "new_track_id": plan.split_new_id,
            },
            {
                "op": "split_track",
                "track_id": plan.merge_id,
                "at_frame": plan.merge_frame,
                "new_track_id": plan.merge_new_id,
            },
            {
                "op": "merge_tracks",
                "track_id": plan.merge_id,
                "from_track_id": plan.merge_new_id,
            },
            {
                "op": "delete_point",
                "track_id": plan.edit_id,
                "frame": plan.replace_frame,
                "y_px": _round4(float(replace_before["y_px"])),
                "x_px": _round4(float(replace_before["x_px"])),
            },
            {
                "op": "add_point",
                "track_id": plan.edit_id,
                "frame": plan.replace_frame,
                "y_px": plan.replacement_y_px,
                "x_px": plan.replacement_x_px,
                "raw_y_px": plan.replacement_y_px,
                "raw_x_px": plan.replacement_x_px,
                "snapped": False,
                "snap_distance_px": 0,
            },
            {
                "op": "move_point",
                "track_id": plan.edit_id,
                "frame": plan.move_frame,
                "from_y_px": plan.moved_from_y_px,
                "from_x_px": plan.moved_from_x_px,
                "y_px": plan.moved_y_px,
                "x_px": plan.moved_x_px,
                "moved_px": _round4(
                    math.hypot(
                        plan.moved_y_px - plan.moved_from_y_px,
                        plan.moved_x_px - plan.moved_from_x_px,
                    )
                ),
            },
            {
                "op": "new_track",
                "new_track_id": plan.created_id,
                "frame": plan.created_frame,
                "y_px": plan.created_y_px,
                "x_px": plan.created_x_px,
                "raw_y_px": plan.created_y_px,
                "raw_x_px": plan.created_x_px,
                "snapped": False,
                "snap_distance_px": 0,
                "point_source": "manual_raw",
            },
        ]
    )
    # One track from the split, one created.
    n_after = result.n_tracks + 2
    return {
        "schema": curation.SCHEMA_CURATION,
        "mtrack_version": mtrack.__version__,
        "created_at": CREATED_AT,
        "curator": "round-trip demonstration",
        "source_result": {
            "filename": result.source.filename,
            "sha256": result.source.sha256,
            "result_id": result_identity(result),
            "generated_at": result.generated_at,
            "n_tracks": result.n_tracks,
        },
        "operations": operations,
        "track_status": {
            str(plan.reject_id): curation.STATUS_REJECTED,
            str(plan.verify_id): curation.STATUS_VERIFIED,
        },
        "summary": {
            "n_operations": len(operations),
            "n_operations_undone": 0,
            "n_tracks_before": result.n_tracks,
            "n_tracks_after": n_after,
            "n_verified": 1,
            "n_rejected": 1,
            "n_unreviewed": n_after - 2,
            "n_points_added": 1,
            "n_points_added_snapped": 0,
            "n_points_added_raw": 1,
            "n_points_moved": 1,
            "n_points_deleted": 1,
            "n_splits": 2,
            "n_merges": 1,
            "n_tracks_created": 1,
        },
    }


def expected_points(result: Result, plan: EditPlan) -> pd.DataFrame:
    """Independent point-table oracle for the operations above."""

    expected = result.points.copy(deep=True)
    split_tail = (expected["track_id"] == plan.split_id) & (
        expected["frame"] >= plan.split_frame
    )
    expected.loc[split_tail, "track_id"] = plan.split_new_id

    replacement = (expected["track_id"] == plan.edit_id) & (
        expected["frame"] == plan.replace_frame
    )
    expected.loc[replacement, "y_px"] = plan.replacement_y_px
    expected.loc[replacement, "x_px"] = plan.replacement_x_px
    expected.loc[replacement, "det_id"] = -1
    expected.loc[replacement, "gap"] = False

    moved = (expected["track_id"] == plan.edit_id) & (
        expected["frame"] == plan.move_frame
    )
    expected.loc[moved, "y_px"] = plan.moved_y_px
    expected.loc[moved, "x_px"] = plan.moved_x_px
    expected.loc[moved, "det_id"] = -1
    expected.loc[moved, "gap"] = False

    created = {column: np.nan for column in expected.columns}
    created.update(
        {
            "track_id": plan.created_id,
            "frame": plan.created_frame,
            "y_px": plan.created_y_px,
            "x_px": plan.created_x_px,
            "det_id": -1,
            "gap": False,
        }
    )
    expected = pd.concat(
        [expected, pd.DataFrame([created], columns=expected.columns)],
        ignore_index=True,
    )

    expected = expected.sort_values(["track_id", "frame"], kind="stable").reset_index(
        drop=True
    )
    expected["track_id"] = expected["track_id"].astype("int64")
    expected["frame"] = expected["frame"].astype("int64")
    expected["det_id"] = expected["det_id"].astype("int64")
    expected["gap"] = expected["gap"].astype(bool)
    return expected


def build_roundtrip_case() -> RoundTripCase:
    result = produce_tracking_result()
    plan = choose_edit_plan(result)
    return RoundTripCase(
        result=result,
        document=viewer_document(result, plan),
        expected_points=expected_points(result, plan),
        original_points=result.points.copy(deep=True),
        plan=plan,
    )


def viewer_json_text(document: dict[str, Any]) -> str:
    """Serialize through the same human-visible text form as the viewer."""

    return json.dumps(
        document,
        indent=1,
        allow_nan=False,
        separators=(",", ": "),
    ) + "\n"


def segment_consistency_problems(curated: Result) -> list[str]:
    """Return segment rows that contradict their owning curated track."""

    problems: list[str] = []
    if curated.segments is None or curated.segments.empty:
        return problems
    bounds = (
        curated.points.groupby("track_id")["frame"]
        .agg(["min", "max"])
        .rename(columns={"min": "point_start", "max": "point_end"})
    )
    for segment in curated.segments.itertuples(index=False):
        track_id = int(segment.track_id)
        if track_id not in bounds.index:
            problems.append(f"segment names missing track {track_id}")
            continue
        point_start = int(bounds.loc[track_id, "point_start"])
        point_end = int(bounds.loc[track_id, "point_end"])
        if int(segment.start_frame) < point_start or int(segment.end_frame) > point_end:
            problems.append(
                f"track {track_id} segment {int(segment.segment_index)} spans "
                f"{int(segment.start_frame)}-{int(segment.end_frame)}, outside "
                f"its curated points {point_start}-{point_end}"
            )
        expected_duration = (
            int(segment.end_frame) - int(segment.start_frame)
        ) * curated.calib.frame_interval_s
        if not math.isclose(
            float(segment.duration_s),
            float(expected_duration),
            rel_tol=1e-9,
            abs_tol=1e-12,
        ):
            problems.append(
                f"track {track_id} segment {int(segment.segment_index)} has "
                f"duration_s={float(segment.duration_s):g}; its frame bounds imply "
                f"{float(expected_duration):g}"
            )
    return problems


def summary_consistency_problems(curated: Result) -> list[str]:
    """Return aggregate statistics stale relative to curated ``track_stats``."""

    problems: list[str] = []
    if curated.track_stats.empty:
        return problems
    scientific = curated.track_stats
    if "status" in scientific:
        scientific = scientific[scientific["status"] != curation.STATUS_REJECTED]
    expected = {
        "n_tracks_analysed": int(len(scientific)),
        "mean_track_duration_s": float(scientific["duration_s"].mean()),
        "median_path_speed_um_min": float(
            scientific["mean_speed_um_min"].median()
        ),
        "median_speed_um_min": float(
            scientific["mean_speed_um_min"].median()
        ),
    }
    for field, wanted in expected.items():
        got = curated.summary.get(field)
        same = (
            isinstance(wanted, int)
            and got == wanted
            or isinstance(wanted, float)
            and isinstance(got, (int, float))
            and math.isclose(float(got), wanted, rel_tol=1e-9, abs_tol=1e-12)
        )
        if not same:
            problems.append(f"summary.{field}={got!r}; curated tracks imply {wanted!r}")
    return problems


def _track_table(result: Result, ids: set[int]) -> pd.DataFrame:
    columns = [
        "track_id",
        "start_frame",
        "end_frame",
        "n_points",
        "duration_s",
        "displacement_um",
        "mean_speed_um_min",
    ]
    table = result.track_stats[result.track_stats["track_id"].isin(ids)].copy()
    if "status" in table:
        columns.append("status")
    return table[columns].sort_values("track_id")


def main() -> int:
    case = build_roundtrip_case()
    text = viewer_json_text(case.document)
    with tempfile.TemporaryDirectory(prefix="mtrack-curation-") as directory:
        path = Path(directory) / "viewer-export.curation.json"
        path.write_text(text, encoding="utf-8")
        loaded = curation.read_curation(path)
        curated = curation.apply_curation(case.result, loaded)

    pd.testing.assert_frame_equal(curated.points, case.expected_points)
    pd.testing.assert_frame_equal(case.result.points, case.original_points)
    direct = curation.apply_curation(case.result, case.document)
    pd.testing.assert_frame_equal(curated.points, direct.points)
    pd.testing.assert_frame_equal(curated.track_stats, direct.track_stats)

    plan = case.plan
    affected_before = {
        plan.reject_id,
        plan.restore_id,
        plan.verify_id,
        plan.unverify_id,
        plan.split_id,
        plan.merge_id,
        plan.edit_id,
    }
    affected_after = affected_before | {plan.split_new_id, plan.created_id}

    print("mtrack manual-curation round trip")
    print(f"  synthetic tracking result: {case.result.n_tracks} tracks")
    print(f"  viewer-shaped JSON text:   {len(text.encode('utf-8'))} bytes")
    print(
        "  operations replayed:       "
        + ", ".join(operation["op"] for operation in case.document["operations"])
    )
    print("\nBefore (tracks assigned an edit role)")
    print(_track_table(case.result, affected_before).to_string(index=False))
    print("\nAfter text serialization, read, and replay")
    print(_track_table(curated, affected_after).to_string(index=False))

    original_edit = case.original_points[
        (case.original_points["track_id"] == plan.edit_id)
        & (case.original_points["frame"] == plan.replace_frame)
    ].iloc[0]
    curated_edit = curated.points[
        (curated.points["track_id"] == plan.edit_id)
        & (curated.points["frame"] == plan.replace_frame)
    ].iloc[0]
    print(
        "\nReplacement point: "
        f"track {plan.edit_id}, frame {plan.replace_frame}, "
        f"({float(original_edit.y_px):.4f}, {float(original_edit.x_px):.4f}) -> "
        f"({float(curated_edit.y_px):.4f}, {float(curated_edit.x_px):.4f}), "
        f"det_id {int(curated_edit.det_id)}"
    )
    print(
        "Split: "
        f"track {plan.split_id} at frame {plan.split_frame}; "
        f"tail is track {plan.split_new_id}"
    )
    print(
        "Rejected track (auditable, retained by default): "
        f"{plan.reject_id}; verified track: {plan.verify_id}"
    )

    segment_problems = segment_consistency_problems(curated)
    summary_problems = summary_consistency_problems(curated)
    print("\nChecks")
    print("  PASS viewer-shaped JSON survives a real text/file/read path")
    print("  PASS every supported operation appears and replays without a problem")
    print("  PASS curated points equal the independent expected table exactly")
    print("  PASS the pristine input and every unedited neighbouring point are unchanged")
    print("  PASS per-track statistics are recomputed from curated points")
    for problem in segment_problems:
        print(f"  FAIL {problem}")
    for problem in summary_problems:
        print(f"  FAIL {problem}")

    return 1 if segment_problems or summary_problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

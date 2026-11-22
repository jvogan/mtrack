"""Release-gate tests for the strict human-curated real-movie benchmark."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from mtrack import curation, io
from mtrack.types import (
    POINT_COLUMNS,
    Calibration,
    Result,
    SourceMeta,
)
from scripts import benchmark_curated


def _inputs(tmp_path):
    movie_path = tmp_path / "movie.npy"
    np.save(movie_path, np.zeros((4, 24, 32), dtype=np.float32))
    loaded = io.load_movie(movie_path, axes="TYX", compute_hash=True)

    points = pd.DataFrame(
        [
            {
                "track_id": tid,
                "frame": frame,
                "y_px": 5.0 + tid,
                "x_px": 6.0 + frame,
                "det_id": tid * 10 + frame,
                "gap": False,
            }
            for tid in range(2)
            for frame in range(4)
        ],
        columns=list(POINT_COLUMNS),
    )
    proposal = Result(
        source=SourceMeta(
            filename=loaded.meta.filename,
            path=loaded.meta.path,
            sha256=loaded.meta.sha256,
            n_frames=4,
            height_px=24,
            width_px=32,
            dtype=loaded.meta.dtype,
            channel=0,
            z_reduction=loaded.meta.z_reduction,
            axes_override=loaded.meta.axes_override,
            raw_axes=loaded.meta.raw_axes,
            effective_axes=loaded.meta.effective_axes,
            axis_interpretation_source=loaded.meta.axis_interpretation_source,
        ),
        calib=Calibration(),
        params={"load": {"frame_range": None}},
        points=points,
        detections_present=False,
    )
    result_path = tmp_path / "proposal.result.json"
    io.write_result(proposal, result_path)
    result_id = proposal.result_id

    source = proposal.source.to_dict(proposal.calib)
    doc = {
        "schema": "mtrack.groundtruth.v1",
        "source": source,
        "seed": None,
        "gt_position": "as_recorded",
        "coverage": {
            "complete": True,
            "n_tracks_curated": 2,
            "n_verified": 2,
            "n_rejected": 0,
            "n_unreviewed": 0,
            "movie_frame_range": [0, 3],
            "fully_reviewed_frames": [[0, 3]],
            "fully_reviewed_frame_count": 4,
            "note": "fixture",
        },
        "provenance": {
            "kind": "manual_curation",
            "curation": {
                "schema": "mtrack.curation.v1",
                "curator": "Human Reviewer",
                "created_at": "2026-07-28T12:00:00Z",
                "n_operations": 2,
                "source_result": {
                    "filename": proposal.source.filename,
                    "sha256": proposal.source.sha256,
                    "result_id": result_id,
                    "generated_at": proposal.generated_at,
                    "n_tracks": 2,
                },
            },
        },
        "tracks": [
            {
                "id": tid,
                "points": [
                    {
                        "frame": frame,
                        "y_px": 5.0 + tid,
                        "x_px": 6.0 + frame,
                    }
                    for frame in range(4)
                ],
                "segments": [],
            }
            for tid in range(2)
        ],
    }
    gt_path = tmp_path / "truth.groundtruth.json"
    gt_path.write_text(json.dumps(doc), encoding="utf-8")
    return movie_path, result_path, gt_path, proposal, loaded, doc


def test_complete_manual_groundtruth_binds_to_result_and_movie(tmp_path):
    _, _, _, proposal, movie, doc = _inputs(tmp_path)
    gt = curation.read_groundtruth(doc)
    audit = benchmark_curated.audit_inputs(
        groundtruth_doc=doc,
        groundtruth=gt,
        proposal=proposal,
        movie=movie,
        movie_sha256=proposal.source.sha256,
    )
    assert audit["status"] == "complete"
    assert audit["human_review_declared"] is True
    assert audit["n_unreviewed"] == 0
    assert audit["source_result_id"] == proposal.result_id


def test_trackmate_or_other_tool_output_cannot_silently_pass_as_curated_truth(
    tmp_path, capsys
):
    """Machine-readable refusal: exit 2 and a stable refusal prefix."""
    movie_path, result_path, gt_path, _, _, doc = _inputs(tmp_path)
    doc["provenance"]["kind"] = "tool-output"
    gt_path.write_text(json.dumps(doc), encoding="utf-8")

    rc = benchmark_curated.main(
        [
            "--movie",
            str(movie_path),
            "--groundtruth",
            str(gt_path),
            "--result",
            str(result_path),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert captured.err.startswith("CURATED BENCHMARK REFUSED:")
    payload = json.loads(captured.err.split(": ", 1)[1])
    assert payload["schema"] == benchmark_curated.REPORT_SCHEMA
    assert payload["status"] == "refused"
    assert "manual_curation" in payload["error"]
    assert "tracker/AI output is not truth" in payload["error"]


def test_partial_or_unknown_coverage_is_a_hard_refusal(tmp_path):
    _, _, _, proposal, movie, doc = _inputs(tmp_path)
    doc["coverage"]["complete"] = False
    doc["coverage"]["n_unreviewed"] = 1
    doc["coverage"]["fully_reviewed_frame_count"] = 3
    doc["coverage"]["fully_reviewed_frames"] = [[0, 2]]
    gt = curation.read_groundtruth(doc)

    try:
        benchmark_curated.audit_inputs(
            groundtruth_doc=doc,
            groundtruth=gt,
            proposal=proposal,
            movie=movie,
            movie_sha256=proposal.source.sha256,
        )
    except benchmark_curated.BenchmarkInputError as exc:
        message = str(exc)
    else:  # pragma: no cover - a failed scientific gate must never get here
        raise AssertionError("partial curation passed the release audit")
    assert "coverage.complete must be true" in message
    assert "coverage.n_unreviewed must be zero" in message
    assert "not every movie frame is marked fully reviewed" in message


def test_unconfirmed_assistant_decisions_are_a_hard_refusal(tmp_path):
    _, _, _, proposal, movie, doc = _inputs(tmp_path)
    doc["provenance"]["curation"]["authorship"] = {
        "assistant_proposed_track_ids": [],
        "assistant_rejected_unconfirmed_track_ids": [1],
        "assistant_changed_unreviewed_track_ids": [],
    }
    gt = curation.read_groundtruth(doc)
    try:
        benchmark_curated.audit_inputs(
            groundtruth_doc=doc,
            groundtruth=gt,
            proposal=proposal,
            movie=movie,
            movie_sha256=proposal.source.sha256,
        )
    except benchmark_curated.BenchmarkInputError as exc:
        message = str(exc)
    else:  # pragma: no cover - a failed scientific gate must never get here
        raise AssertionError("unconfirmed assistant rejections passed the audit")
    assert "assistant_rejected_unconfirmed_track_ids" in message

    doc["provenance"]["curation"]["authorship"][
        "assistant_rejected_unconfirmed_track_ids"
    ] = []
    audit = benchmark_curated.audit_inputs(
        groundtruth_doc=doc,
        groundtruth=curation.read_groundtruth(doc),
        proposal=proposal,
        movie=movie,
        movie_sha256=proposal.source.sha256,
    )
    assert audit["status"] == "complete"


def test_complete_claim_cannot_omit_a_proposal_track(tmp_path):
    _, _, _, proposal, movie, doc = _inputs(tmp_path)
    doc["coverage"]["n_tracks_curated"] = 1
    doc["coverage"]["n_verified"] = 1
    doc["tracks"] = doc["tracks"][:1]
    gt = curation.read_groundtruth(doc)

    try:
        benchmark_curated.audit_inputs(
            groundtruth_doc=doc,
            groundtruth=gt,
            proposal=proposal,
            movie=movie,
            movie_sha256=proposal.source.sha256,
        )
    except benchmark_curated.BenchmarkInputError as exc:
        message = str(exc)
    else:  # pragma: no cover - a failed scientific gate must never get here
        raise AssertionError("a coverage count omitting a proposal track passed")
    assert "coverage.n_tracks_curated does not match the supplied result" in message


def test_report_is_reproducible_and_scores_fresh_product_not_proposal(tmp_path):
    movie_path, result_path, gt_path, proposal, _, _ = _inputs(tmp_path)
    calls = []

    def fresh_product(path, **kwargs):
        calls.append((path, kwargs))
        # A copy read from disk makes it impossible for build_report to score an
        # in-memory mutation of the proposal fixture.
        return io.read_result(result_path)

    first = benchmark_curated.build_report(
        movie_path=movie_path,
        groundtruth_path=gt_path,
        result_path=result_path,
        tracker=fresh_product,
    )
    second = benchmark_curated.build_report(
        movie_path=movie_path,
        groundtruth_path=gt_path,
        result_path=result_path,
        tracker=fresh_product,
    )
    assert first == second
    assert len(calls) == 2
    assert calls[0][0] == movie_path
    assert calls[0][1]["compute_hash"] is True
    assert first["product"]["uses_public_defaults"] is True
    assert first["product"]["result_id"] == proposal.result_id
    assert first["score"]["detection"]["f1"] == 1.0
    assert first["snapshot"]["schema"] == benchmark_curated.SNAPSHOT_SCHEMA


def test_snapshot_gate_allows_improvement_and_rejects_regression(tmp_path):
    movie_path, result_path, gt_path, _, _, _ = _inputs(tmp_path)

    def product(path, **kwargs):
        return io.read_result(result_path)

    report = benchmark_curated.build_report(
        movie_path=movie_path,
        groundtruth_path=gt_path,
        result_path=result_path,
        tracker=product,
    )
    reference = json.loads(json.dumps(report["snapshot"]))
    current = json.loads(json.dumps(reference))
    current["detection"]["f1"] = reference["detection"]["f1"] - 0.2
    failures = benchmark_curated.evaluate_snapshot_gate(current, reference)
    assert any("detection.f1 regressed" in failure for failure in failures)

    current["detection"]["f1"] = reference["detection"]["f1"]
    current["detection"]["rmse_px"] = 0.0
    assert benchmark_curated.evaluate_snapshot_gate(current, reference) == []


def test_snapshot_gate_refuses_a_different_truth_population(tmp_path):
    movie_path, result_path, gt_path, _, _, _ = _inputs(tmp_path)
    report = benchmark_curated.build_report(
        movie_path=movie_path,
        groundtruth_path=gt_path,
        result_path=result_path,
        tracker=lambda path, **kwargs: io.read_result(result_path),
    )
    reference = json.loads(json.dumps(report["snapshot"]))
    current = json.loads(json.dumps(reference))
    current["inputs"]["groundtruth_sha256"] = "f" * 64
    current["inputs"]["n_gt_points"] += 1
    failures = benchmark_curated.evaluate_snapshot_gate(current, reference)
    assert any("inputs.groundtruth_sha256 changed" in failure for failure in failures)
    assert any("inputs.n_gt_points changed" in failure for failure in failures)


def test_command_runs_the_actual_shipped_path_and_writes_candidate(tmp_path):
    movie_path, result_path, gt_path, _, _, _ = _inputs(tmp_path)
    report_path = tmp_path / "report.json"
    snapshot_path = tmp_path / "snapshot.json"
    rc = benchmark_curated.main(
        [
            "--movie",
            str(movie_path),
            "--groundtruth",
            str(gt_path),
            "--result",
            str(result_path),
            "--out",
            str(report_path),
            "--snapshot-out",
            str(snapshot_path),
        ]
    )
    assert rc == 0
    report = json.loads(report_path.read_text())
    snapshot = json.loads(snapshot_path.read_text())
    assert report["gate"]["status"] == "candidate-no-reference"
    assert report["product"]["entrypoint"] == "mtrack.cli.track"
    assert report["audit"]["status"] == "complete"
    assert snapshot == report["snapshot"]

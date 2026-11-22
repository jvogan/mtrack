#!/usr/bin/env python
"""Strict real-movie benchmark for reviewed ``mtrack.groundtruth.v1`` data.

This command is deliberately separate from ``benchmark_real.py``.  The latter
is a survey: unavailable registered datasets are skipped, and some references
are outputs from other trackers.  This command is a release gate.  It requires
one exact movie, the original result that was curated, and an exhaustive
human-curation export; any missing provenance or incomplete review is fatal.

The original result is used only to prove what the curator reviewed.  Metrics
are computed from a fresh run through the currently shipped ``mtrack.track``
defaults, never from that proposal result.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import random
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON_SRC = REPO_ROOT / "python" / "src"
if str(PYTHON_SRC) not in sys.path:
    sys.path.insert(0, str(PYTHON_SRC))

from mtrack import __version__ as MTRACK_VERSION  # noqa: E402
from mtrack import cli, curation, io, validate  # noqa: E402


REPORT_SCHEMA = "mtrack.curated-benchmark-report.v1"
SNAPSHOT_SCHEMA = "mtrack.curated-benchmark-snapshot.v1"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RESULT_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

# Directional metrics make a small improvement pass without blessing a
# regression.  Counts are still present in the report, but are not individually
# gated: changing a threshold can trade FP against FN, and F1 captures that
# trade without pretending either count has a universal optimum.
HIGHER_IS_BETTER = (
    "detection.precision",
    "detection.f1",
    "tracking.idf1",
    "tracking.mota",
    "tracking.track_purity",
    "tracking.target_effectiveness",
)
LOWER_IS_BETTER = (
    "detection.rmse_px",
    "detection.rmse_debiased_px",
    "tracking.motp_px",
    "tracking.fragments_per_gt_track",
)


class BenchmarkInputError(ValueError):
    """The three benchmark inputs cannot support a defensible release score."""


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BenchmarkInputError(f"cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise BenchmarkInputError(f"{path}: expected a JSON object")
    return value


def _sha256_file(path: Path) -> str:
    return io.sha256_file(path)


def _normalise_sha(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise BenchmarkInputError(f"{where} must contain a SHA-256 string")
    digest = value.removeprefix("sha256:")
    if not _SHA256_RE.fullmatch(digest):
        raise BenchmarkInputError(
            f"{where} must be 64 lowercase hexadecimal characters"
        )
    return digest


def _require_int(value: Any, where: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise BenchmarkInputError(f"{where} must be an integer >= {minimum}")
    return int(value)


def _json_ready(value: Any) -> Any:
    """Strict-JSON conversion: NaN is missing data, never a JSON extension."""
    if isinstance(value, dict):
        return {str(k): _json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _nested(mapping: dict[str, Any], dotted: str) -> Any:
    value: Any = mapping
    for key in dotted.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def _same_number(left: Any, right: Any) -> bool:
    if left is None and right is None:
        return True
    try:
        return math.isclose(float(left), float(right), rel_tol=0, abs_tol=1e-12)
    except (TypeError, ValueError):
        return False


def _source_interpretation(proposal: Any) -> dict[str, Any]:
    px_source = proposal.calib.pixel_size_source or proposal.calib.source
    dt_source = proposal.calib.frame_interval_source or proposal.calib.source
    return {
        "channel": int(proposal.source.channel),
        "z": proposal.source.z_reduction or "max",
        "axes": proposal.source.axes_override,
        "pixel_size_um": (
            None if px_source == "assumed" else float(proposal.calib.pixel_size_um)
        ),
        "frame_interval_s": (
            None
            if dt_source == "assumed"
            else float(proposal.calib.frame_interval_s)
        ),
    }


def audit_inputs(
    *,
    groundtruth_doc: dict[str, Any],
    groundtruth: Any,
    proposal: Any,
    movie: Any,
    movie_sha256: str,
) -> dict[str, Any]:
    """Enforce completeness and bind curation -> proposal -> movie bytes."""
    problems: list[str] = []

    if groundtruth_doc.get("schema") != "mtrack.groundtruth.v1":
        problems.append("ground truth schema is not mtrack.groundtruth.v1")
    if groundtruth_doc.get("gt_position") != "as_recorded":
        problems.append("gt_position must be 'as_recorded' for manual curation")
    if groundtruth.params.get("provenance") != "manual_curation":
        problems.append(
            "provenance.kind must be 'manual_curation'; tracker/AI output is not truth"
        )

    provenance = groundtruth_doc.get("provenance")
    curation_block = (
        provenance.get("curation") if isinstance(provenance, dict) else None
    )
    if not isinstance(curation_block, dict):
        problems.append("provenance.curation is missing")
        curation_block = {}
    if curation_block.get("schema") != "mtrack.curation.v1":
        problems.append("provenance.curation.schema is not mtrack.curation.v1")
    curator = curation_block.get("curator")
    if not isinstance(curator, str) or not curator.strip():
        problems.append("provenance.curation.curator must name the human reviewer")
    authorship = curation_block.get("authorship")
    if authorship is not None:
        pending = (
            [
                key
                for key in (
                    "assistant_proposed_track_ids",
                    "assistant_rejected_unconfirmed_track_ids",
                    "assistant_changed_unreviewed_track_ids",
                )
                if authorship.get(key)
            ]
            if isinstance(authorship, dict)
            else ["authorship is not an object"]
        )
        if pending:
            problems.append(
                "provenance.curation.authorship lists assistant decisions no "
                f"person confirmed ({', '.join(pending)}); every verdict in a "
                "release benchmark must come from a person"
            )
    created_at = curation_block.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        problems.append("provenance.curation.created_at is missing")
    else:
        try:
            parsed_created_at = datetime.fromisoformat(
                created_at.replace("Z", "+00:00")
            )
            if parsed_created_at.tzinfo is None:
                raise ValueError("timezone is missing")
        except ValueError:
            problems.append(
                "provenance.curation.created_at must be an ISO-8601 timestamp "
                "with a timezone"
            )
    try:
        n_operations = _require_int(
            curation_block.get("n_operations"),
            "provenance.curation.n_operations",
        )
    except BenchmarkInputError as exc:
        problems.append(str(exc))
        n_operations = 0

    source_result = curation_block.get("source_result")
    if not isinstance(source_result, dict):
        problems.append("provenance.curation.source_result is missing")
        source_result = {}
    declared_result_id = source_result.get("result_id")
    actual_result_id = io.result_identity(proposal)
    if not isinstance(declared_result_id, str) or not _RESULT_ID_RE.fullmatch(
        declared_result_id
    ):
        problems.append("curation source_result.result_id is not a canonical identity")
    elif declared_result_id != actual_result_id:
        problems.append(
            "curation source_result.result_id does not match the supplied result"
        )
    try:
        declared_source_tracks = _require_int(
            source_result.get("n_tracks"),
            "provenance.curation.source_result.n_tracks",
        )
        if declared_source_tracks != proposal.n_tracks:
            problems.append(
                "curation source_result.n_tracks does not match the supplied result"
            )
    except BenchmarkInputError as exc:
        problems.append(str(exc))

    coverage = groundtruth_doc.get("coverage")
    if not isinstance(coverage, dict):
        problems.append("coverage is missing; unknown coverage cannot pass a release gate")
        coverage = {}
    if coverage.get("complete") is not True:
        problems.append("coverage.complete must be true")
    count_fields: dict[str, int] = {}
    for key in (
        "n_tracks_curated",
        "n_verified",
        "n_rejected",
        "n_unreviewed",
        "fully_reviewed_frame_count",
    ):
        try:
            count_fields[key] = _require_int(coverage.get(key), f"coverage.{key}")
        except BenchmarkInputError as exc:
            problems.append(str(exc))
            count_fields[key] = -1
    if count_fields["n_unreviewed"] != 0:
        problems.append("coverage.n_unreviewed must be zero")
    if (
        count_fields["n_tracks_curated"] >= 0
        and count_fields["n_tracks_curated"] != proposal.n_tracks
    ):
        problems.append(
            "coverage.n_tracks_curated does not match the supplied result"
        )
    if (
        count_fields["n_verified"] >= 0
        and count_fields["n_verified"] != groundtruth.n_tracks
    ):
        problems.append("coverage.n_verified does not match exported truth tracks")
    if (
        count_fields["n_tracks_curated"] >= 0
        and count_fields["n_verified"] >= 0
        and count_fields["n_rejected"] >= 0
        and count_fields["n_tracks_curated"]
        != count_fields["n_verified"] + count_fields["n_rejected"]
    ):
        problems.append(
            "coverage track counts are inconsistent: curated != verified + rejected"
        )

    n_frames = int(movie.n_frames)
    if n_frames <= 0:
        problems.append("movie has no frames")
    expected_range = [0, n_frames - 1] if n_frames else None
    if coverage.get("movie_frame_range") != expected_range:
        problems.append("coverage.movie_frame_range does not cover the supplied movie")
    if count_fields["fully_reviewed_frame_count"] != n_frames:
        problems.append("not every movie frame is marked fully reviewed")
    if coverage.get("fully_reviewed_frames") != (
        [[0, n_frames - 1]] if n_frames else []
    ):
        problems.append("coverage.fully_reviewed_frames is not the whole movie")

    if groundtruth.n_tracks <= 0 or groundtruth.points.empty:
        problems.append("ground truth contains no verified tracks or points")
    elif n_operations <= 0:
        problems.append("a non-empty human curation must record at least one operation")
    if groundtruth_doc.get("seed") not in (None, -1):
        problems.append("manual ground truth must not claim a generator seed")
    raw_tracks = groundtruth_doc.get("tracks")
    if isinstance(raw_tracks, list):
        raw_ids = [track.get("id") for track in raw_tracks if isinstance(track, dict)]
        if len(raw_ids) != len(raw_tracks):
            problems.append("every ground-truth track must be a JSON object")
        elif (
            any(isinstance(tid, bool) or not isinstance(tid, int) for tid in raw_ids)
            or len(set(raw_ids)) != len(raw_ids)
        ):
            problems.append("ground-truth track ids must be unique integers")
        if any(
            not isinstance(track.get("points"), list) or not track.get("points")
            for track in raw_tracks
            if isinstance(track, dict)
        ):
            problems.append("every verified ground-truth track must contain points")

    source_doc = groundtruth_doc.get("source")
    if not isinstance(source_doc, dict):
        problems.append("ground truth source block is missing")
        source_doc = {}
    hashes: list[tuple[str, Any]] = [
        ("ground truth source.sha256", source_doc.get("sha256")),
        ("proposal result source.sha256", proposal.source.sha256),
        ("curation source_result.sha256", source_result.get("sha256")),
    ]
    for label, value in hashes:
        try:
            if _normalise_sha(value, label) != movie_sha256:
                problems.append(f"{label} does not match the supplied movie bytes")
        except BenchmarkInputError as exc:
            problems.append(str(exc))

    h, w = movie.shape_yx
    expected_geometry = {
        "n_frames": n_frames,
        "height_px": h,
        "width_px": w,
        "channel": int(proposal.source.channel),
    }
    for key, expected in expected_geometry.items():
        raw = source_doc.get(key)
        if isinstance(raw, bool) or raw != expected:
            problems.append(
                f"ground truth source.{key}={raw!r} does not match {expected!r}"
            )
        got = getattr(proposal.source, key)
        if got != expected:
            problems.append(
                f"proposal result source.{key}={got!r} does not match {expected!r}"
            )

    # A whole-movie release benchmark cannot quietly be a frame-strided viewer
    # adaptation.  The exporter already refuses those; enforce it again here.
    load_params = proposal.params.get("load") if isinstance(proposal.params, dict) else {}
    if isinstance(load_params, dict) and load_params.get("frame_range") is not None:
        problems.append("proposal result used frame_range; curate the full movie")

    points = groundtruth.points
    if not points.empty:
        frames = points["frame"].to_numpy(dtype=float)
        ys = points["y_px"].to_numpy(dtype=float)
        xs = points["x_px"].to_numpy(dtype=float)
        if not (
            np.isfinite(frames).all()
            and np.isfinite(ys).all()
            and np.isfinite(xs).all()
        ):
            problems.append("ground-truth coordinates contain non-finite values")
        if np.any(frames < 0) or np.any(frames >= n_frames):
            problems.append("ground-truth point frame lies outside the movie")
        if np.any(ys < 0) or np.any(ys >= h) or np.any(xs < 0) or np.any(xs >= w):
            problems.append("ground-truth point coordinate lies outside the movie")
        if points.duplicated(["track_id", "frame"]).any():
            problems.append("a ground-truth track has more than one point in a frame")

    # Calibration and stack interpretation are identity-bearing scientific
    # choices.  Compare their serialized declarations, not filenames or paths.
    for key, expected in (
        ("z_reduction", proposal.source.z_reduction),
        ("axes_override", proposal.source.axes_override),
    ):
        if source_doc.get(key) != expected:
            problems.append(f"ground truth source.{key} does not match the result")
    if source_doc.get("calibration_source") != proposal.calib.source:
        problems.append("ground truth calibration_source does not match the result")
    if not _same_number(
        source_doc.get("pixel_size_um"), proposal.calib.pixel_size_um
    ) and source_doc.get("pixel_size_um") is not None:
        problems.append("ground truth pixel_size_um does not match the result")
    if not _same_number(
        source_doc.get("frame_interval_s"), proposal.calib.frame_interval_s
    ) and source_doc.get("frame_interval_s") is not None:
        problems.append("ground truth frame_interval_s does not match the result")

    if problems:
        raise BenchmarkInputError(
            "input audit failed:\n  - " + "\n  - ".join(problems)
        )

    return {
        "status": "complete",
        "human_review_declared": True,
        "curator": curator.strip(),
        "created_at": created_at,
        "n_operations": n_operations,
        "n_tracks_reviewed": count_fields["n_tracks_curated"],
        "n_verified": count_fields["n_verified"],
        "n_rejected": count_fields["n_rejected"],
        "n_unreviewed": 0,
        "fully_reviewed_frame_count": n_frames,
        "source_result_id": actual_result_id,
        "note": (
            "The file declares manual curation and exhaustive proposal review. "
            "This is provenance validation, not independent proof of a person's "
            "identity. Precision is interpretable for this proposal-complete "
            "reference; recall remains proposal-dependent because a comet "
            "the original detector never proposed is in it only if a curator "
            "traced it as a new track, and proposal-complete review does not "
            "show that every visible comet was traced."
        ),
    }


def _implementation_digest() -> str:
    h = hashlib.sha256()
    files = sorted((PYTHON_SRC / "mtrack").rglob("*.py")) + [Path(__file__).resolve()]
    for path in files:
        rel = path.relative_to(REPO_ROOT).as_posix().encode("utf-8")
        h.update(len(rel).to_bytes(4, "big"))
        h.update(rel)
        data = path.read_bytes()
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    return h.hexdigest()


def _track_defaults() -> dict[str, Any]:
    signature = inspect.signature(cli.track)
    defaults: dict[str, Any] = {}
    for name, parameter in signature.parameters.items():
        if name == "path_or_movie":
            continue
        value = parameter.default
        defaults[name] = None if value is inspect.Parameter.empty else value
    return _json_ready(defaults)


def make_snapshot(report: dict[str, Any]) -> dict[str, Any]:
    score = report["score"]
    return {
        "schema": SNAPSHOT_SCHEMA,
        "inputs": {
            "movie_sha256": report["inputs"]["movie_sha256"],
            "groundtruth_sha256": report["inputs"]["groundtruth_sha256"],
            "source_result_id": report["audit"]["source_result_id"],
            "n_frames": report["inputs"]["n_frames"],
            "n_gt_tracks": score["counts"]["n_gt_tracks"],
            "n_gt_points": score["counts"]["n_gt_points"],
        },
        "product": {
            "entrypoint": "mtrack.cli.track",
            "uses_public_defaults": True,
            "load_interpretation": report["product"]["load_interpretation"],
            "mtrack_version": report["implementation"]["mtrack_version"],
            "implementation_sha256": report["implementation"][
                "implementation_sha256"
            ],
            "result_id": report["product"]["result_id"],
        },
        "scoring": report["scoring"],
        "counts": score["counts"],
        "detection": score["detection"],
        "tracking": score["tracking"],
        "limitations": report["limitations"],
    }


def evaluate_snapshot_gate(
    current: dict[str, Any],
    reference: dict[str, Any],
    *,
    absolute_tolerance: float = 0.01,
    relative_tolerance: float = 0.02,
) -> list[str]:
    """Return release-gate failures against the reference snapshot."""
    failures: list[str] = []
    if reference.get("schema") != SNAPSHOT_SCHEMA:
        return [f"reference schema must be {SNAPSHOT_SCHEMA}"]
    if current.get("schema") != SNAPSHOT_SCHEMA:
        return [f"current schema must be {SNAPSHOT_SCHEMA}"]

    invariants = (
        "inputs.movie_sha256",
        "inputs.groundtruth_sha256",
        "inputs.source_result_id",
        "inputs.n_frames",
        "inputs.n_gt_tracks",
        "inputs.n_gt_points",
        "product.entrypoint",
        "product.uses_public_defaults",
        "product.load_interpretation",
        "scoring",
    )
    for key in invariants:
        if _nested(current, key) != _nested(reference, key):
            failures.append(
                f"{key} changed: reference={_nested(reference, key)!r}, "
                f"current={_nested(current, key)!r}"
            )

    for key, direction in [
        *((key, "lower") for key in LOWER_IS_BETTER),
        *((key, "higher") for key in HIGHER_IS_BETTER),
    ]:
        now = _nested(current, key)
        before = _nested(reference, key)
        if before is None:
            # A baseline with no value cannot impose a quantitative threshold.
            continue
        if now is None:
            failures.append(f"{key} is missing; reference={before!r}")
            continue
        try:
            now_f, before_f = float(now), float(before)
        except (TypeError, ValueError):
            failures.append(f"{key} is not numeric")
            continue
        allowance = max(
            float(absolute_tolerance), abs(before_f) * float(relative_tolerance)
        )
        regressed = (
            now_f < before_f - allowance
            if direction == "higher"
            else now_f > before_f + allowance
        )
        if regressed:
            failures.append(
                f"{key} regressed: reference={before_f:.6g}, "
                f"current={now_f:.6g}, allowance={allowance:.6g}"
            )
    return failures


def build_report(
    *,
    movie_path: Path,
    groundtruth_path: Path,
    result_path: Path,
    match_radius_px: float = 3.0,
    tracker: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """Audit the inputs, rerun the product defaults, and return strict JSON."""
    groundtruth_doc = _load_json(groundtruth_path)
    try:
        groundtruth = curation.read_groundtruth(groundtruth_doc)
        proposal = io.read_result(result_path)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise BenchmarkInputError(f"cannot parse curated inputs: {exc}") from exc

    interpretation = _source_interpretation(proposal)
    movie_sha = _sha256_file(movie_path)
    try:
        movie = io.load_movie(
            movie_path,
            channel=interpretation["channel"],
            pixel_size_um=interpretation["pixel_size_um"],
            frame_interval_s=interpretation["frame_interval_s"],
            z=interpretation["z"],
            axes=interpretation["axes"],
            compute_hash=True,
        )
    except (OSError, ValueError, TypeError, NotImplementedError) as exc:
        raise BenchmarkInputError(f"cannot load movie {movie_path}: {exc}") from exc

    audit = audit_inputs(
        groundtruth_doc=groundtruth_doc,
        groundtruth=groundtruth,
        proposal=proposal,
        movie=movie,
        movie_sha256=movie_sha,
    )

    random.seed(0)
    np.random.seed(0)
    run = tracker or cli.track
    product = run(
        movie_path,
        channel=interpretation["channel"],
        pixel_size_um=interpretation["pixel_size_um"],
        frame_interval_s=interpretation["frame_interval_s"],
        z=interpretation["z"],
        axes=interpretation["axes"],
        # Explicit because provenance is a release-gate requirement, even
        # though this is also the public default.
        compute_hash=True,
    )
    if _normalise_sha(product.source.sha256, "product source.sha256") != movie_sha:
        raise BenchmarkInputError("fresh product result is not bound to the movie bytes")

    score = validate.score(
        product, groundtruth, match_radius_px=float(match_radius_px)
    )
    score = _json_ready(score)
    report = {
        "schema": REPORT_SCHEMA,
        "implementation": {
            "mtrack_version": MTRACK_VERSION,
            "implementation_sha256": _implementation_digest(),
            "note": (
                "Digest covers scripts/benchmark_curated.py and every Python "
                "source file under python/src/mtrack."
            ),
        },
        "inputs": {
            "movie": str(movie_path.resolve()),
            "movie_sha256": movie_sha,
            "groundtruth": str(groundtruth_path.resolve()),
            "groundtruth_sha256": _sha256_file(groundtruth_path),
            "proposal_result": str(result_path.resolve()),
            "proposal_result_file_sha256": _sha256_file(result_path),
            "n_frames": int(movie.n_frames),
            "shape_yx": [int(v) for v in movie.shape_yx],
        },
        "audit": audit,
        "product": {
            "entrypoint": "mtrack.cli.track",
            "uses_public_defaults": True,
            "seed": 0,
            "load_interpretation": interpretation,
            "call_defaults": _track_defaults(),
            "result_id": io.result_identity(product),
            "n_detections": int(len(product.detections)),
            "n_tracks": int(product.n_tracks),
        },
        "scoring": {
            "match_radius_px": float(match_radius_px),
            "ground_truth_position": "as_recorded",
            "prediction_surface": "fresh Result tracked points",
        },
        "score": score,
        "limitations": [
            "Human review is declared by the artifact; this command cannot authenticate the curator.",
            "The reference begins from one tracker proposal and cannot reveal comets that proposal never detected, so recall is not an unbiased real-movie error rate.",
            "EB-comet disappearance does not distinguish catastrophe from tracking failure.",
        ],
    }
    report["snapshot"] = make_snapshot(report)
    return _json_ready(report)


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _print_refusal(message: str) -> None:
    """One line whose suffix is strict JSON for shell and CI consumers."""
    payload = {
        "schema": REPORT_SCHEMA,
        "status": "refused",
        "error": str(message),
    }
    print(
        "CURATED BENCHMARK REFUSED: "
        + json.dumps(payload, sort_keys=True, allow_nan=False),
        file=sys.stderr,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Strictly audit and score a fully human-curated real movie through "
            "the currently shipped mtrack.track defaults."
        )
    )
    parser.add_argument("--movie", required=True, type=Path)
    parser.add_argument("--groundtruth", required=True, type=Path)
    parser.add_argument(
        "--result",
        required=True,
        type=Path,
        help="the original mtrack.result.v1 that the human curated",
    )
    parser.add_argument("--out", type=Path, help="full report JSON")
    parser.add_argument("--snapshot-out", type=Path, help="compact gate snapshot JSON")
    parser.add_argument(
        "--reference",
        type=Path,
        help="previously reviewed snapshot; present means enforce the release gate",
    )
    parser.add_argument("--match-radius-px", type=float, default=3.0)
    parser.add_argument("--absolute-tolerance", type=float, default=0.01)
    parser.add_argument("--relative-tolerance", type=float, default=0.02)
    args = parser.parse_args(argv)

    if args.match_radius_px <= 0:
        parser.error("--match-radius-px must be positive")
    if args.absolute_tolerance < 0 or args.relative_tolerance < 0:
        parser.error("gate tolerances must be nonnegative")

    out = args.out or args.groundtruth.with_suffix(".benchmark-report.json")
    snapshot_out = args.snapshot_out or args.groundtruth.with_suffix(
        ".benchmark-snapshot.json"
    )
    try:
        report = build_report(
            movie_path=args.movie,
            groundtruth_path=args.groundtruth,
            result_path=args.result,
            match_radius_px=args.match_radius_px,
        )
    except BenchmarkInputError as exc:
        _print_refusal(str(exc))
        return 2

    gate_failures: list[str] = []
    if args.reference is not None:
        try:
            reference = _load_json(args.reference)
        except BenchmarkInputError as exc:
            _print_refusal(str(exc))
            return 2
        gate_failures = evaluate_snapshot_gate(
            report["snapshot"],
            reference,
            absolute_tolerance=args.absolute_tolerance,
            relative_tolerance=args.relative_tolerance,
        )

    report["gate"] = {
        "status": (
            "candidate-no-reference"
            if args.reference is None
            else ("passed" if not gate_failures else "failed")
        ),
        "reference": (
            None if args.reference is None else str(args.reference.resolve())
        ),
        "failures": gate_failures,
        "note": (
            "A candidate is not a release pass. Review and accept its compact "
            "snapshot, then use that file with --reference in release checks."
            if args.reference is None
            else "Compared directionally with the accepted reviewed snapshot."
        ),
    }
    _write_json(out, report)
    _write_json(snapshot_out, report["snapshot"])

    det = report["score"]["detection"]
    trk = report["score"]["tracking"]
    print(
        "CURATED REAL BENCHMARK: "
        f"F1={det.get('f1')!r}, precision={det.get('precision')!r}, "
        f"IDF1={trk.get('idf1')!r}, MOTA={trk.get('mota')!r}"
    )
    print(f"audit: COMPLETE ({report['audit']['n_unreviewed']} unreviewed tracks)")
    print(f"wrote report: {out}")
    print(f"wrote snapshot: {snapshot_out}")
    if args.reference is None:
        print("GATE STATUS: CANDIDATE ONLY — no accepted reference was supplied.")
        return 0
    if gate_failures:
        print("GATE STATUS: FAILED")
        for failure in gate_failures:
            print(f"  - {failure}")
        return 1
    print("GATE STATUS: PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python
"""The registered-reference benchmark: run mtrack over every dataset carrying
a reference, and score it without pretending every reference is ground truth.

Usage
-----
    PYTHONPATH=python/src python scripts/benchmark_real.py --table-thresholds
    PYTHONPATH=python/src python scripts/benchmark_real.py --table-thresholds --skip-heavy
    PYTHONPATH=python/src python scripts/benchmark_real.py --table-thresholds --benchmark-only
    PYTHONPATH=python/src python scripts/benchmark_real.py --table-thresholds --only zenodo-14043236-eb1-test

Writes ``examples/benchmark_real.csv`` — one tidy row per dataset, every scalar
metric — and prints a readable table. ``--table-thresholds`` detects each
dataset at its threshold in ``TABLE_THRESHOLD_SNR``, the thresholds the
committed table is computed at. Without it, each dataset gets mtrack's
automatic threshold.

``scripts/benchmark.py`` is the synthetic benchmark, scored against
``mtrack.synth``'s own ground truth. This is its counterpart: the same pipeline
against references this project did not generate. The current registry contains
independent synthetic truth and real movies with tool-output references, but no
human-annotated real microscopy truth. Both scripts are needed and neither
substitutes for that missing dataset.

Reading the numbers
-------------------
**The reference column is the most important one in the table.** Two kinds of
"ground truth" appear here and they do not mean the same thing:

``truth``   The ISBI Particle Tracking Challenge annotation, generated with the
            pixels by an independent group's simulator. Precision against it is
            a genuine false-positive rate, and recall a genuine miss rate.

``tool``    A TrackMate export. This is **that tool's output at whatever
            settings its authors chose, not a hand annotation.** Recall against
            it is interpretable — it says how much of what TrackMate found we
            also find. **Precision against it is not an error rate.** Our
            detector finds roughly twice as many objects on the EB1 movie; those
            extra detections are some mixture of real comets TrackMate's
            threshold missed and genuine false positives, and nothing in this
            table distinguishes the two. The unmatched detections therefore
            measure disagreement with TrackMate, not false positives.

``human``   An ``mtrack.groundtruth.v1`` file curated in the viewer. An
            annotation, so precision is an error rate — but only over the region
            a human actually inspected. See ``docs/DATA_WORKFLOW.md``.

**This scores the pipeline, not the detector.** ``validate.score()`` on a
``Result`` compares its *tracked* points. The track-length filter removes some
detections, and gap closing adds interpolated points. On the EB1 test split,
2,319 detections become 2,554 scored points: 13 are omitted and 248 are
interpolated. Interpolations account for 9.7% of the scored points and count in
the precision denominator. The table prints both
``det`` and ``scored``; ``scored`` is what precision and recall refer to.
Detector-only numbers are a different quantity, and are not what this
benchmark is for.

RMSE is reported **in pixels**, because every dataset registered here declares
``calibration.source = "none-in-file"``: no pixel size exists in the files or the
deposits, so any nanometre figure would be the 0.1 µm/px default dressed up as a
measurement. Where a dataset does carry a real calibration the nm column fills
in and the px column stays authoritative.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np


def _import_mtrack():
    """Import the repository package from ``python/src``.

    Keep this aligned with ``scripts/benchmark.py``.  The real package is
    intentionally lazy, while a synthetic package stub omits package metadata
    such as ``__version__`` that result serialization requires.
    """
    root = Path(__file__).resolve().parents[1]
    src = root / "python" / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from mtrack import cli, datasets, validate  # noqa: PLC0415

    return cli, datasets, validate, root


cli, datasets, validate, REPO_ROOT = _import_mtrack()

#: How each ground-truth format should be read, printed in the ``ref`` column
#: and spelled out under the table. This is the interpretation caveat, kept
#: beside the number it qualifies rather than in a document nobody opens.
REFERENCE_KINDS = {
    "true-ground-truth": (
        "truth",
        "annotation generated with the pixels — precision IS an error rate",
    ),
    "tool-output": (
        "tool",
        "TrackMate's own output, not an annotation — recall is interpretable, "
        "PRECISION IS NOT AN ERROR RATE",
    ),
    "human-curated": (
        "human",
        "human-curated in the viewer — precision is an error rate over the "
        "inspected region only",
    ),
    "topology-only": (
        "topo",
        "CTC track lifetimes without positions — localisation metrics are "
        "meaningless",
    ),
}

#: Detection/localisation table: (row key, heading, format). Kept separate from
#: identity/linking metrics because detection F1 can stay high while linking is
#: useless.
DETECTION_TABLE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("dataset", "dataset", "{:<34s}"),
    ("reference", "ref", "{:<6s}"),
    ("snr", "SNR", "{:>4s}"),
    ("density", "density", "{:>7s}"),
    ("n_frames", "frames", "{:>6.0f}"),
    ("n_gt_points", "gt pts", "{:>7.0f}"),
    # `det` is what the detector emitted; `scored` is what the metrics were
    # actually computed over, and they are not the same number in either
    # direction. validate.score() scores a Result's *tracked* points, so
    # detections the linker could not place in a track are dropped, and
    # gap-closed points the detector never saw are added. On the EB1 test split
    # that is 2,319 detections -> 2,554 scored points: 13 omitted, 248
    # interpolated. Printing only `det` beside a precision would invite
    # multiplying the two, which would be wrong.
    ("n_detections", "det", "{:>7.0f}"),
    ("n_pred_points", "scored", "{:>7.0f}"),
    ("n_tracks", "tracks", "{:>7.0f}"),
    ("recall", "recall", "{:>7.3f}"),
    ("precision", "prec", "{:>7.3f}"),
    ("f1", "F1", "{:>6.3f}"),
    ("rmse_px", "RMSE px", "{:>8.3f}"),
    # RMSE with the systematic along-axis offset removed. Against a foreign
    # annotation the raw figure can be almost all offset: on ISBI snr 7 low it is
    # 1.76 px, of which 79% is a constant -1.71 px along-axis shift. This column
    # is the scatter that remains, which is what "localisation accuracy" means.
    ("rmse_debiased_px", "RMSE-db", "{:>8.3f}"),
    ("along_axis_median_px", "along", "{:>+7.2f}"),
    ("across_axis_median_px", "across", "{:>+7.2f}"),
)

#: The repo's standard identity/linking metrics, all read directly from
#: ``mtrack.validate.score()["tracking"]``. No second scorer lives here.
TRACKING_TABLE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("dataset", "dataset", "{:<34s}"),
    ("n_gt_tracks", "GT tr", "{:>6.0f}"),
    ("n_tracks", "pred tr", "{:>7.0f}"),
    ("mota", "MOTA", "{:>7.3f}"),
    ("motp_px", "MOTP px", "{:>7.3f}"),
    ("idf1", "IDF1", "{:>7.3f}"),
    ("id_switches", "IDSW", "{:>6.0f}"),
    ("track_purity", "purity", "{:>7.3f}"),
    ("target_effectiveness", "target", "{:>7.3f}"),
    ("fragments_per_gt_track", "frag/GT", "{:>7.2f}"),
    ("fragmentations", "FM", "{:>6.0f}"),
    ("track_s", "track s", "{:>7.1f}"),
    ("score_s", "score s", "{:>7.1f}"),
)

#: The detection threshold (``threshold_snr``) of each row in
#: ``examples/benchmark_real.csv``. ``--table-thresholds`` passes these, so each
#: row records ``threshold_snr_source: "user"``.
TABLE_THRESHOLD_SNR: dict[str, float] = {
    "zenodo-14043236-eb1-test": 5.0,
    "zenodo-14043236-eb1-train": 5.5,
    "zenodo-14043236-isbi-mt-snr7-low": 5.6,
    "zenodo-14043236-isbi-mt-snr7-high": 5.3,
    "zenodo-14043236-ccr5-test": 14.0,
    "zenodo-14043236-lysosome-test": 5.3,
}


def _fmt(value: Any, spec: str) -> str:
    """Format a cell, degrading to a dash rather than raising on None/NaN."""
    if value is None:
        return spec.replace("+", "").format("-") if "s" in spec else _dash(spec)
    if isinstance(value, str):
        return spec.format(value) if "s" in spec else _dash(spec)
    try:
        if value != value:  # NaN
            return _dash(spec)
        return spec.format(value)
    except (TypeError, ValueError):
        return _dash(spec)


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _dash(spec: str) -> str:
    width = "".join(c for c in spec if c.isdigit() or c == ".").split(".")[0] or "6"
    return f"{'-':>{int(width)}}"


def _negative_control_metrics(
    points: Any,
    ground_truth: Any,
    *,
    match_radius_px: float,
    seed: int,
    offset_px: float,
) -> dict[str, Any]:
    """Score two deliberately broken predictions with the existing scorer.

    The identity control shuffles IDs independently inside every frame. Point
    coordinates are untouched, so detection F1 should be identical while IDF1
    collapses. A single global permutation would *not* be a valid control:
    identity labels are arbitrary and IDF1 correctly maps them one-to-one.

    The position control offsets both coordinates. It should damage detection
    matching as well. These controls are diagnostics only; they never replace or
    modify the real prediction.
    """
    identity_broken = points.copy(deep=True)
    rng = np.random.default_rng(int(seed))
    if not identity_broken.empty and "track_id" in identity_broken.columns:
        for indices in identity_broken.groupby("frame", sort=True).indices.values():
            idx = np.asarray(indices, dtype=int)
            ids = identity_broken.iloc[idx]["track_id"].to_numpy(copy=True)
            rng.shuffle(ids)
            identity_broken.iloc[
                idx, identity_broken.columns.get_loc("track_id")
            ] = ids

    position_broken = points.copy(deep=True)
    if not position_broken.empty:
        position_broken["y_px"] = position_broken["y_px"].astype(float) + float(offset_px)
        position_broken["x_px"] = position_broken["x_px"].astype(float) + float(offset_px)

    id_score = validate.score(
        identity_broken, ground_truth, match_radius_px=match_radius_px
    )
    offset_score = validate.score(
        position_broken, ground_truth, match_radius_px=match_radius_px
    )
    return {
        "negative_control_seed": int(seed),
        "identity_shuffle_f1": id_score["detection"].get("f1"),
        "identity_shuffle_idf1": id_score["tracking"].get("idf1"),
        "identity_shuffle_mota": id_score["tracking"].get("mota"),
        "identity_shuffle_id_switches": id_score["tracking"].get("id_switches"),
        "offset_px": float(offset_px),
        "offset_f1": offset_score["detection"].get("f1"),
        "offset_idf1": offset_score["tracking"].get("idf1"),
        "offset_mota": offset_score["tracking"].get("mota"),
    }


def run_one(
    entry: dict[str, Any],
    match_radius_px: float,
    track_kwargs: dict[str, Any],
    *,
    seed: int = 0,
    negative_control: bool = False,
    negative_control_offset_px: float = 5.0,
) -> dict[str, Any]:
    """Track one dataset and score it. Never raises; failures become a row."""
    did = entry["id"]
    row: dict[str, Any] = {
        "dataset": did,
        "name": entry["name"],
        "licence": entry.get("licence"),
        "licence_tier": entry["licence_tier"],
        "ground_truth_format": entry.get("ground_truth"),
        "status": "ok",
        "note": "",
        "seed": int(seed),
    }

    t0 = time.perf_counter()
    try:
        movie = datasets.load(did, fetch_if_missing=False)
        gt = datasets.load_ground_truth(did)
    except Exception as exc:  # noqa: BLE001
        row["status"] = "error"
        row["note"] = f"{type(exc).__name__}: {exc}"
        return row

    if gt is None:  # pragma: no cover - caller filters on has_ground_truth
        row["status"] = "skipped"
        row["note"] = "no ground truth"
        return row

    kind = gt.params.get("reference_kind", "")
    row["reference"] = REFERENCE_KINDS.get(kind, (kind or "?", ""))[0]
    row["reference_kind"] = kind
    row["n_frames"] = movie.n_frames
    row["n_gt_points"] = int(len(gt.points))
    row["n_gt_tracks"] = int(gt.n_tracks)
    row["calibration_source"] = movie.calib.source
    row["pixel_size_um"] = movie.calib.pixel_size_um
    row["frame_interval_s"] = movie.calib.frame_interval_s
    # The ISBI XML carries the scientifically meaningful difficulty axes. Both
    # registered MT scenarios are SNR 7; density, not SNR, is what differs.
    row["snr"] = gt.params.get("snr")
    row["density"] = gt.params.get("density")
    row["difficulty"] = ", ".join(
        f"{key}={value}"
        for key, value in (("snr", row["snr"]), ("density", row["density"]))
        if value not in (None, "")
    ) or "not provided"

    # Timed separately, because on the high-density scenario the total is
    # minutes and it is not obvious which half of the work that is. A benchmark
    # whose slowest row nobody can attribute is a benchmark nobody will optimise.
    t_track = time.perf_counter()
    try:
        res = cli.track(movie, compute_hash=False, **track_kwargs)
    except Exception as exc:  # noqa: BLE001
        row["status"] = "error"
        row["note"] = f"track() raised {type(exc).__name__}: {exc}"
        row["runtime_s"] = time.perf_counter() - t0
        return row
    row["track_s"] = time.perf_counter() - t_track

    row["n_detections"] = int(len(res.detections))
    row["n_tracks"] = int(res.n_tracks)

    t_score = time.perf_counter()
    try:
        sc = validate.score(res, gt, match_radius_px=match_radius_px)
    except Exception as exc:  # noqa: BLE001
        row["status"] = "error"
        row["note"] = f"score() raised {type(exc).__name__}: {exc}"
        row["runtime_s"] = time.perf_counter() - t0
        return row
    row["score_s"] = time.perf_counter() - t_score

    det = sc["detection"]
    trk = sc.get("tracking") or {}
    row.update(
        {
            "n_pred_points": sc["counts"]["n_pred_points"],
            "prediction_source": sc["config"]["prediction_source"],
            "recall": det.get("recall"),
            "precision": det.get("precision"),
            "f1": det.get("f1"),
            "rmse_px": det.get("rmse_px"),
            "rmse_debiased_px": det.get("rmse_debiased_px"),
            "rmse_nm": det.get("rmse_nm") if movie.calib.source != "assumed" else None,
            "along_axis_median_px": det.get("along_axis_median_px"),
            "across_axis_median_px": det.get("across_axis_median_px"),
            # A small MAD beside a consistent median is what distinguishes a
            # systematic convention offset from ordinary localisation noise.
            "along_axis_mad_px": det.get("along_axis_mad_px"),
            "across_axis_mad_px": det.get("across_axis_mad_px"),
            "n_axis_pairs": det.get("n_axis_pairs"),
            "tp": det.get("tp"),
            "fp": det.get("fp"),
            "fn": det.get("fn"),
            "precision_scope": det.get("precision_scope"),
            "mota": trk.get("mota"),
            "motp_px": trk.get("motp_px"),
            "motp_normalised": trk.get("motp_normalised"),
            "idf1": trk.get("idf1"),
            "idp": trk.get("idp"),
            "idr": trk.get("idr"),
            "idtp": trk.get("idtp"),
            "idfp": trk.get("idfp"),
            "idfn": trk.get("idfn"),
            "id_switches": trk.get("id_switches"),
            "track_purity": trk.get("track_purity"),
            "track_purity_median": trk.get("track_purity_median"),
            "target_effectiveness": trk.get("target_effectiveness"),
            "fragments_per_gt_track": trk.get("fragments_per_gt_track"),
            "fragmentations": trk.get("fragmentations"),
            "gt_coverage_mean": trk.get("gt_coverage_mean"),
            "mostly_tracked": trk.get("mostly_tracked"),
            "partially_tracked": trk.get("partially_tracked"),
            "mostly_lost": trk.get("mostly_lost"),
            "missed_gt_tracks": trk.get("missed_gt_tracks"),
            "false_positive_tracks": trk.get("false_positive_tracks"),
            "match_radius_px": match_radius_px,
        }
    )

    if negative_control:
        row.update(
            _negative_control_metrics(
                res.points,
                gt,
                match_radius_px=match_radius_px,
                seed=seed,
                offset_px=negative_control_offset_px,
            )
        )

    row["params_detect"] = json.dumps(res.params.get("detect", {}), sort_keys=True)
    row["runtime_s"] = time.perf_counter() - t0
    return row


def _select(
    args: argparse.Namespace,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Return ``(all_ground_truth, selected, not_selected_reasons)``.

    The default is the literal requirement: every registered dataset with
    ground truth. ``benchmark=false`` means "out of biological domain", not
    "invisible"; the reference kind and tags keep those rows from becoming a
    microtubule headline. ``--benchmark-only`` restores the older four-row
    standing set.
    """
    all_entries = datasets.list_datasets(has_ground_truth=True)
    entries = list(all_entries)
    excluded: dict[str, str] = {}
    if args.only:
        wanted = set(args.only)
        entries = [e for e in entries if e["id"] in wanted]
        missing = wanted - {e["id"] for e in entries}
        if missing:
            raise SystemExit(
                f"No registered dataset with ground truth named: "
                f"{', '.join(sorted(missing))}"
            )
        for e in all_entries:
            if e["id"] not in wanted:
                excluded[e["id"]] = "not selected by --only"
    elif args.benchmark_only:
        entries = [e for e in entries if e.get("benchmark")]
        for e in all_entries:
            if not e.get("benchmark"):
                excluded[e["id"]] = "benchmark=false; excluded by --benchmark-only"

    if args.skip_heavy:
        kept = []
        for e in entries:
            if "heavy" in (e.get("tags") or []):
                excluded[e["id"]] = "tagged heavy; excluded by --skip-heavy"
            else:
                kept.append(e)
        entries = kept
    return all_entries, entries, excluded


def _skip_row(entry: dict[str, Any], reason: str, *, seed: int) -> dict[str, Any]:
    return {
        "dataset": entry["id"],
        "name": entry["name"],
        "licence": entry.get("licence"),
        "licence_tier": entry["licence_tier"],
        "ground_truth_format": entry.get("ground_truth"),
        "status": "skipped",
        "note": reason,
        "seed": int(seed),
    }


def _print_table(
    title: str,
    columns: tuple[tuple[str, str, str], ...],
    rows: list[dict[str, Any]],
) -> None:
    print(title)
    header = "  ".join(
        f"{head:<{_width(spec)}}" if "s" in spec else f"{head:>{_width(spec)}}"
        for _, head, spec in columns
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        if row["status"] != "ok":
            print(f"{row['dataset']:<34}  {row['status'].upper()}: {row['note']}")
            continue
        print("  ".join(_fmt(row.get(key), spec) for key, _, spec in columns))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=(
            "Run the pipeline over registered datasets carrying a reference, "
            "using mtrack.validate for detection and identity metrics."
        )
    )
    ap.add_argument("--out", default=str(REPO_ROOT / "examples" / "benchmark_real.csv"),
                    help="CSV output path")
    ap.add_argument("--only", nargs="*", help="run only these dataset ids")
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument(
        "--all",
        action="store_true",
        help="explicitly select all registered ground-truth datasets (the default)",
    )
    selection.add_argument(
        "--benchmark-only",
        action="store_true",
        help="select only benchmark=true rows (the older four-row MT-only set)",
    )
    ap.add_argument("--skip-heavy", action="store_true",
                    help="skip datasets tagged 'heavy'")
    ap.add_argument("--match-radius-px", type=float, default=3.0)
    thresholds = ap.add_mutually_exclusive_group()
    thresholds.add_argument("--threshold-snr", type=float, default=None,
                            help="override the auto-chosen detection threshold")
    thresholds.add_argument(
        "--table-thresholds",
        action="store_true",
        help="detect each dataset at the threshold examples/benchmark_real.csv "
             "is computed at (TABLE_THRESHOLD_SNR); a dataset not listed there "
             "gets the automatic threshold",
    )
    ap.add_argument("--min-track-length-frames", type=int, default=2,
                    help="default 2, not the pipeline's 5: the EB1 reference "
                         "has a median track length of 3 frames, and a filter "
                         "at 5 would discard most of what it is scored against")
    ap.add_argument(
        "--seed",
        type=int,
        default=0,
        help="deterministic seed (recorded in every row; also drives controls)",
    )
    ap.add_argument(
        "--negative-control",
        action="store_true",
        help="also score frame-wise shuffled IDs and position-offset predictions; "
             "use with --only for a quick scorer falsification",
    )
    ap.add_argument(
        "--negative-control-offset-px",
        type=float,
        default=5.0,
        help="offset on both axes for --negative-control (default: 5 px)",
    )
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    all_entries, selected_entries, excluded = _select(args)

    track_kwargs: dict[str, Any] = {
        "min_track_length_frames": args.min_track_length_frames,
        "run_dynamics": False,  # no calibration, so no defensible µm/min
        "run_qc": True,
    }
    if args.threshold_snr is not None:
        track_kwargs["threshold_snr"] = args.threshold_snr

    rows = []
    for e in selected_entries:
        if not datasets.is_available(e["id"]):
            reason = (
                "not cached; no network attempted. Fetch explicitly with: "
                "PYTHONPATH=python/src .venv/bin/python -m mtrack.datasets "
                f"fetch {e['id']}"
                + ("" if datasets.may_fetch_by_default(e) else " --allow-noncommercial")
            )
            print(f"skipping {e['id']}: {reason}", flush=True)
            rows.append(_skip_row(e, reason, seed=args.seed))
            continue
        row_kwargs = dict(track_kwargs)
        if args.table_thresholds and e["id"] in TABLE_THRESHOLD_SNR:
            row_kwargs["threshold_snr"] = TABLE_THRESHOLD_SNR[e["id"]]
        print(f"running {e['id']} …", flush=True)
        rows.append(
            run_one(
                e,
                args.match_radius_px,
                row_kwargs,
                seed=args.seed,
                negative_control=args.negative_control,
                negative_control_offset_px=args.negative_control_offset_px,
            )
        )

    # ---- tables ----------------------------------------------------------
    print()
    _print_table(
        "DETECTION / LOCALISATION (point matching; identity ignored)",
        DETECTION_TABLE_COLUMNS,
        rows,
    )
    print()
    _print_table(
        "LINKING / IDENTITY (same matched points; track IDs matter)",
        TRACKING_TABLE_COLUMNS,
        [row for row in rows if row["status"] == "ok"],
    )

    if args.negative_control:
        print()
        print("NEGATIVE CONTROLS (the real prediction above is unchanged)")
        for row in rows:
            if row["status"] != "ok":
                continue
            print(f"  {row['dataset']}:")
            print(
                "    real                 "
                f"F1={row['f1']:.6f}  IDF1={row['idf1']:.6f}  "
                f"MOTA={row['mota']:.6f}"
            )
            print(
                f"    IDs shuffled/frame  F1={row['identity_shuffle_f1']:.6f}  "
                f"IDF1={row['identity_shuffle_idf1']:.6f}  "
                f"MOTA={row['identity_shuffle_mota']:.6f}  "
                f"IDSW={row['identity_shuffle_id_switches']}"
            )
            print(
                f"    positions +({row['offset_px']:.1f}, {row['offset_px']:.1f}) px  "
                f"F1={row['offset_f1']:.6f}  IDF1={row['offset_idf1']:.6f}  "
                f"MOTA={row['offset_mota']:.6f}"
            )

    # ---- the caveat, beside the numbers it qualifies ----------------------
    ok_rows = [r for r in rows if r["status"] == "ok"]
    kinds = {r.get("reference_kind") for r in ok_rows}
    print()
    print("ref column — what the reference actually is:")
    for kind in sorted(k for k in kinds if k):
        short, meaning = REFERENCE_KINDS.get(kind, (kind, "unknown reference kind"))
        print(f"  {short:<6} {meaning}")
    if "tool-output" in kinds:
        print()
        print("  A tool-derived reference cannot separate 'we found a comet it")
        print("  missed' from 'we found a false positive'. Read recall and RMSE;")
        print("  do not read precision as an error rate.")
    if "true-ground-truth" in kinds:
        print()
        print("  The ISBI 'truth' rows are synthetic movies from an independent")
        print("  simulator, not real microscopy. They avoid mtrack grading its own")
        print("  simulator, but they are not a real annotated-data upper bound.")

    # A large along-axis median beside a near-zero across-axis median means a
    # position-convention mismatch, not a bad detector — the two are
    # indistinguishable in a scalar RMSE, because each comet points a different
    # way and the offset cancels in x and y. Say so where it happens.
    skewed = [
        r for r in rows
        if r["status"] == "ok"
        and _finite(r.get("along_axis_median_px"))
        and _finite(r.get("across_axis_median_px"))
        and abs(r["along_axis_median_px"]) > 0.5
        and abs(r["along_axis_median_px"]) > 4 * abs(r["across_axis_median_px"])
    ]
    if skewed:
        print()
        print("along/across — a systematic along-axis offset with near-zero")
        print("  across-axis error is a POSITION CONVENTION difference, not error:")
        for r in skewed:
            mad = r.get("along_axis_mad_px")
            db = r.get("rmse_debiased_px")
            share = (
                f", {100 * (1 - db / r['rmse_px']):.0f}% of RMSE is the offset"
                if _finite(db) and _finite(r.get("rmse_px")) and r["rmse_px"] > 0
                else ""
            )
            print(
                f"    {r['dataset']:<34} along {r['along_axis_median_px']:+.2f} px"
                + (f" (MAD {mad:.2f})" if _finite(mad) else "")
                + f", across {r['across_axis_median_px']:+.2f} px"
            )
            print(
                f"      RMSE {r['rmse_px']:.2f} px -> "
                + (f"{db:.2f} px debiased" if _finite(db) else "n/a")
                + share
            )
        print("  A negative along-axis median means the detection sits BEHIND the")
        print("  reference position in the direction of travel, which is what a")
        print("  centroid over a finite window of an asymmetric, exponentially")
        print("  decaying comet profile must do. A small MAD beside a consistent")
        print("  median means systematic, not noise: a known, correctable offset —")
        print("  which is what the debiased RMSE quantifies. Where the two RMSE")
        print("  figures differ by this much, the raw one is not an accuracy figure.")
        print("  See docs/CONTRACT.md §1 and docs/VALIDATION.md §3.")

    assumed = [r for r in ok_rows if r.get("calibration_source") == "assumed"]
    if assumed:
        print()
        print(
            f"{len(assumed)} of {len(ok_rows)} scored datasets carry no "
            "calibration in the file"
        )
        print("  or the deposit, so RMSE is reported in pixels. A nanometre figure")
        print("  would be the 0.1 µm/px default, not a measurement.")

    # ---- CSV -------------------------------------------------------------
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fields: list[str] = []
    for row in rows:
        for k in row:
            if k not in fields:
                fields.append(k)
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    print(f"\nwrote {out}  ({len(rows)} rows)")

    # ---- explicit coverage ----------------------------------------------
    scored = sum(r["status"] == "ok" for r in rows)
    skipped = sum(r["status"] == "skipped" for r in rows)
    failed = sum(r["status"] == "error" for r in rows)
    print()
    print(
        "COVERAGE: "
        f"registered ground-truth datasets={len(all_entries)}; "
        f"selected={len(selected_entries)}; scored={scored}; skipped={skipped}; "
        f"failed={failed}; not selected={len(excluded)}."
    )
    for row in rows:
        if row["status"] in {"skipped", "error"}:
            print(f"  {row['status']}: {row['dataset']}: {row['note']}")
    for did, reason in sorted(excluded.items()):
        print(f"  not selected: {did}: {reason}")
    if (
        len(selected_entries) == len(all_entries)
        and scored == len(all_entries)
        and skipped == 0
        and failed == 0
    ):
        print("COVERAGE STATUS: COMPLETE registered ground-truth sweep.")
    elif skipped or failed:
        print("COVERAGE STATUS: PARTIAL; skipped/failed rows are listed above.")
    else:
        print(
            "COVERAGE STATUS: INTENTIONALLY PARTIAL selection; "
            "exclusions are listed above."
        )

    human_real = sum(r.get("reference_kind") == "human-curated" for r in ok_rows)
    print(
        "REAL HUMAN-ANNOTATED COVERAGE: "
        f"{human_real}; the current registry does not contain a human-annotated "
        "real microscopy ground-truth dataset."
    )

    return 1 if any(r["status"] == "error" for r in rows) else 0


def _width(spec: str) -> int:
    digits = "".join(c if c.isdigit() else " " for c in spec.replace(".", " ")).split()
    return int(digits[0]) if digits else 6


if __name__ == "__main__":
    raise SystemExit(main())

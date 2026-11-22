#!/usr/bin/env python3
"""Kymograph page fixtures that carry automatic streak measurements.

Usage: make_auto_fixture.py OUT_DIR [RECORD.json]

Writes auto.html (two paths: three streaks, one below the cut-off, a tracker
cross-check) and auto-empty.html (automatic measurement ran, found nothing),
both built on the small synthetic track record from make_fixture.py. With
RECORD.json (any mtrack.kymograph.v1 record) it also writes record-auto.html:
that record with plausible streaks added, for screenshots on real data.

The segments follow the auto_measurements schema. When the installed
mtrack already knows that field, its own writer and identity are used;
otherwise this file adds the field to the identity the same way and writes the
page with validation bypassed. Positions are fixed so a browser gate can check
pixels.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mtrack import kymograph  # noqa: E402
from mtrack.types import Calibration  # noqa: E402

import make_fixture  # noqa: E402

CALIBRATION = Calibration(
    pixel_size_um=0.11,
    frame_interval_s=4.0,
    source="user",
    pixel_size_source="user",
    frame_interval_source="user",
)


def _unit(doc: dict) -> tuple[str, float]:
    """Best rate unit and the factor from px/frame to it."""
    source = doc["source"]
    px = source.get("pixel_size_um") if source["pixel_size_calibration_source"] != "assumed" else None
    dt = source.get("frame_interval_s") if source["frame_interval_calibration_source"] != "assumed" else None
    if px and dt:
        return "µm/min", px * 60.0 / dt
    if px:
        return "µm/frame", px
    if dt:
        return "px/min", 60.0 / dt
    return "px/frame", 1.0


def segment(doc: dict, roi_index: int, k: int, start: tuple[float, float],
            end: tuple[float, float], *, passes: bool = True,
            status: str = "auto", score: float = 0.8) -> dict:
    """start/end are (row, column) in kymograph pixels."""
    roi = doc["rois"][roi_index]
    step = float(roi["step_px"])
    source = doc["source"]
    unit, factor = _unit(doc)
    px = source.get("pixel_size_um")
    dt = source.get("frame_interval_s")
    frames = roi["sampling"]["frame_indices"]

    def point(row: float, column: float) -> dict:
        frame = float(frames[0]) + row * (
            (frames[-1] - frames[0]) / max(1, len(frames) - 1)
        )
        return {
            "row": row,
            "column": column,
            "frame": frame,
            "distance_px": column * step,
            "distance_um": column * step * px if px else None,
            "time_s": frame * dt if dt else None,
        }

    a = point(*start)
    b = point(*end)
    elapsed = b["frame"] - a["frame"]
    distance = b["distance_px"] - a["distance_px"]
    slope = distance / elapsed
    se = abs(slope) * 0.06
    rows = int(round(end[0] - start[0])) + 1
    return {
        "id": f"auto-{roi['id']}-{k}",
        "roi_id": roi["id"],
        "status": status,
        "classification": "growth" if doc["observation"]["marker_mode"] == "comet" else "unclassified",
        "start": a,
        "end": b,
        "n_points": rows,
        "elapsed_frames": elapsed,
        "distance_px": distance,
        "slope_px_per_frame": slope,
        "slope_se_px_per_frame": se,
        "speed_um_min": abs(slope) * factor if unit == "µm/min" else None,
        "speed_se_um_min": se * factor if unit == "µm/min" else None,
        "rate": {"value": abs(slope) * factor, "se": se * factor, "unit": unit},
        "quality": {
            "score": score,
            "rows": rows,
            "displacement_px": abs(distance),
            "rms_px": 0.4 if passes else 1.9,
            "snr": 6.5 if passes else 2.1,
            "slope_t": abs(slope) / se,
            "passes": passes,
            "reason": None if passes else "fit RMS above 1.2 px",
        },
    }


def attach(doc: dict, segments: list[dict], *, reasons: dict | None = None,
           cross: dict | None = None, seeded: list[str] | None = None) -> dict:
    doc = copy.deepcopy(doc)
    unit, _ = _unit(doc)
    reasons = reasons or {}
    cross = cross or {}
    counted = [s for s in segments if s["quality"]["passes"] and s["status"] != "rejected"]
    values = sorted(s["rate"]["value"] for s in counted)

    def q(p: float):
        if not values:
            return None
        pos = (len(values) - 1) * p
        lo, hi = math.floor(pos), math.ceil(pos)
        return values[lo] + (values[hi] - values[lo]) * (pos - lo)

    rois = []
    for roi in doc["rois"]:
        mine = [s for s in counted if s["roi_id"] == roi["id"]]
        rois.append({
            "roi_id": roi["id"],
            "status": "measured" if mine else "no_streak",
            "reason": None if mine else reasons.get(roi["id"], "no ridge above the noise floor"),
            "n_segments": len(mine),
            "median_rate": statistics.median(s["rate"]["value"] for s in mine) if mine else None,
            "cross_check": cross.get(roi["id"]),
        })
    pairs = [c for c in cross.values() if c and c.get("tracker_rate") is not None]
    doc["auto_measurements"] = {
        "method": "ridge_trace_theil_sen.v1",
        "params": {
            "background": "column_median_then_row_median",
            "smooth_sigma_px": 1.0,
            "peak_threshold_sd": 3.0,
            "max_jump_px": 3.0,
            "max_residual_px": 2.0,
            "max_gap_rows": 1,
            "min_rows": 4,
            "min_displacement_px": 3.0,
            "max_rms_px": 1.2,
            "min_snr": 3.0,
            "min_slope_t": 3.0,
            **({"seeded_segment_ids": list(seeded)} if seeded is not None else {}),
        },
        "segments": segments,
        "rois": rois,
        "pooled": {
            "n_segments": len(values),
            "n_rois": len({s["roi_id"] for s in counted}),
            "median": q(0.5),
            "q1": q(0.25),
            "q3": q(0.75),
            "mean": statistics.fmean(values) if values else None,
            "sd": statistics.stdev(values) if len(values) > 1 else None,
            "unit": unit,
            "classification": "growth" if doc["observation"]["marker_mode"] == "comet" else "unclassified",
            "cross_check": {
                "n_pairs": len(pairs),
                "median_kymograph": statistics.median(c["kymograph_rate"] for c in pairs) if pairs else None,
                "median_tracker": statistics.median(c["tracker_rate"] for c in pairs) if pairs else None,
                "median_difference": statistics.median(c["difference"] for c in pairs) if pairs else None,
            },
        },
    }
    payload = kymograph._identity_payload(doc)
    if "auto_measurements" not in payload:
        payload["auto_measurements"] = copy.deepcopy(doc["auto_measurements"])
    canonical = json.dumps(
        kymograph._identity_number_normal_form(payload),
        allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")
    doc["kymograph_id"] = kymograph._digest(canonical)
    return doc


def write(doc: dict, path: Path) -> None:
    try:
        kymograph.write_html(doc, path, overwrite=True)
    except (ValueError, TypeError):
        # An mtrack without the auto_measurements field: write the same page
        # with the Python-side shape check skipped.
        original = kymograph.validate_document
        kymograph.validate_document = lambda document: document
        try:
            kymograph.write_html(doc, path, overwrite=True)
        finally:
            kymograph.validate_document = original
    print(f"wrote {path}")


def comet_track_record() -> dict:
    doc = make_fixture.build_track_multi(CALIBRATION)
    # Comet marker so the streaks count as growth; QC follows from it.
    source = make_fixture.movie(CALIBRATION)
    from mtrack import build_kymograph_document
    import pandas as pd
    from mtrack.types import Result

    points = pd.DataFrame({
        "track_id": [11] * 4 + [22] * 4,
        "frame": [0, 5, 10, 17] * 2,
        "y_px": [15.0] * 4 + [19.0] * 4,
        "x_px": [8.0, 14.0, 20.0, 28.0, 12.0, 18.0, 24.0, 32.0],
        "det_id": list(range(8)),
        "gap": [False] * 8,
    })
    result = Result(source=source.meta, calib=CALIBRATION, points=points)
    doc = build_kymograph_document(
        source, mode="track", result=result, track_ids=[11, 22],
        width_px=3.0, step_px=1.0, interpolation="linear", reduce="mean",
        projection="max", marker_mode="comet", observed_end="plus",
        generated_at="2026-11-16T12:00:00Z",
    )
    return doc


def edge_track_record() -> dict:
    """Three comet tracks; the movie is blank from x = 49, so the first path's
    last columns, within half a band of the edge, read zero in every frame."""
    source = make_fixture.movie(CALIBRATION)
    source.frames[:, :, 49:] = 0.0
    from mtrack import build_kymograph_document
    import pandas as pd
    from mtrack.types import Result

    frames = [0, 5, 10, 17]
    points = pd.DataFrame({
        "track_id": [11] * 4 + [22] * 4 + [33] * 4,
        "frame": frames * 3,
        "y_px": [17.0] * 4 + [8.0] * 4 + [26.0] * 4,
        "x_px": [10.0, 22.0, 34.0, 50.0, 6.0, 12.0, 18.0, 26.0, 8.0, 14.0, 20.0, 30.0],
        "det_id": list(range(12)),
        "gap": [False] * 12,
    })
    result = Result(source=source.meta, calib=CALIBRATION, points=points)
    return build_kymograph_document(
        source, mode="track", result=result, track_ids=[11, 22, 33],
        width_px=3.0, step_px=1.0, interpolation="linear", reduce="mean",
        projection="max", marker_mode="comet", observed_end="plus",
        generated_at="2026-11-16T12:00:00Z",
    )


def write_direction_fixture(out: Path) -> None:
    """auto-dir.html: 16 passing streaks on the first path (10 A to B, 6 B to
    A) and one below the cut-off, so labels must thin out; one streak on each
    other path; three tracked comets measured both ways."""
    base = edge_track_record()
    segs = []
    k = 0
    for i in range(10):  # A to B: column grows down the rows
        k += 1
        r0 = float(i % 6)
        c0 = 2.0 + 4.0 * i
        segs.append(segment(base, 0, k, (r0, c0), (r0 + 6.0, c0 + 3.0 + 0.3 * i), score=0.8))
    for i in range(6):  # B to A: column shrinks down the rows
        k += 1
        r0 = 8.0 + float(i % 3)
        c0 = 40.0 - 5.0 * i
        segs.append(segment(base, 0, k, (r0, c0), (r0 + 6.0, c0 - 3.0 - 0.4 * i), score=0.75))
    k += 1
    segs.append(segment(base, 0, k, (14.0, 30.0), (16.0, 31.0), passes=False, score=0.2))
    segs.append(segment(base, 1, 1, (2.0, 3.0), (12.0, 12.0), score=0.85))
    segs.append(segment(base, 2, 1, (3.0, 4.0), (13.0, 14.0), score=0.82))
    ids = [r["id"] for r in base["rois"]]
    rates = [(segs[0], 20.0, 21.5), (segs[-2], 18.0, 17.5), (segs[-1], 16.0, 15.0)]
    cross = {
        roi_id: {
            "track_id": track_id,
            "segment_ids": [seg["id"]],
            "kymograph_rate": kymo,
            "tracker_rate": trk,
            "difference": kymo - trk,
            "unit": "µm/min",
            "reason": None,
        }
        for roi_id, track_id, (seg, kymo, trk) in zip(ids, [11, 22, 33], rates)
    }
    write(attach(base, segs, cross=cross), out / "auto-dir.html")
    (out / "auto-dir-segments.json").write_text(json.dumps(segs, ensure_ascii=False, indent=1))


def write_pieces_fixture(out: Path) -> None:
    """auto-pieces.html: the second path holds 16 passing streaks, three of
    them pieces of the tracked comet (params.seeded_segment_ids) with
    only the first cross-checked, so labels thin out to the pieces; the first
    and third paths hold one streak each, so the page must open on the second."""
    base = edge_track_record()
    segs = [segment(base, 0, 1, (2.0, 4.0), (12.0, 16.0), score=0.8)]
    pieces = [((0.0, 2.0), (5.0, 7.0)), ((7.0, 8.0), (12.0, 13.5)), ((14.0, 14.0), (17.0, 17.0))]
    for k, (start, end) in enumerate(pieces, 1):
        segs.append(segment(base, 1, k, start, end, score=0.85))
    for i in range(13):
        r0 = float(i % 9)
        c0 = 1.0 + 1.5 * i
        segs.append(segment(base, 1, 4 + i, (r0, c0), (r0 + 5.0, c0 + 3.5 + 0.2 * i), score=0.7))
    segs.append(segment(base, 2, 1, (3.0, 4.0), (13.0, 14.0), score=0.82))
    second = base["rois"][1]["id"]
    seeded = [f"auto-{second}-{k}" for k in (1, 2, 3)]
    cross = {
        second: {
            "track_id": 22,
            "segment_ids": [seeded[0]],
            "kymograph_rate": 18.0,
            "tracker_rate": 17.5,
            "difference": 0.5,
            "unit": "µm/min",
            "reason": None,
        },
    }
    # Like the other fixtures here, the pooled block is this file's own
    # (write() falls back when mtrack's validator disagrees with it); the
    # pieces keep the v4 rules: no shared row, every cross-checked id listed.
    write(attach(base, segs, cross=cross, seeded=seeded), out / "auto-pieces.html")


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "out/kymograph-auto")
    out.mkdir(parents=True, exist_ok=True)
    base = comet_track_record()
    segs = [
        segment(base, 0, 1, (1.0, 4.0), (9.0, 14.0), score=0.91),
        segment(base, 0, 2, (10.0, 6.0), (16.0, 13.0), score=0.74),
        # A weak candidate close enough to compete with the first measured pick.
        segment(base, 0, 3, (3.0, 6.2), (6.0, 9.95), passes=False, score=0.2),
        segment(base, 1, 1, (2.0, 5.0), (15.0, 20.0), score=0.86),
    ]
    first, second = base["rois"][0]["id"], base["rois"][1]["id"]
    cross = {
        first: {
            "track_id": 11,
            "segment_ids": [segs[0]["id"], segs[1]["id"]],
            "kymograph_rate": 20.0,
            "tracker_rate": 21.5,
            "difference": -1.5,
            "unit": "µm/min",
            "reason": None,
        },
        second: None,
    }
    write(attach(base, segs, cross=cross), out / "auto.html")
    empty = attach(base, [], reasons={
        first: "no ridge above the noise floor",
        second: "streaks shorter than 4 frames",
    })
    write(empty, out / "auto-empty.html")
    (out / "auto-segments.json").write_text(json.dumps(segs, ensure_ascii=False, indent=1))
    write_direction_fixture(out)
    write_pieces_fixture(out)
    if len(sys.argv) > 2:
        record = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        real = []
        for index, roi in enumerate(record["rois"]):
            rows = len(roi["sampling"]["frame_indices"])
            cols = roi["sampling"]["shape"][1] if "shape" in roi["sampling"] else 100
            if index == 2:
                continue  # one path with no streak
            for k, (r0, c0, dr, dc) in enumerate([(2, 0.15, 14, 0.18), (22, 0.4, 16, 0.2), (40, 0.1, 12, 0.14)][: 1 + index % 3]):
                r1 = min(rows - 1, r0 + dr)
                real.append(segment(record, index, k + 1, (float(r0), c0 * cols),
                                    (float(r1), (c0 + dc) * cols), score=0.6 + 0.05 * k))
        write(attach(record, real), out / "record-auto.html")


if __name__ == "__main__":
    main()

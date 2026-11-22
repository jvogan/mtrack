#!/usr/bin/env python
"""Generate a realistic demo bundle for the viewer, with no dependency on the
rest of the pipeline.

This exists so the viewer can be developed, reviewed and regression-tested
before ``detect``/``link``/``dynamics`` are finished, and so
``examples/viewer-demo.html`` is reproducible: a synthetic EB3-comet movie is
drawn directly with numpy, ground-truth tracks are turned into an
``mtrack.types.Result`` by hand, and every statistic is computed from the
generated coordinates rather than invented.

    python viewer/make_demo.py                       # writes examples/viewer-demo.html
    python viewer/make_demo.py --frames 300 --size 512 --out /tmp/big.html
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "python" / "src"))

from mtrack.types import (  # noqa: E402  (path set up above)
    Calibration,
    Flag,
    Movie,
    Result,
    SourceMeta,
)
from mtrack import viewer  # noqa: E402
from mtrack.dynamics import compute_summary  # noqa: E402
from mtrack.qc import verdict as qc_verdict  # noqa: E402

PIXEL_SIZE_UM = 0.107
FRAME_INTERVAL_S = 2.0

# Pinned, so the demo is byte-reproducible.
#
# `Result.generated_at` defaults to the wall clock, and this script never
# passed one — so two runs of identical code differed at exactly one place and
# no byte-comparison was possible. That single unpinned field is why
# `examples/viewer-demo.html` shipped 28-July code until a human happened to
# read the build hash out of it: nothing could tell "regenerated and identical"
# from "never regenerated", so nothing checked.
#
# Same device as `scripts/demo_eb3_kymograph.py`, which pins its own clock and
# does have a byte guard as a result. The date is when the demo was pinned, not
# when it is rebuilt; bump it only alongside a deliberate refresh of the
# committed artifact.
GENERATED_AT = "2026-08-02T00:00:00Z"


# ─────────────────────────────────────────────────────────────────────────────
# synthetic kinetics
# ─────────────────────────────────────────────────────────────────────────────


def _make_segments(rng: np.random.Generator, n_frames: int) -> list[tuple[str, int, float]]:
    """A plausible dynamic-instability history: (kind, n_frames, µm/s)."""
    segments: list[tuple[str, int, float]] = []
    remaining = n_frames
    kind = "growth"
    while remaining > 2:
        if kind == "growth":
            length = int(rng.integers(6, 18))
            rate = float(rng.normal(0.26, 0.05))  # ≈ 15.6 µm/min
            nxt = "pause" if rng.random() < 0.45 else "shrink"
        elif kind == "pause":
            length = int(rng.integers(3, 8))
            rate = float(rng.normal(0.0, 0.01))
            nxt = "shrink" if rng.random() < 0.55 else "growth"
        else:
            length = int(rng.integers(3, 10))
            rate = -abs(float(rng.normal(0.42, 0.09)))  # ≈ 25 µm/min
            nxt = "growth"
        length = min(length, remaining)
        segments.append((kind, length, rate))
        remaining -= length
        kind = nxt
    return segments


def _build_tracks(rng: np.random.Generator, n_frames: int, size: int, n_tracks: int):
    """Ground-truth tracks plus their segment table rows."""
    tracks = []
    margin = 24
    for tid in range(n_tracks):
        start = int(rng.integers(0, max(1, n_frames - 12)))
        life = int(min(n_frames - start, rng.integers(12, min(60, n_frames))))
        if life < 5:
            continue
        angle = float(rng.uniform(0, 2 * math.pi))
        ux, uy = math.cos(angle), math.sin(angle)
        y0 = float(rng.uniform(margin, size - margin))
        x0 = float(rng.uniform(margin, size - margin))

        segments = _make_segments(rng, life)
        frames: list[int] = []
        ys: list[float] = []
        xs: list[float] = []
        seg_rows: list[dict] = []

        pos_um = 0.0
        frame = start
        for index, (kind, length, rate_um_s) in enumerate(segments):
            seg_start = frame
            for _ in range(length):
                if frame >= n_frames:
                    break
                jitter_y, jitter_x = rng.normal(0, 0.28, 2)
                y = y0 + (pos_um / PIXEL_SIZE_UM) * uy + jitter_y
                x = x0 + (pos_um / PIXEL_SIZE_UM) * ux + jitter_x
                if not (2 <= y < size - 2 and 2 <= x < size - 2):
                    break
                frames.append(frame)
                ys.append(float(y))
                xs.append(float(x))
                pos_um += rate_um_s * FRAME_INTERVAL_S
                frame += 1
            seg_end = frame - 1
            if seg_end > seg_start:
                seg_rows.append(
                    {
                        "segment_index": index,
                        "kind": kind,
                        "start_frame": seg_start,
                        "end_frame": seg_end,
                        "duration_s": (seg_end - seg_start) * FRAME_INTERVAL_S,
                        "length_um": abs(rate_um_s) * (seg_end - seg_start) * FRAME_INTERVAL_S,
                        "speed_um_min": abs(rate_um_s) * 60.0,
                        "r2": float(np.clip(rng.normal(0.96, 0.03), 0.55, 0.999)),
                    }
                )
            if frame >= n_frames or (frames and not (2 <= ys[-1] < size - 2)):
                break

        if len(frames) < 5:
            continue
        tracks.append(
            {
                "id": len(tracks),
                "frames": frames,
                "ys": ys,
                "xs": xs,
                "angle": angle,
                "segments": seg_rows,
            }
        )
    return tracks


# ─────────────────────────────────────────────────────────────────────────────
# imagery
# ─────────────────────────────────────────────────────────────────────────────


def _render_movie(tracks, n_frames: int, size: int, rng: np.random.Generator) -> np.ndarray:
    """An EB3-comet-like movie: elongated Gaussian comets, camera offset, shot
    noise and a slow photobleach so the fixed contrast mapping has something
    real to show."""
    frames = np.zeros((n_frames, size, size), dtype=np.float32)
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)

    for t in range(n_frames):
        img = np.zeros((size, size), dtype=np.float32)
        bleach = math.exp(-t / (n_frames * 1.6))
        for track in tracks:
            try:
                k = track["frames"].index(t)
            except ValueError:
                continue
            y = track["ys"][k]
            x = track["xs"][k]
            # Comet elongated along the direction of travel.
            if k > 0:
                dy = y - track["ys"][k - 1]
                dx = x - track["xs"][k - 1]
            else:
                dy, dx = math.sin(track["angle"]), math.cos(track["angle"])
            norm = math.hypot(dy, dx) or 1.0
            uy, ux = dy / norm, dx / norm
            along = (yy - y) * uy + (xx - x) * ux
            across = -(yy - y) * ux + (xx - x) * uy
            sigma_along, sigma_across = 2.6, 1.35
            amp = 900.0 * bleach * (0.75 + 0.5 * rng.random())
            # A trailing tail: half-Gaussian behind the leading edge.
            tail = np.where(along < 0, 2.1, 1.0)
            img += amp * np.exp(
                -0.5 * ((along / (sigma_along * tail)) ** 2 + (across / sigma_across) ** 2)
            )
        img += 105.0
        img = rng.poisson(np.clip(img, 0, None)).astype(np.float32)
        img += rng.normal(0.0, 6.0, img.shape).astype(np.float32)
        frames[t] = img
    return frames


# ─────────────────────────────────────────────────────────────────────────────
# statistics (computed, not invented)
# ─────────────────────────────────────────────────────────────────────────────


def _msd_alpha(frames: list[int], ys: list[float], xs: list[float]) -> float:
    n = len(frames)
    if n < 5:
        return float("nan")
    y = np.asarray(ys) * PIXEL_SIZE_UM
    x = np.asarray(xs) * PIXEL_SIZE_UM
    lags = range(1, max(2, min(n // 2, 12)))
    taus, msds = [], []
    for lag in lags:
        dy = y[lag:] - y[:-lag]
        dx = x[lag:] - x[:-lag]
        msd = float(np.mean(dy**2 + dx**2))
        if msd <= 0:
            continue
        taus.append(lag * FRAME_INTERVAL_S)
        msds.append(msd)
    if len(taus) < 3:
        return float("nan")
    slope, _ = np.polyfit(np.log(taus), np.log(msds), 1)
    return float(slope)


def _track_stats(track) -> dict:
    frames = track["frames"]
    y = np.asarray(track["ys"]) * PIXEL_SIZE_UM
    x = np.asarray(track["xs"]) * PIXEL_SIZE_UM
    steps = np.hypot(np.diff(y), np.diff(x))
    duration_s = (frames[-1] - frames[0]) * FRAME_INTERVAL_S
    path = float(steps.sum())
    displacement = float(math.hypot(y[-1] - y[0], x[-1] - x[0]))
    step_speeds = steps / FRAME_INTERVAL_S * 60.0
    return {
        "track_id": track["id"],
        "start_frame": frames[0],
        "end_frame": frames[-1],
        "n_points": len(frames),
        "n_gaps": 0,
        "duration_s": duration_s,
        "displacement_um": displacement,
        "path_length_um": path,
        "straightness": displacement / path if path > 0 else float("nan"),
        "mean_speed_um_min": path / duration_s * 60.0 if duration_s > 0 else float("nan"),
        "speed_sd_um_min": float(step_speeds.std(ddof=1)) if step_speeds.size > 1 else float("nan"),
        "direction_rad": float(math.atan2(y[-1] - y[0], x[-1] - x[0])),
        "msd_alpha": _msd_alpha(frames, track["ys"], track["xs"]),
    }


def _truncate_at_first_catastrophe(track) -> None:
    """Cut a track where an EB comet would actually vanish.

    A comet marks the growing end and disappears at catastrophe, so a comet-mode
    track cannot contain a shrink or a subsequent regrowth. Keeping the full
    grow/pause/shrink history under a flag that says shrinkage is not measurable
    would put the contradiction back at the track level after removing it from
    the summary.
    """
    growth_segs = []
    for seg in track["segments"]:
        if seg["kind"] == "shrink":
            break
        growth_segs.append(seg)
    if not growth_segs or len(growth_segs) == len(track["segments"]):
        track["segments"] = growth_segs
        return
    last_frame = growth_segs[-1]["end_frame"]
    keep = sum(1 for f in track["frames"] if f <= last_frame)
    track["frames"] = track["frames"][:keep]
    track["ys"] = track["ys"][:keep]
    track["xs"] = track["xs"][:keep]
    track["segments"] = growth_segs


def _path_length_inflation(tracks) -> float:
    """Summed path length over net displacement, across growth intervals only.

    The contract's definition is the ratio of the growth rate by summed path
    length to the same rate by linear fit. Measured over growth — where motion is
    unidirectional — the ratio isolates localisation noise. Measured over a whole
    grow-and-shrink track it would instead measure the kinetics, since net
    displacement collapses while path length keeps accumulating, and would report
    a noise-dominated 2.2x for a clean movie.
    """
    path_total = 0.0
    net_total = 0.0
    for track in tracks:
        frames = track["frames"]
        for seg in track["segments"]:
            if seg["kind"] != "growth":
                continue
            idx = [i for i, f in enumerate(frames) if seg["start_frame"] <= f <= seg["end_frame"]]
            if len(idx) < 2:
                continue
            ys = [track["ys"][i] for i in idx]
            xs = [track["xs"][i] for i in idx]
            path_total += sum(
                math.hypot(ys[k] - ys[k - 1], xs[k] - xs[k - 1]) for k in range(1, len(idx))
            )
            net_total += math.hypot(ys[-1] - ys[0], xs[-1] - xs[0])
    return path_total / net_total if net_total > 0 else float("nan")


# ─────────────────────────────────────────────────────────────────────────────
# assembly
# ─────────────────────────────────────────────────────────────────────────────


def build_result(
    n_frames: int,
    size: int,
    n_tracks: int,
    seed: int,
    with_movie: bool,
    comet_mode: bool = False,
) -> Result:
    """Synthesise a result.

    ``comet_mode`` switches what the "analysis" is allowed to claim. EB comets
    mark growing ends only, so a comet-mode run reports growth rate and
    apparent comet-disappearance rates, while leaving shrinkage, rescue and
    dynamicity null. See the
    ``segments_from_comets`` flag, whose text is quoted verbatim from
    ``mtrack.qc``. The default is a tip-tracking run, where shrinkage is
    directly observed and every field is legitimate; that is also the demo that
    exercises the whole viewer.
    """
    rng = np.random.default_rng(seed)
    tracks = _build_tracks(rng, n_frames, size, n_tracks)
    if comet_mode:
        for track in tracks:
            _truncate_at_first_catastrophe(track)
        tracks = [t for t in tracks if len(t["frames"]) >= 5 and t["segments"]]
        for i, track in enumerate(tracks):
            track["id"] = i
    if not tracks:
        raise RuntimeError("no synthetic tracks survived generation; adjust the parameters")

    point_rows = []
    stat_rows = []
    segment_rows = []
    detection_rows = []
    det_id = 0
    for track in tracks:
        for frame, y, x in zip(track["frames"], track["ys"], track["xs"]):
            point_rows.append(
                {
                    "track_id": track["id"],
                    "frame": frame,
                    "y_px": y,
                    "x_px": x,
                    "det_id": det_id,
                    "gap": False,
                }
            )
            detection_rows.append(
                {
                    "frame": frame,
                    "det_id": det_id,
                    "y_px": y,
                    "x_px": x,
                    "intensity": float(700 + 300 * rng.random()),
                    "snr": float(4 + 5 * rng.random()),
                    "sigma_px": 1.9,
                    "angle_rad": track["angle"],
                    "elongation": 1.9,
                }
            )
            det_id += 1
        stat_rows.append(_track_stats(track))
        for seg in track["segments"]:
            segment_rows.append({"track_id": track["id"], **seg})

    # A handful of spurious detections per frame, so the Detections layer looks
    # like real data rather than a copy of the tracks.
    for frame in range(n_frames):
        for _ in range(int(rng.integers(0, 4))):
            detection_rows.append(
                {
                    "frame": frame,
                    "det_id": det_id,
                    "y_px": float(rng.uniform(2, size - 2)),
                    "x_px": float(rng.uniform(2, size - 2)),
                    "intensity": float(180 + 120 * rng.random()),
                    "snr": float(2.5 + rng.random()),
                    "sigma_px": 1.6,
                    "angle_rad": float("nan"),
                    "elongation": float("nan"),
                }
            )
            det_id += 1

    points = pd.DataFrame(point_rows)
    stats = pd.DataFrame(stat_rows)
    segments = pd.DataFrame(segment_rows)
    detections = (
        pd.DataFrame(detection_rows)
        .sort_values(["frame", "det_id"], kind="stable")
        .reset_index(drop=True)
    )

    # Introduce a few gap-closed points so the viewer's hollow markers appear.
    if len(points) > 40:
        gap_idx = points.sample(n=max(1, len(points) // 40), random_state=seed).index
        points.loc[gap_idx, "gap"] = True
        points.loc[gap_idx, "det_id"] = -1
        gap_counts = points.groupby("track_id", sort=False)["gap"].agg(["size", "sum"])
        stats["n_gaps"] = stats["track_id"].map(gap_counts["sum"]).astype(int)
        stats["n_points"] = (
            stats["track_id"].map(gap_counts["size"]).astype(int) - stats["n_gaps"]
        )

    calib = Calibration(
        pixel_size_um=PIXEL_SIZE_UM, frame_interval_s=FRAME_INTERVAL_S, source="user"
    )
    # Every rate, frequency and share of time comes from the function a real
    # run calls (`mtrack.cli.track`), over the tables above, so the demo page
    # shows only numbers the core computes for this bundle. The counts it
    # cannot see are added as the command line adds them.
    summary = compute_summary(
        points,
        stats,
        segments,
        calib,
        comet_mode=comet_mode,
        n_frames=n_frames,
        shape_yx=(size, size),
        min_track_length_frames=5,
        max_gap_frames=2,
    )
    summary.update(
        {
            "n_detections": int(len(detections)),
            "n_tracks": int(len(tracks)),
            "n_tracks_analysed": int((stats["n_points"] >= 5).sum()),
            "min_track_length_frames": 5,
            "median_speed_um_min": float(stats["mean_speed_um_min"].median()),
            "mean_track_duration_s": float(stats["duration_s"].mean()),
        }
    )

    lengths = stats["n_points"].to_numpy()
    hist_bins = [1, 2, 3, 5, 8, 13, 21, 34]
    counts = [int(((lengths >= a)).sum()) for a in hist_bins]
    step95 = float(
        np.percentile(
            np.hypot(
                np.diff(points["y_px"].to_numpy()), np.diff(points["x_px"].to_numpy())
            ),
            95,
        )
    )
    qc = {
        # Marker mode is tri-state in the result contract. This synthetic demo
        # knows its own modality, so false is an assertion for the default
        # labelled-tip movie rather than a fallback for missing provenance.
        "comet_mode": comet_mode,
        "linking_distance_px": 7.0,
        "linking_distance_um": 7.0 * PIXEL_SIZE_UM,
        "expected_step_px_at_20um_min": 20.0 / 60.0 * FRAME_INTERVAL_S / PIXEL_SIZE_UM,
        "track_length_histogram": {"bins": hist_bins, "counts": counts},
        "fraction_tracks_lt_5_frames": float((lengths < 5).mean()),
        "drift_estimable": True,
        "drift_px_per_frame": [0.01, -0.04],
        "drift_reject_reason": None,
        "mean_snr": float(detections["snr"].mean()),
        "observed_step_p95_px": step95,
        # 1.0 is noiseless; the demo's 0.28 px jitter against ~4.7 px steps puts
        # it just above 1.
        "path_length_inflation": _path_length_inflation(tracks),
        "confinement_ratio_median": float(stats["straightness"].median()),
        # The counts `mtrack.qc.verdict` reads from `qc`, as `qc.assess`
        # records them; without them the verdict says no track was analysed.
        "n_detections": int(summary["n_detections"]),
        "n_tracks": int(summary["n_tracks"]),
        "n_tracks_analysed": int(summary["n_tracks_analysed"]),
        "tracks_before_filter_known": True,
        "min_track_length_frames": int(summary["min_track_length_frames"]),
        "calibration_source": calib.source,
    }

    result = Result(
        source=SourceMeta(
            filename="eb3_tirf_demo.tif" if comet_mode else "mt_tips_synthetic.tif",
            path=None,
            sha256=None,
            n_frames=n_frames,
            height_px=size,
            width_px=size,
            dtype="uint16",
            channel=0,
        ),
        calib=calib,
        params={
            "preprocess": {"background": "rolling_ball", "radius_px": 12, "bleach_correct": True},
            "detect": {"method": "dog", "sigma_px": [1.2, 2.6], "threshold_snr": 3.0},
            "link": {"method": "lap_motion", "max_distance_px": 7.0, "max_gap_frames": 2},
            # `min_segment_frames` is real and load-bearing: curation reads it
            # back to re-fit segments. `comet_mode` is equally load-bearing:
            # false means shrink/rescue are observable, while a missing value
            # means the modality is unknown and those claims must be withheld.
            "dynamics": {
                "method": "changepoint",
                "min_segment_frames": 3,
                "comet_mode": comet_mode,
            },
            "synthetic": {"generator": "viewer/make_demo.py", "seed": seed},
        },
        detections=detections,
        points=points,
        track_stats=stats,
        segments=segments,
        summary=summary,
        qc=qc,
        generated_at=GENERATED_AT,
    )
    result.summary.setdefault("dynamics", {})["comet_mode"] = comet_mode
    result.summary["dynamics"]["n_segments"] = int(len(segments))
    if comet_mode:
        # Verbatim from mtrack.qc so the demo shows exactly what a real run says.
        result.add_flag(
            "info",
            "segments_from_comets",
            "Dynamics were measured from EB-comet tracks, which mark growing ends "
            "only. Shrinkage rate, rescue frequency and dynamicity are not "
            "measurable from these data and are reported as null. The reported "
            "catastrophe-frequency fields are apparent comet-disappearance rates. "
            "A disappearance can reflect catastrophe, pause, focal-plane loss, "
            "photobleaching, threshold loss or tracking failure, so these rates "
            "are not bounds on catastrophe frequency.",
        )
    if qc["fraction_tracks_lt_5_frames"] > 0.25:
        result.add_flag(
            "warn",
            "many_short_tracks",
            f"{qc['fraction_tracks_lt_5_frames']:.0%} of tracks are <5 frames; consider "
            "raising the detection threshold or lowering the linking distance.",
        )
    if summary["n_tracks_analysed"] < 20:
        result.add_flag(
            "warn",
            "few_tracks",
            f"Only {summary['n_tracks_analysed']} analysed tracks (past the length filter) — "
            "the rate estimates are underpowered.",
        )

    # The trust status and the verdict, from the same function a real run
    # uses (`mtrack.qc.verdict` writes `qc.trust` as it goes), so the demo
    # page shows the result block a user sees on their own movie.
    result.qc["verdict"] = qc_verdict(
        result.qc,
        result.summary,
        result.flags,
        calib=calib,
        n_frames=n_frames,
        params=result.params,
    )

    if with_movie:
        frames = _render_movie(tracks, n_frames, size, rng)
        result.movie = Movie(frames=frames, calib=calib, meta=result.source)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--frames", type=int, default=120)
    ap.add_argument("--size", type=int, default=384)
    ap.add_argument("--tracks", type=int, default=46)
    ap.add_argument("--seed", type=int, default=20260724)
    ap.add_argument("--out", default=str(REPO / "examples" / "viewer-demo.html"))
    ap.add_argument("--json-out", default=None, help="also write the raw bundle JSON here")
    ap.add_argument("--no-movie", action="store_true", help="tracks-only bundle")
    ap.add_argument(
        "--comet-mode",
        action="store_true",
        help="report only what EB-comet data supports, and raise segments_from_comets",
    )
    ap.add_argument("--max-side", type=int, default=1024)
    ap.add_argument("--quality", type=int, default=82)
    ap.add_argument("--budget-mb", type=float, default=24.0)
    args = ap.parse_args(argv)

    result = build_result(
        args.frames, args.size, args.tracks, args.seed, not args.no_movie, args.comet_mode
    )
    print(
        f"synthesised {len(result.track_stats)} tracks, {len(result.points)} points, "
        f"{len(result.segments)} segments, {len(result.detections)} detections"
    )

    bundle = viewer.build_bundle(
        result, max_side_px=args.max_side, quality=args.quality, byte_budget_mb=args.budget_mb
    )
    report = viewer.bundle_size_report(bundle)
    movie_block = bundle["movie"] or {}
    if movie_block:
        print(
            f"movie: {movie_block['n_frames']} frames, tile "
            f"{movie_block['tile_w_px']}×{movie_block['tile_h_px']} px, grid "
            f"{movie_block['cols']}×{movie_block['rows']}, "
            f"{len(movie_block['sheets'])} sheet(s), display_scale "
            f"{movie_block['display_scale']}"
        )
        print(f"  degradation: {bundle['result']['params']['viewer']['degradation'] or 'none'}")
    for key, value in report.items():
        print(f"  {key}: {value / 1e6:.2f} MB")

    path, size = viewer.write_html(
        result,
        args.out,
        title=result.source.filename,
        max_side_px=args.max_side,
        quality=args.quality,
        byte_budget_mb=args.budget_mb,
    )
    print(f"wrote {path} ({size / 1e6:.2f} MB)")

    if args.json_out:
        jpath, jsize = viewer.write_bundle(
            result,
            args.json_out,
            max_side_px=args.max_side,
            quality=args.quality,
            byte_budget_mb=args.budget_mb,
        )
        print(f"wrote {jpath} ({jsize / 1e6:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Z-stacks and channels: what a file holds, and every z plane in one run.

``mtrack planes STACK`` surveys every z plane on a few frames (moving comets
found, signal against noise), ranks the planes, tracks the best ones in full and
writes one gallery page with the tracked planes side by side, and ``planes.csv``
with one row per plane. In that table ``rank`` is the order to read (tracked
planes first, best first, the plane the answer names is 1); ``survey_rank`` is
the survey's own order. ``mtrack planes
--describe MOVIE`` reads one time point and says what the file holds: axes,
frames, planes, channels, calibration found or missing, and a rough time to
track it.

Tracking is two-dimensional, on one plane or on the planes merged into one
image. On one plane, a comet that moves out of the plane ends its track, and
that ending counts as a comet disappearance. On the merged image (the
brightest pixel over z), a speed is the in-plane part of the comet's motion,
and comets at different depths can cross and be joined. No mtrack tool
follows a comet from plane to plane.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io as _io
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Any, Mapping, Optional, Sequence

import numpy as np

from .io import series_selection_line

__all__ = [
    "SCHEMA_PLANES",
    "best_plane_sentence",
    "describe",
    "describe_lines",
    "estimate_seconds",
    "main",
    "rank_planes",
    "run",
    "stack_lines",
    "survey",
    "tracked_order",
]

SCHEMA_PLANES = "mtrack.planes.v1"
#: Frames of each plane the survey counts, spread over the movie; it also
#: reads each one's next frame to see which spots move.
SURVEY_FRAMES = 6
#: Planes tracked in full when the caller names none.
DEFAULT_BEST = 3

#: Room the gallery's 3D view may take on top of the tiles' ceiling
#: (gallery.DEFAULT_MAX_BYTES_MB, 12 MB). volume.py caps the view's sheets at
#: VOLUME_MAX_BYTES (4 MB); its script and settings add about 30 kB. A whole
#: page then stays under 16.5 MB, below the connector's 24 MiB reply cap.
GALLERY_3D_ROOM_MB = 4.5

#: The reply's line for a page that carries its 3D view: the "3D" button beside
#: "Planes" shows every plane of the stack as one volume that turns when dragged.
#: Nine words, so a 60-word connector reply keeps a table row beside it.
VIEW_3D_LINE = "The page's 3D button shows the stack in 3D."

#: A survey spot is still, not a comet, when another spot lies within
#: STILL_PX of it in its adjacent frame and in at least STILL_SHARE of the
#: far survey frames.
STILL_PX = 1.5
STILL_SHARE = 0.8
#: Planes within this share of the highest survey count form a plateau; the
#: planes tracked are then spread over it rather than taken side by side.
PLATEAU_SHARE = 0.9
#: Rough tracking cost on this project's laptop under load: a fixed start plus
#: seconds per million pixel-frames (52 one-plane runs of the demo stack took
#: 1.0-6.6 s; 10 to 16 million pixel-frame movies took 12-29 s).
_START_S = 3.0
_S_PER_MPX_FRAME = 1.3
#: Reading and merging planes: the demo stack's merged run (137 million pixels
#: read) took 8.0 s against 4.9 s for one plane.
_S_PER_MPX_READ = 0.025
#: The survey: a fixed cost per plane plus seconds per million pixel-frames
#: read and detected (1.2-2.9 s a plane for the demo stack's 6 x 67,431 px).
_SURVEY_START_S = 0.5
_SURVEY_S_PER_MPX_FRAME = 2.5
#: Worker processes at most. Planes are independent, so the survey and the
#: tracking run several side by side; every result equals the one-worker run.
MAX_WORKERS = 4
#: Growth-rate statuses, best first, for naming the best tracked plane.
_STATUS_RANK = {"usable": 0, "usable_with_caveats": 1, "withheld": 2, "not_measured": 3}
_STATUS_WORDS = {
    "usable": "usable",
    "usable_with_caveats": "usable with caveats",
    "withheld": "withheld",
    "not_measured": "not measured",
}


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        return None
    return int(value)


def default_workers() -> int:
    """Half the cores this process may use, at most MAX_WORKERS; one on three cores or fewer."""
    try:
        cores = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except AttributeError:  # macOS has no affinity call
        cores = os.cpu_count() or 1
    return max(1, min(MAX_WORKERS, cores // 2))


@contextlib.contextmanager
def _pool(workers: int) -> Any:
    """A pool of ``workers`` processes, or None for one worker (work runs here).

    Workers start fresh (spawn), as a forked process may inherit a lock some
    library thread held. A failure cancels the planes not yet started.
    """
    if workers <= 1:
        yield None
        return
    import multiprocessing  # noqa: PLC0415
    from concurrent.futures import ProcessPoolExecutor  # noqa: PLC0415

    pool = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
    try:
        yield pool
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown(wait=True)


def _in_order(pool: Any, task: Any, jobs: Sequence[tuple], progress: Any = None) -> list[Any]:
    """``task(*job)`` for each job, results in job order; ``progress(done, total)`` as each ends."""
    if pool is None:
        results = []
        for count, job in enumerate(jobs):
            results.append(task(*job))
            if progress is not None:
                progress(count + 1, len(jobs))
        return results
    from concurrent.futures import as_completed  # noqa: PLC0415

    futures = [pool.submit(task, *job) for job in jobs]
    for count, future in enumerate(as_completed(futures)):
        future.result()  # the first failure stops the run
        if progress is not None:
            progress(count + 1, len(jobs))
    return [future.result() for future in futures]


def stack_lines(load: Any) -> list[str]:
    """The reply's lines on what was done with the z planes and channels.

    Read from ``params.load``: ``source_n_z_planes``, ``source_z_index``,
    ``z_reduction``, ``source_n_channels`` and ``channel``. Empty for a movie
    with neither axis, so its reply is unchanged.
    """
    if not isinstance(load, Mapping):
        return []
    lines: list[str] = []
    n_z = _count(load.get("source_n_z_planes"))
    if n_z is not None and n_z > 1:
        index = _count(load.get("source_z_index"))
        reduction = load.get("z_reduction")
        if index is not None:
            lines.append(
                f"Z: plane {index} of {n_z} (planes count from 0); a comet "
                "leaving this plane ends its track there."
            )
        elif reduction in ("max", "mean"):
            how = "(brightest pixel)" if reduction == "max" else "(mean of the planes)"
            lines.append(
                f"Z: {n_z} planes merged {how}, so speeds omit motion along z; "
                f"for one plane, pass z=0 to {n_z - 1}."
            )
    n_c = _count(load.get("source_n_channels"))
    if n_c is not None and n_c > 1:
        channel = _count(load.get("channel")) or 0
        lines.append(f"Channel {channel}, the {_ordinal(channel + 1)} of {n_c} "
                     "(channels count from 0).")
    return lines


def _ordinal(n: int) -> str:
    words = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth")
    return words[n - 1] if 1 <= n <= len(words) else f"{n}th"


def estimate_seconds(n_frames: int, height: int, width: int, n_runs: int = 1) -> int:
    """A rough time to track ``n_runs`` movies of this size, in seconds."""
    mpx_frames = float(n_frames) * float(height) * float(width) / 1e6
    return int(math.ceil(n_runs * (_START_S + _S_PER_MPX_FRAME * mpx_frames)))


def _about(seconds: float) -> str:
    if seconds < 90:
        return f"about {max(5, int(round(seconds / 5.0)) * 5)} s"
    return f"about {int(round(seconds / 60.0))} min"


def describe(
    path: str | os.PathLike[str],
    *,
    axes: Optional[str] = None,
    channel: int = 0,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    series: Optional[int | str] = None,
) -> dict[str, Any]:
    """What a movie file holds, from one time point: no tracking, no hash.

    Returns axes, frame, plane and channel counts, image size, calibration
    with where each value came from (``metadata``, ``user`` or missing), and
    a rough tracking time for the default run. A file mtrack would refuse
    returns ``{"readable": False, "refusal": <the loader's sentence>}``.
    """
    from .io import load_movie  # noqa: PLC0415

    name = Path(path).name
    kw = dict(channel=channel, frame_range=(0, 1), compute_hash=False,
              pixel_size_um=pixel_size_um, frame_interval_s=frame_interval_s,
              series=series)
    from .io import MovieAnswer  # noqa: PLC0415

    inferred = None
    try:
        try:
            movie = load_movie(path, axes=axes, **kw)
        except MovieAnswer:
            raise
        except ValueError as refusal:
            # A plain stack of images: judged from the data, as mtrack track does.
            from .cli import _plain_stack_axis  # noqa: PLC0415

            inferred = _plain_stack_axis(path, argparse.Namespace(axes=axes, series=series), refusal)
            movie = load_movie(path, axes=inferred["applied_axes"], **kw)
    except (ValueError, NotImplementedError, OSError) as exc:
        report = {"schema": SCHEMA_PLANES + ".describe", "file": name, "readable": False,
                  "refusal": str(exc).strip()}
        if isinstance(exc, MovieAnswer):
            report["answer"] = exc.record()
        report["lines"] = describe_lines(report)
        return report
    meta, calib = movie.meta, movie.calib
    n_frames = int(getattr(meta, "_source_n_frames", movie.n_frames))
    n_z = _count(getattr(meta, "_source_n_z_planes", None))
    n_c = _count(getattr(meta, "_source_n_channels", None))
    height, width = int(movie.frames.shape[1]), int(movie.frames.shape[2])
    px_source = calib.pixel_size_source or calib.source
    dt_source = calib.frame_interval_source or calib.source
    known = ("metadata", "user")
    one = estimate_seconds(n_frames, height, width)
    if n_z and n_z > 1:
        # The merged image reads every plane of every frame first.
        one += int(math.ceil(_S_PER_MPX_READ * n_frames * n_z * height * width / 1e6))
    report: dict[str, Any] = {
        "schema": SCHEMA_PLANES + ".describe",
        "file": name,
        "readable": True,
        "axes": meta.effective_axes,
        "n_frames": n_frames,
        "n_z_planes": n_z,
        "n_channels": n_c,
        "height_px": height,
        "width_px": width,
        "dtype": meta.dtype,
        "pixel_size_um": float(calib.pixel_size_um) if px_source in known else None,
        "pixel_size_source": px_source if px_source in known else "missing",
        "frame_interval_s": float(calib.frame_interval_s) if dt_source in known else None,
        "frame_interval_source": dt_source if dt_source in known else "missing",
        "estimate_s": one,
        "estimate_planes_s": (
            int(math.ceil(n_z * (_SURVEY_START_S + _SURVEY_S_PER_MPX_FRAME * min(n_frames, 2 * SURVEY_FRAMES)
                                 * height * width / 1e6)))
            + estimate_seconds(n_frames, height, width, min(DEFAULT_BEST, n_z))
        ) if n_z and n_z > 1 else None,
        "axes_judged_from_image": inferred is not None,
    }
    series_record = getattr(meta, "_series", None)
    if series_selection_line(series_record):
        report["series"] = series_record
    report["lines"] = describe_lines(report)
    return report


def describe_lines(report: Mapping[str, Any]) -> list[str]:
    """The reply lines for :func:`describe`: what is in the file, then the time."""
    if not report.get("readable"):
        refusal = str(report.get("refusal"))
        name = str(report.get("file"))
        return [refusal if refusal.startswith(name) else f"{name}: {refusal}"]
    parts = [f"{report['n_frames']} frame{'s' if report['n_frames'] != 1 else ''}"]
    n_z, n_c = report.get("n_z_planes"), report.get("n_channels")
    if n_z:
        parts.append(f"{n_z} z planes")
    if n_c:
        parts.append(f"{n_c} channels")
    parts.append(f"{report['width_px']} x {report['height_px']} px")
    judged = ", judged from the image" if report.get("axes_judged_from_image") else ""
    first = f"{report['file']}: " + ", ".join(parts) + f" (axes {report['axes']}{judged})."
    px = report.get("pixel_size_um")
    dt = report.get("frame_interval_s")
    calibration = "; ".join([
        f"{px:.4g} µm per pixel" if px is not None else "pixel size missing",
        f"{dt:.4g} s per frame" if dt is not None else "frame interval missing",
    ])
    source = {report.get("pixel_size_source"), report.get("frame_interval_source")} - {"missing"}
    origin = " (from the file)" if source == {"metadata"} else " (as given)" if source == {"user"} else ""
    lines = [first, f"Calibration: {calibration}{origin}."]
    if selected := series_selection_line(report.get("series")):
        lines.insert(1, selected)
    z = f"Z: {n_z} planes, merged unless given one (z=0 to {n_z - 1})" if n_z else ""
    if n_c:
        lines.append(f"Channel: 0 unless given 0 to {n_c - 1} (channels count from 0).")
    if report["n_frames"] < 2:
        lines += [z + "."] if z else []
        lines.append("Tracking needs at least 2 frames.")
        return lines
    # A z-stack gives its planes and both times in one line.
    timing = f"{z}; tracking takes " if z else "Tracking takes "
    timing += _about(report["estimate_s"])
    if report.get("estimate_planes_s"):
        survey = ", a survey of all planes " if z else "; comparing planes, "
        timing += survey + _about(report["estimate_planes_s"])
    lines.append(timing + ".")
    return lines


# ─────────────────────────────────────────────────────────────────────────────
# survey
# ─────────────────────────────────────────────────────────────────────────────


def _survey_frames(n_frames: int, k: int = SURVEY_FRAMES) -> list[int]:
    if n_frames <= k:
        return list(range(n_frames))
    return sorted({int(round(v)) for v in np.linspace(0, n_frames - 1, k)})


def _read_frames(frames: Sequence[int], n_frames: int) -> list[int]:
    """The survey frames and each one's next frame (the one before, at the end).

    A frame far away cannot show whether a spot moved: a new comet may pass
    where an old one was. The adjacent frame shows it.
    """
    nexts = {f + 1 if f + 1 < n_frames else f - 1 for f in frames}
    return sorted({int(f) for f in frames} | {int(f) for f in nexts if f >= 0})


def _processed(movie: Any) -> Any:
    """The plane's sample frames after mtrack track's own preprocessing."""
    import inspect  # noqa: PLC0415

    from .cli import track  # noqa: PLC0415
    from .preprocess import preprocess  # noqa: PLC0415

    defaults = inspect.signature(track).parameters
    processed, _ = preprocess(
        movie, background=defaults["background"].default,
        background_radius_px=defaults["background_radius_px"].default,
        bleach=defaults["bleach"].default, correct_drift=False,
        denoise_method=defaults["denoise"].default,
        denoise_sigma=defaults["denoise_sigma"].default,
    )
    return processed


def _still(spots: Any, frames_read: Optional[Sequence[int]] = None,
           counted: Optional[Sequence[int]] = None) -> np.ndarray:
    """Spots that stay within STILL_PX across their adjacent frame and in most far frames.

    ``frame`` in ``spots`` counts the frames read; ``frames_read`` gives each
    one's frame in the movie (default: the same numbers). Far frames are the
    ``counted`` ones (default: all frames read). A growing comet
    moves between adjacent frames, or has moved on by a far frame; a fixed
    punctum does neither. A far frame alone cannot tell: a new comet may sit
    where an old one was.
    """
    from scipy.spatial import cKDTree  # noqa: PLC0415

    still = np.zeros(len(spots), dtype=bool)
    if not len(spots):
        return still
    frames = spots["frame"].to_numpy()
    yx = spots[["y_px", "x_px"]].to_numpy(dtype=float)
    keys = np.unique(frames)
    if keys.size < 2:
        return still
    movie = dict(enumerate(frames_read)) if frames_read is not None else {}
    when = {int(k): int(movie.get(int(k), int(k))) for k in keys}
    counted = set(when.values()) if counted is None else {int(f) for f in counted}
    trees = {int(k): cKDTree(yx[frames == k]) for k in keys}
    for key in keys:
        mine = np.nonzero(frames == key)[0]
        near = [k for k in trees if abs(when[k] - when[int(key)]) == 1]
        far = [k for k in trees if abs(when[k] - when[int(key)]) > 1 and when[k] in counted]
        stays = np.ones(mine.size, dtype=bool)
        if near:
            stays &= np.any([np.isfinite(trees[k].query(yx[mine], distance_upper_bound=STILL_PX)[0])
                             for k in near], axis=0)
        if far:
            hits = np.sum([np.isfinite(trees[k].query(yx[mine], distance_upper_bound=STILL_PX)[0])
                           for k in far], axis=0)
            stays &= hits >= max(1, math.ceil(STILL_SHARE * len(far)))
        still[mine] = stays
    return still


def _detect_count(processed: Any, plane: int, settings: Mapping[str, float],
                  frames_read: Optional[Sequence[int]] = None,
                  counted: Optional[Sequence[int]] = None) -> dict[str, Any]:
    """Moving and still spots per counted frame, and the moving ones' signal-to-noise."""
    from .detect import detect_spots  # noqa: PLC0415

    spots = detect_spots(processed, method="dog", **settings)
    still = _still(spots, frames_read, counted)
    if counted is not None and frames_read is not None and len(spots):
        keep = np.isin(np.asarray(frames_read)[spots["frame"].to_numpy(dtype=int)],
                       np.asarray(counted))
        spots, still = spots[keep], still[keep]
    snr = (spots["snr"].to_numpy(dtype=float)[~still] if "snr" in spots and len(spots)
           else np.array([]))
    snr = snr[np.isfinite(snr)]
    n = max(1, len(counted) if counted is not None else int(processed.n_frames))
    return {
        "plane": int(plane),
        "comets_per_frame": round(float((~still).sum()) / n, 1),
        "still_per_frame": round(float(still.sum()) / n, 1),
        "signal": round(float(np.median(snr)), 1) if snr.size else None,
    }


def _survey_plane(path: str, axes: Optional[str], channel: int, plane: int,
                  read: Sequence[int], series: Optional[int | str] = None,
                  ) -> tuple[Any, dict[str, Any]]:
    """One plane's survey frames, preprocessed, and the detector's suggestion for them."""
    from .detect import suggest_params  # noqa: PLC0415
    from .io import load_movie  # noqa: PLC0415

    movie = load_movie(path, axes=axes, channel=channel, z=plane, compute_hash=False,
                       frame_range=(read[0], read[-1] + 1), series=series)
    movie.frames = np.ascontiguousarray(movie.frames[[f - read[0] for f in read]])
    processed = _processed(movie)
    return processed, suggest_params(processed, method="dog")


def survey(
    path: str | os.PathLike[str],
    *,
    planes: Optional[Sequence[int]] = None,
    axes: Optional[str] = None,
    channel: int = 0,
    n_frames: int = SURVEY_FRAMES,
    progress: Any = None,
    workers: int = 1,
    series: Optional[int | str] = None,
) -> list[dict[str, Any]]:
    """Survey z planes on ``n_frames`` frames spread over the movie.

    Each plane is read on its own (``z=index``) and preprocessed the way
    ``mtrack track`` does it, and the detector suggests a threshold and spot
    size for it. Every plane is then detected at one setting, the median of
    the suggestions, so the counts compare: a plane whose own threshold came
    out low would otherwise count more faint spots. ``comets_per_frame``
    counts spots that move between survey frames, ``still_per_frame`` those
    that stay put (fixed puncta, not growing ends); ``signal`` is the moving
    spots' median signal-to-noise ratio. ``workers`` processes share the
    planes; the rows are the same for any number.
    """
    head = describe(path, axes=axes, channel=channel, series=series)
    with _pool(workers) as pool:
        return _survey(path, head, pool, planes=planes, axes=axes, channel=channel,
                       n_frames=n_frames, progress=progress, series=series)


def _refusal(head: Mapping[str, Any]) -> ValueError:
    """The exception for a file :func:`describe` found unreadable; an answer stays one."""
    from .io import MovieAnswer  # noqa: PLC0415

    answer = head.get("answer")
    if isinstance(answer, Mapping):
        return MovieAnswer(head["refusal"], str(answer.get("kind") or "unreadable"),
                           answer.get("images"), answer.get("n_images"))
    return ValueError(head["refusal"])


def _survey(path: str | os.PathLike[str], head: Mapping[str, Any], pool: Any, *,
            planes: Optional[Sequence[int]], axes: Optional[str], channel: int,
            n_frames: int, progress: Any,
            series: Optional[int | str] = None) -> list[dict[str, Any]]:
    """:func:`survey` on a file already described, in ``pool`` (None: here)."""
    if not head.get("readable"):
        raise _refusal(head)
    n_z = head.get("n_z_planes")
    if not n_z:
        raise ValueError(
            f"{head['file']} has no z planes (axes {head['axes']}); track it as one movie."
        )
    chosen = list(range(n_z)) if planes is None else [int(p) for p in planes]
    frames = _survey_frames(int(head["n_frames"]), n_frames)
    read = _read_frames(frames, int(head["n_frames"]))
    done = _in_order(pool, _survey_plane,
                     [(str(path), axes, channel, plane, read, series) for plane in chosen],
                     progress)
    processed = [movie for movie, _ in done]
    suggestions = [suggestion for _, suggestion in done]
    settings = {key: float(np.median([float(s[key]) for s in suggestions]))
                for key in ("sigma_px", "threshold_snr", "min_separation_px", "edge_margin_px")}
    counts = _in_order(pool, _detect_count,
                       [(movie, plane, settings, read, frames)
                        for plane, movie in zip(chosen, processed)])
    rows = []
    for row, suggestion in zip(counts, suggestions):
        row["own_threshold_snr"] = float(suggestion["threshold_snr"])
        row["survey_threshold_snr"] = settings["threshold_snr"]
        rows.append(row)
    return rows


def rank_planes(rows: Sequence[Mapping[str, Any]]) -> list[int]:
    """Plane indices, best first: most comets per frame, then stronger signal."""
    return [
        int(row["plane"])
        for row in sorted(
            rows,
            key=lambda r: (-(r.get("comets_per_frame") or 0.0), -(r.get("signal") or 0.0), r["plane"]),
        )
    ]


# ─────────────────────────────────────────────────────────────────────────────
# tracking the chosen planes
# ─────────────────────────────────────────────────────────────────────────────


def _still_detections(tracks: Sequence[Mapping[str, Any]]) -> int:
    """Detections on tracks of three or more points whose ends lie within STILL_PX.

    Such a track is a fixed punctum, not a growing comet.
    """
    total = 0
    for track in tracks:
        points = [p for p in track.get("points") or [] if not p.get("gap")]
        if len(points) < 3:
            continue
        dy = float(points[-1]["y_px"]) - float(points[0]["y_px"])
        dx = float(points[-1]["x_px"]) - float(points[0]["x_px"])
        if math.hypot(dy, dx) <= STILL_PX:
            total += len(points)
    return total


def _track_one(
    path: str, out: Path, z: Any, *, axes: Optional[str], channel: int,
    pixel_size_um: Optional[float], frame_interval_s: Optional[float],
    series: Optional[int | str] = None,
) -> dict[str, Any]:
    """Run ``mtrack track`` on one plane (or the merged image) into ``out``."""
    from .cli import _main as cli_main  # noqa: PLC0415

    out.mkdir(parents=True, exist_ok=True)
    argv = [
        "track", "--output", str(out / "result.json"),
        "--viewer-bundle", str(out / "viewer.json"),
        "--biology-json", str(out / "biology.json"),
        "--z", str(z), "--channel", str(int(channel)),
    ]
    if axes:
        argv += ["--axes", axes]
    if series is not None:
        # One token, so a name that begins with "-" is not read as a flag.
        from .io import series_text  # noqa: PLC0415

        argv.append(f"--series={series_text(series)}")
    if pixel_size_um is not None:
        argv += ["--pixel-size-um", repr(float(pixel_size_um))]
    if frame_interval_s is not None:
        argv += ["--frame-interval-s", repr(float(frame_interval_s))]
    argv += ["--", str(path)]
    stdout = _io.StringIO()
    started = time.perf_counter()
    with contextlib.redirect_stdout(stdout):
        code = cli_main(argv)
    if code != 0:
        raise ValueError(f"tracking z={z} stopped with exit code {code}")
    doc = json.loads((out / "result.json").read_text(encoding="utf-8"))
    trust = ((doc.get("qc") or {}).get("trust") or {}).get("growth_rate") or {}
    record = (doc.get("summary") or {}).get("growth_rate_um_min") or {}
    status = str(trust.get("status") or "not_measured")
    median = record.get("median") if status in ("usable", "usable_with_caveats") else None
    reply = [line for line in stdout.getvalue().splitlines() if line.strip()]
    n_det = _count((doc.get("summary") or {}).get("n_detections"))
    if n_det is not None:
        n_det = max(0, n_det - _still_detections(doc.get("tracks") or []))
    n_frames = _count((doc.get("source") or {}).get("n_frames"))
    return {
        "status": status,
        "comets_per_frame": (round(n_det / n_frames, 1) if n_det is not None and n_frames
                             else None),
        "growth_rate_um_min": round(float(median), 1) if isinstance(median, (int, float)) else None,
        "n_segments": _count(record.get("n")),
        "n_tracks": len(doc.get("tracks") or []),
        "reply_first_line": reply[0] if reply else "",
        "result": str(out / "result.json"),
        "viewer_bundle": str(out / "viewer.json"),
        "seconds": round(time.perf_counter() - started, 2),
    }


def _track_job(path: str, out: Path, z: Any, axes: Optional[str], channel: int,
               pixel_size_um: Optional[float], frame_interval_s: Optional[float],
               series: Optional[int | str] = None) -> dict[str, Any]:
    """:func:`_track_one` with every argument in order, for a worker process."""
    return _track_one(path, out, z, axes=axes, channel=channel,
                      pixel_size_um=pixel_size_um, frame_interval_s=frame_interval_s,
                      series=series)


def plateau(survey_rows: Sequence[Mapping[str, Any]]) -> list[int]:
    """Planes whose survey count comes within 10% of the highest, in z order."""
    counts = [r["comets_per_frame"] for r in survey_rows
              if isinstance(r.get("comets_per_frame"), (int, float))]
    if not counts or max(counts) <= 0:
        return []
    top = max(counts)
    return sorted(int(r["plane"]) for r in survey_rows
                  if isinstance(r.get("comets_per_frame"), (int, float))
                  and r["comets_per_frame"] >= PLATEAU_SHARE * top)


def _plane_words(planes: Sequence[int]) -> str:
    """"planes 17-40" for a run of neighbours, else "12 planes"."""
    if list(planes) == list(range(planes[0], planes[-1] + 1)):
        return f"planes {planes[0]}-{planes[-1]}"
    return f"{len(planes)} planes"


def _best_key(row: Mapping[str, Any]) -> tuple:
    """Rate status first, then measured segments, then the run's comet count."""
    rated = str(row.get("status")) in ("usable", "usable_with_caveats")
    return (_STATUS_RANK.get(str(row.get("status")), 9) if rated else 9,
            -(row.get("n_segments") or 0) if rated else 0,
            -(row.get("comets_per_frame") or 0.0), row["plane"])


def tracked_order(rows: Sequence[Mapping[str, Any]]) -> list[int]:
    """Tracked planes, best first, by the rule of the "Best" line.

    The one ranking of tracked planes: the reply's table rows and the
    gallery's tiles both follow it, so the third row is the third tile.
    """
    tracked = [r for r in rows if r.get("tracked") and isinstance(r.get("plane"), int)]
    return [int(r["plane"]) for r in sorted(tracked, key=lambda r: (not r.get("best"), _best_key(r)))]


def best_plane_sentence(rows: Sequence[Mapping[str, Any]], n_z: int,
                        survey_rows: Sequence[Mapping[str, Any]] = ()) -> tuple[Optional[int], str]:
    """The best tracked plane and why, in one sentence.

    A plane whose growth rate is usable beats one with caveats; then more
    measured segments. When no plane gives a rate, the plane with the most
    comets per frame in its tracked run leads, under "Most comets". Every
    count is the tracked run's own, the one the table prints. When the
    survey found more near-equal planes than were tracked, the sentence
    names the best of the tracked planes only and how to rank them all.
    """
    tracked = [r for r in rows if r.get("tracked") and isinstance(r.get("plane"), int)]
    if not tracked:
        return None, "No plane was tracked."
    best = min(tracked, key=_best_key)
    comets = best.get("comets_per_frame")
    # Printed as the table prints it, so the two read the same number.
    found = f"{comets:g} comets per frame" if isinstance(comets, (int, float)) else "most comets"
    status = str(best.get("status"))
    rated = status in ("usable", "usable_with_caveats")
    flat = plateau(survey_rows)
    if len(flat) > len(tracked) > 1:
        named = (f"is best: growth rate {best['growth_rate_um_min']:g} µm/min, "
                 f"{_STATUS_WORDS[status]} ({best.get('n_segments')} segments)") if rated else (
            "had most comets" + (f": {comets:g} per frame" if isinstance(comets, (int, float)) else ""))
        # The count tracked leads the first sentence: in the app "Of the 3 tracked" in a
        # second sentence was dropped, and plane 29 became "the best of the 51".
        return int(best["plane"]), (
            f"Of {len(tracked)} tracked planes, plane {best['plane']} {named}. "
            f"{_plane_words(flat).capitalize()} had near-equal counts when surveyed. "
            f'For the single best plane, track all {n_z} (planes="all").')
    # Only the tracked planes were ranked, so the line names how many, not the stack's size.
    if rated:
        why = (f"growth rate {best['growth_rate_um_min']:g} µm/min, "
               f"{_STATUS_WORDS[status]} ({best.get('n_segments')} segments; {found})")
        return int(best["plane"]), f"Best of {len(tracked)} tracked: plane {best['plane']}, {why}."
    reason = _withheld_reason(str(best.get("reply_first_line") or ""))
    return int(best["plane"]), (
        f"Most comets of {len(tracked)} tracked: plane {best['plane']} ({found}). None gave a growth rate"
        + (f": {reason}." if reason else ".")
    )


def _withheld_reason(line: str) -> str:
    """The first reason in "Growth rate withheld (…): reason; advice", or ''.

    The tracking reply may also write it as "Growth rate withheld (…). Reason;
    advice": the reason then loses its capital to follow the colon here.
    """
    if not line.startswith("Growth rate withheld"):
        return ""
    at = min((i for i in (line.find("): "), line.find("). ")) if i >= 0), default=-1)
    if at < 0:
        return ""
    reason = line[at + 3:].split(";")[0].strip().rstrip(".")
    return reason[:1].lower() + reason[1:] if reason[1:2].islower() else reason


# ─────────────────────────────────────────────────────────────────────────────
# the run
# ─────────────────────────────────────────────────────────────────────────────


def _write_json(path: Path, doc: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + ".part")
    temporary.write_text(json.dumps(doc, indent=1, allow_nan=False), encoding="utf-8")
    os.replace(temporary, path)


_TRACKED_KEYS = ("status", "growth_rate_um_min", "n_segments", "n_tracks", "comets_per_frame",
                 "result", "viewer_bundle", "viewer_html")


def _table_rows(survey_rows: Sequence[Mapping[str, Any]], tracked: Mapping[Any, Mapping[str, Any]],
                order: Sequence[int], best: Optional[int] = None) -> list[dict[str, Any]]:
    """One row per plane. A tracked plane's comets per frame is its tracked run's.

    ``rank`` is the one order to read: tracked planes first, in the order of
    :func:`tracked_order` (the plane the answer names is 1), then the planes
    that were only surveyed, in survey order. ``survey_rank`` is the survey's
    own order, ``order``, for every surveyed plane.
    """
    survey_rank = {plane: i + 1 for i, plane in enumerate(order)}
    rows = []
    for row in survey_rows:
        entry = {"plane": row["plane"], "rank": None, "survey_rank": survey_rank.get(row["plane"]),
                 "survey_comets_per_frame": row["comets_per_frame"],
                 "survey_still_per_frame": row.get("still_per_frame"),
                 "comets_per_frame": row["comets_per_frame"], "signal": row["signal"],
                 "tracked": row["plane"] in tracked, "best": row["plane"] == best}
        entry.update({k: v for k, v in (tracked.get(row["plane"]) or {}).items()
                      if k in _TRACKED_KEYS})
        rows.append(entry)
    # Tracked planes lead; the rest follow in survey order.
    known = {r["plane"] for r in rows}
    sequence = dict.fromkeys([*tracked_order(rows), *(p for p in order if p in known),
                              *(r["plane"] for r in rows)])
    rank = {plane: i + 1 for i, plane in enumerate(sequence)}
    for entry in rows:
        entry["rank"] = rank.get(entry["plane"])
    if "max" in tracked:
        entry = {"plane": "merged", "rank": None, "survey_rank": None,
                 "survey_comets_per_frame": None,
                 "survey_still_per_frame": None, "comets_per_frame": None, "signal": None,
                 "tracked": True, "best": False}
        entry.update({k: v for k, v in tracked["max"].items() if k in _TRACKED_KEYS})
        rows.append(entry)
    return rows


def _write_csv(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    from .io import COLUMN_GUIDE  # noqa: PLC0415

    columns = [column for column, _unit, _meaning in COLUMN_GUIDE["planes"]]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in columns})


def _write_columns_guide(table: Path, file_name: str) -> str:
    """``planes_columns.txt`` beside the table: what each column means, rank and survey_rank first."""
    from .io import _atomic_write_bytes, columns_guide_path, columns_guide_text  # noqa: PLC0415

    guide = columns_guide_path(table)
    _atomic_write_bytes(guide, columns_guide_text(
        {table.name: "planes"}, title=f"Columns of the plane table of {file_name}",
        calibration=False).encode("utf-8"))
    return str(guide)


def table_text(rows: Sequence[Mapping[str, Any]], limit: Optional[int] = None) -> list[str]:
    """The reply's table: tracked planes, the best first, then the merged image.

    Planes follow the rule of the "Best" line, so the plane it names heads
    the table and the counts it quotes are the ones printed here.
    """
    order = {plane: i for i, plane in enumerate(tracked_order(rows))}
    shown = [r for r in rows if r.get("tracked")]
    shown.sort(key=lambda r: (not isinstance(r.get("plane"), int), order.get(r.get("plane"), 0)))
    if limit is not None:
        shown = shown[:limit]
    head = ["plane", "comets/frame", "signal", "growth rate", "tracks"]
    body = []
    for r in shown:
        status = _STATUS_WORDS.get(str(r.get("status")), str(r.get("status")))
        rate = (f"{r['growth_rate_um_min']:g} µm/min, {status}"
                if r.get("growth_rate_um_min") is not None else status)
        body.append([
            str(r["plane"]),
            "" if r.get("comets_per_frame") is None else f"{r['comets_per_frame']:g}",
            "" if r.get("signal") is None else f"{r['signal']:g}",
            rate,
            "" if r.get("n_tracks") is None else str(r["n_tracks"]),
        ])
    widths = [max(len(row[i]) for row in [head, *body]) for i in range(len(head))]
    return ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip()
            for row in [head, *body]]


def _choose(planes: Any, order: Sequence[int], n_best: int, n_z: int,
            survey_rows: Sequence[Mapping[str, Any]] = ()) -> list[int]:
    """The planes to track. On a plateau of near-equal counts, spread over it."""
    if planes is None or planes == "best":
        n = max(1, int(n_best))
        flat = plateau(survey_rows)
        if len(flat) > n > 1:
            picks = [flat[int(round(i))] for i in np.linspace(0, len(flat) - 1, n)]
            return list(dict.fromkeys(picks))
        return list(order[:n])
    if planes == "all":
        return list(range(n_z))
    chosen = [int(p) for p in planes]
    bad = [p for p in chosen if not 0 <= p < n_z]
    if bad:
        from .io import _out_of_range  # noqa: PLC0415

        raise ValueError(_out_of_range("z", bad[0], n_z))
    return list(dict.fromkeys(chosen))


def run(
    path: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
    *,
    planes: Any = None,
    n_best: int = DEFAULT_BEST,
    merged: bool = False,
    axes: Optional[str] = None,
    channel: int = 0,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    survey_frames: int = SURVEY_FRAMES,
    gallery: bool = True,
    workers: int = 1,
    series: Optional[int | str] = None,
) -> dict[str, Any]:
    """Survey every plane, rank them, track the chosen planes, build the gallery.

    ``planes`` is ``None`` or ``"best"`` (the ``n_best`` top-ranked planes),
    ``"all"``, or a list of plane indices. ``merged`` also tracks the merged
    image (brightest pixel over z). ``out_dir/planes.json`` records progress
    after each plane and the final report; ``planes.csv`` holds the table and
    ``planes_columns.txt`` says what each column means. In the report,
    ``ranked`` lists the planes in the table's ``rank`` order: tracked planes
    first, best first (the first is ``best_plane``), then planes only
    surveyed, in survey order. Each row's ``survey_rank`` is the survey's own
    order, which chose the planes to track. ``workers`` processes survey and
    track planes side by side (``mtrack planes`` uses :func:`default_workers`);
    the report is the same for any number. A script that passes more than one
    needs the ``if __name__ == "__main__":`` guard, as workers start fresh.
    """
    path = str(Path(path).expanduser().resolve())
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    manifest = out / "planes.json"
    started = time.perf_counter()
    head = describe(path, axes=axes, channel=channel,
                    pixel_size_um=pixel_size_um, frame_interval_s=frame_interval_s,
                    series=series)
    if not head.get("readable"):
        raise _refusal(head)
    n_z = head.get("n_z_planes")
    if not n_z:
        raise ValueError(f"{head['file']} has no z planes (axes {head['axes']}); track it as one movie.")
    state: dict[str, Any] = {"schema": SCHEMA_PLANES, "file": head["file"], "movie": path,
                             "n_z_planes": n_z, "stage": "survey", "surveyed": 0,
                             "tracked": 0, "to_track": None, "done": False}
    _write_json(manifest, state)

    def surveyed(done: int, total: int) -> None:
        state["surveyed"] = done
        _write_json(manifest, state)

    def tracked_so_far(done: int, total: int) -> None:
        state["tracked"] = done
        _write_json(manifest, state)

    # One pool for the survey and the tracking: the workers start once.
    with _pool(int(workers)) as pool:
        survey_rows = _survey(path, head, pool, planes=None, axes=axes, channel=channel,
                              n_frames=survey_frames, progress=surveyed, series=series)
        survey_s = time.perf_counter() - started
        order = rank_planes(survey_rows)
        chosen = _choose(planes, order, n_best, n_z, survey_rows)
        flat = plateau(survey_rows) if planes in (None, "best") else []
        spread = len(flat) > len(chosen) > 1
        targets: list[Any] = list(chosen) + (["max"] if merged else [])
        state.update(stage="track", to_track=len(targets))
        _write_json(manifest, state)
        records = _in_order(pool, _track_job, [
            (path, out / ("merged" if z == "max" else f"z{int(z):02d}"), z, axes, channel,
             pixel_size_um, frame_interval_s, series) for z in targets], tracked_so_far)
        tracked: dict[Any, dict[str, Any]] = dict(zip(targets, records))
        for z, record in tracked.items():
            if z != "max":
                record.update(plane=int(z), tracked=True)
        best, sentence = best_plane_sentence(
            [dict(r, tracked=True) for z, r in tracked.items() if z != "max"], n_z, survey_rows)
        rows = _table_rows(survey_rows, tracked, order, best)
        page = None
        left_out = None
        if gallery:
            state.update(stage="gallery")
            _write_json(manifest, state)
            page = str(out / "planes-gallery.html")
            left_out = _gallery(head, tracked, rows, page, best, pool,
                                volume=_volume(path, head, best, axes, channel, series, pool))
    _write_csv(out / "planes.csv", rows)
    columns_txt = _write_columns_guide(out / "planes.csv", head["file"])
    report = {
        "schema": SCHEMA_PLANES,
        "file": head["file"],
        "movie": path,
        "n_z_planes": n_z,
        "n_frames": head["n_frames"],
        **({"series": head["series"]} if "series" in head else {}),
        "survey_frames": _survey_frames(int(head["n_frames"]), survey_frames),
        "ranked": [r["plane"] for r in sorted(
            (r for r in rows if isinstance(r["plane"], int)), key=lambda r: r["rank"])],
        "spread_over": flat if spread else None,
        "best_plane": best,
        "best_sentence": sentence,
        "planes": rows,
        "table_csv": str(out / "planes.csv"),
        "columns_txt": columns_txt,
        "gallery_html": page,
        **({"gallery_3d_left_out": left_out} if left_out else {}),
        "seconds": {"survey": round(survey_s, 1),
                    "total": round(time.perf_counter() - started, 1)},
        "stage": "done",
        "surveyed": len(survey_rows),
        "tracked": len(targets),
        "to_track": len(targets),
        "done": True,
    }
    report["reply"] = reply_lines(report)
    _write_json(manifest, report)
    return report


def _gallery_tile(bundle: str, label: str, plane: Optional[dict[str, Any]],
                  viewer_html: Optional[str]) -> Any:
    """One gallery tile from a tracked plane's viewer file, for a worker process."""
    from . import gallery  # noqa: PLC0415

    return gallery.from_bundle(bundle, label=label, plane=plane, viewer_html=viewer_html)


def _gallery_best_reason(rows: Sequence[Mapping[str, Any]], best: Optional[int]) -> str:
    """Explain the winning criterion from the same ranking as the report."""
    if best is None:
        return ""
    ranked = [r for r in rows if r.get("tracked") and isinstance(r.get("plane"), int)]
    winner = next(r for r in ranked if r["plane"] == best)
    status, segments, comets, _ = _best_key(winner)
    name = f"Plane {best}"
    if len(ranked) == 1:
        return f"{name} was the only plane tracked."
    if status == 9:
        tied = [r["plane"] for r in ranked if r["plane"] != best and _best_key(r)[2] == comets]
        if tied:
            return (f"{name} had the most comets per frame ({-comets:g}, tied with "
                    f"{_gallery_tie_words(tied)}) and had the lowest plane number in the tie.")
        # Rated planes rank first, so here no plane has a growth rate: nothing to set apart.
        return f"{name} had the most comets ({-comets:g} per frame)."
    peers = [r for r in ranked if _best_key(r)[0] == status]
    words = _STATUS_WORDS[str(winner["status"])]
    if len(peers) == 1:
        return f"{name} was the only plane with a growth rate rated {words}."
    segment_ties = [r for r in peers if r["plane"] != best and _best_key(r)[1] == segments]
    if not segment_ties:
        return f"{name} had the most growth segments ({-segments}) among planes rated {words}."
    segment_planes = _gallery_tie_words([r["plane"] for r in segment_ties])
    segment_scope = f" among planes rated {words}" if len(peers) < len(ranked) else ""
    comet_scope = " among those tied planes" if any(_best_key(r)[2] < comets for r in ranked) else ""
    reason = (f"{name} is best: most growth segments{segment_scope} ({-segments}, tied with {segment_planes})"
              f" and most comets per frame{comet_scope}")
    comet_ties = [r["plane"] for r in segment_ties if _best_key(r)[2] == comets]
    if comet_ties:
        return (f"{reason} ({-comets:g}, tied with "
                f"{_gallery_tie_words(comet_ties)}), with the lowest plane number in the tie.")
    return f"{reason} ({-comets:g})."


def _gallery_tie_words(planes: Sequence[int]) -> str:
    """Name small groups of tied planes and count larger ones."""
    if len(planes) == 1:
        return f"plane {planes[0]}"
    if len(planes) > 5:
        return f"{len(planes)} other planes"
    numbers = [str(plane) for plane in sorted(planes)]
    return "planes " + ", ".join(numbers[:-1]) + " and " + numbers[-1]


def _volume(path: str, head: Mapping[str, Any], best: Optional[int], axes: Optional[str],
            channel: int, series: Optional[int | str], pool: Any) -> Optional[dict[str, Any]]:
    """The page's 3D view: every plane at the frames the tiles show (mtrack.volume)."""
    from . import volume  # noqa: PLC0415

    if best is None:
        return None
    return volume.build(path, n_z=int(head["n_z_planes"]), n_frames=int(head["n_frames"]),
                        height_px=int(head["height_px"]), width_px=int(head["width_px"]),
                        best_plane=int(best), pixel_size_um=head.get("pixel_size_um"),
                        axes=axes, channel=channel, series=series, pool=pool)


def _gallery(head: Mapping[str, Any], tracked: Mapping[Any, Mapping[str, Any]],
             rows: Sequence[Mapping[str, Any]], page: str, best: Optional[int] = None,
             pool: Any = None, volume: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Write the gallery page; returns the sentence saying its 3D view was left out, if it was."""
    from . import gallery  # noqa: PLC0415

    n_z = int(head["n_z_planes"])
    # Tiles follow the report table, including when every rate is withheld.
    keys = [z for z in tracked_order(rows) if z in tracked]
    jobs = []
    for z in [*keys, *(["max"] if "max" in tracked else [])]:
        record = tracked[z]
        viewer_html = record.get("viewer_html")
        relative_viewer = Path(os.path.relpath(viewer_html, Path(page).parent)).as_posix() if viewer_html else None
        label = "All planes merged" if z == "max" else f"Plane {z} of {n_z}"
        plane = None if z == "max" else {"axis": "z", "index": int(z), "count": n_z}
        jobs.append((record["viewer_bundle"], label, plane, relative_viewer))
    # Reading each viewer file is most of the page's time, so the workers read them.
    items = _in_order(pool, _gallery_tile, jobs)
    shown = len(items)
    count = len(keys)
    if count < n_z:
        subject = f"Tracked {count} of {n_z} surveyed planes · "
    elif count == 1:
        subject = "1 plane of "
    else:
        subject = f"{count} planes of "
    suffix = " + merged" if "max" in tracked else ""
    name = str(head["file"])
    limit = gallery.MAX_LABEL_CHARS - len(subject) - len(suffix)
    if len(name) > limit:
        name = name[:limit - 1] + "…"
    title = subject + name + suffix
    # Many tiles take smaller previews, so a page of all 51 planes stays under the size limit.
    # The 3D view has its own room on top; a page it would push over is written without it.
    left_out: list[str] = []
    gallery.write_html(items, page, title=title, best_plane=best, plane_summary=_gallery_best_reason(rows, best),
                       max_tile_px=480 if shown <= 4 else 320 if shown <= 12 else 144, volume=volume,
                       volume_room_mb=GALLERY_3D_ROOM_MB, volume_left_out=left_out.append)
    return left_out[0] if left_out else None


def reply_lines(report: Mapping[str, Any]) -> list[str]:
    """The run's reply: the answer, the table, the files are listed by the caller."""
    n_z = report["n_z_planes"]
    # On a plateau, line 1 already says which planes were near-equal.
    lines = [report["best_sentence"]]
    if selected := series_selection_line(report.get("series")):
        lines.append(selected)
    lines.append(
        f"Surveyed {n_z} planes on {len(report['survey_frames'])} frames, ranked by moving "
        "comets; each tracked plane on its own, in 2-D:"
    )
    lines += table_text(report["planes"], limit=10)
    extra = sum(1 for row in report["planes"] if row.get("tracked")) - 10
    if extra > 0:
        lines.append(f"{extra} more tracked planes in the table file.")
    if left_out := report.get("gallery_3d_left_out"):
        lines.append(left_out)
    elif report.get("gallery_html") and report.get("best_plane") is not None:
        # The page carries the 3D view (_gallery_3d.html) whenever it has a best plane and room.
        lines.append(VIEW_3D_LINE)
    return lines


def _progress_line(state: Mapping[str, Any]) -> str:
    n_z = state.get("n_z_planes")
    if state.get("stage") == "survey":
        return f"Surveyed {state.get('surveyed', 0)} of {n_z} planes."
    if state.get("stage") == "track":
        return f"Surveyed {n_z} planes; tracked {state.get('tracked', 0)} of {state.get('to_track')}."
    return f"Surveyed {n_z} planes; tracked {state.get('tracked', 0)}; building the gallery."


def _plane_list(text: str) -> Any:
    word = text.strip().lower()
    if word in ("best", "all"):
        return word
    try:
        return [int(part) for part in word.replace(" ", "").split(",") if part != ""]
    except ValueError:
        raise argparse.ArgumentTypeError(
            "planes must be best, all, or plane numbers such as 0,10,25 (planes count from 0)"
        ) from None


def _series_argument(spec: str) -> int | str:
    from .cli import _parse_series_argument  # noqa: PLC0415

    return _parse_series_argument(spec)


def main(argv: Optional[Sequence[str]] = None, prog: str = "mtrack planes") -> int:
    from .cli import SERIES_HELP  # noqa: PLC0415

    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Survey every z plane of a stack on a few frames, rank the planes by moving "
            "comets (fixed spots do not count), track the best ones in full (2-D, each "
            "plane on its own) and write a gallery page with them side by side. On a "
            "plateau of near-equal planes, the tracked ones are spread across it. Planes "
            "count from 0."
        ),
    )
    parser.add_argument("movie", help="the z-stack movie (TIFF, OME-TIFF or .npy with --axes)")
    parser.add_argument("-o", "--out", metavar="DIR",
                        help="output folder (default: MOVIE's name + '-planes' beside it)")
    parser.add_argument("--describe", action="store_true",
                        help="only say what the file holds and how long tracking takes")
    parser.add_argument("--planes", type=_plane_list, default="best", metavar="WHICH",
                        help="best (default), all, or plane numbers such as 0,10,25")
    parser.add_argument("--best", type=int, default=DEFAULT_BEST, metavar="N",
                        help=f"how many top-ranked planes to track (default {DEFAULT_BEST})")
    parser.add_argument("--merged", action="store_true",
                        help="also track the planes merged into one image (brightest pixel)")
    parser.add_argument("--axes", default=None, metavar="LETTERS")
    parser.add_argument("--channel", type=int, default=0)
    parser.add_argument("--series", type=_series_argument, default=None, metavar="N|NAME",
                        help=SERIES_HELP)
    parser.add_argument("--pixel-size-um", type=float, default=None)
    parser.add_argument("--frame-interval-s", type=float, default=None)
    parser.add_argument("--survey-frames", type=int, default=SURVEY_FRAMES, metavar="N")
    parser.add_argument("--no-gallery", action="store_true")
    parser.add_argument("--workers", type=int, default=None, metavar="N",
                        help=f"planes run side by side (default: half the cores, at most {MAX_WORKERS})")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    from .io import MovieAnswer  # noqa: PLC0415

    axes = args.axes.upper() if args.axes else None
    try:
        if args.describe:
            report = describe(args.movie, axes=axes, channel=args.channel,
                              pixel_size_um=args.pixel_size_um,
                              frame_interval_s=args.frame_interval_s, series=args.series)
            if report.get("answer"):
                # An answer: the JSON (when asked for) on stdout, the text last on stderr.
                if args.json:
                    print(json.dumps(report, allow_nan=False))
                from .cli import print_answer  # noqa: PLC0415

                return print_answer(ValueError(report["refusal"]))
            print(json.dumps(report, allow_nan=False) if args.json else "\n".join(report["lines"]))
            return 0 if report.get("readable") else 2
        out = args.out or str(Path(args.movie).with_name(
            Path(args.movie).name.split(".")[0] + "-planes"))
        report = run(args.movie, out, planes=args.planes, n_best=args.best, merged=args.merged,
                     axes=axes, channel=args.channel, pixel_size_um=args.pixel_size_um,
                     frame_interval_s=args.frame_interval_s, survey_frames=args.survey_frames,
                     gallery=not args.no_gallery, series=args.series,
                     workers=default_workers() if args.workers is None else max(1, args.workers))
    except MovieAnswer as answer:
        from .cli import print_answer  # noqa: PLC0415

        return print_answer(answer)
    except (ValueError, NotImplementedError, OSError) as exc:
        print(f"error: {str(exc).strip()}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, allow_nan=False))
    else:
        print("\n".join(report["reply"]))
        print(f"wrote {report['table_csv']}")
        print(f"wrote {report['columns_txt']}")
        if report.get("gallery_html"):
            print(f"wrote {report['gallery_html']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(prog="python -m mtrack.planes"))

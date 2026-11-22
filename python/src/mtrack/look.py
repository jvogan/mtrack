"""Inspect a spot or follow a track through its source movie frames."""

from __future__ import annotations

from io import BytesIO
import math
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .io import _atomic_write_bytes, load_movie, read_result, refuse_other_replayed_image, replay_series
from .trust import trust_for_result
from .types import MAX_SAFE_INTEGER, Calibration, Result, _safe_finite_number, _safe_whole_number

NEARBY_PX = 3.0
_CROP_PX = 65
_ZOOM = 6
_TRAIL_FRAMES = 12
_MAX_CROPS = 6
_COLORS = ("#67d8ff", "#ffa563", "#b8ea79", "#e8a5ff", "#ffe26c")
_TRACK_MEASURES = ("n_points", "n_gaps", "straightness", "msd_alpha", "median_snr")


def _source_frame(
    result: Result, path: Path, frame: int, *, verify_checksum: bool = True,
) -> tuple[np.ndarray, list[int]]:
    source = result.source
    load = result.params.get("load") or {}
    if load.get("pixel_resample"):
        raise ValueError("look requires square source pixels. This movie has rectangular pixels.")
    expected_count = load.get("source_n_frames")
    if isinstance(expected_count, int) and frame >= expected_count:
        raise ValueError(f"frame {frame} is outside the movie (0 to {expected_count - 1})")
    z = load.get("source_z_index")
    if z is None:
        z = source.z_reduction if source.z_reduction is not None else "max"
    try:
        movie = load_movie(
            path, channel=source.channel, z=z, axes=source.axes_override,
            series=replay_series(load), frame_range=(frame, frame + 1),
            compute_hash=verify_checksum and source.sha256 is not None,
        )
    except ValueError as exc:
        if "selected zero frames" in str(exc):
            raise ValueError(f"frame {frame} is outside the movie") from exc
        raise
    refuse_other_replayed_image(movie, source, load)
    if source.sha256 and verify_checksum:
        if movie.meta.sha256 != source.sha256:
            raise ValueError("the movie checksum differs from the tracking result's source")
    elif not source.sha256 and source.filename and source.filename != path.name:
        raise ValueError("the movie file name differs from the tracking result's source")
    if getattr(movie.meta, "_pixel_resample", None):
        raise ValueError("look requires square source pixels. This movie has rectangular pixels.")
    image = movie.frames[0]
    count = getattr(movie.meta, "_source_n_frames", None)
    if image.shape != (source.height_px, source.width_px) or (
        expected_count is not None and expected_count != count
    ):
        raise ValueError("the movie geometry differs from the tracking result's source")
    frames = load.get("source_frame_indices")
    if frames is None:
        selection = load.get("frame_range")
        frames = (list(range(count)[slice(*selection)]) if selection is not None
                  else list(range(source.n_frames)))
    if (not isinstance(frames, list) or len(frames) != source.n_frames
            or any(type(f) is not int or f < 0 or (count is not None and f >= count) for f in frames)
            or any(a >= b for a, b in zip(frames, frames[1:]))):
        raise ValueError("the tracking result has an invalid source frame map")
    return image, frames


def _source_positions(result: Result, points, frames: list[int]):
    drift = (result.params.get("preprocess") or {}).get("drift") or {}
    if drift.get("applied"):
        shifts = np.asarray(drift.get("cumulative_shift_yx_px"), dtype=float)
        if shifts.shape != (len(frames), 2) or not np.isfinite(shifts).all():
            raise ValueError("the result records drift correction without a valid source transform")
        # Drift correction shifted each raw image by the negative of this displacement.
        offsets = shifts[points["frame"].to_numpy(dtype=int)]
        points = points.assign(y_px=points["y_px"] + offsets[:, 0], x_px=points["x_px"] + offsets[:, 1])
    return points


def _tracks_in_source(result: Result, frames: list[int], frame: int):
    points = result.points
    if not len(points) or frame not in frames:
        return points.iloc[:0], points.iloc[:0]
    local = frames.index(frame)
    first = int(np.searchsorted(frames, frame - _TRAIL_FRAMES))
    recent = _source_positions(result, points[points["frame"].between(first, local)], frames)
    return recent[recent["frame"] == local], recent


def _number_or_none(value: float) -> float | None:
    return float(value) if math.isfinite(value) else None


def _track_measurements(result: Result):
    stats = result.track_stats.set_index("track_id")
    stats["review_status"] = stats["status"].fillna("unreviewed") if "status" in stats else "unreviewed"
    stats["median_snr"] = np.nan
    if not result.detections.empty:
        points = result.points
        observed = points.loc[~points["gap"] & points["det_id"].ge(0), ["track_id", "det_id"]]
        snr = observed["det_id"].map(result.detections.set_index("det_id")["snr"]).astype(float)
        stats["median_snr"] = snr.groupby(observed["track_id"]).median()
    medians = stats.loc[stats["review_status"].ne("rejected"), list(_TRACK_MEASURES)].median()
    return stats, {key: _number_or_none(value) for key, value in medians.items()}


def _nearby(
    result: Result, stats, current, frames: list[int], x: float, y: float, *, whole_track: bool = False,
) -> list[dict[str, Any]]:
    distances = np.hypot(current["x_px"] - x, current["y_px"] - y)
    closest = current.assign(distance_px=distances)
    closest = closest[closest["distance_px"] <= NEARBY_PX].sort_values(["distance_px", "track_id"])
    if closest.empty:
        return []
    wanted = set(closest["track_id"])
    points = result.points[result.points["track_id"].isin(wanted)]
    bounds = points.groupby("track_id")["frame"].agg(["min", "max"])
    segments = result.segments
    backward = set(segments.loc[segments["backward"], "track_id"]) if "backward" in segments else set()
    qc_ids = {}
    for key in ("path_speed_unreliable", "high_path_inflation"):
        ids = result.qc.get(f"{key}_track_ids")
        qc_ids[key] = set(ids) if isinstance(ids, list) and all(type(i) is int for i in ids) else None
    rate_status = trust_for_result(result)["growth_rate"]["status"]
    output = []
    for track in closest.itertuples(index=False):
        stat = stats.loc[track.track_id]
        rate = None
        if stat["review_status"] != "rejected" and rate_status in ("usable", "usable_with_caveats"):
            growth = segments[(segments["track_id"] == track.track_id) & (segments["kind"] == "growth")]
            if not whole_track:
                growth = growth[(growth["start_frame"] <= track.frame) & (growth["end_frame"] >= track.frame)]
            if "counts_for_growth_rate" in growth:
                growth = growth[growth["counts_for_growth_rate"]]
            speeds = growth["speed_um_min"].to_numpy(dtype=float)
            finite = speeds[np.isfinite(speeds)]
            if len(finite):
                rate = float(np.median(finite))
        start, end = bounds.loc[track.track_id]
        output.append({
            "track_id": int(track.track_id), "distance_px": float(track.distance_px),
            "growth_rate_um_min": rate,
            "first_frame": frames[int(start)], "last_frame": frames[int(end)],
            "interpolated": bool(track.gap),
            "evidence": {
                "n_points": int(stat["n_points"]), "n_gaps": int(stat["n_gaps"]),
                "straightness": _number_or_none(stat["straightness"]),
                "msd_alpha": _number_or_none(stat["msd_alpha"]),
                "median_snr": _number_or_none(stat["median_snr"]),
                "review_status": stat["review_status"],
                **{key: None if ids is None else track.track_id in ids for key, ids in qc_ids.items()},
                "has_backward_segments": track.track_id in backward,
            },
        })
    return output


def _metric_scale_label(length_um: float) -> tuple[str, ImageFont.ImageFont | ImageFont.FreeTypeFont | None]:
    for name in ("DejaVuSans.ttf", "Arial.ttf", None):
        try:
            font = ImageFont.truetype(name, 12) if name else ImageFont.load_default(size=12)
            micro = font.getmask("µ")
            missing = font.getmask("\u0378")  # an unassigned code point
            if micro.getbbox() and (micro.size != missing.size or bytes(micro) != bytes(missing)):
                return f"{length_um:g} µm", font
        except (ImportError, OSError, UnicodeEncodeError):
            continue
    return f"{length_um:g} um", None


def _scale_bar(draw: ImageDraw.ImageDraw, width: int, height: int, calib: Calibration, zoom: int) -> None:
    available_px = (width - 16) / zoom
    if available_px < 2 or height < 36:
        return
    limit_px = min(available_px, width / (3 * zoom))
    font = None
    if calib.pixel_size_source in ("user", "metadata"):
        limit_um = limit_px * calib.pixel_size_um
        power = 10.0 ** math.floor(math.log10(limit_um))
        length = max(n * power for n in (1, 2, 5) if n * power <= limit_um)
        pixels = length / calib.pixel_size_um
        label, font = _metric_scale_label(length)
    else:
        pixels = max(1, int(limit_px))
        pixels = 10 if pixels >= 10 else pixels
        label = f"{pixels} px"
    x0, y0 = 8, height - 8
    draw.text((x0, y0 - 20), label, font=font, fill="white", stroke_width=1, stroke_fill="black")
    line = (x0, y0, x0 + pixels * zoom, y0)
    draw.line(line, fill="black", width=5)
    draw.line(line, fill="white", width=2)


def _crop_window(shape: tuple[int, int], x: float, y: float, edge: int) -> tuple[int, int, int]:
    height, width = shape
    left = max(0, min(int(x) - edge // 2, width - edge))
    top = max(0, min(int(y) - edge // 2, height - edge))
    return left, top, edge


def _track_window(shape: tuple[int, int], path) -> tuple[int, int, int] | None:
    left, top = (math.floor(v + 0.5) for v in path[["x_px", "y_px"]].min())
    right, bottom = (math.floor(v + 0.5) for v in path[["x_px", "y_px"]].max())
    extent = 1 + max(right - left, bottom - top)
    limit = 3 * _CROP_PX
    if extent > limit:
        return None
    edge = min(limit, max(_CROP_PX, extent + 11))
    return _crop_window(shape, (left + right + 1) / 2, (top + bottom + 1) / 2, edge)


def _render(
    image: np.ndarray, current, recent, x: float, y: float, calib: Calibration,
    *, follow: bool = False, window: tuple[int, int, int] | None = None,
) -> Image.Image:
    left, top, edge = window or _crop_window(image.shape, x, y, _CROP_PX)
    crop = image[top:top + edge, left:left + edge]
    finite = np.isfinite(crop)
    intensities = np.zeros(crop.shape, dtype=np.uint8)
    if finite.any():
        lo, hi = np.percentile(crop[finite], (1, 99.5))
        if hi > lo:
            intensities[finite] = np.clip((crop[finite] - lo) / (hi - lo) * 255, 0, 255)
    base = Image.fromarray(intensities).convert("RGB")
    zoom = _CROP_PX * _ZOOM // edge
    canvas = base.resize((base.width * zoom, base.height * zoom), Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(canvas)

    def position(y_px: float, x_px: float) -> tuple[float, float]:
        if follow:
            height, width = image.shape
            x_px = min(max(x_px, 0), width - 1)
            y_px = min(max(y_px, 0), height - 1)
        return (x_px - left + 0.5) * zoom, (y_px - top + 0.5) * zoom

    px, py = position(y, x)
    if follow:
        path = [position(p.y_px, p.x_px) for p in recent.itertuples()]
        radius = max(7, 2 * zoom)
        ring = (px - radius, py - radius, px + radius, py + radius)
        overlay = Image.new("RGBA", canvas.size)
        trail = ImageDraw.Draw(overlay)
        if len(path) > 1:
            trail.line(path, fill=(103, 216, 255, 110), width=1)
            trail.ellipse(ring, fill=(0, 0, 0, 0))
        canvas.paste(overlay, mask=overlay.getchannel("A"))
        draw.ellipse((px - radius - 1, py - radius - 1, px + radius + 1, py + radius + 1),
                     outline="black", width=3)
        draw.ellipse(ring, outline="white")
        _scale_bar(draw, canvas.width, canvas.height, calib, zoom)
        return canvas

    visible = current[
        current["x_px"].between(left - NEARBY_PX, left + base.width + NEARBY_PX)
        & current["y_px"].between(top - NEARBY_PX, top + base.height + NEARBY_PX)
    ]
    nearby_history = recent[recent["track_id"].isin(visible["track_id"])]
    for track_id, group in nearby_history.groupby("track_id"):
        color = _COLORS[int(track_id) % len(_COLORS)]
        path = [position(p.y_px, p.x_px) for p in group.sort_values("frame").itertuples()]
        if len(path) > 1:
            draw.line(path, fill=color, width=2)
        head_x, head_y = path[-1]
        draw.ellipse((head_x - 4, head_y - 4, head_x + 4, head_y + 4), outline=color, width=2)
    cross = [(px - 11, py, px - 4, py), (px + 4, py, px + 11, py),
             (px, py - 11, px, py - 4), (px, py + 4, px, py + 11)]
    for line in cross:
        draw.line(line, fill="black", width=5)
        draw.line(line, fill="white", width=2)
    _scale_bar(draw, canvas.width, canvas.height, calib, zoom)
    return canvas


def _sample_frames(track_frames: list[int], count: int) -> list[int]:
    if count == 0:
        return []
    if len(track_frames) <= count:
        return track_frames
    if count == 1:
        return [track_frames[len(track_frames) // 2]]
    targets = np.linspace(track_frames[0], track_frames[-1], count)
    nearest = np.searchsorted(track_frames, targets[1:-1])
    selected = [0]
    for slot, (target, right) in enumerate(zip(targets[1:-1], nearest), start=1):
        # Leave enough saved positions for the later crops, including the last.
        lo = selected[-1] + 1
        hi = len(track_frames) - count + slot
        candidates = [min(hi, max(lo, i)) for i in (right - 1, right)]
        selected.append(min(candidates, key=lambda i: abs(track_frames[i] - target)))
    return [track_frames[i] for i in selected] + [track_frames[-1]]


def _follow_frames(path, frames: list[int], frame: int | None) -> list[int]:
    observed = [frames[i] for i in path.loc[~path["gap"], "frame"]]
    filled = [frames[i] for i in path.loc[path["gap"], "frame"]]
    if frame is not None and frame in filled:
        filled.remove(frame)
        selected = [frame, *_sample_frames(observed, _MAX_CROPS - 1)]
    else:
        selected = _sample_frames(observed, _MAX_CROPS).copy()
        if frame is not None and frame not in selected:
            nearest = min(range(1, len(selected) - 1), key=lambda i: abs(selected[i] - frame))
            selected[nearest] = frame
    return sorted(selected + _sample_frames(filled, _MAX_CROPS - len(selected)))


def _label_crops(crops: list[tuple[Image.Image, str]]) -> Image.Image:
    width, height = crops[0][0].size
    header = 22
    font = ImageFont.load_default(size=15)
    cell_width = max(width, math.ceil(max(font.getlength(label) for _, label in crops)) + 8)
    columns = min(3, len(crops))
    rows = math.ceil(len(crops) / columns)
    sheet = Image.new("RGB", (columns * cell_width, rows * (height + header)), "#171717")
    draw = ImageDraw.Draw(sheet)
    for i, (crop, label) in enumerate(crops):
        row, column = divmod(i, columns)
        left, top = column * cell_width, row * (height + header)
        sheet.paste(crop, (left + (cell_width - width) // 2, top + header))
        draw.text((left + 4, top + 3), label, font=font, fill="white")
    return sheet


def look(
    result_path: str | os.PathLike[str], *, movie: str | os.PathLike[str],
    frame: int | None = None, x: float | None = None, y: float | None = None,
    track_id: int | None = None, output: str | os.PathLike[str] | None = None, result_id: str | None = None,
) -> dict[str, Any]:
    """Write a PNG of a point or a named track in the source movie."""
    if frame is not None:
        frame = _safe_whole_number(frame, "frame")
        if not 0 <= frame < MAX_SAFE_INTEGER:
            raise ValueError(f"frame {frame} is outside the movie; use a zero-based source frame")
    if track_id is None:
        if frame is None or x is None or y is None:
            raise ValueError("Give a track number or a source frame with x and y.")
        x = _safe_finite_number(x, "x")
        y = _safe_finite_number(y, "y")
    else:
        track_id = _safe_whole_number(track_id, "track_id")
        if track_id < 0:
            raise ValueError("Track numbers start at 0.")
    result_file = Path(result_path).expanduser()
    movie_file = Path(movie).expanduser()
    destination = (Path(output).expanduser() if output is not None
                   else result_file.with_suffix(".look.png"))
    if destination.suffix.lower() != ".png":
        raise ValueError("look output must end in .png")
    for source_file in (result_file, movie_file):
        if destination.resolve() == source_file.resolve() or (
            destination.exists() and source_file.exists() and destination.samefile(source_file)
        ):
            raise ValueError("look output would replace an input file")
    result = read_result(result_file, expected_file_id=result_id)
    if track_id is not None:
        path = result.points[result.points["track_id"].eq(track_id)].sort_values("frame")
        if path.empty:
            raise ValueError(f"Track {track_id} is missing from the tracking result.")
    # Check the movie checksum once and recover the source frame map before following the track.
    first_read = frame if frame is not None else 0
    first_image, frames = _source_frame(result, movie_file, first_read)
    crop_frames = [first_read]
    window = None
    if track_id is not None:
        if frame is not None and frame not in {frames[i] for i in path["frame"]}:
            raise ValueError(f"Track {track_id} has no position on source frame {frame}.")
        path = _source_positions(result, path, frames)
        crop_frames = _follow_frames(path, frames, frame)
        window = _track_window(first_image.shape, path)

    stats, medians = _track_measurements(result)
    crops = []
    report_frame = frame if frame is not None else crop_frames[0]
    for crop_frame in crop_frames:
        image = first_image if crop_frame == first_read else _source_frame(
            result, movie_file, crop_frame, verify_checksum=False,
        )[0]
        label = f"Frame {crop_frame} (Fiji {crop_frame + 1})"
        if track_id is None:
            current, recent = _tracks_in_source(result, frames, crop_frame)
        else:
            local = frames.index(crop_frame)
            current = path[path["frame"].eq(local)]
            recent = path[path["frame"].le(local)]
            spot = current.iloc[0]
            x, y = float(spot["x_px"]), float(spot["y_px"])
            label += f"  x {x:.1f}, y {y:.1f} px"
            if spot["gap"]:
                label += "  Interpolated"
        height, width = image.shape
        if track_id is None and not (-0.5 <= x < width - 0.5 and -0.5 <= y < height - 0.5):
            raise ValueError(f"spot (x {x:g}, y {y:g}) is outside the {width} by {height} px movie")
        crops.append((_render(image, current, recent, x, y, result.calib,
                              follow=track_id is not None, window=window), label))
        if crop_frame == report_frame:
            report = {
                "frame": crop_frame, "x": x, "y": y, "radius_px": NEARBY_PX,
                "tracked_frame": crop_frame in frames, "source_verified": bool(result.source.sha256),
                "tracks": _nearby(result, stats, current, frames, x, y, whole_track=frame is None),
                "movie_medians": medians, "picture_path": str(destination.absolute()),
            }
    if track_id is not None:
        report["crop_frames"] = crop_frames
    picture = _label_crops(crops) if track_id is not None else crops[0][0]
    data = BytesIO()
    picture.save(data, format="PNG")
    _atomic_write_bytes(destination, data.getvalue())
    return report


def _describe_evidence(evidence: dict[str, Any], medians: dict[str, float | None], *, short: bool = False) -> str:
    def number(value: float | None, spec: str = "g") -> str:
        return "missing" if value is None else format(value, spec)

    path_speed = evidence["path_speed_unreliable"]
    path_inflation = evidence["high_path_inflation"]
    quality = []
    if path_speed:
        quality.append("unreliable path speed")
    if path_inflation:
        quality.append("high path inflation")
    if evidence["has_backward_segments"]:
        quality.append("backward segments")
    if path_speed is None and path_inflation is None:
        quality.append("quality flags missing")
    elif path_speed is None:
        quality.append("path speed QC missing")
    elif path_inflation is None:
        quality.append("path inflation QC missing")
    if not quality:
        quality.append("no quality flags")

    observed = number(medians["n_points"])
    filled = number(medians["n_gaps"])
    straightness = number(evidence["straightness"], ".2f")
    movie_straightness = number(medians["straightness"], ".2f")
    slope = number(evidence["msd_alpha"], ".2f")
    movie_slope = number(medians["msd_alpha"], ".2f")
    snr = number(evidence["median_snr"], ".1f")
    movie_snr = number(medians["median_snr"], ".1f")
    slope_guide = "" if short else ", 2 directed, 1 random"
    snr_label = "median SNR" if short else "median signal-to-noise"
    return (
        f"({evidence['n_points']} observed, {evidence['n_gaps']} filled, movie medians {observed}/{filled}), "
        f"straightness {straightness} (movie {movie_straightness}), "
        f"MSD slope {slope} (movie {movie_slope}{slope_guide}), "
        f"{snr_label} {snr} (movie {movie_snr}). "
        f"{evidence['review_status'].capitalize()}, {', '.join(quality)}"
    )


def describe(report: dict[str, Any], *, limit: int | None = None, track_id: int | None = None) -> str:
    """Describe the spot or named track against the movie medians."""
    warning = "" if report["source_verified"] else "Source unverified (checksum missing).\n"
    tracks = report["tracks"]
    if "crop_frames" in report:
        [track] = tracks
        line = f"Track {track['track_id']}, frames {track['first_frame']}–{track['last_frame']} "
        line += _describe_evidence(track["evidence"], report["movie_medians"], short=True) + "."
        if track["growth_rate_um_min"] is not None:
            line += f" Growth {track['growth_rate_um_min']:.1f} µm/min (descriptive track fit)."
        line += f" Frame {report['frame']} at x {report['x']:.1f}, y {report['y']:.1f} px."
        return warning + line
    lead = f"Frame {report['frame']} (Fiji {report['frame'] + 1}), within {NEARBY_PX:g} px."
    lead = warning + lead
    if not report["tracked_frame"]:
        return f"{lead} This frame was outside the tracking selection."
    if not tracks:
        return f"{lead} No nearby tracks."
    focus_index = next((i for i, track in enumerate(tracks) if track["track_id"] == track_id), 0)
    if focus_index:
        tracks = [tracks[focus_index], *tracks[:focus_index], *tracks[focus_index + 1:]]
    lines = [lead]
    for i, track in enumerate(tracks[:limit]):
        line = f"Track {track['track_id']}: {track['distance_px']:.1f} px"
        if i == 0:
            line += " away"
        line += f", frames {track['first_frame']}–{track['last_frame']}"
        if i == 0:
            line += " " + _describe_evidence(track["evidence"], report["movie_medians"])
        if track["growth_rate_um_min"] is not None:
            fit = "descriptive track fit" if i == 0 else "one track's fitted rate, descriptive"
            line += f", growth {track['growth_rate_um_min']:.1f} µm/min ({fit})"
        if track["interpolated"]:
            line += ", interpolated"
        lines.append(("" if i == 0 else "- ") + line + ".")
    if limit is not None and len(tracks) > limit:
        lines.append(f"{len(tracks) - limit} more in the track list.")
    return "\n".join(lines)

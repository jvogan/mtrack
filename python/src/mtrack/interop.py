"""Tracks, points and masks from other tools: read, check against the image, write.

mtrack keeps calibration, rates, QC and trust. Another tool may supply the
detections (``track(detections=...)``), the links (``track(tracks=...)``) or a
label image (:mod:`mtrack.regions`). Everything supplied is checked against the
movie before a number is reported:

* the positions must sit on signal: the median background-subtracted
  intensity at the supplied points, in robust noise units, must reach
  :data:`MIN_SIGNAL_NOISE_UNITS` and beat the same points with x and y swapped
  and one frame earlier or later (:func:`check_positions_on_image`);
* a table with track ids passed as detections is refused, so supplied links are
  never thrown away and relinked without a word
  (:func:`refuse_track_table_as_detections`);
* frames are 0-based source-file frames on import and export, including after
  a frame window.

Track readers return one row per observed point with columns ``track_id``,
``frame`` (0-based source frame), ``y_px`` and ``x_px`` (0-based source pixel
centres). A graph format (TrackMate session XML, GEFF) is cut into linear
tracks at every split and merge, because comets do not divide; the cuts are
counted in the record.
"""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

#: Track formats :func:`read_tracks` reads.
TRACKS_FORMATS = ("csv", "trackmate-xml", "geff", "ctc")
#: Names of the export formats :func:`export_tracks` writes.
EXPORT_FORMATS = ("tracks-csv", "napari", "trackmate-csv", "geff", "ctc", "imagej")
#: Column names that carry a link between rows. A detection table never has
#: one; a table that does came from a tracker.
TRACK_ID_COLUMNS = (
    "track_id", "TRACK_ID", "particle", "parent", "parent_id", "track", "trackid",
    "Track ID", "TrackID", "tracklet_id", "lineage_id",
)
#: Column names a person's table is likely to carry, by the name mtrack reads,
#: matched in any letter case. When a table has two of them, the earlier wins.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "frame": ("frame", "t", "frame_id", "frame_index", "frame_number", "frame_no", "frames",
              "timepoint", "time_point", "slice"),
    "y_px": ("y_px", "y", "y_pixel", "y_pixels", "ypx", "row", "centroid_y", "centroid-0"),
    "x_px": ("x_px", "x", "x_pixel", "x_pixels", "xpx", "col", "column", "centroid_x", "centroid-1"),
    "track_id": ("track_id", "track", "trackid", "track id", "track_number", "particle",
                 "tracklet_id", "trajectory", "traj", "id"),
}
#: Names that mark a track table in any letter case, as an import reads them.
#: A bare "id" often numbers spots, so it alone does not.
_TRACK_NAMES = {n.lower() for n in (*TRACK_ID_COLUMNS, *COLUMN_ALIASES["track_id"])} - {"id"}
#: How a refusal names each column a table lacks, and what to call it.
_COLUMN_WORDS = {
    "frame": ("frame", "frame or t (0-based)"),
    "y_px": ("y", "y or y_px (pixels, 0-based, the row)"),
    "x_px": ("x", "x or x_px (pixels, 0-based)"),
    "track_id": ("track", "track_id or track"),
}


def read_columns_as(
    columns: Sequence[Any], wanted: Sequence[str], *, what: str = "The table"
) -> dict[str, str]:
    """Which column of a table to read as each ``wanted`` name: ``{column: name}`` to rename.

    A column of the exact name is read as itself; otherwise the first of
    :data:`COLUMN_ALIASES` present in any letter case. Raises one line naming
    what is missing, or two columns that could each be one quantity.
    """
    names = [str(c) for c in columns]
    taken = {n for n in names if n in wanted}
    renames: dict[str, str] = {}
    missing: list[str] = []
    for want in wanted:
        if want in names:
            continue
        pick = None
        for alias in COLUMN_ALIASES.get(want, (want,)):
            hits = [n for n in names if n.strip().lower() == alias and n not in taken]
            if len(hits) > 1:
                raise ValueError(
                    f"{what} has columns {hits[0]!r} and {hits[1]!r}, which could each be "
                    f"{_COLUMN_WORDS.get(want, (want,))[0]}; rename one."
                )
            if hits:
                pick = hits[0]
                break
        if pick is None:
            missing.append(want)
        else:
            renames[pick] = want
            taken.add(pick)
    if missing:
        roles = [_COLUMN_WORDS.get(m, (m, m))[0] for m in missing]
        hints = [_COLUMN_WORDS.get(m, (m, m))[1] for m in missing]
        said = roles[0] if len(roles) == 1 else ", ".join(roles[:-1]) + " or " + roles[-1]
        raise ValueError(f"{what} has no {said} column; name {'it' if len(roles) == 1 else 'them'} "
                         f"{'; '.join(hints)}.")
    return renames


def columns_read_text(renames: Mapping[str, str]) -> str:
    """``x as x_px, t as frame``: what a reply says it read each renamed column as."""
    return ", ".join(f"{column} as {name}" for column, name in renames.items())


#: The supplied positions must sit at least this far above background, as the
#: median over all points of the 3 x 3 mean around each point, in noise units
#: of one pixel. mtrack's own detections measure 8.2 on the demo neuron movie,
#: 3.3 to 19 on five synthetic presets and 2.0 on the low_snr preset; positions
#: on background (x and y swapped, or random) measure -0.01 to 0.1.
MIN_SIGNAL_NOISE_UNITS = 1.0
#: An alternative reading (x and y swapped, one frame earlier, one frame later)
#: that beats the supplied one by this factor means the table is misread.
ALTERNATIVE_MARGIN = 1.25
#: Fewer observed points than this and the signal check is not run; its
#: median would rest on too few samples to refuse anything. Five is the
#: shortest track mtrack measures by default.
MIN_POINTS_FOR_CHECK = 5
#: Largest number of points sampled for the signal check.
MAX_POINTS_FOR_CHECK = 20_000
#: A file pixel size differing from the movie's by more than this fraction is
#: refused: the tracks were made on another image or another calibration.
PIXEL_SIZE_TOLERANCE = 0.01
#: Largest tracks file read, in bytes.
MAX_TRACKS_FILE_BYTES = 1_600_000_000


class PositionCheckError(ValueError):
    """Supplied positions do not fit the image; the message says what to fix."""


# --------------------------------------------------------------------------
# F1: positions against the image
# --------------------------------------------------------------------------


def _frame_stats(frame: np.ndarray) -> tuple[float, float]:
    sample = frame[:: max(1, frame.shape[0] // 256), :: max(1, frame.shape[1] // 256)]
    sample = sample.astype(np.float64, copy=False).ravel()
    median = float(np.median(sample))
    mad = float(np.median(np.abs(sample - median))) * 1.4826
    if not math.isfinite(mad) or mad <= 0:
        spread = float(np.std(sample))
        mad = spread if spread > 0 else 1.0
    return median, mad


def _signal_at(
    frames: np.ndarray,
    stats: dict[int, tuple[float, float]],
    frame_idx: np.ndarray,
    y: np.ndarray,
    x: np.ndarray,
) -> tuple[Optional[float], int]:
    """Median 3 x 3 signal at the points in noise units, and how many counted."""
    n_frames, height, width = frames.shape
    yi = np.rint(y).astype(np.int64)
    xi = np.rint(x).astype(np.int64)
    ok = (
        (frame_idx >= 0) & (frame_idx < n_frames)
        & (yi >= 0) & (yi < height) & (xi >= 0) & (xi < width)
    )
    if ok.sum() < MIN_POINTS_FOR_CHECK:
        return None, int(ok.sum())
    values = np.empty(int(ok.sum()), dtype=np.float64)
    for out_index, (f, r, c) in enumerate(zip(frame_idx[ok], yi[ok], xi[ok])):
        f = int(f)
        if f not in stats:
            stats[f] = _frame_stats(frames[f])
        median, noise = stats[f]
        patch = frames[f, max(0, r - 1): r + 2, max(0, c - 1): c + 2]
        values[out_index] = (float(np.mean(patch)) - median) / noise
    return float(np.median(values)), int(ok.sum())


def check_positions_on_image(
    frames: np.ndarray,
    frame_idx: Sequence[int] | np.ndarray,
    y_px: Sequence[float] | np.ndarray,
    x_px: Sequence[float] | np.ndarray,
    *,
    what: str = "detections",
    raise_on_failure: bool = True,
) -> dict[str, Any]:
    """Measure whether supplied positions sit on signal, and refuse if not.

    ``frames`` is the ``(T, Y, X)`` stack the positions refer to (mtrack uses
    its background-subtracted frames); ``frame_idx`` indexes its first axis.
    The supplied reading is compared with three wrong readings a table can
    carry unnoticed: x and y swapped, and every frame one too late or one too
    early (a 1-based table). Returns the measured numbers; raises
    :class:`PositionCheckError` with one sentence naming the likely cause and
    the fix when the supplied reading is below :data:`MIN_SIGNAL_NOISE_UNITS`
    or an alternative beats it by :data:`ALTERNATIVE_MARGIN`.
    """
    frames = np.asarray(frames)
    f = np.asarray(frame_idx, dtype=np.int64)
    y = np.asarray(y_px, dtype=np.float64)
    x = np.asarray(x_px, dtype=np.float64)
    record: dict[str, Any] = {
        "what": what,
        "unit": "median of the 3 x 3 mean at each point minus the frame median, "
        "in robust noise units of one pixel",
        "n_points": int(f.size),
        "min_signal": MIN_SIGNAL_NOISE_UNITS,
        "alternative_margin": ALTERNATIVE_MARGIN,
    }
    if frames.ndim != 3 or f.size < MIN_POINTS_FOR_CHECK:
        record["status"] = "not_run_too_few_points"
        return record
    if f.size > MAX_POINTS_FOR_CHECK:
        pick = np.random.default_rng(0).choice(f.size, MAX_POINTS_FOR_CHECK, replace=False)
        pick.sort()
        f, y, x = f[pick], y[pick], x[pick]
        record["n_points_sampled"] = int(MAX_POINTS_FOR_CHECK)
    stats: dict[int, tuple[float, float]] = {}
    given, _ = _signal_at(frames, stats, f, y, x)
    alternatives = {
        "x_y_swapped": _signal_at(frames, stats, f, x, y),
        "one_frame_later": _signal_at(frames, stats, f + 1, y, x),
        "one_frame_earlier": _signal_at(frames, stats, f - 1, y, x),
    }
    record["signal_as_given"] = None if given is None else round(given, 3)
    record["signal_alternatives"] = {
        name: (None if value is None else round(value, 3))
        for name, (value, _n) in alternatives.items()
    }
    if given is None:
        record["status"] = "not_run_too_few_points"
        return record
    best_name, best_value = None, None
    for name, (value, count) in alternatives.items():
        # A swap that throws most points off a non-square image is no rival.
        if value is None or count < 0.5 * f.size:
            continue
        if best_value is None or value > best_value:
            best_name, best_value = name, value
    problem: Optional[str] = None
    if (
        best_value is not None
        and best_value >= MIN_SIGNAL_NOISE_UNITS
        and best_value > ALTERNATIVE_MARGIN * max(given, 0.0)
    ):
        fix = {
            "x_y_swapped": (
                "x and y look swapped; mtrack reads y_px as the row and x_px as "
                "the column, so swap those two columns"
            ),
            "one_frame_later": (
                "the frames look one too early; check the frame numbering and "
                "add 1 to frame"
            ),
            "one_frame_earlier": (
                "the frames look numbered from 1; mtrack reads 0-based source "
                "frames, so subtract 1 from frame"
            ),
        }[best_name]
        problem = (
            f"The supplied {what} fit the image better another way: {fix} "
            f"(signal {given:.1f} as given, {best_value:.1f} "
            f"{best_name.replace('_', ' ')}). Nothing was measured."
        )
        record["status"] = "refused_better_alternative"
        record["better_alternative"] = best_name
    elif given < MIN_SIGNAL_NOISE_UNITS:
        problem = (
            f"The supplied {what} sit on background, not on comets (signal "
            f"{given:.1f} noise units, at least {MIN_SIGNAL_NOISE_UNITS:g} "
            "needed); check they were made on this movie, in pixels, with y as "
            "the row. Nothing was measured."
        )
        record["status"] = "refused_off_signal"
    else:
        record["status"] = "passed"
    if problem is not None:
        record["message"] = problem
        if raise_on_failure:
            raise PositionCheckError(problem)
    return record


# --------------------------------------------------------------------------
# F3: a track table passed as detections
# --------------------------------------------------------------------------


def refuse_track_table_as_detections(columns: Sequence[str]) -> None:
    """Refuse a detections table that carries links or gap-filled rows."""
    names = [str(c) for c in columns]
    links = [c for c in names if c.strip().lower() in _TRACK_NAMES]
    if links:
        raise ValueError(
            f"This table has track ids ({links[0]}), so it holds tracks, not "
            "detections; import it with `mtrack import-tracks MOVIE FILE "
            "--tracker-name NAME` to keep its links. "
            "Passed as detections it would be relinked and its gap-filled rows "
            "counted as comets."
        )
    if "gap" in names:
        raise ValueError(
            "This table has a gap column, so it came from a tracker and some "
            "rows are gap-filled guesses; import it with `mtrack import-tracks`, "
            "or drop the gap rows and the gap column first."
        )


# --------------------------------------------------------------------------
# reading tracks
# --------------------------------------------------------------------------


def _file_record(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    total = 0
    if path.is_dir():
        for child in sorted(p for p in path.rglob("*") if p.is_file()):
            rel = child.relative_to(path).as_posix().encode("utf-8")
            digest.update(len(rel).to_bytes(4, "big") + rel)
            data = child.read_bytes()
            total += len(data)
            digest.update(len(data).to_bytes(8, "big") + data)
    else:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                total += len(block)
                digest.update(block)
    return {"filename": path.name, "sha256": digest.hexdigest(), "bytes": int(total)}


def detect_tracks_format(path: str | os.PathLike[str]) -> str:
    """Name the track format of ``path`` from its name and first bytes."""
    p = Path(os.fspath(path))
    lower = p.name.lower()
    if p.is_dir() and (p / "res_track.txt").is_file():
        return "ctc"
    if p.is_dir() or lower.endswith((".geff", ".zarr", ".geff.zarr")):
        return "geff"
    if lower.endswith(".xml"):
        return "trackmate-xml"
    if lower.endswith(".csv"):
        return "csv"
    raise ValueError(
        f"Cannot tell the track format of {p.name!r} from its name; pass "
        "--format csv, trackmate-xml or geff."
    )


def chains_from_graph(
    frames: np.ndarray, edges: np.ndarray
) -> tuple[np.ndarray, dict[str, int]]:
    """Cut a track graph into linear tracks; return a track id per node.

    ``frames`` holds each node's frame; ``edges`` is ``(E, 2)`` node indices.
    An edge is kept when its earlier node has one successor and its later node
    one predecessor; at a split or merge every branch starts a new track.
    Nodes with no kept edge are one-point tracks.
    """
    n = int(frames.size)
    edges = np.asarray(edges, dtype=np.int64).reshape(-1, 2)
    if edges.size:
        a, b = edges[:, 0], edges[:, 1]
        same = frames[a] == frames[b]
        if same.any():
            k = int(np.flatnonzero(same)[0])
            raise ValueError(
                f"edge {k} joins two points on the same frame ({int(frames[a[k]])}); "
                "a track link must go from one frame to a later one."
            )
        src = np.where(frames[a] < frames[b], a, b)
        dst = np.where(frames[a] < frames[b], b, a)
    else:
        src = dst = np.zeros(0, dtype=np.int64)
    out_deg = np.bincount(src, minlength=n)
    in_deg = np.bincount(dst, minlength=n)
    keep = (out_deg[src] == 1) & (in_deg[dst] == 1)
    nxt = np.full(n, -1, dtype=np.int64)
    has_prev = np.zeros(n, dtype=bool)
    nxt[src[keep]] = dst[keep]
    has_prev[dst[keep]] = True
    track = np.full(n, -1, dtype=np.int64)
    starts = np.flatnonzero(~has_prev)
    starts = starts[np.lexsort((starts, frames[starts]))]
    for tid, node in enumerate(starts):
        while node >= 0 and track[node] < 0:
            track[node] = tid
            node = nxt[node]
    return track, {
        "n_splits_cut": int((out_deg > 1).sum()),
        "n_merges_cut": int((in_deg > 1).sum()),
        "n_edges": int(edges.shape[0]),
    }


def _length_scale_to_px(
    unit: Optional[str], file_px_um: Optional[float], movie_px_um: Optional[float],
    what: str,
) -> tuple[float, dict[str, Any]]:
    """Multiplier turning file lengths into movie pixels, with its record."""
    from .datasets import _PIXEL_UNITS  # noqa: PLC0415
    from .io import _length_to_um  # noqa: PLC0415

    record: dict[str, Any] = {"declared_space_unit": unit}
    if (unit or "").strip().lower() in _PIXEL_UNITS:
        record["coordinates"] = "pixels"
        if file_px_um is not None and movie_px_um is not None:
            _check_pixel_size(file_px_um, movie_px_um, what)
        return 1.0, record
    unit_um = _length_to_um(1.0, unit)
    if unit_um is None:
        raise ValueError(
            f"{what} gives positions in {unit!r}, which mtrack cannot convert; "
            "export the tracks in pixels or micrometres."
        )
    px = file_px_um if file_px_um is not None else movie_px_um
    if px is None:
        raise ValueError(
            f"{what} gives positions in {unit}, and neither the file nor the "
            "movie has a confirmed pixel size; pass --pixel-size-um so they can "
            "be converted to pixels."
        )
    if file_px_um is not None and movie_px_um is not None:
        _check_pixel_size(file_px_um, movie_px_um, what)
    record["coordinates"] = "physical"
    record["pixel_size_um_used"] = float(px)
    record["pixel_size_from"] = "file" if file_px_um is not None else "movie"
    return float(unit_um) / float(px), record


def _check_pixel_size(file_px_um: float, movie_px_um: float, what: str) -> None:
    if abs(file_px_um - movie_px_um) > PIXEL_SIZE_TOLERANCE * movie_px_um:
        raise ValueError(
            f"{what} was made at {file_px_um:.4g} µm per pixel and the movie is "
            f"{movie_px_um:.4g} µm per pixel; they must agree within 1%. Re-export "
            "the tracks from this movie, or pass the right --pixel-size-um."
        )


def _read_trackmate_xml(
    path: Path, *, shape_tyx: tuple[int, int, int], movie_px_um: Optional[float],
    movie_dt_s: Optional[float] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    from .datasets import _parse_xml_file  # noqa: PLC0415

    root = _parse_xml_file(path)
    what = f"TrackMate file {path.name!r}"
    record: dict[str, Any] = {"format": "trackmate-xml"}
    if root.tag == "Tracks":
        record["variant"] = "simplified-export"
        scale, unit_record = _length_scale_to_px(
            root.get("spaceUnits"), None, movie_px_um, what
        )
        record.update(unit_record)
        rows = []
        for tid, particle in enumerate(root.iter("particle")):
            for det in particle.iter("detection"):
                who = f"{what}: a detection of particle {tid}"
                rows.append(
                    (tid, _whole(det.get("t"), what, "t"),
                     _xml_number(det, "y", who) * scale, _xml_number(det, "x", who) * scale,
                     _xml_number(det, "z", who, default=0.0) * scale)
                )
        table = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px", "z_px"])
        record.update({"n_splits_cut": 0, "n_merges_cut": 0})
        # A script that never calls model.setPhysicalUnits leaves the label at
        # "pixels" on positions TrackMate computed in micrometres, and this export,
        # unlike a session, carries no pixel width. Positions that reach over half
        # of the movie's field in micrometres, and not past its edge, are read as
        # micrometres: as pixels they would all sit in one corner. The check on
        # the image, which runs next, still judges the reading.
        if (unit_record.get("coordinates") == "pixels" and movie_px_um and movie_px_um < 0.5
                and len(table)):
            fov = (shape_tyx[1] * movie_px_um, shape_tyx[2] * movie_px_um)
            top = (table["y_px"].max(), table["x_px"].max())
            if all(0.5 * f < m <= f for m, f in zip(top, fov)):
                table[["y_px", "x_px", "z_px"]] /= movie_px_um
                record.update(coordinates="calibrated_units", pixel_size_um_used=float(movie_px_um),
                              pixel_size_from="movie")
        return table, record
    if root.tag != "TrackMate":
        raise ValueError(
            f"{what} has root <{root.tag}>; expected a TrackMate session "
            "(<TrackMate>) or the tracks export (<Tracks>)."
        )
    record["variant"] = "session"
    record["trackmate_version"] = root.get("version")
    model = root.find("Model")
    if model is None:
        raise ValueError(f"{what} has no <Model>; save the TrackMate session again.")
    image = root.find("./Settings/ImageData")
    file_px: Optional[float] = None
    unit = model.get("spatialunits")
    if image is not None:
        from .io import _length_to_um  # noqa: PLC0415

        dims = {
            key: image.get(key) for key in ("width", "height", "nframes", "nslices")
        }
        expected = {"width": shape_tyx[2], "height": shape_tyx[1], "nframes": shape_tyx[0]}
        for key, want in expected.items():
            value = dims.get(key)
            if value is not None and int(float(value)) not in (0, want):
                raise ValueError(
                    f"{what} was made on an image with {key} {int(float(value))}, "
                    f"and this movie has {want}; open the movie the tracks came from."
                )
        if dims.get("nslices") not in (None, "0", "1"):
            raise ValueError(
                f"{what} was made on a 3-D stack ({dims['nslices']} slices); mtrack "
                "reads 2-D tracks. Track a projection or one plane in TrackMate."
            )
        if image.get("pixelwidth") is not None:
            file_px = _length_to_um(float(image.get("pixelwidth")), unit)
            height_px = image.get("pixelheight")
            if height_px is not None and not math.isclose(
                float(height_px), float(image.get("pixelwidth")), rel_tol=1e-6
            ):
                raise ValueError(
                    f"{what} has pixels {image.get('pixelwidth')} wide and "
                    f"{height_px} high; mtrack reads square pixels only. Calibrate "
                    "the image with square pixels in Fiji and track again."
                )
        record["image_filename"] = image.get("filename")
        # The session's own frame interval, in the model's time unit; a
        # session made at another interval than the movie's is refused, as a
        # pixel size is (an uncalibrated session says "frame" and is skipped).
        from .io import _time_to_s  # noqa: PLC0415

        interval = image.get("timeinterval")
        file_dt = None if interval is None else _time_to_s(float(interval), model.get("timeunits"))
        if file_dt is not None and file_dt > 0:
            record["frame_interval_s_in_file"] = float(file_dt)
            if movie_dt_s is not None and abs(file_dt - movie_dt_s) > PIXEL_SIZE_TOLERANCE * movie_dt_s:
                raise ValueError(
                    f"{what} was made at {file_dt:.4g} s per frame and the movie is "
                    f"{movie_dt_s:.4g} s per frame; they must agree within 1%. Re-export the "
                    "tracks from this movie, or pass the right --frame-interval-s."
                )
    scale, unit_record = _length_scale_to_px(unit, file_px, movie_px_um, what)
    raw_width = None if image is None or image.get("pixelwidth") is None else float(image.get("pixelwidth"))
    if unit_record.get("coordinates") == "pixels" and raw_width is not None and not math.isclose(raw_width, 1.0, rel_tol=1e-9):
        # TrackMate computes positions in the image's calibrated units; the
        # model's unit label is whatever the GUI or a script set. A headless
        # save keeps the label "pixels" while positions are in micrometres,
        # so the label alone would read them 1/pixelwidth times too small.
        scale = 1.0 / raw_width
        unit_record["coordinates"] = "calibrated_units"
        unit_record["pixelwidth_used"] = raw_width
        if movie_px_um is not None:
            _check_pixel_size(raw_width, movie_px_um, what)
    record.update(unit_record)
    ids: list[str] = []
    saved_ids: list[Optional[str]] = []
    rows = []
    visible: list[bool] = []
    for frame_el in model.findall("./AllSpots/SpotsInFrame"):
        for spot in frame_el.findall("Spot"):
            ids.append(spot.get("ID"))
            saved_ids.append(spot.get("MTRACK_TRACK_ID"))
            visible.append(spot.get("VISIBILITY", "1") != "0")
            who = f"{what}: spot {spot.get('ID')}"
            rows.append(
                (
                    _whole(spot.get("FRAME", frame_el.get("frame")), what, "FRAME"),
                    _xml_number(spot, "POSITION_Y", who) * scale,
                    _xml_number(spot, "POSITION_X", who) * scale,
                    _xml_number(spot, "POSITION_Z", who, default=0.0) * scale,
                )
            )
    index = {sid: i for i, sid in enumerate(ids)}
    if len(index) != len(ids):
        raise ValueError(f"{what} repeats a spot ID.")
    keep: Optional[set[str]] = None
    filtered = model.find("./FilteredTracks")
    if filtered is not None:
        keep = {t.get("TRACK_ID") for t in filtered.findall("TrackID")}
    edges = []
    in_track = np.zeros(len(ids), dtype=bool)
    all_tracks = model.findall("./AllTracks/Track")
    for track in all_tracks:
        if keep is not None and track.get("TRACK_ID") not in keep:
            continue
        for edge in track.findall("Edge"):
            try:
                a = index[edge.get("SPOT_SOURCE_ID")]
                b = index[edge.get("SPOT_TARGET_ID")]
            except KeyError:
                raise ValueError(
                    f"{what}: track {track.get('TRACK_ID')} links a spot that is "
                    "not in the file."
                ) from None
            edges.append((a, b))
            in_track[a] = in_track[b] = True
    frames = np.asarray([r[0] for r in rows], dtype=np.int64)
    track_ids, cut = chains_from_graph(frames, np.asarray(edges, dtype=np.int64))
    original_ids = None
    if saved_ids and all(value is not None for value in saved_ids):
        try:
            candidates = [_whole(value, what, "MTRACK_TRACK_ID") for value in saved_ids]
        except ValueError:
            candidates = []
        if candidates:
            pairs = pd.DataFrame({"chain": track_ids, "original": candidates}).drop_duplicates()
            if not (pairs["chain"].duplicated().any() or pairs["original"].duplicated().any()):
                original_ids = candidates

    if not edges and original_ids is None:
        # A session saved after detection holds spots and no links (the
        # project's own LabelImage.xml is one). Read as one-point tracks it
        # made a reply about "linked tracks" that were never linked.
        if not ids:
            raise ValueError(
                f"{what} holds no spots; run the detector in TrackMate and save the session again."
            )
        if all_tracks and keep is not None and not any(t.get("TRACK_ID") in keep for t in all_tracks):
            raise ValueError(
                f"{what} holds {len(all_tracks)} tracks and a track filter removed all of them; "
                "loosen the filter in TrackMate and save the session again."
            )
        if all_tracks:
            raise ValueError(f"{what} holds {len(all_tracks)} tracks and none has a link between two spots.")
        raise ValueError(
            f"{what} has {len(ids)} spots and no tracks; run the tracking step in "
            "TrackMate and save the session again."
        )
    record.update(cut)
    table = pd.DataFrame(rows, columns=["frame", "y_px", "x_px", "z_px"])
    table.insert(0, "track_id", original_ids if original_ids is not None else track_ids)
    # Visible spots outside every kept track stay in as one-point tracks:
    # they are detections, so QC's crowding checks count them, and the track
    # length filter leaves them out of every rate. Spots TrackMate's own spot
    # filters hid (VISIBILITY 0) are dropped.
    keep_rows = in_track | np.asarray(visible, dtype=bool)
    record["n_spots_outside_tracks"] = int((keep_rows & ~in_track).sum())
    record["n_hidden_spots_dropped"] = int((~keep_rows).sum())
    return table.loc[keep_rows].reset_index(drop=True), record


def _xml_number(element: Any, name: str, who: str, *, default: Optional[float] = None) -> float:
    """A finite number from an attribute, or a sentence naming the element and the attribute."""
    value = element.get(name)
    if default is not None and not value:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{who} has {name} {value!r}, which is not a number.") from None
    if not math.isfinite(number):
        raise ValueError(f"{who} has {name} {value!r}, which is not a finite number.")
    return number


def _whole(value: Any, what: str, name: str) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = float("nan")
    if not math.isfinite(number) or number != round(number) or number < 0:
        raise ValueError(f"{what}: {name} {value!r} is not a 0-based frame number.")
    return int(round(number))


def _read_geff(
    path: Path, *, movie_px_um: Optional[float], movie_dt_s: Optional[float]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    try:
        import geff  # noqa: PLC0415
    except ImportError:
        raise ValueError(
            "Reading GEFF needs the geff package (MIT): pip install geff. "
            "Or export the tracks as CSV with track_id, frame, y_px, x_px."
        ) from None
    what = f"GEFF {path.name!r}"
    graph, metadata = geff.read(str(path), backend="networkx")
    axes = list(metadata.axes or [])
    by_type: dict[str, list[Any]] = {}
    for axis in axes:
        by_type.setdefault(str(axis.type), []).append(axis)
    names = {str(axis.name): axis for axis in axes}
    time_axes = by_type.get("time", [])
    space = by_type.get("space", [])
    if len(time_axes) != 1:
        raise ValueError(f"{what} needs exactly one time axis; it has {len(time_axes)}.")
    if {"y", "x"} - set(names) or len(space) != 2:
        raise ValueError(
            f"{what} needs two space axes named y and x (2-D tracks); it has "
            f"{', '.join(str(a.name) for a in space) or 'none'}."
        )
    t_axis, y_axis, x_axis = time_axes[0], names["y"], names["x"]
    record: dict[str, Any] = {
        "format": "geff",
        "geff_version": metadata.geff_version,
        "axis_names": [str(a.name) for a in axes],
    }
    units = {str(y_axis.unit) if y_axis.unit else None, str(x_axis.unit) if x_axis.unit else None}
    if len(units) != 1:
        raise ValueError(f"{what} gives y and x different units ({sorted(map(str, units))}).")
    for axis in (t_axis, y_axis, x_axis):
        offset = getattr(axis, "offset", None)
        if offset not in (None, 0, 0.0):
            raise ValueError(
                f"{what} shifts axis {axis.name} by an offset of {offset}; mtrack "
                "reads positions without a transform. Write the shifted values "
                "into the positions and drop the offset."
            )
    from .datasets import _PIXEL_UNITS  # noqa: PLC0415

    unit = units.pop()
    scales = [
        (getattr(a, "scale", None), getattr(a, "scaled_unit", None)) for a in (y_axis, x_axis)
    ]
    if scales[0] != scales[1]:
        raise ValueError(f"{what} scales y and x differently ({scales}); mtrack reads square pixels only.")
    file_px = None
    scale_attr, scaled_unit = scales[0]
    if scale_attr is not None:
        if (unit or "").strip().lower() not in _PIXEL_UNITS or not scaled_unit:
            raise ValueError(
                f"{what} gives a space scale on {unit!r} coordinates; mtrack reads "
                "a scale only as the pixel size of pixel coordinates. Write the "
                "positions in pixels or micrometres without a scale."
            )
        from .io import _length_to_um  # noqa: PLC0415

        file_px = _length_to_um(float(scale_attr), scaled_unit)
        if file_px is None:
            raise ValueError(f"{what}: scaled unit {scaled_unit!r} is not a length mtrack converts.")
    scale, unit_record = _length_scale_to_px(unit, file_px, movie_px_um, what)
    record.update(unit_record)
    nodes = list(graph.nodes)
    index = {node: i for i, node in enumerate(nodes)}
    t_raw = np.asarray([graph.nodes[n][t_axis.name] for n in nodes], dtype=float)
    t_unit = (str(t_axis.unit) if t_axis.unit else "").strip().lower()
    t_scale, t_scaled_unit = getattr(t_axis, "scale", None), getattr(t_axis, "scaled_unit", None)
    if t_scale is not None and t_scaled_unit:
        # A scaled time axis: one unit of t lasts `scale` scaled units, so the
        # file may hold every second frame of the movie. Times that do not
        # fall on the movie's frames are refused below.
        from .io import _time_to_s  # noqa: PLC0415

        step_s = _time_to_s(float(t_scale), t_scaled_unit)
        if step_s is None or not step_s > 0:
            raise ValueError(f"{what}: time scale {t_scale!r} {t_scaled_unit!r} is not a time mtrack converts.")
        if movie_dt_s is None:
            raise ValueError(
                f"{what} says one time step lasts {step_s:g} s, and the movie has no "
                "frame interval to compare; give --frame-interval-s."
            )
        t_frames = t_raw * step_s / movie_dt_s
        record["time_unit"] = f"{step_s:g} s per step"
    elif t_unit in ("", "frame", "frames", "none"):
        t_frames = t_raw
        record["time_unit"] = "frames"
    else:
        from .io import _time_to_s  # noqa: PLC0415

        unit_s = _time_to_s(1.0, t_axis.unit)
        if unit_s is None or movie_dt_s is None:
            raise ValueError(
                f"{what} gives time in {t_axis.unit!r}; mtrack needs frame numbers "
                "or a time unit and a confirmed frame interval (--frame-interval-s)."
            )
        t_frames = t_raw * unit_s / movie_dt_s
        record["time_unit"] = str(t_axis.unit)
    if not np.all(np.isfinite(t_frames)) or np.any(np.abs(t_frames - np.rint(t_frames)) > 1e-3):
        raise ValueError(
            f"{what}: time values do not fall on whole frames; check the time axis "
            "unit and the frame interval."
        )
    frames = np.rint(t_frames).astype(np.int64)
    ys = np.asarray([graph.nodes[n][y_axis.name] for n in nodes], dtype=float) * scale
    xs = np.asarray([graph.nodes[n][x_axis.name] for n in nodes], dtype=float) * scale
    edges = np.asarray([(index[u], index[v]) for u, v in graph.edges], dtype=np.int64)
    track_ids, cut = chains_from_graph(frames, edges)
    record.update(cut)
    table = pd.DataFrame({"track_id": track_ids, "frame": frames, "y_px": ys, "x_px": xs})
    return table, record


#: TrackMate's spot table: mtrack's trackmate-csv export, or the Spots table
#: TrackMate itself exports, which repeats the header as names, short names
#: and units in its first rows.
TRACKMATE_SPOT_COLUMNS = ("TRACK_ID", "FRAME", "POSITION_X", "POSITION_Y")
#: A napari Tracks layer saved as CSV: ``mtrack export --to napari``.
NAPARI_TRACK_COLUMNS = ("track_id", "t", "y", "x")
TRACK_CSV_COLUMNS = ("track_id", "frame", "y_px", "x_px")


def _read_tracks_csv(p: Path, *, movie_px_um: Optional[float]) -> tuple[pd.DataFrame, dict[str, Any]]:
    """A tracks CSV as ``track_id, frame, y_px, x_px`` rows, with what was converted.

    Reads mtrack's own CSVs back: lines starting with ``#`` (the calibration
    lines of ``--csv`` tables) are skipped; a napari tracks CSV (``track_id, t,
    y, x``) and a TrackMate spot table (``TRACK_ID, FRAME, POSITION_X/Y`` in
    µm, divided here by the movie's pixel size) are recognised. A missing
    column is named in words, with the columns the file has.
    """
    try:
        table = pd.read_csv(p, comment="#", float_precision="round_trip", skip_blank_lines=True)
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as exc:
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise ValueError(f"{p.name!r} cannot be read as a CSV table ({first}).") from None
    table.columns = [str(c).strip() for c in table.columns]
    columns = list(table.columns)
    have = set(columns)
    record: dict[str, Any] = {"format": "csv", "coordinates": "pixels"}
    with p.open(encoding="utf-8", errors="replace") as handle:
        head = [line for _i, line in zip(range(5), handle) if line.startswith("#")]
    if any("resampled from" in line for line in head):
        # mtrack's --csv tables of a resampled movie are in its square pixels.
        record["coordinates"] = "square pixels"
    if set(TRACKMATE_SPOT_COLUMNS) <= have and not set(TRACK_CSV_COLUMNS) & have:
        frame = pd.to_numeric(table["FRAME"], errors="coerce")
        units = " ".join(str(v) for v in table.loc[frame.isna(), "POSITION_X"].tolist()).lower()
        rows = frame.notna().to_numpy()
        track = pd.to_numeric(table["TRACK_ID"], errors="coerce")
        tracked = rows & track.notna().to_numpy()
        in_pixels = "pixel" in units
        if not in_pixels and movie_px_um is None:
            raise ValueError(
                f"{p.name!r} is a TrackMate spot table with positions in µm, and the movie "
                "has no pixel size to turn them into pixels; give --pixel-size-um."
            )
        scale = 1.0 if in_pixels else float(movie_px_um)
        out = pd.DataFrame({
            "track_id": track[tracked].to_numpy(dtype=float),
            "frame": frame[tracked].to_numpy(dtype=float),
            "y_px": pd.to_numeric(table.loc[tracked, "POSITION_Y"], errors="coerce").to_numpy(dtype=float) / scale,
            "x_px": pd.to_numeric(table.loc[tracked, "POSITION_X"], errors="coerce").to_numpy(dtype=float) / scale,
        })
        if "POSITION_Z" in have:
            out["z_px"] = pd.to_numeric(table.loc[tracked, "POSITION_Z"], errors="coerce").fillna(0.0).to_numpy(dtype=float) / scale
        if out["frame"].ne(out["frame"].round()).any() or out[["y_px", "x_px"]].isna().any().any():
            raise ValueError(f"{p.name!r}: FRAME must hold whole numbers and POSITION_X/Y numbers in every row.")
        out["frame"] = out["frame"].astype(np.int64)
        record.update({
            "format": "trackmate-csv",
            "coordinates": "pixels" if in_pixels else "micrometres",
            "pixel_size_um_divided_by": None if in_pixels else scale,
            "n_header_rows_skipped": int((~rows).sum()),
            "n_untracked_spots_dropped": int((rows & ~tracked).sum()),
        })
        return out, record
    if set(NAPARI_TRACK_COLUMNS) <= have and not set(TRACK_CSV_COLUMNS[1:]) & have:
        record["variant"] = "napari"
    # track, id, t, x, y, Frame and the like are read as mtrack's names; the
    # record (and the reply) says which column was read as what.
    try:
        renames = read_columns_as(columns, TRACK_CSV_COLUMNS, what=repr(p.name))
    except ValueError as exc:
        shown = ", ".join(columns[:20]) + (" ..." if len(columns) > 20 else "")
        hint = (" TrackMate positions are in µm: mtrack reads TRACK_ID, FRAME, POSITION_X and "
                "POSITION_Y together." if "TRACK_ID" in have else "")
        raise ValueError(f"{exc} It has: {shown}.{hint}") from None
    if renames:
        table = table.rename(columns=renames)
        if record.get("variant") != "napari":
            record["columns_read_as"] = dict(renames)
    # mtrack numbers a windowed or every-Nth-frame run's frames from the first
    # analysed frame, and its comment line says which file frame each is.
    from .io import CSV_FRAME_NOTE_RE  # noqa: PLC0415

    mapping = next(
        (m for m in (CSV_FRAME_NOTE_RE.search(line) for line in head) if m), None
    )
    if mapping is not None:
        start, step = int(mapping.group(1)), int(mapping.group(2))
        frame = pd.to_numeric(table["frame"], errors="coerce")
        # Check before mapping: 6 + 2 x 0.5 is the whole frame 7.
        values = frame.to_numpy(dtype=float)
        fractional = np.isfinite(values) & (values != np.round(values))
        if fractional.any():
            row = int(np.flatnonzero(fractional)[0])
            raise ValueError(
                f"{p.name!r} row {row} has frame {values[row]:g}, which is not "
                "a whole number. Frames count the analysed frames from 0."
            )
        table["frame"] = start + step * frame
        record["frames_mapped_to_file"] = {"start": start, "step": step}
    return table, record


def _read_ctc(p: Path, *, shape_tyx: tuple[int, int, int]) -> tuple[pd.DataFrame, dict[str, Any]]:
    """A Cell Tracking Challenge result folder as track points.

    Each label's position in a frame is the centroid of its pixels in
    ``maskTTT.tif``. Tracks come from ``labels.csv`` (label -> track_id) when
    the folder has one, as ``mtrack export --to ctc`` writes; otherwise a
    label continues its parent's track when it is that parent's only child,
    and every other label starts a track.
    """
    import re as _re  # noqa: PLC0415

    import tifffile  # noqa: PLC0415

    try:
        res = np.loadtxt(p / "res_track.txt", dtype=np.int64, ndmin=2)
    except ValueError:
        raise ValueError(f"{p.name}/res_track.txt must hold four whole numbers per line (L B E P).") from None
    if res.size and res.shape[1] != 4:
        raise ValueError(f"{p.name}/res_track.txt must hold four whole numbers per line (L B E P).")
    masks = {}
    for f in p.glob("mask*.tif"):
        m = _re.fullmatch(r"mask(\d+)\.tif", f.name)
        if m:
            masks[int(m.group(1))] = f
    if not masks:
        raise ValueError(f"{p.name} has res_track.txt but no maskTTT.tif images.")
    _n, height, width = (int(v) for v in shape_tyx)
    rows: list[tuple[int, int, float, float]] = []
    for t in sorted(masks):
        lab = tifffile.imread(masks[t])
        if lab.shape != (height, width):
            raise ValueError(
                f"{masks[t].name} is {lab.shape[1]}x{lab.shape[0]} px and the movie "
                f"{width}x{height} px; export the masks from this movie."
            )
        yy, xx = np.nonzero(lab)
        if not yy.size:
            continue
        ids = lab[yy, xx].astype(np.int64)
        count = np.bincount(ids)
        sy, sx = np.bincount(ids, weights=yy), np.bincount(ids, weights=xx)
        for label in np.flatnonzero(count):
            rows.append((int(label), int(t), sy[label] / count[label], sx[label] / count[label]))
    table = pd.DataFrame(rows, columns=["label", "frame", "y_px", "x_px"])
    labels_csv = p / "labels.csv"
    if labels_csv.is_file():
        mapping = pd.read_csv(labels_csv)
        track_of = dict(zip(mapping["label"].astype(int), mapping["track_id"].astype(int)))
        source = "labels.csv"
    else:
        parent = {int(l): int(par) for l, _b, _e, par in res}
        # Every parent link, not only a chain of only children: a label with
        # two children ends the chain walk below and could hide a cycle.
        acyclic: set[int] = set()
        for label in parent:
            path: set[int] = set()
            current = label
            while current and current in parent and current not in acyclic:
                if current in path:
                    raise ValueError(
                        f"{p.name}/res_track.txt makes label {current} its own "
                        "ancestor; each parent must start before its child."
                    )
                path.add(current)
                current = parent[current]
            acyclic.update(path)
        children: dict[int, int] = {}
        for par in parent.values():
            if par:
                children[par] = children.get(par, 0) + 1
        # Follow each label up its chain of only children to the label that
        # starts the chain, whatever order the label numbers come in: a
        # parent may carry a larger number than its child (99 -> 10 -> 1).
        track_of = {}
        for label in sorted(parent):
            chain: list[int] = []
            current = label
            while current not in track_of:
                if current in chain:
                    raise ValueError(
                        f"{p.name}/res_track.txt makes label {current} its own "
                        "ancestor; each parent must start before its child."
                    )
                chain.append(current)
                par = parent[current]
                if par and children.get(par) == 1 and par in parent:
                    current = par
                else:
                    track_of[current] = current
            for member in chain:
                track_of[member] = track_of[current]
        source = "parent links"
    unknown = sorted(set(table["label"]) - set(track_of))
    if unknown:
        raise ValueError(f"label {unknown[0]} is in the masks but not in res_track.txt.")
    table["track_id"] = table["label"].map(track_of).astype(np.int64)
    out = table[["track_id", "frame", "y_px", "x_px"]].sort_values(["track_id", "frame"]).reset_index(drop=True)
    record = {"format": "ctc", "coordinates": "pixels", "positions": "centroids of the mask labels",
              "tracks_from": source, "n_labels": int(len(res)), "n_splits_cut": 0, "n_merges_cut": 0}
    return out, record


def read_tracks(
    path: str | os.PathLike[str],
    fmt: str = "auto",
    *,
    shape_tyx: tuple[int, int, int],
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    pixel_resample: Optional[dict[str, Any]] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Read another tool's tracks as source-frame, analysed-pixel point rows.

    ``pixel_resample`` is ``params.load.pixel_resample`` of a movie whose
    non-square pixels mtrack resampled: positions in the file's pixels are
    then mapped onto the square ones (a CSV mtrack wrote in square pixels
    says so in its comment lines and is left as it is).

    ``shape_tyx`` is the source movie's frame count and size; ``pixel_size_um``
    and ``frame_interval_s`` its confirmed calibration, or ``None`` when it has
    none. Returns the table (``track_id``, ``frame``, ``y_px``, ``x_px`` plus any
    measurement columns a CSV carried, gap rows removed) and a record of what
    was read and converted. Nothing is guessed: a unit, axis or image size that
    does not fit is refused with the fix.
    """
    p = Path(os.fspath(path)).expanduser()
    if not p.exists():
        raise ValueError(f"tracks file not found: {p}")
    if fmt in (None, "auto"):
        fmt = detect_tracks_format(p)
    if fmt not in TRACKS_FORMATS:
        raise ValueError(f"--format must be one of {', '.join(TRACKS_FORMATS)}; got {fmt!r}")
    if p.is_file() and p.stat().st_size > MAX_TRACKS_FILE_BYTES:
        raise ValueError(f"tracks file {p.name!r} is over {MAX_TRACKS_FILE_BYTES} bytes.")
    file_record = _file_record(p)
    if fmt == "csv":
        if p.suffix.lower() != ".csv":
            raise ValueError(f"a tracks CSV must end in .csv; got {p.name!r}")
        table, record = _read_tracks_csv(p, movie_px_um=pixel_size_um)
        columns = [str(c) for c in table.columns]
        if "gap" in columns:
            gap = table["gap"]
            if gap.dtype == object:
                gap = gap.astype(str).str.strip().str.lower().isin(("true", "1"))
            gap = gap.astype(bool).to_numpy()
            record["n_gap_rows_dropped"] = int(gap.sum())
            table = table.loc[~gap].drop(columns=["gap"]).reset_index(drop=True)
        if "det_id" in table.columns:
            # mtrack's own points CSV numbers gap rows -1; any left are hand
            # placed, and det_id is not needed to keep the links.
            table = table.drop(columns=["det_id"])
        record.update({"n_splits_cut": 0, "n_merges_cut": 0})
    elif fmt == "trackmate-xml":
        table, record = _read_trackmate_xml(p, shape_tyx=shape_tyx, movie_px_um=pixel_size_um,
                                            movie_dt_s=frame_interval_s)
    elif fmt == "ctc":
        raw_yx = (pixel_resample or {}).get("source_shape_yx")
        table, record = _read_ctc(
            p, shape_tyx=shape_tyx if not raw_yx else (shape_tyx[0], *raw_yx)
        )
    else:
        table, record = _read_geff(p, movie_px_um=pixel_size_um, movie_dt_s=frame_interval_s)
    raw_ids = table["track_id"]
    if pd.api.types.is_integer_dtype(raw_ids.dtype):
        ids = raw_ids.to_numpy(dtype=np.int64)
        bad = ids < 0
    else:
        tid = pd.to_numeric(raw_ids, errors="coerce").to_numpy(dtype=float)
        # Above 2**53 a float cannot hold every whole number, so two ids could
        # collapse into one track.
        bad = ~np.isfinite(tid) | (tid != np.round(tid)) | (tid < 0) | (tid > 2**53)
        ids = np.where(bad, 0, tid).astype(np.int64)
    if bad.any():
        raise ValueError(
            f"track_id must hold whole numbers from 0 to 2**53 in every row; row "
            f"{int(np.flatnonzero(bad)[0])} does not."
        )
    table["track_id"] = ids
    repeated = table.duplicated(["track_id", "frame"], keep="first").to_numpy()
    if repeated.any():
        row = int(np.flatnonzero(repeated)[0])
        raise ValueError(
            f"track {int(table['track_id'].iloc[row])} has two points on frame "
            f"{table['frame'].iloc[row]} (row {row}); a comet track has one point "
            "per frame. Split the track or drop the extra point."
        )
    # TrackMate's LoG detector now and then places two spots on one pixel
    # position (11 of 24,900 on the act-2 neuron movie), and the tracker puts
    # them in two tracks. One comet cannot be two observations: the point stays
    # in the longer track and leaves the other, which keeps its links around
    # the hole. More than 1% coincident points means the file is not one set
    # of tracks, and it is refused.
    coincident = table.duplicated(["frame", "y_px", "x_px"], keep=False).to_numpy()
    if coincident.any():
        if coincident.sum() > max(2, 0.01 * len(table)):
            raise ValueError(
                f"{int(coincident.sum())} points share a frame and position with a "
                "point of another track; export one set of tracks."
            )
        length = table.groupby("track_id")["frame"].transform("size").to_numpy()
        order = np.lexsort((table["track_id"].to_numpy(), -length))
        drop = np.zeros(len(table), dtype=bool)
        drop[order] = table.iloc[order].duplicated(["frame", "y_px", "x_px"], keep="first").to_numpy()
        table = table.loc[~drop].reset_index(drop=True)
        record["n_coincident_points_dropped"] = int(drop.sum())
    if "z_px" in table.columns:
        # mtrack measures in the image plane. A file whose tracks move in z
        # gets the 2-D caveat (apply_movie_density adds it); its speeds are
        # the in-plane part of the motion.
        z_range = table.groupby("track_id")["z_px"].agg(lambda z: float(z.max() - z.min()))
        record["n_tracks_moving_in_z"] = int((z_range > 1e-6).sum())
        record["largest_z_change_px"] = float(z_range.max()) if len(z_range) else 0.0
        table = table.drop(columns=["z_px"])
    # Only positions still in the file's pixels are resampled. Square pixels
    # are already the movie's; micrometres were divided by its square pixel
    # size, which gives square pixels on both axes.
    if pixel_resample and record.get("coordinates") == "pixels":
        axis = "y_px" if pixel_resample.get("axis") == "Y" else "x_px"
        table[axis] = table[axis].to_numpy(dtype=float) * float(pixel_resample["factor"])
        record["file_pixels_mapped_to_square"] = {
            "axis": pixel_resample.get("axis"), "factor": float(pixel_resample["factor"])}
    record["file"] = file_record
    record["n_points"] = int(len(table))
    record["n_tracks_supplied"] = int(table["track_id"].nunique()) if len(table) else 0
    return table, record


def points_from_tracks(
    bound: pd.DataFrame, track_ids: np.ndarray, carry: Sequence[str] = ()
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Build ``Result.points`` from bound detections and their supplied track ids.

    ``bound`` is the detections table in the pipeline's shape (analysed-frame
    indices, ``det_id``); ``track_ids`` gives each row's track. Missing frames
    inside a track are filled by linear interpolation and marked ``gap`` with
    ``det_id == -1``, as mtrack's own linker marks them, so no consumer can
    take one for an observation.
    """
    from .link import _coerce_point_dtypes  # noqa: PLC0415
    from .types import POINT_COLUMNS, empty_frame  # noqa: PLC0415

    record: dict[str, Any] = {"method": "external", "source": "external"}
    if bound.empty:
        record.update({"n_tracks": 0, "n_gap_points": 0, "max_gap_frames": 0})
        return _coerce_point_dtypes(empty_frame(POINT_COLUMNS)), record
    table = pd.DataFrame(
        {
            "track_id": np.asarray(track_ids, dtype=np.int64),
            "frame": bound["frame"].to_numpy(dtype=np.int64),
            "y_px": bound["y_px"].to_numpy(dtype=float),
            "x_px": bound["x_px"].to_numpy(dtype=float),
            "det_id": bound["det_id"].to_numpy(dtype=np.int64),
        }
    ).sort_values(["track_id", "frame"], kind="stable")
    parts = []
    steps: list[float] = []
    gap_steps: list[float] = []
    max_gap = 0
    n_gap = 0
    for tid, group in table.groupby("track_id", sort=True):
        f = group["frame"].to_numpy()
        y = group["y_px"].to_numpy()
        x = group["x_px"].to_numpy()
        part = {"track_id": [], "frame": [], "y_px": [], "x_px": [], "det_id": [], "gap": []}
        for k in range(len(f)):
            if k:
                missing = int(f[k] - f[k - 1] - 1)
                step = float(np.hypot(y[k] - y[k - 1], x[k] - x[k - 1]))
                (steps if missing == 0 else gap_steps).append(step)
                if missing > 0:
                    max_gap = max(max_gap, missing)
                    for step in range(1, missing + 1):
                        frac = step / (missing + 1)
                        part["track_id"].append(tid)
                        part["frame"].append(int(f[k - 1] + step))
                        part["y_px"].append(y[k - 1] + frac * (y[k] - y[k - 1]))
                        part["x_px"].append(x[k - 1] + frac * (x[k] - x[k - 1]))
                        part["det_id"].append(-1)
                        part["gap"].append(True)
                        n_gap += 1
            part["track_id"].append(tid)
            part["frame"].append(int(f[k]))
            part["y_px"].append(float(y[k]))
            part["x_px"].append(float(x[k]))
            part["det_id"].append(int(group["det_id"].iloc[k]))
            part["gap"].append(False)
        parts.append(pd.DataFrame(part))
    points = pd.concat(parts, ignore_index=True)
    wanted = [c for c in carry if c in bound.columns and c != "det_id"]
    if wanted:
        lookup = bound[["det_id"] + wanted]
        points = points.merge(lookup, on="det_id", how="left")
        points.loc[points["gap"].to_numpy(dtype=bool), wanted] = np.nan
        record["carry_columns"] = list(wanted)
    points = _coerce_point_dtypes(points)
    # QC compares the linking distance with the spacing of comets. Supplied
    # links have no gate, so the distance is measured from them: the longest
    # one-frame step, which is never more than the tracker's own gate. One long
    # wrong link raises it, and QC then withholds the rate, as it should.
    realised = float(max(steps)) if steps else 0.0
    record.update(
        {
            "n_tracks": int(points["track_id"].nunique()),
            "n_gap_points": int(n_gap),
            "max_gap_frames": int(max_gap),
            "linking_distance_px": realised,
            "max_distance_px": realised,
            "gate_source": "largest_supplied_one_frame_step",
            "one_frame_step_px_p99": float(np.percentile(steps, 99)) if steps else None,
            "largest_gap_step_px": float(max(gap_steps)) if gap_steps else None,
        }
    )
    return points, record


# --------------------------------------------------------------------------
# writing tracks
# --------------------------------------------------------------------------


def _source_frames(result: Any, frames: np.ndarray) -> np.ndarray:
    """Analysed-frame indices to 0-based source-file frames."""
    load = (result.params or {}).get("load") or {}
    indices = load.get("source_frame_indices")
    frames = np.asarray(frames, dtype=np.int64)
    if not indices:
        return frames
    lookup = np.asarray(indices, dtype=np.int64)
    if frames.size and (frames.min() < 0 or frames.max() >= lookup.size):
        raise ValueError(
            "result.points has a frame outside params.load.source_frame_indices; "
            "the result is inconsistent, so its frames cannot be numbered."
        )
    return lookup[frames]


def _source_interval_s(result: Any) -> float:
    """Seconds between consecutive source frames."""
    load = (result.params or {}).get("load") or {}
    indices = load.get("source_frame_indices") or []
    step = int(indices[1] - indices[0]) if len(indices) > 1 else 1
    return float(result.calib.frame_interval_s) / max(step, 1)


def observed_points(result: Any) -> pd.DataFrame:
    """Observed track points with source frames and detection measurements."""
    pts = result.points
    if pts is None or pts.empty:
        return pd.DataFrame(columns=["track_id", "frame", "y_px", "x_px"])
    if "gap" in pts:
        pts = pts[~pts["gap"].to_numpy(dtype=bool)]
    pts = pts.sort_values(["track_id", "frame"], kind="stable").reset_index(drop=True)
    # Positions go out in the movie file's pixels: a movie with non-square
    # pixels was resampled to square ones, and resampled pixel j along that
    # axis is file pixel j / factor (as mtrack.io.to_napari maps it).
    to_file = {"Y": 1.0, "X": 1.0}
    resample = ((getattr(result, "params", None) or {}).get("load") or {}).get("pixel_resample")
    if resample:
        to_file[resample["axis"]] = 1.0 / float(resample["factor"])
    out = pd.DataFrame(
        {
            "track_id": pts["track_id"].to_numpy(dtype=np.int64),
            "frame": _source_frames(result, pts["frame"].to_numpy()),
            "y_px": pts["y_px"].to_numpy(dtype=float) * to_file["Y"],
            "x_px": pts["x_px"].to_numpy(dtype=float) * to_file["X"],
        }
    )
    det = result.detections
    if det is not None and not det.empty and "det_id" in pts:
        cols = [c for c in ("intensity", "snr", "sigma_px") if c in det.columns]
        if cols:
            joined = pts[["det_id"]].merge(
                det[["det_id"] + cols].drop_duplicates("det_id"), on="det_id", how="left"
            )
            for c in cols:
                out[c] = joined[c].to_numpy(dtype=float)
    return out


def _calibrated(result: Any) -> bool:
    from .io import _csv_calibration_axes  # noqa: PLC0415

    spatial, temporal = _csv_calibration_axes(result)
    return bool(spatial and temporal)


def write_tracks_csv(result: Any, path: str | os.PathLike[str]) -> Path:
    """Observed points as ``track_id, frame, y_px, x_px`` (source frames).

    This is the table ``mtrack import-tracks --format csv`` reads, so a round
    trip gives back the same tracks. Gap-filled points are left out.
    """
    from .io import _atomic_write_bytes  # noqa: PLC0415

    table = observed_points(result)
    return _atomic_write_bytes(
        Path(path).expanduser(), table.to_csv(index=False, float_format="%.6f").encode()
    )


def write_napari_csv(result: Any, path: str | os.PathLike[str]) -> Path:
    """A napari Tracks layer as CSV: ``track_id, t, y, x`` (source frames).

    Load with ``viewer.add_tracks(numpy.loadtxt(path, delimiter=",",
    skiprows=1))`` over the raw movie. Gap-filled points are left out; napari
    draws the line across a missing frame itself.
    """
    from .io import _atomic_write_bytes  # noqa: PLC0415

    obs = observed_points(result)
    table = pd.DataFrame(
        {"track_id": obs["track_id"], "t": obs["frame"], "y": obs["y_px"], "x": obs["x_px"]}
    )
    return _atomic_write_bytes(
        Path(path).expanduser(), table.to_csv(index=False, float_format="%.6f").encode()
    )


def write_geff(result: Any, path: str | os.PathLike[str]) -> Path:
    """Tracks as a GEFF graph (zarr): nodes ``t, y, x`` in frames and pixels.

    ``t`` is the 0-based source frame. When the result is calibrated, the axes
    carry ``scale`` and ``scaled_unit`` (seconds per frame, micrometres per
    pixel), so a reader can convert. Needs the geff package.
    """
    try:
        import geff  # noqa: PLC0415
        import networkx as nx  # noqa: PLC0415
    except ImportError:
        raise ValueError("Writing GEFF needs the geff package (MIT): pip install geff.") from None
    out = Path(path).expanduser()
    if out.exists():
        raise ValueError(f"{out} exists; GEFF is a folder, so choose a new name.")
    obs = observed_points(result)
    graph = nx.DiGraph()
    previous: dict[int, int] = {}
    for node, row in enumerate(obs.itertuples(index=False)):
        attrs = {"t": int(row.frame), "y": float(row.y_px), "x": float(row.x_px),
                 "track_id": int(row.track_id)}
        graph.add_node(node, **attrs)
        tid = int(row.track_id)
        if tid in previous:
            graph.add_edge(previous[tid], node)
        previous[tid] = node
    kwargs: dict[str, Any] = {
        "axis_names": ["t", "y", "x"],
        "axis_types": ["time", "space", "space"],
        "axis_units": [None, None, None],
    }
    if _calibrated(result):
        px = float(result.calib.pixel_size_um)
        kwargs["axis_scales"] = [_source_interval_s(result), px, px]
        kwargs["scaled_units"] = ["second", "micrometer", "micrometer"]
    geff.write(graph, str(out), **kwargs)
    return out


def write_ctc(result: Any, directory: str | os.PathLike[str]) -> Path:
    """A Cell Tracking Challenge result folder that CTC tools read.

    Writes ``maskTTT.tif`` (uint16, one per source frame of the movie) with a
    disc for every observed comet, ``res_track.txt`` (``L B E P``) and
    ``labels.csv`` mapping each label to mtrack's ``track_id``. A track with
    unobserved frames is split there into labels joined by a parent link, so
    every label is present on every frame from B to E. The disc radius is
    ``max(2, round(2 * sigma_px))``; CTC positions are the disc centroids.
    """
    import tifffile  # noqa: PLC0415

    out = Path(directory).expanduser()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty; CTC results go in a new folder.")
    out.mkdir(parents=True, exist_ok=True)
    obs = observed_points(result)
    load = (result.params or {}).get("load") or {}
    height, width = _image_shape(result)
    n_source = int(load.get("source_n_frames") or (int(obs["frame"].max()) + 1 if len(obs) else 1))
    sigma = obs["sigma_px"].to_numpy(dtype=float) if "sigma_px" in obs else np.full(len(obs), np.nan)
    radius = np.where(np.isfinite(sigma), np.maximum(2, np.rint(2 * sigma)), 2).astype(int)
    labels = np.zeros(len(obs), dtype=np.int64)
    rows: list[tuple[int, int, int, int, int]] = []
    label = 0
    for tid, idx in obs.groupby("track_id", sort=True).indices.items():
        frames = obs["frame"].to_numpy()[idx]
        parent = 0
        start = 0
        for k in range(1, len(idx) + 1):
            if k == len(idx) or frames[k] != frames[k - 1] + 1:
                label += 1
                labels[idx[start:k]] = label
                rows.append((label, int(frames[start]), int(frames[k - 1]), parent, int(tid)))
                parent = label
                start = k
    if label > 65535:
        raise ValueError("more than 65,535 CTC labels; a uint16 mask cannot hold them.")
    yy, xx = np.ogrid[:height, :width]
    by_frame = obs.groupby("frame").indices
    digits = max(3, len(str(n_source - 1)))
    for f in range(n_source):
        mask = np.zeros((height, width), dtype=np.uint16)
        for i in by_frame.get(f, []):
            r = radius[i]
            cy, cx = obs["y_px"].iloc[i], obs["x_px"].iloc[i]
            y0, y1 = max(0, int(cy) - r - 1), min(height, int(cy) + r + 2)
            x0, x1 = max(0, int(cx) - r - 1), min(width, int(cx) + r + 2)
            disc = (yy[y0:y1] - cy) ** 2 + (xx[:, x0:x1] - cx) ** 2 <= r * r
            window = mask[y0:y1, x0:x1]
            window[disc & (window == 0)] = labels[i]
            if not (window == labels[i]).any():
                # Two comets closer than a disc: the later one keeps its centre
                # pixel, so every label is present on every frame of its span.
                mask[min(height - 1, int(round(cy))), min(width - 1, int(round(cx)))] = labels[i]
        expected = {int(labels[i]) for i in by_frame.get(f, [])}
        lost = expected - set(np.unique(mask).tolist())
        if lost:
            raise ValueError(
                f"frame {f} has comets closer than one pixel, so label "
                f"{min(lost)} has no pixel left in the CTC mask; a CTC mask cannot "
                "hold them. Merge or drop the duplicate tracks first."
            )
        tifffile.imwrite(out / f"mask{f:0{digits}d}.tif", mask, compression="zlib")
    (out / "res_track.txt").write_text(
        "".join(f"{l} {b} {e} {p}\n" for l, b, e, p, _t in rows), encoding="utf-8"
    )
    pd.DataFrame(rows, columns=["label", "begin", "end", "parent", "track_id"]).to_csv(
        out / "labels.csv", index=False
    )
    return out


def _image_shape(result: Any) -> tuple[int, int]:
    """The movie file's image size (before any square-pixel resample)."""
    resample = ((result.params or {}).get("load") or {}).get("pixel_resample") or {}
    if resample.get("source_shape_yx"):
        height, width = resample["source_shape_yx"]
        return int(height), int(width)
    source = result.source
    height = getattr(source, "height_px", 0)
    width = getattr(source, "width_px", 0)
    if height and width:
        return int(height), int(width)
    raise ValueError("the result does not record the image size, so masks cannot be drawn.")


def export_tracks(
    result: Any, to: str, path: str | os.PathLike[str], *,
    result_path: Optional[str | os.PathLike[str]] = None,
    movie_path: Optional[str | os.PathLike[str]] = None,
    no_movie: bool = False,
    marks: Optional[str | os.PathLike[str]] = None,
    kymographs: Sequence[str | os.PathLike[str]] = (),
) -> Path:
    """Write ``result``'s tracks in format ``to`` (one of :data:`EXPORT_FORMATS`).

    Each CSV export also gets ``X_columns.txt`` beside it (for a CTC folder
    ``D``, ``D_columns.txt``): every column, its unit and its meaning.
    """
    if to == "imagej":
        from .imagej import write_bundle

        return write_bundle(result, path, result_path=result_path, movie_path=movie_path,
                            no_movie=no_movie, marks=marks, kymographs=kymographs)
    if to == "tracks-csv":
        written = write_tracks_csv(result, path)
    elif to == "napari":
        written = write_napari_csv(result, path)
    elif to == "trackmate-csv":
        from .io import to_trackmate_csv  # noqa: PLC0415

        written = to_trackmate_csv(result, path)
    elif to == "geff":
        return write_geff(result, path)
    elif to == "ctc":
        written = write_ctc(result, path)
    else:
        raise ValueError(f"--to must be one of {', '.join(EXPORT_FORMATS)}; got {to!r}")
    write_export_columns(written, to)
    return written


def write_export_columns(written: Path, to: str) -> Path:
    """Write the column guide beside an export: ``X.csv`` -> ``X_columns.txt``."""
    from .io import _atomic_write_bytes, columns_guide_path, columns_guide_text  # noqa: PLC0415

    if to == "ctc":
        table, key = Path(written) / "labels.csv", "ctc-labels"
        name = f"{Path(written).name}/labels.csv"
    else:
        table, key, name = Path(written), to, Path(written).name
    header = [str(c) for c in pd.read_csv(table, nrows=0, comment="#").columns]
    text = columns_guide_text(
        {name: key}, title=f"Columns of {name} ({to} export of mtrack)", header={name: header}
    )
    if to == "ctc":
        text += ("res_track.txt holds one line per label: label, first frame, last frame, "
                 "parent label (CTC's L B E P).\nmaskNNN.tif holds one disc per comet, valued "
                 "by its label, in frame NNN.\n")
    return _atomic_write_bytes(columns_guide_path(written), text.encode("utf-8"))


# --------------------------------------------------------------------------
# masks: a label image against the comets
# --------------------------------------------------------------------------

#: A transposed label image that holds this many more comets in its
#: foreground (as a fraction of all comets) than the image as given means the
#: masks were saved with x and y swapped.
LABEL_TRANSPOSE_MARGIN = 0.10


def check_labels_against_points(
    labels: np.ndarray, frame: np.ndarray, y_px: np.ndarray, x_px: np.ndarray
) -> dict[str, Any]:
    """Refuse a label image whose transpose fits the comets clearly better.

    ``labels`` is YX or TYX on the movie's pixel grid; the points are observed
    comet positions (analysed frames, source pixels). Compares the share of
    comets that fall inside a mask, as given and with x and y swapped. Only a
    square image can be transposed without failing the shape check, so only a
    square one is tested. Masks that cover the whole field (a tiling) cannot be
    tested this way: every comet is inside either reading.
    """
    labels = np.asarray(labels)
    height, width = labels.shape[-2:]
    record: dict[str, Any] = {"n_points": int(len(y_px))}
    if height != width:
        record["status"] = "not_run_not_square"
        return record
    yi = np.clip(np.rint(np.asarray(y_px, dtype=float)).astype(np.int64), 0, height - 1)
    xi = np.clip(np.rint(np.asarray(x_px, dtype=float)).astype(np.int64), 0, width - 1)
    if len(y_px) < 20:
        record["status"] = "not_run_too_few_points"
        return record
    if labels.ndim == 3:
        fi = np.clip(np.asarray(frame, dtype=np.int64), 0, labels.shape[0] - 1)
        given = labels[fi, yi, xi] > 0
        swapped = labels[fi, xi, yi] > 0
    else:
        given = labels[yi, xi] > 0
        swapped = labels[xi, yi] > 0
    record["share_inside_as_given"] = round(float(given.mean()), 4)
    record["share_inside_transposed"] = round(float(swapped.mean()), 4)
    if swapped.mean() - given.mean() >= LABEL_TRANSPOSE_MARGIN:
        record["status"] = "refused_transposed"
        raise ValueError(
            "The label image looks transposed: "
            f"{100 * given.mean():.0f}% of comets fall inside a mask as given and "
            f"{100 * swapped.mean():.0f}% with x and y swapped. Save the masks "
            "with rows as y (for example numpy.transpose the array) and run again."
        )
    record["status"] = "passed"
    return record


def roi_from_labels(
    labels: np.ndarray, label_ids: Sequence[int], *, max_vertices: int = 1000
) -> list[list[list[float]]]:
    """Outline chosen labels of a YX label image as polygons for ``track(roi=...)``.

    Each connected piece of the chosen labels becomes one polygon traced along
    its pixel edges (``skimage.measure.find_contours`` at level 0.5), then
    simplified until all polygons together have at most ``max_vertices``
    vertices. A hole inside a mask is filled: the region is the outer outline.
    Restricting by a mask uses the same region code as a drawn ROI, so tracks
    that leave the region are censored, not read as catastrophes.
    """
    from skimage import measure  # noqa: PLC0415

    from .types import AnalysisRegion  # noqa: PLC0415

    labels = np.asarray(labels)
    if labels.ndim != 2 or labels.dtype.kind not in "iu":
        raise ValueError("roi_from_labels needs one YX integer label image.")
    ids = [int(i) for i in label_ids]
    missing = [i for i in ids if i <= 0 or not (labels == i).any()]
    if missing:
        raise ValueError(f"label(s) {missing} are not in the label image.")
    chosen = np.isin(labels, ids)
    pieces = measure.label(chosen, connectivity=1)
    outlines = []
    for piece in range(1, int(pieces.max()) + 1):
        padded = np.pad(pieces == piece, 1).astype(float)
        contours = measure.find_contours(padded, 0.5)
        outer = max(contours, key=len) - 1.0  # undo the padding
        outlines.append(outer)
    if len(outlines) > 64:
        raise ValueError(
            f"the chosen labels make {len(outlines)} separate pieces; at most 64 "
            "regions are accepted. Choose fewer labels or merge pieces first."
        )
    tolerance = 0.5
    while True:
        polygons = [measure.approximate_polygon(o, tolerance)[:-1] for o in outlines]
        if sum(len(p) for p in polygons) <= max_vertices:
            break
        tolerance *= 1.5
    spec = [[[float(y), float(x)] for y, x in polygon] for polygon in polygons]
    AnalysisRegion.from_spec(spec)  # refuses a self-crossing outline with the reason
    return spec


def merge_close_spots(
    frames: np.ndarray,
    y_px: np.ndarray,
    x_px: np.ndarray,
    rank: np.ndarray,
    within_px: float,
) -> np.ndarray:
    """Which supplied spots survive when spots closer than ``within_px`` merge.

    In each frame the spot with the highest ``rank`` is kept and every spot
    closer than ``within_px`` to it is dropped; then the highest of those left,
    and so on. A detector that marks one comet two or three times along its
    tail leaves one spot per comet. A missing rank counts as the lowest; equal
    ranks keep the earlier row. Returns a boolean mask over the rows.
    """
    from scipy.spatial import cKDTree  # noqa: PLC0415

    frames = np.asarray(frames, dtype=np.int64)
    y_px = np.asarray(y_px, dtype=float)
    x_px = np.asarray(x_px, dtype=float)
    rank = np.asarray(rank, dtype=float)
    rank = np.where(np.isfinite(rank), rank, -np.inf)
    keep = np.ones(len(frames), dtype=bool)
    radius = float(within_px)
    for frame in np.unique(frames):
        rows = np.flatnonzero(frames == frame)
        if rows.size < 2:
            continue
        points = np.c_[y_px[rows], x_px[rows]]
        tree = cKDTree(points)
        alive = np.ones(rows.size, dtype=bool)
        # Highest rank first; lexsort's last key is the primary one.
        for i in np.lexsort((rows, -rank[rows])):
            if not alive[i]:
                continue
            near = np.asarray(tree.query_ball_point(points[i], radius), dtype=np.int64)
            near = near[near != i]
            if near.size:
                gap = np.hypot(*(points[near] - points[i]).T)
                alive[near[gap < radius]] = False
        keep[rows] = alive
    return keep


# --------------------------------------------------------------------------
# supplied tracks against the movie's own comets: coverage and crowding
# --------------------------------------------------------------------------

#: A supplied point and an mtrack comet in the same frame are one comet when
#: they lie within this many pixels, paired one to one (the benchmark's
#: detection rule on simulated movies).
COVERAGE_RADIUS_PX = 2.0

#: The benchmark's track rule: whole tracks paired one to one by the ISBI 2012
#: Particle Tracking Challenge assignment, positions within 5 px.
TRACK_MATCH_RULE = "paired one to one by the ISBI 2012 track rule, within 5 px"


def _pairs_within(a: np.ndarray, b: np.ndarray, radius: float) -> int:
    """How many of ``a`` pair one to one with ``b`` within ``radius`` px."""
    from scipy.optimize import linear_sum_assignment  # noqa: PLC0415
    from scipy.spatial import cKDTree  # noqa: PLC0415

    if not len(a) or not len(b):
        return 0
    near = cKDTree(a).sparse_distance_matrix(cKDTree(b), radius, output_type="coo_matrix")
    if near.nnz == 0:
        return 0
    rows = np.unique(near.row)
    cols = np.unique(near.col)
    cost = np.full((len(rows), len(cols)), 1e6)
    cost[np.searchsorted(rows, near.row), np.searchsorted(cols, near.col)] = near.data
    i, j = linear_sum_assignment(cost)
    return int((cost[i, j] <= radius).sum())


def movie_comet_check(
    processed: Any,
    supplied: pd.DataFrame,
    *,
    linking_distance_px: Optional[float],
    region: Any = None,
    method: str = "dog",
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Run mtrack's own detector and compare its comets with the supplied points.

    ``supplied`` holds the observed supplied points in analysed frames
    (``frame``, ``y_px``, ``x_px``). Returns the record and mtrack's
    detections. The record counts the comets the supplied points cover, the
    supplied points that sit on no comet, and the share of mtrack's comets with
    a same-frame neighbour inside ``linking_distance_px``: the movie's real
    density, which the supplied points alone understate when the other tool
    kept only its linked spots.
    """
    from .detect import detect_spots, suggest_params  # noqa: PLC0415
    from .qc import within_frame_nearest_neighbour_diagnostics  # noqa: PLC0415

    suggestion = suggest_params(processed, method=method)
    margin = float(suggestion["edge_margin_px"])
    comets = detect_spots(
        processed,
        method=method,
        sigma_px=float(suggestion["sigma_px"]),
        threshold_snr=suggestion["threshold_snr"],
        min_separation_px=float(suggestion["min_separation_px"]),
        edge_margin_px=margin,
    )
    if region is not None and len(comets):
        inside = region.contains(
            comets["y_px"].to_numpy(dtype=float), comets["x_px"].to_numpy(dtype=float)
        )
        comets = comets.loc[np.asarray(inside, dtype=bool)].reset_index(drop=True)
    height, width = (int(v) for v in processed.frames.shape[-2:])
    y = supplied["y_px"].to_numpy(dtype=float)
    x = supplied["x_px"].to_numpy(dtype=float)
    # mtrack's detector looks no closer than its edge margin to the border, so
    # a supplied point there cannot be on one of its comets.
    away = (y >= margin) & (y <= height - 1 - margin) & (x >= margin) & (x <= width - 1 - margin)
    checked = supplied.loc[away]
    covered = 0
    by_frame = {int(f): g[["y_px", "x_px"]].to_numpy(dtype=float) for f, g in checked.groupby("frame")}
    for frame, group in comets.groupby("frame"):
        theirs = by_frame.get(int(frame))
        if theirs is not None:
            covered += _pairs_within(group[["y_px", "x_px"]].to_numpy(dtype=float), theirs, COVERAGE_RADIUS_PX)
    record: dict[str, Any] = {
        "detector": {"method": method, **{k: suggestion[k] for k in ("sigma_px", "threshold_snr", "min_separation_px", "edge_margin_px")}},
        "match_radius_px": COVERAGE_RADIUS_PX,
        "n_comets": int(len(comets)),
        "n_comets_covered": int(covered),
        "n_points_checked": int(len(checked)),
        "n_points_on_no_comet": int(len(checked) - covered),
        "n_points_near_edge": int((~away).sum()),
    }
    if linking_distance_px is not None and linking_distance_px > 0 and len(comets):
        nn = within_frame_nearest_neighbour_diagnostics(comets, linking_distance_px=float(linking_distance_px))
        record.update(
            {
                "linking_distance_px": float(linking_distance_px),
                "fraction_comets_with_neighbour_inside_gate": nn["fraction_detections_with_in_gate_competitor"],
                "n_comets_with_neighbour_inside_gate": nn["n_detections_with_in_gate_competitor"],
                "n_comets_evaluated": int(nn["n_detections_evaluated"]),
            }
        )
    return record, comets


def apply_movie_density(result: Any, processed: Any, *, region: Any = None) -> dict[str, Any]:
    """Judge crowding on supplied tracks by the movie's comets, not the supplied points.

    Another tool usually exports only the spots it linked, so the supplied
    points look sparser than the movie is; on the crowded preset mtrack's own
    tracks, imported back, read usable where mtrack's run withheld. mtrack's
    detector runs on the same frames; when its comets are more crowded inside
    the supplied tracks' linking distance than the supplied points are, QC's
    crowding numbers are replaced by the movie's and the crowding rule applies
    as it does to mtrack's own run. Returns the record, also kept at
    ``qc["movie_comets"]`` and ``params["detect"]["movie_comets"]``.
    """
    from .qc import DEFAULT_THRESHOLDS, _lead  # noqa: PLC0415

    qc = result.qc if isinstance(result.qc, dict) else {}
    gate = qc.get("linking_distance_px") or (result.params.get("link") or {}).get("linking_distance_px")
    # Every supplied point, also those in tracks too short to measure.
    det = result.detections
    supplied = (pd.DataFrame(columns=["frame", "y_px", "x_px"]) if det is None or det.empty
                else det[["frame", "y_px", "x_px"]])
    record, _comets = movie_comet_check(processed, supplied, linking_distance_px=gate, region=region)
    movie_fraction = record.get("fraction_comets_with_neighbour_inside_gate")
    own_fraction = qc.get("fraction_detections_with_same_frame_neighbour_inside_gate")
    bound = float((qc.get("thresholds") or {}).get(
        "max_in_gate_competitor_fraction", DEFAULT_THRESHOLDS["max_in_gate_competitor_fraction"]))
    record["crowding_from"] = "supplied_points"
    if movie_fraction is not None and (own_fraction is None or movie_fraction > own_fraction):
        record["crowding_from"] = "mtrack_comets"
        record["supplied_points_fraction"] = own_fraction
        qc["fraction_detections_with_same_frame_neighbour_inside_gate"] = movie_fraction
        qc["n_detections_with_same_frame_neighbour_inside_gate"] = record["n_comets_with_neighbour_inside_gate"]
        qc["n_detections_evaluated_for_within_frame_nn"] = record["n_comets_evaluated"]
        fired = movie_fraction >= bound
        already = any(flag.code == "linking_too_permissive" for flag in result.flags)
        if fired and not already:
            result.add_flag(
                "warn",
                "linking_too_permissive",
                _lead(
                    "Crowded spots make speeds and rates unreliable.",
                    f"{movie_fraction * 100:.0f}% of the comets mtrack finds in this movie "
                    f"({record['n_comets_with_neighbour_inside_gate']} of {record['n_comets_evaluated']}) "
                    f"have a same-frame neighbour within the {float(gate):.1f} px longest step of the "
                    "supplied tracks. Re-track with a smaller linking distance.",
                ),
            )
    qc["movie_comets"] = record
    result.params.setdefault("detect", {})["movie_comets"] = record
    _flag_tracks_moving_in_z(result)
    return record


def _flag_tracks_moving_in_z(result: Any) -> None:
    """The 2-D caveat for supplied tracks that move in z.

    Uses the flag a projected Z stack gets (trust: growth and event rates
    usable with caveats, no simulated error). A movie with a Z axis gets that
    flag, or the one-plane flag, from its own axes, so it is not added twice.
    """
    read = ((result.params or {}).get("link") or {}).get("tracks_read") or {}
    n = int(read.get("n_tracks_moving_in_z") or 0)
    axes = result.source.effective_axes or result.source.axes_override or ""
    if not n or "Z" in axes or any(f.code in ("z_projection_2d", "z_plane_2d") for f in result.flags):
        return
    result.add_flag(
        "warn", "z_projection_2d",
        f"{n} imported tracks move in z; speeds are the in-plane part of their motion.",
    )


def compare_with_mtrack(imported: Any, own: Any) -> dict[str, Any]:
    """Both growth rates, their difference, and how many imported tracks match.

    ``own`` is mtrack's own result for the same movie. Tracks are compared on
    source frames, observed points only, by :data:`TRACK_MATCH_RULE`. A
    result for another movie, calibration or frame selection is refused.
    """
    from .isbi import score_isbi  # noqa: PLC0415
    from .trust import trust_for_result  # noqa: PLC0415

    def _same(a: Any, b: Any) -> bool:
        return a is None or b is None or abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a)))

    a_src, b_src = imported.source, own.source
    own_detect = (own.params or {}).get("detect") or {}
    if ((own.params or {}).get("link") or {}).get("method") == "external" or own_detect.get("source") == "external":
        raise ValueError(
            "The result to compare with was not tracked by mtrack (its detections or links came from "
            "another tool); pass mtrack's own result, or compare true.")
    a_sha, b_sha = getattr(a_src, "sha256", None), getattr(b_src, "sha256", None)
    if not (a_sha and b_sha):
        raise ValueError("mtrack's result does not record the movie's hash, so it cannot be matched to "
                         "this movie; use compare true.")
    if a_sha != b_sha:
        raise ValueError("mtrack's result is for another movie (the file hashes differ); run mtrack on this movie.")
    from .io import image_index  # noqa: PLC0415

    # Two images of one file share its hash; the image index tells them apart.
    a_image = image_index((imported.params or {}).get("load"))
    b_image = image_index((own.params or {}).get("load"))
    if a_image != b_image:
        raise ValueError(
            f"mtrack's result measured image {b_image} of the file and these tracks are on "
            f"image {a_image}; run both on the same image.")
    selection = ("channel", "z_reduction", "effective_axes")
    differ = [name for name in selection if getattr(a_src, name, None) != getattr(b_src, name, None)]
    if differ:
        raise ValueError(
            f"mtrack's result read the movie with another {', '.join(differ).replace('_', ' ')}; "
            "run both with the same channel, z and axes.")
    if bool((imported.params or {}).get("roi")) != bool((own.params or {}).get("roi")):
        raise ValueError("One result is restricted to a region and the other is not; compare like with like.")
    if not (_same(imported.calib.pixel_size_um, own.calib.pixel_size_um)
            and _same(imported.calib.frame_interval_s, own.calib.frame_interval_s)):
        raise ValueError(
            "mtrack's result uses another pixel size or frame interval; run both with the same calibration.")
    a_frames = [int(v) for v in (imported.params.get("load") or {}).get("source_frame_indices") or []]
    b_frames = [int(v) for v in (own.params.get("load") or {}).get("source_frame_indices") or []]
    if not (a_frames and b_frames) or a_frames != b_frames:
        raise ValueError("mtrack's result analysed other frames, or does not record them; run both on the same frames.")

    def _rate(result: Any) -> dict[str, Any]:
        growth = (result.summary or {}).get("growth_rate_um_min") or {}
        trust = trust_for_result(result).get("growth_rate") or {}
        status = trust.get("status")
        median = growth.get("median") if isinstance(growth, dict) else None
        blocking = trust.get("blocking") or []
        return {
            "median_um_min": None if median is None or status in ("withheld", "not_measured") else float(median),
            "status": status,
            "reason": blocking[0].get("reason") if blocking else None,
            "n_segments": growth.get("n") if isinstance(growth, dict) else None,
        }

    mine, theirs = _rate(own), _rate(imported)
    a_pts, b_pts = observed_points(imported), observed_points(own)
    n_imported = int(a_pts["track_id"].nunique()) if len(a_pts) else 0
    n_own = int(b_pts["track_id"].nunique()) if len(b_pts) else 0
    matched = 0
    if n_imported and n_own:
        matched = int(score_isbi(a_pts, b_pts)["tp_theta"])
    difference = None
    if mine["median_um_min"] is not None and theirs["median_um_min"] is not None:
        diff = theirs["median_um_min"] - mine["median_um_min"]
        difference = {"um_min": diff, "percent": 100.0 * diff / mine["median_um_min"] if mine["median_um_min"] else None}
    return {
        "imported": theirs,
        "mtrack": mine,
        "difference": difference,
        "n_imported_tracks": n_imported,
        "n_mtrack_tracks": n_own,
        "n_imported_tracks_matched": matched,
        "match_rule": TRACK_MATCH_RULE,
    }

"""ImageJ ROI files and Fiji exchange in source-image pixel coordinates.

RoiDecoder.java documents the binary layout. Coordinates here are (y, x)
pixel centres. PointRoi counters retain their one-based stack positions.
"""

from __future__ import annotations

import csv
import math
import os
import re
import struct
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable

import numpy as np


_TYPES = {
    0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freehand line",
    5: "polyline", 7: "freehand area", 8: "traced area", 9: "angle", 10: "point",
}
_CODES = {name: code for code, name in _TYPES.items()}
_AREAS = {"polygon", "rectangle", "oval", "freehand area", "traced area", "composite"}
_LINES = {"line", "polyline", "freehand line"}
_FIJI_SHAPES = {"polyline": "segmented line", "freehand area": "freehand selection"}
_BOUNDS = {"rectangle", "oval"}
_MIN_POINTS = {"point": 1, "line": 2, "polyline": 2, "freehand line": 2,
               "rectangle": 2, "oval": 2, "polygon": 3, "freehand area": 3,
               "traced area": 3, "composite": 3}
_HEADER = 64
_SUBPIXEL = 128
_FIRST_FRAME = 1
_MAX_ROI_BYTES = 16 * 1024**2
_MAX_ROI_SET_BYTES = 256 * 1024**2
_MAX_ROI_DIRECTORY_BYTES = 1024**2  # ZIP directory for an interactive import.
_ROI_EXPORT_DATE = (1980, 1, 1, 0, 0, 0)
_ROI_ROLE_PROPERTY = "mtrack_roi"
_ROI_ROLE_PATTERN = re.compile(rf"{_ROI_ROLE_PROPERTY}\s*[:=]\s*(.*?)\s*")
_OVERLAY_ROLE = "overlay"
_MACRO_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_UNSAFE_FILENAME = re.compile(r'[/\\<>:"|?*\ud800-\udfff]')
_RESULTS_MEASUREMENTS = {
    "Area", "Mean", "StdDev", "Mode", "Min", "Max", "XM", "YM", "Perim.",
    "BX", "BY", "Width", "Height", "Major", "Minor", "Angle", "Circ.", "Feret",
    "IntDen", "Median", "Skew", "Kurt", "%Area", "RawIntDen", "Ch", "Z",
    "FeretX", "FeretY", "FeretAngle", "MinFeret", "AR", "Round", "Solidity",
    "MinThr", "MaxThr", "Label",
}


@dataclass(frozen=True)
class Roi:
    """An ImageJ selection in mtrack coordinates.

    Rectangle and oval use two opposing corners of the bounding box. A point
    selection may also give a position for each point. None means all frames.
    A T-only hyperstack position is explicit. Composites use one closed
    ring per outline in outline_paths.
    """

    kind: str
    points_yx: tuple[tuple[float, float], ...]
    name: str = ""
    frame: int | None = None
    point_frames: tuple[int | None, ...] = ()
    channel: int | None = None
    z_slice: int | None = None
    properties: str = ""
    hyperstack: bool = False
    outline_paths: tuple[tuple[tuple[float, float], ...], ...] = ()
    stroke_width_px: float | None = None
    entry: str = field(default="", compare=False, repr=False)
    point_positions: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        minimum = _MIN_POINTS.get(self.kind)
        if minimum is None:
            raise ValueError(f"unsupported ImageJ ROI kind {self.kind}")
        if len(self.points_yx) < minimum or (
            self.kind in _BOUNDS | {"line"} and len(self.points_yx) != 2
        ):
            raise ValueError(f"ImageJ {self.kind} ROI has the wrong number of points")
        if any(not (math.isfinite(y) and math.isfinite(x)) for y, x in self.points_yx):
            raise ValueError(f"ImageJ {self.kind} ROI has non-finite coordinates")
        if self.kind in _BOUNDS:
            (y0, x0), (y1, x1) = self.points_yx
            if not (y1 > y0 and x1 > x0):
                raise ValueError(f"ImageJ {self.kind} ROI has empty bounds")
        for positions in (self.point_frames, self.point_positions):
            if positions and (self.kind != "point" or len(positions) != len(self.points_yx)):
                raise ValueError("ImageJ point positions must map every point")
        if self.point_frames and self.point_positions:
            raise ValueError("ImageJ points cannot have both frames and stack positions")
        if self.stroke_width_px is not None and not (
            0 < self.stroke_width_px <= np.finfo(np.float32).max
        ):
            raise ValueError("ImageJ line stroke width must be positive and finite")


def _coordinates(points: np.ndarray, kind: str, *, to_fiji: bool) -> np.ndarray:
    """Swap axis order in either direction. Areas alone use corner coordinates."""
    offset = 0.5 if to_fiji else -0.5
    return points[:, ::-1] + (offset if kind in _AREAS else 0.0)


def _frame(position: int) -> int | None:
    if position < 0:
        raise ValueError("ImageJ ROI has a negative stack position")
    return position - _FIRST_FRAME if position else None


def _position(frame: int | None, limit: int = 0x7FFFFFFF) -> int:
    if frame is None:
        return 0
    if isinstance(frame, (bool, np.bool_)) or not isinstance(frame, (int, np.integer)):
        raise ValueError("ImageJ ROI frame must be a whole number")
    if not 0 <= int(frame) < limit:
        raise ValueError(f"ImageJ ROI frame must be between 0 and {limit - 1}")
    return int(frame) + _FIRST_FRAME


def require_channel(recorded: int | None, selected: int, label: str, *, input_name="--channel") -> None:
    """Compare a zero-based ROI/Results channel with the selected source channel."""
    if recorded is not None and recorded != selected:
        raise ValueError(
            f"{label} records Fiji channel {recorded + 1}, but mtrack is using channel "
            f"{selected} (zero-based). Select mtrack channel {recorded} with {input_name}."
        )


def resolve_point_position(position: int, *, channels: int | None, planes: int | None,
                           frames: int, label: str = "Fiji point") -> tuple[int | None, int | None, int | None]:
    """Resolve a one-based position in Fiji's C-fastest, then Z, then T stack."""
    if position == 0:
        return None, None, None
    if channels is None or planes is None:
        raise ValueError(f"{label} position needs the source channel and Z plane counts. "
                         "Give the original movie with its stack dimensions.")
    frame, within_frame = divmod(position - 1, channels * planes)
    plane, channel = divmod(within_frame, channels)
    if frame >= frames:
        raise ValueError(f"{label} stack position {position} is outside the source stack")
    return channel, plane, frame


def _needs_mask(shape: str) -> ValueError:
    return ValueError(
        f"ImageJ {shape} needs a mask. In Fiji use Edit > Selection > Create Mask, "
        "save the mask as TIFF, then pass --roi-mask MASK.tif:255 to mtrack track "
        "or --labels MASK.tif --model 'ImageJ ROI Manager' --review-status manual to regions."
    )


def _composite_paths(data: bytes, count: int, end: int) -> tuple:
    """Read the straight subpaths of an ImageJ ShapeRoi in (y, x) coordinates."""
    if _HEADER + 4 * count > end:
        raise ValueError("truncated ImageJ composite coordinates")
    segments = np.frombuffer(data, dtype=">f4", offset=_HEADER, count=count)
    paths = []
    path: list[tuple[float, float]] = []
    i = 0
    while i < count:
        op = segments[i]
        if op in (2, 3):
            raise _needs_mask("composite selection")
        if op == 4 and len(path) >= 3:
            paths.append(tuple(path))
            path = []
            i += 1
            continue
        if not ((op == 0 and not path) or (op == 1 and path)) or i + 3 > count:
            raise ValueError("invalid ImageJ composite path")
        x, y = map(float, segments[i + 1:i + 3])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("ImageJ composite ROI has non-finite coordinates")
        path.append((y - 0.5, x - 0.5))
        i += 3
    if path or not paths:
        raise ValueError("ImageJ composite ROI needs closed outlines")
    return tuple(paths)


def _roi_labels(data: bytes, header2: int, name: str) -> tuple[str, str]:
    if not header2:
        return name, ""
    if header2 < _HEADER:
        raise ValueError("invalid second header in ImageJ ROI")
    if len(data) < header2 + 24:
        raise ValueError("truncated ImageJ ROI")

    def read_text(field: int, label: str, default: str) -> str:
        if len(data) < header2 + field + 8:
            return default
        offset, length = struct.unpack_from(">II", data, header2 + field)
        if not length:
            return default
        if offset < header2 + 52 or offset + 2 * length > len(data):
            raise ValueError(f"truncated ImageJ ROI {label}")
        return data[offset:offset + 2 * length].decode("utf-16-be")

    return read_text(16, "name", name), read_text(40, "properties", "")


def decode_roi(data: bytes, *, name: str = "") -> Roi:
    """Decode one .roi. Refuse unsupported variants rather than using their bounds."""
    if len(data) < _HEADER or data[:4] != b"Iout":
        raise ValueError("not an ImageJ ROI (expected the Iout header)")

    def read(fmt: str, offset: int, *, end: int = len(data)):
        if offset < 0 or offset + struct.calcsize(fmt) > end:
            raise ValueError("truncated ImageJ ROI")
        return struct.unpack_from(fmt, data, offset)

    version, = read(">H", 4)
    kind = _TYPES.get(data[6], f"type {data[6]}")
    subtype, options = read(">HH", 48)
    shape_count, = read(">I", 36)
    if shape_count:
        kind = "composite"
    elif kind == "rectangle" and read(">H", 54)[0]:
        raise _needs_mask("rounded rectangle")
    # These two variants store the polygon as well as the original drawing handles.
    area_variant = (kind, subtype) in {("freehand area", 3), ("polygon", 5)}
    if kind not in _MIN_POINTS or (subtype and not area_variant) or options & 1:
        shape = {1: "text", 2: "image", 4: "arrow"}.get(subtype, _FIJI_SHAPES.get(kind, kind))
        if options & 1:
            shape = f"spline-fitted {shape}"
        raise ValueError(f"ImageJ {shape} selection cannot be imported. Save an area outline "
                         "for tracking or regions, or a straight or segmented line for kymographs.")

    position, header2 = read(">ii", 56)
    # PointRoi uses -2 when its points belong to different stack positions.
    pointwise = kind == "point" and position == -2
    frame = None if pointwise else _frame(position)
    channel = z_slice = None
    t = 0
    xy_end = header2 or len(data)
    counters = 0
    name, properties = _roi_labels(data, header2, name)
    stroke = read(">H", 34)[0] if kind in _LINES else 0
    if header2:
        c, z, t = read(">iii", header2 + 4)
        channel, z_slice = _frame(c), _frame(z)
        frame = _frame(t) if c or z or t else frame
        if kind in _LINES and len(data) >= header2 + 40:
            extended_width, = read(">f", header2 + 36)
            if extended_width > 0:
                stroke = extended_width
        if kind == "point" and len(data) >= header2 + 52:
            counters, = read(">I", header2 + 48)
    if pointwise and not counters:
        raise ValueError("ImageJ multi-point ROI is missing its per-point positions")

    point_positions = ()
    subpixel = bool(options & _SUBPIXEL) and version >= 222
    paths = ()
    if shape_count:
        paths = _composite_paths(data, shape_count, xy_end)
        yx = paths[0]
    elif kind == "line":
        xy = np.asarray(read(">4f", 18)).reshape(2, 2)
    else:
        top, left, bottom, right = (
            value + 65536 if value < -5000 else value for value in read(">4h", 8)
        )
        if kind in _BOUNDS:
            if subpixel and version >= 223:
                left, top, width, height = read(">4f", 18)
                right, bottom = left + width, top + height
            xy = np.array([[left, top], [right, bottom]], dtype=float)
        else:
            count = read(">H", 16)[0] or read(">I", 18)[0]
            if count > (xy_end - _HEADER) // (12 if subpixel else 4):
                raise ValueError(f"truncated ImageJ {kind} coordinates")
            if subpixel:
                xy = np.frombuffer(data, dtype=">f4", count=2 * count,
                                   offset=_HEADER + 4 * count).astype(float)
                xy = xy.reshape(2, count).T
            else:
                xy = np.frombuffer(data, dtype=">i2", count=2 * count, offset=_HEADER)
                # ImageJ clips negative integer offsets to zero.
                xy = np.maximum(xy.reshape(2, count).T, 0) + np.array([left, top])
            if counters:
                if counters < header2 + 52 or counters + 4 * count > len(data):
                    raise ValueError("truncated ImageJ point positions")
                numbers = np.frombuffer(data, dtype=">u4", count=count, offset=counters)
                point_positions = tuple(int(number) >> 8 for number in numbers)

    if not paths:
        yx = tuple(tuple(point) for point in _coordinates(xy, kind, to_fiji=False))
    return Roi(kind, yx, name, frame, channel=channel, z_slice=z_slice, properties=properties,
               hyperstack=t > 0 and channel is None and z_slice is None,
               outline_paths=paths,
               stroke_width_px=float(stroke) if stroke else None,
               point_positions=point_positions)


def encode_roi(roi: Roi) -> bytes:
    """Write the ImageJ ROI layout, with absolute float32 subpixel coordinates."""
    paths = roi.outline_paths
    if paths:
        xy = _coordinates(np.concatenate(paths), roi.kind, to_fiji=True)
    else:
        xy = _coordinates(np.asarray(roi.points_yx, dtype=float), roi.kind, to_fiji=True)
    if np.abs(xy).max() > np.finfo(np.float32).max:
        raise ValueError(f"ImageJ {roi.kind} ROI coordinates exceed float32 range")
    low = np.floor(xy.min(axis=0))
    high = np.ceil(xy.max(axis=0))
    # Keep valid legacy header and integer offsets alongside the float coordinates.
    # ImageJ reads the floats when SUB_PIXEL_RESOLUTION is set.
    left, top = np.clip(low, -5000, 60535).astype(int)
    right, bottom = np.clip(high, -5000, 60535).astype(int)
    header = bytearray(_HEADER)
    header[:4] = b"Iout"
    struct.pack_into(">HB", header, 4, 228, _CODES["rectangle" if paths else roi.kind])
    struct.pack_into(">4H", header, 8, top % 65536, left % 65536,
                     bottom % 65536, right % 65536)
    options = 0 if paths else _SUBPIXEL
    if roi.stroke_width_px is not None:
        options |= 8192  # SCALE_STROKE_WIDTH
        struct.pack_into(">H", header, 34, min(int(roi.stroke_width_px), 32767))
    struct.pack_into(">H", header, 50, options)
    coordinates = b""
    if paths:
        # A Fiji composite uses an even-odd path. Each ring is a move, line
        # segments and a close, in absolute ImageJ corner coordinates.
        segments = []
        start = 0
        for path in paths:
            end = start + len(path)
            segments.extend(np.column_stack((np.r_[0, np.ones(len(path) - 1)], xy[start:end])).ravel())
            segments.append(4)  # PathIterator.SEG_CLOSE
            start = end
        struct.pack_into(">I", header, 36, len(segments))
        coordinates = np.asarray(segments, dtype=">f4").tobytes()
    elif roi.kind in _BOUNDS:
        struct.pack_into(">4f", header, 18, *xy[0], *(xy[1] - xy[0]))
    elif roi.kind == "line":
        struct.pack_into(">4f", header, 18, *xy.ravel())
    else:
        count = len(xy)
        if count <= 65535:
            struct.pack_into(">H", header, 16, count)
        elif roi.kind == "point":
            struct.pack_into(">I", header, 18, count)
        else:
            raise ValueError(f"ImageJ {roi.kind} ROI supports at most 65535 vertices")
        offsets = np.clip(np.floor(xy - [left, top] + 0.5), 0, 32767)
        coordinates = offsets.T.astype(">i2").tobytes() + xy.T.astype(">f4").tobytes()

    frame, c, z = _position(roi.frame), _position(roi.channel), _position(roi.z_slice)
    offset = _HEADER + len(coordinates)
    hyperstack = roi.hyperstack or bool(c or z)
    legacy_position = 0 if hyperstack else frame
    point_positions = roi.point_positions or tuple(_position(f, 0xFFFFFF) for f in roi.point_frames)
    if len(set(point_positions)) > 1 and not (frame or hyperstack):
        legacy_position = -2
    struct.pack_into(">iI", header, 56, legacy_position, offset)
    extended = bytearray(_HEADER)
    struct.pack_into(">III", extended, 4, c, z, frame if hyperstack else 0)
    if roi.stroke_width_px is not None:
        struct.pack_into(">f", extended, 36, roi.stroke_width_px)
    name = roi.name.encode("utf-16-be")
    if name:
        struct.pack_into(">II", extended, 16, offset + _HEADER, len(name) // 2)
    props = roi.properties.encode("utf-16-be")
    if props:
        struct.pack_into(">II", extended, 40, offset + _HEADER + len(name), len(props) // 2)
    counters = b""
    if point_positions:
        struct.pack_into(">I", extended, 48, offset + _HEADER + len(name) + len(props))
        counters = b"".join(struct.pack(">I", position << 8) for position in point_positions)
    return bytes(header) + coordinates + bytes(extended) + name + props + counters


def read_rois(
    path: str | Path, *, on_invalid: Callable[[str, ValueError], None] | None = None,
    max_entries: int | None = None, on_overlay: Callable[[], None] | None = None,
) -> list[Roi]:
    """Read ROIs in archive order. When on_overlay is supplied, skip and report mtrack overlays."""
    path = Path(path).expanduser()

    def read_entry(data: bytes, entry: str) -> None:
        try:
            rois.append(replace(decode_roi(data, name=Path(entry).stem), entry=entry))
        except ValueError as exc:
            if on_invalid is None:
                raise ValueError(f"{entry!r} in {path.name!r}: {exc}" if entry != path.name
                                 else f"{entry!r}: {exc}") from exc
            on_invalid(Path(entry).stem, exc)

    def check_limit(count: int) -> None:
        if max_entries is not None and count > max_entries:
            raise ValueError(f"Import at most {max_entries} selections at a time. Save a smaller Fiji ROI set.")

    rois: list[Roi] = []
    if path.suffix.lower() == ".roi":
        with path.open("rb") as handle:
            data = handle.read(_MAX_ROI_BYTES + 1)
        if len(data) > _MAX_ROI_BYTES:
            raise ValueError(f"ImageJ ROI {path.name!r} is too large")
        if on_overlay is not None and _roi_overlay_kind(data, path.stem)[0] == _OVERLAY_ROLE:
            on_overlay()
        else:
            check_limit(1)
            read_entry(data, path.name)
        return rois
    if path.suffix.lower() != ".zip":
        raise ValueError("--roi-file requires an ImageJ .roi or RoiSet.zip")
    try:
        with path.open("rb") as handle:
            if max_entries is not None:
                # ZipFile loads the entire directory before infolist() is
                # available. Use its ZIP/ZIP64 footer reader first to bound it.
                footer = zipfile._EndRecData(handle)
                if footer is None:
                    raise zipfile.BadZipFile("the ROI set has no ZIP directory")
                if footer[zipfile._ECD_SIZE] > _MAX_ROI_DIRECTORY_BYTES:
                    raise ValueError("The Fiji ROI set's directory is too large. Save a smaller ROI set.")
            with zipfile.ZipFile(handle) as archive:
                entries = [item for item in archive.infolist()
                           if not item.is_dir() and item.filename.lower().endswith(".roi")
                           and not item.filename.startswith("__MACOSX/")]
                if (sum(item.file_size for item in entries) > _MAX_ROI_SET_BYTES
                        or any(item.file_size > _MAX_ROI_BYTES for item in entries)):
                    raise ValueError(f"ImageJ ROI set {path.name!r} is too large")
                if not entries:
                    raise ValueError(f"ImageJ ROI set {path.name!r} contains no .roi files")
                if on_overlay is not None:
                    # An added or re-saved selection lacks the fixed ZIP date
                    # written by mtrack, even if the companion is still there.
                    legacy = _has_mtrack_export_companion(path)
                    classified = [
                        (item, *_roi_overlay_kind(archive.read(item), Path(item.filename).stem,
                                                 legacy=legacy and item.date_time == _ROI_EXPORT_DATE))
                        for item in entries
                    ]
                    legacy = legacy and all(role is None for _, role, _ in classified)
                    kept = []
                    for item, role, legacy_name in classified:
                        if role == _OVERLAY_ROLE or (legacy and legacy_name):
                            on_overlay()
                        else:
                            kept.append(item)
                            check_limit(len(kept))
                    entries = kept
                else:
                    check_limit(len(entries))
                for item in entries:
                    read_entry(archive.read(item), item.filename)
                return rois
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ValueError(f"could not read ImageJ ROI set {path.name!r}: {exc}") from exc


def _has_mtrack_export_companion(path: Path) -> bool:
    """Recognise an older ROI set by the TrackMate file written beside it."""
    suffix = "_RoiSet.zip"
    if not path.name.endswith(suffix):
        return False
    companion = path.with_name(f"{path.name.removesuffix(suffix)}_tracks.xml")
    if companion.is_symlink() or not companion.is_file():
        return False
    try:
        with companion.open("rb") as handle:
            header = handle.read(1024)
    except OSError:
        return False
    return bool(re.match(
        rb'(?:<\?xml[^>]*\?>\s*)?<TrackMate(?=\s)[^>]*\smtrack_export="imagej"(?=[\s/>])[^>]*>',
        header,
    ))


def _roi_overlay_kind(data: bytes, name: str, *, legacy: bool = False) -> tuple[str | None, bool]:
    """Read an overlay role and, for legacy exports, check the old naming pattern."""
    if len(data) < _HEADER or data[:4] != b"Iout":
        return None, False
    try:
        header2, = struct.unpack_from(">i", data, 60)
        name, properties = _roi_labels(data, header2, name)
    except ValueError:
        return None, False  # Keep invalid metadata for the regular reader's notice.
    for line in properties.splitlines():
        if role := _ROI_ROLE_PATTERN.fullmatch(line):
            return role[1], False
    if not legacy:
        return None, False
    kind = "composite" if struct.unpack_from(">I", data, 36)[0] else _TYPES.get(data[6])
    return None, bool(
        (kind == "polyline" and re.fullmatch(r"track [0-9]+", name))
        or (kind == "point" and re.fullmatch(r"comets frame [0-9]+", name))
        or (kind in _AREAS and re.fullmatch(r"analysis region [0-9]+", name))
        or (kind in _LINES and re.fullmatch(r"kymograph [0-9]+(?:_[0-9]+)?", name))
    )


def _write_roi_set(path, encoded: Iterable[tuple[str, bytes]]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        used = set()
        for index, (name, data) in enumerate(encoded, 1):
            stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)[:100].strip(". ") or f"ROI {index}"
            leaf = f"{stem}.roi"
            while leaf.casefold() in used:
                stem += f" {index}"
                leaf = f"{stem}.roi"
            used.add(leaf.casefold())
            entry = zipfile.ZipInfo(leaf, _ROI_EXPORT_DATE)
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)


def write_roi_set(path: str | Path, rois: Iterable[Roi]) -> Path:
    """Write a zip which ImageJ's ROI Manager can open."""
    path = Path(path)
    _write_roi_set(path, ((roi.name, encode_roi(roi)) for roi in rois))
    return path


def _read_kind(path: str | Path, accepted: set[str], use: str) -> tuple[list[Roi], str]:
    rois = read_rois(path)
    counts = Counter(roi.kind for roi in rois)
    kinds = ", ".join(f"{count} {kind}" for kind, count in counts.items())
    for roi in rois:
        if roi.kind not in accepted:
            shape = _FIJI_SHAPES.get(roi.kind, roi.kind)
            if roi.kind in _LINES:
                route = "Use mtrack kymograph --mode line --roi-file for lines"
            elif roi.kind in _AREAS:
                route = "Use mtrack track --roi-file for areas"
            else:
                route = "For points, save a Fiji Results CSV and use --detections with --fiji-results-units"
            raise ValueError(f"{Path(path).name} contains 1 {shape} ROI ({roi.entry!r}) "
                             f"that cannot be used here. {use}. {route}.")
    position = " Using their geometry on all frames." if any(
        roi.frame is not None or roi.channel is not None or roi.z_slice is not None
        for roi in rois
    ) else ""
    return rois, f"Read ImageJ {Path(path).name} ({kinds}).{position}"


def _corners(roi: Roi) -> tuple[tuple[float, float], ...]:
    (y0, x0), (y1, x1) = roi.points_yx
    return ((y0, x0), (y0, x1), (y1, x1), (y1, x0))


def area_rois(path: str | Path, *, command: str = "regions") -> tuple[list[Roi], str]:
    return _read_kind(path, _AREAS, f"Save an area selection for {command}")


def roi_polygon(roi: Roi) -> tuple[tuple[float, float], ...]:
    if roi.outline_paths:
        raise ValueError(
            "Tracking requires simple area outlines. Use regions --roi-file to preserve all "
            "parts and holes of the composite, or save separate simple outlines for tracking."
        )
    if roi.kind == "rectangle":
        return _corners(roi)
    if roi.kind == "oval":
        low, high = np.asarray(roi.points_yx)
        angles = np.linspace(0, 2 * np.pi, 256, endpoint=False)
        points = (low + high) / 2 + (high - low) / 2 * np.column_stack(
            (np.sin(angles), np.cos(angles))
        )
        return tuple(tuple(point) for point in points)
    return roi.points_yx


def roi_mask(roi: Roi, shape: tuple[int, int]) -> np.ndarray:
    """Rasterise an area on the source pixel grid, preserving composite holes."""
    mask = np.zeros(shape, dtype=bool)
    if roi.kind in _BOUNDS:
        # ImageJ Roi(double, ...) truncates the origin and rounds each size up.
        (y0, x0), (y1, x1) = roi.points_yx
        top, left = int(y0 + 0.5), int(x0 + 0.5)
        height, width = math.ceil(y1 - y0), math.ceil(x1 - x0)
        ys = slice(max(0, top), min(shape[0], top + height))
        xs = slice(max(0, left), min(shape[1], left + width))
        if ys.start < ys.stop and xs.start < xs.stop:
            if roi.kind == "oval":
                # ImageJ OvalRoi.getMask uses the centre of the integer bounds.
                a, b = width / 2, height / 2
                x = np.arange(xs.start, xs.stop) - left - (a - 0.5)
                y = np.arange(ys.start, ys.stop) - top - (b - 0.5)
                mask[ys, xs] = x**2 / a**2 + y[:, None]**2 / b**2 <= 1
            else:
                mask[ys, xs] = True
        return mask
    for y, start, stop in _polygon_spans(roi.outline_paths or (roi.points_yx,), shape):
        mask[y, start:stop] = True
    return mask


def _polygon_spans(paths, shape: tuple[int, int]) -> Iterator[tuple[int, int, int]]:
    # ImageJ PolygonFiller (public domain) rounds the edge's Y endpoints,
    # pairs the active edges on each scanline, then rounds the X crossings.
    height, width = shape
    starts: dict[int, list[tuple[int, float, float, float]]] = {}
    last = 0
    for path in paths:
        for a, b in zip(path, path[1:] + path[:1]):
            (y0, x0), (y1, x1) = sorted((a, b))
            # In centre coordinates, floor(y + 1) is ImageJ's Math.round.
            start = max(0, math.floor(y0) + 1)
            stop = min(height, math.floor(y1) + 1)
            if start >= stop:
                continue
            slope = (x1 - x0) / (y1 - y0)
            starts.setdefault(start, []).append((stop, y0, x0, slope))
            last = max(last, stop)
    active = []
    for y in range(min(starts, default=0), last):
        active = [edge for edge in active if edge[0] > y]
        active.extend(starts.get(y, ()))
        cuts = sorted(x0 + (y - y0) * slope for _, y0, x0, slope in active)
        for left, right in zip(cuts[::2], cuts[1::2]):
            # PolygonFiller adds 1e-8 before converting crossings to pixels.
            x0 = max(0, math.floor(left + 1 + 1e-8))
            x1 = min(width, math.floor(right + 1 + 1e-8))
            if x0 < x1:
                yield y, x0, x1


def tracking_region(rois: list[Roi], shape: tuple[int, int], channel: int):
    """Represent Fiji's counted pixels with their exact source-pixel outlines."""
    from .types import AnalysisRegion

    polygons, shapes = [], []
    for roi in rois:
        require_channel(roi.channel, channel, f"ImageJ ROI {roi.entry!r}")
        if roi.outline_paths:
            roi_polygon(roi)  # Reports the existing mask route for composites.
        paths = tuple(_tracking_pixel_paths(roi_mask(roi, shape)))
        if not paths:
            raise ValueError(f"ImageJ area {roi.name!r} covers no source pixel")
        polygons.extend(paths)
        shapes.extend(["rectangle" if roi.kind == "rectangle" else "polygon"] * len(paths))
    return AnalysisRegion(tuple(polygons), tuple(shapes))


def _tracking_pixel_paths(mask: np.ndarray, row_offset: int = 0) -> Iterator[tuple]:
    from .types import MAX_ROI_VERTICES

    paths = _pixel_outline(mask)
    # Holes run counterclockwise. Cut along a pixel edge when a path has a
    # hole, touches itself at a corner, or is too detailed for one polygon.
    if all(
        len(path) <= MAX_ROI_VERTICES and len(set(path)) == len(path)
        and sum(x0 * y1 - x1 * y0 for (y0, x0), (y1, x1) in zip(path, path[1:] + path[:1])) > 0
        for path in paths
    ):
        for path in paths:
            yield tuple((y + row_offset, x) for y, x in path)
    else:
        middle = mask.shape[0] // 2
        yield from _tracking_pixel_paths(mask[:middle], row_offset)
        yield from _tracking_pixel_paths(mask[middle:], row_offset + middle)


def _pixel_outline(mask: np.ndarray) -> tuple:
    """Trace directed pixel edges clockwise, keeping only turns."""
    padded = np.pad(mask, 1)
    neighbors = (padded[:-2, 1:-1], padded[1:-1, 2:],
                 padded[2:, 1:-1], padded[1:-1, :-2])
    corners = ((0, 0), (0, 1), (1, 1), (1, 0))
    steps = ((0, 1), (1, 0), (0, -1), (-1, 0))
    edges = {}
    for direction, (neighbor, (oy, ox)) in enumerate(zip(neighbors, corners)):
        for y, x in np.argwhere(mask & ~neighbor):
            edges[(int(y) + oy, int(x) + ox, direction)] = None

    paths = []
    for first in list(edges):
        if first not in edges:
            continue
        edge = first
        turns = []
        while True:
            del edges[edge]
            y, x, direction = edge
            dy, dx = steps[direction]
            y, x = y + dy, x + dx
            # At diagonal contact, turn right to keep the two pixels separate.
            for turn in (1, 0, -1):
                following = (y, x, (direction + turn) % 4)
                if following == first or following in edges:
                    break
            if turn:
                turns.append((y - 0.5, x - 0.5))
            if following == first:
                break
            edge = following
        paths.append(tuple(turns))
    return tuple(paths)


def mask_roi(mask: np.ndarray, *, name: str, frame: int | None = None,
             properties: str = "", rectangle: bool = False) -> Roi:
    """Give an area ROI the exact integer-corner boundary of a pixel mask."""
    paths = _pixel_outline(mask)
    if not paths:
        raise ValueError(f"ImageJ area {name!r} covers no source pixel")
    if len(paths) == 1 and len(paths[0]) <= 65535:
        points = paths[0]
        if rectangle and len(points) == 4:
            return Roi("rectangle", (tuple(map(min, zip(*points))), tuple(map(max, zip(*points)))),
                       name=name, frame=frame, properties=properties)
        return Roi("polygon", points, name=name, frame=frame, properties=properties)
    return Roi("composite", paths[0], name=name, frame=frame, properties=properties,
               outline_paths=paths)


def _track_area_roi(roi: Roi, shape: tuple[int, int]) -> Roi:
    from .types import AnalysisRegion

    region = AnalysisRegion.from_spec(roi_polygon(roi))
    y, x = np.indices(shape)
    mask = region.contains(y.ravel(), x.ravel()).reshape(shape)
    return mask_roi(mask, name=roi.name, frame=roi.frame, properties=roi.properties,
                    rectangle=roi.kind == "rectangle")


def write_region_roi_set(path: Path, labels: np.ndarray, names: dict[int, str] | None) -> None:
    """Export the measured regions directly from the regions command's YX labels."""
    from io import BytesIO

    from .io import _atomic_write_bytes

    names = names or {}
    rois = (mask_roi(labels == label, name=names.get(label, f"Region {label}"), rectangle=True)
            for label in np.unique(labels) if label > 0)
    payload = BytesIO()
    _write_roi_set(payload, ((roi.name, encode_roi(roi)) for roi in rois))
    _atomic_write_bytes(path, payload.getvalue())


def line_rois(path: str | Path) -> tuple[list[Roi], str]:
    return _read_kind(path, _LINES, "Save a straight, segmented or freehand line for kymographs")


def _looks_like_results(columns: list[str]) -> bool:
    return {"X", "Y"}.issubset(columns) and (
        not columns[0].strip() or bool(_RESULTS_MEASUREMENTS.intersection(columns))
        or set(columns) in ({"X", "Y", "Slice"}, {"X", "Y", "Frame"})
    )


def results_frame_column(columns: list[str]) -> str | None:
    """Recognise a Fiji Results header with or without its row-number column."""
    if not _looks_like_results(columns):
        return None
    matches = [column for column in columns if column in {"Slice", "Frame"}]
    if not matches:
        return None
    if len(matches) != 1 or {"x_px", "y_px", "frame"}.intersection(columns):
        raise ValueError(
            "ImageJ Results needs X, Y and exactly one Slice or Frame column. "
            "Save a point Results table from the time series, or use frame, y_px, x_px."
        )
    return matches[0]


def results_format_error(name: str) -> ValueError:
    return ValueError(
        f"ImageJ Results {name!r} may use tab or semicolon separators or comma decimals. "
        "In Fiji, re-save it as a comma-separated CSV with a decimal point (.)."
    )


def results_csv_error(head: bytes, name: str, *, malformed: bool = False) -> ValueError | None:
    """Recognise a Results table even when its separator prevents CSV parsing."""
    lines = head.decode("utf-8-sig", errors="replace").splitlines()
    header = next((line for line in lines if line.strip()), None)
    if header is None:
        return None
    for delimiter in ("\t", ";", ","):
        columns = next(csv.reader([header], delimiter=delimiter))
        if (delimiter != "," or malformed) and _looks_like_results(columns) and (
            {"Slice", "Frame"}.intersection(columns)
        ):
            return results_format_error(name)
    return None


def results_to_source(x_um: np.ndarray, y_um: np.ndarray, positions: np.ndarray,
                      pixel_size_um: float, origin_xy=(0.0, 0.0)) -> tuple[np.ndarray, np.ndarray]:
    """Map Fiji's point table to (y, x) pixels and source frames, with scale 1 for pixels."""
    pixels_xy = np.column_stack((x_um, y_um)) / pixel_size_um + origin_xy
    return _coordinates(pixels_xy, "point", to_fiji=False), positions - _FIRST_FRAME


def results_origin(raw: tuple | None) -> tuple[float, float]:
    """Read ImageJ's origin in pixels, refusing a value mtrack cannot read.

    ImageJ's FileOpener reads a missing xorigin or yorigin as 0.
    """
    if raw is None:
        return 0.0, 0.0
    try:
        if not any(isinstance(value, bool) for value in raw):
            origin = tuple(0.0 if value is None else float(value) for value in raw)
            if all(math.isfinite(value) for value in origin):
                return origin
    except (ValueError, TypeError, OverflowError):
        pass
    raise ValueError("Cannot read the movie's ImageJ origin. "
                     "Reset the origin in Fiji (Image > Properties) and measure again.")


def results_look_calibrated(x: np.ndarray, y: np.ndarray, shape: tuple[int, int],
                            pixel_size_um: float | None, units: str, origin_xy=(0.0, 0.0)) -> bool:
    """Check declared Fiji units against the valid source coordinates."""
    if pixel_size_um is None or not x.size:
        return False
    height, width = shape
    px_x = x / pixel_size_um + origin_xy[0]
    px_y = y / pixel_size_um + origin_xy[1]
    outside = (px_x < -0.5) | (px_x > width - 0.5)
    outside |= (px_y < -0.5) | (px_y > height - 0.5)
    if units == "um" and outside.any():
        row = int(np.flatnonzero(outside)[0])
        raise ValueError(
            f"ImageJ Results row {row} lies outside the image in µm. "
            "If X and Y are in pixels, use --fiji-results-units px."
        )
    return units == "px" and pixel_size_um <= 0.25 and not outside.any()


def _same_digest(left: str | None, right: str | None) -> bool:
    return bool(left and right and left.removeprefix("sha256:") == right.removeprefix("sha256:"))


def _mark_rois(path: str | Path, result, n_frames: int) -> list[Roi]:
    from .marks import ROI_RESULT_PROPERTY, load_for_movie

    file_id = result.file_result_id or result.result_id
    document = load_for_movie(path, name=result.source.filename, sha256=result.source.sha256,
                              result_ids=(file_id,), label="--marks")

    rois = []
    for index, mark in enumerate(document["marks"], 1):
        kind, frame = mark["kind"], mark["frame"]
        if frame is not None and frame >= n_frames:
            raise ValueError(f"mark {index} frame is outside the source movie")
        yx = tuple(tuple(p) for p in mark["points_yx"])
        if kind == "line" and len(yx) > 2:
            kind = "polyline"
        elif kind == "area":
            kind = mark["shape"]
            if kind == "rectangle":
                low, high = tuple(map(min, zip(*yx))), tuple(map(max, zip(*yx)))
                # An axis with one centre needs the edges of that pixel.
                yx = (tuple(a - 0.5 if a == b else a for a, b in zip(low, high)),
                      tuple(b + 0.5 if a == b else b for a, b in zip(low, high)))
        note = mark.get("note", "")
        properties = f"{_ROI_ROLE_PROPERTY}: mark\n"
        if note:
            properties += "note: " + " ".join(note.splitlines()) + "\n"
        if mark.get("track_ids"):
            properties += "track_ids: " + ", ".join(map(str, mark["track_ids"])) + "\n"
            if kind in _AREAS and file_id:
                properties += f"{ROI_RESULT_PROPERTY}: {file_id}\n"
        rois.append(Roi(kind, yx, name=f"mark {mark['id']}", frame=frame,
                        z_slice=mark.get("z_index"), properties=properties))
    return rois


def _bundle_movie(result, load, shape, movie_path):
    from .io import load_movie, refuse_other_replayed_image, replay_series

    source = result.source
    movie = load_movie(movie_path, channel=source.channel,
                       z="max" if source.z_reduction is None else source.z_reduction,
                       axes=source.axes_override, series=replay_series(load))
    refuse_other_replayed_image(movie, source, load)
    if source.sha256 and not _same_digest(movie.meta.sha256, source.sha256):
        raise ValueError("--movie is a different file from the tracking result (SHA-256 mismatch)")
    if movie.frames.shape != shape:
        raise ValueError(f"movie shape {movie.frames.shape} does not match the result's source {shape}")
    if getattr(movie.meta, "_pixel_resample", None) != load.get("pixel_resample"):
        raise ValueError("the movie and tracking result use different pixel grids")
    frames = movie.frames
    planes = getattr(movie.meta, "_source_n_z_planes", 1)
    plane = getattr(movie.meta, "_source_z_index", None)
    dtype = np.dtype(movie.meta.dtype)
    if (dtype.kind, dtype.itemsize) in {("u", 1), ("u", 2), ("i", 2)}:
        limits = np.iinfo(dtype)
        if (limits.min <= frames.min() and frames.max() <= limits.max
                and all(np.equal(frame, np.trunc(frame)).all() for frame in frames)):
            frames = frames.astype(dtype.newbyteorder("="))
    return frames, planes, plane if planes > 1 else None


def _bundle_kymographs(paths, result, load, shape):
    from .kymograph import _decode_sampling, read_document

    for index, path in enumerate(paths, 1):
        doc = read_document(path)
        source = doc["source"]
        if not _same_digest(source["sha256"], result.source.sha256):
            raise ValueError(f"kymograph {Path(path).name!r} comes from a different source image")
        track_source = result.source
        mismatch = f"kymograph {Path(path).name!r} uses a different"
        axes = source.get("effective_axes") or source.get("axes_override")
        track_axes = track_source.effective_axes or track_source.axes_override
        if (axes != track_axes if axes and track_axes
                else source.get("axes_override") != track_source.axes_override):
            raise ValueError(f"{mismatch} axis interpretation ({axes} vs {track_axes})")
        if source["channel"] != track_source.channel:
            raise ValueError(f"{mismatch} channel ({source['channel']} vs {track_source.channel})")
        if source["z_reduction"] != track_source.z_reduction:
            raise ValueError(f"{mismatch} Z plane or projection "
                             f"({source['z_reduction']} vs {track_source.z_reduction})")
        if (source.get("series") or {}).get("index") != (load.get("series") or {}).get("index"):
            raise ValueError(f"{mismatch} source image series")
        if (source["source_n_frames"], source["height_px"], source["width_px"]) != shape:
            raise ValueError(f"{mismatch} source frame count or pixel grid")
        source_frames = source["source_frame_indices"]
        loaded_stride = source_frames[1] - source_frames[0] if len(source_frames) > 1 else 1
        source_dt = (source["frame_interval_s"] or loaded_stride) / loaded_stride
        for roi in doc["rois"]:
            frames = [source_frames[f] for f in roi["sampling"]["frame_indices"]]
            stride = frames[1] - frames[0] if len(frames) > 1 else 1
            if any(right - left != stride for left, right in zip(frames, frames[1:])):
                raise ValueError("ImageJ kymograph TIFF needs equally spaced source frames")
            x_step = roi["step_px"] * (source["pixel_size_um"] or 1.0)
            y_step = source_dt * stride
            line = tuple(tuple(p) for p in roi["vertices_yx"])
            suffix = str(roi["id"]) if index == 1 else f"{index}_{roi['id']}"
            yield (f"kymo_{suffix}.tif", Roi("line" if len(line) == 2 else "polyline", line,
                                           name=f"kymograph {suffix}", stroke_width_px=roi["width_px"]),
                   _decode_sampling(roi), (1 / x_step, 1 / y_step),
                   {"unit": "um" if source["pixel_size_um"] is not None else "pixel",
                    "yunit": "sec" if source["frame_interval_s"] is not None else "frame",
                    "yorigin": -frames[0] / stride})


# These declarations carry TrackMate's spot/edge/track fields. An extra spot
# feature preserves mtrack's IDs when the XML is read directly back by mtrack.
_TRACKMATE_SPOT_FEATURES = (
    ("QUALITY", "Quality", "QUALITY", False), ("POSITION_X", "X", "POSITION", False),
    ("POSITION_Y", "Y", "POSITION", False), ("POSITION_Z", "Z", "POSITION", False),
    ("POSITION_T", "T", "TIME", False), ("FRAME", "Frame", "NONE", True),
    ("RADIUS", "Radius", "LENGTH", False), ("VISIBILITY", "Visibility", "NONE", True),
    ("MTRACK_TRACK_ID", "mtrack track ID", "NONE", True),
)


def _write_trackmate(path, points, image_name, shape, px, dt, spatial, temporal):
    add = ET.SubElement
    root = ET.Element("TrackMate", version="7.14.0", mtrack_export="imagej")
    model = add(root, "Model", spatialunits="micron" if spatial else "pixel",
                timeunits="sec" if temporal else "frame")
    declarations = add(model, "FeatureDeclarations")
    for name, features in (
        ("SpotFeatures", _TRACKMATE_SPOT_FEATURES),
        ("EdgeFeatures", (("SPOT_SOURCE_ID", "Source spot ID", "NONE", True),
                          ("SPOT_TARGET_ID", "Target spot ID", "NONE", True),
                          ("LINK_COST", "Link cost", "COST", False))),
        ("TrackFeatures", (("TRACK_INDEX", "Track index", "NONE", True),
                           ("TRACK_ID", "Track ID", "NONE", True))),
    ):
        node = add(declarations, name)
        for key, label, dimension, is_int in features:
            add(node, "Feature", feature=key, name=label, shortname=label,
                dimension=dimension, isint=str(is_int).lower())
    spots = add(model, "AllSpots", nspots=str(len(points)))
    for frame, group in points.groupby("frame"):
        frame_node = add(spots, "SpotsInFrame", frame=str(frame))
        for row in group.itertuples():
            quality, radius = getattr(row, "snr", 1.0), getattr(row, "sigma_px", 2.0)
            add(frame_node, "Spot", ID=str(row.Index), name=f"ID{row.Index}", VISIBILITY="1",
                FRAME=str(frame), POSITION_T=str(frame * dt), POSITION_X=str(row.x_px * px),
                POSITION_Y=str(row.y_px * px), POSITION_Z="0.0",
                RADIUS=str((radius if math.isfinite(radius) and radius > 0 else 2.0) * px),
                QUALITY=str(quality if math.isfinite(quality) else 1.0),
                MTRACK_TRACK_ID=str(row.track_id))
    tracks = add(model, "AllTracks")
    visible = add(model, "FilteredTracks")
    for tid, (mtrack_id, group) in enumerate(points.groupby("track_id")):
        if len(group) < 2:
            continue
        track = add(tracks, "Track", name=f"Track {mtrack_id}", TRACK_ID=str(tid))
        add(visible, "TrackID", TRACK_ID=str(tid))
        for left, right in zip(group.index, group.index[1:]):
            add(track, "Edge", SPOT_SOURCE_ID=str(left), SPOT_TARGET_ID=str(right))
    settings = add(root, "Settings")
    n, h, w = shape
    add(settings, "ImageData", filename=image_name, folder="", width=str(w), height=str(h),
        nslices="1", nframes=str(n), pixelwidth=str(px), pixelheight=str(px),
        voxeldepth="1.0", timeinterval=str(dt))
    add(settings, "BasicSettings", xstart="0", xend=str(w - 1), ystart="0", yend=str(h - 1),
        zstart="0", zend="0", tstart="0", tend=str(n - 1))
    add(settings, "DetectorSettings", DETECTOR_NAME="MANUAL_DETECTOR", RADIUS="5.0")
    add(settings, "InitialSpotFilter", feature="QUALITY", value="0.0", isabove="true")
    add(settings, "SpotFilterCollection")
    add(settings, "TrackerSettings", TRACKER_NAME="MANUAL_TRACKER")
    add(settings, "TrackFilterCollection")
    analyzers = add(settings, "AnalyzerCollection")
    for analyzer in ("SpotAnalyzers", "EdgeAnalyzers", "TrackAnalyzers"):
        add(analyzers, analyzer)
    ET.ElementTree(root).write(path, encoding="UTF-8", xml_declaration=True)


def _macro_string(text: str) -> str:
    """Quote a filename for ImageJ's macro tokenizer."""
    if _MACRO_CONTROL.search(text):
        raise ValueError(
            "ImageJ macro file names cannot contain control or line-break characters. "
            "Rename the file to remove them."
        )
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _fiji_macro(movie_name, source_name, roi_name, kymo_names, shape, *,
                channel=0, z_reduction="max", load=None, px=1.0, dt=1.0,
                spatial=False, temporal=False, stack_name=None, plane=None):
    macro = ['dir = File.getDirectory(getInfo("macro.filepath"));']
    if movie_name is None:
        from .io import replay_series

        load = load or {}
        n, h, w = shape
        selected_channel = int(channel) + 1
        spatial_unit = "um" if spatial else "pixel"
        time_unit = "sec" if temporal else "frame"
        series = int(replay_series(load)) + 1
        plane = load.get("source_z_index")
        if plane is None and isinstance(z_reduction, int):
            plane = z_reduction
        macro.extend([
            # Fiji's --headless launcher sets this JVM property. The default
            # keeps the macro usable when desktop Fiji leaves it unset.
            'if (call("java.lang.System.getProperty", "java.awt.headless", "false") == "true") {',
            '    print("Open this macro in desktop Fiji or use the full mtrack bundle.");',
            '    exit();',
            '}',
            f'path = dir + {_macro_string(source_name)};',
            'if (!File.isFile(path)) path = File.openDialog("Open the original time series");',
            'imagesBefore = nImages;',
            'lower = toLowerCase(path);',
            'if (matches(lower, ".*[.](ome[.](tif|tiff)|czi|nd2|lif|lsm|oib|oif|stk)$")) {',
            '    if (indexOf(path, "[") >= 0 || indexOf(path, "]") >= 0)',
            '        exit("Move the original movie to a path without square brackets for Bio-Formats.");',
            '    run("Bio-Formats Importer", "open=[" + path + "] color_mode=Default '
            f'view=Hyperstack stack_order=XYCZT series_{series}");',
            '} else {',
            '    open(path);',
            '}',
            'if (nImages <= imagesBefore) {',
            '    print("Fiji could not open the original movie. Check the file and try again.");',
            '    exit();',
            '}',
            'getDimensions(w, h, c, z, t);',
        ])
        if n > 1 and (load.get("source_n_z_planes") or 1) == 1:
            macro.extend([
                f'if (t == 1 && z == {n}) {{',
                f'    Stack.setDimensions(c, 1, {n});',
                '    getDimensions(w, h, c, z, t);',
                '}',
            ])
        macro.extend([
            f'if (c < {selected_channel}) exit("The recorded channel is missing.");',
            'if (c > 1) {',
            '    if (z == 1 && t == 1) {',
            f'        Stack.setPosition({selected_channel}, 1, 1);',
            '        run("Duplicate...", "title=[mtrack source]");',
            '    } else {',
            f'        run("Duplicate...", "title=[mtrack source] duplicate channels={selected_channel}");',
            '    }',
            '    getDimensions(w, h, c, z, t);',
            '}',
        ])
        if plane is not None or z_reduction == "middle":
            selected_plane = str(int(plane) + 1) if plane is not None else "floor(z / 2) + 1"
            macro.extend([
                f'plane = {selected_plane};',
                'if (z < plane) exit("The recorded Z plane is missing.");',
                'if (z > 1) {',
                '    if (t == 1) {',
                '        Stack.setPosition(1, plane, 1);',
                '        run("Duplicate...", "title=[mtrack plane]");',
                '    } else {',
                '        run("Duplicate...", "title=[mtrack plane] duplicate slices=" + plane);',
                '    }',
                '    getDimensions(w, h, c, z, t);',
                '}',
            ])
        else:
            method = "Average Intensity" if z_reduction == "mean" else "Max Intensity"
            macro.append('if (z > 1) {')
            if z_reduction == "mean":
                macro.append('    run("32-bit");')
            macro.extend([
                f'    run("Z Project...", "start=1 stop=" + z + " projection=[{method}] all");',
                '    getDimensions(w, h, c, z, t);',
                '}',
            ])
        macro.extend([
            f'if (w != {w} || h != {h} || c != 1 || z != 1 || t != {n})',
            '    exit("Open the original time series used by mtrack.");',
            'getVoxelSize(oldX, oldY, depth, oldUnit);',
            f'setVoxelSize({px}, {px}, depth, "{spatial_unit}");',
            f'Stack.setXUnit("{spatial_unit}");',
            f'Stack.setYUnit("{spatial_unit}");',
            f'Stack.setFrameInterval({dt});',
            f'Stack.setTUnit("{time_unit}");',
        ])
        if roi_name is not None:
            macro.extend([f'roiManager("Open", dir + {_macro_string(roi_name)});',
                          'run("From ROI Manager");'])
    else:
        if stack_name is not None and plane is None:
            macro.append(f'open(dir + {_macro_string(stack_name)});')
        macro.append(f'open(dir + {_macro_string(movie_name)});')
        if stack_name is not None and plane is not None:
            macro.append(f'Stack.setPosition({channel + 1}, {plane + 1}, 1);')
    if kymo_names:
        macro.append("movie = getImageID();")
        macro.extend(f'open(dir + {_macro_string(name)});' for name in kymo_names)
        macro.append("selectImage(movie);")
    if movie_name is None:
        message = ("Opened the original movie and loaded mtrack ROIs."
                   if roi_name is not None else "Opened the original movie.")
        macro.append(f'print("{message}");')
    return "\n".join(macro) + "\n"


_ROTATION_MACRO = "Rotate the stack in 3D.ijm"


def _rotation_macro(stack_name: str, channel: int, calibrated: bool) -> str:
    """Project the first volume with ImageJ's built-in brightest-point projector."""
    return "\n".join([
        'dir = File.getDirectory(getInfo("macro.filepath"));',
        'headless = (call("java.lang.System.getProperty", "java.awt.headless", "false") == "true");',
        'if (headless) setBatchMode(true);',
        f'open(dir + {_macro_string(stack_name)});',
        'source = getImageID();',
        'getDimensions(w, h, c, z, t);',
        f'run("Duplicate...", "title=[First volume] duplicate channels={channel + 1} slices=1-" + z + " frames=1");',
        'volume = getImageID();',
        'if (volume == source) exit("Fiji did not copy the first volume.");',
        'selectImage(source);',
        'close();',
        'selectImage(volume);',
        'run("Remove Overlay");',
        'getVoxelSize(x, y, depth, unit);',
        *([] if calibrated else ['depth = x;']),
        # The volume's full range would let the two brightest poles set white
        # and its zero-filled edges set black, leaving the comets dim grey.
        '// Black and white as Fiji\'s Auto contrast sets them on the maximum projection.',
        'run("Z Project...", "projection=[Max Intensity]");',
        'run("Enhance Contrast", "saturated=1");',
        'getMinAndMax(black, white);',
        'close();',
        'selectImage(volume);',
        '// The projector takes 8-bit volumes. Convert only this copy.',
        'if (bitDepth == 8) run("16-bit");',
        'setMinAndMax(black, white);',
        'run("8-bit");',
        'run("3D Project...", "projection=[Brightest Point] axis=Y-Axis slice=" + depth'
        ' + " initial=0 total=360 rotation=10 lower=1 upper=255 opacity=0 surface=100 interior=50 interpolate");',
        'rotation = getImageID();',
        'if (rotation == volume) exit("Fiji did not make a 3D rotation.");',
        'selectImage(volume);',
        'close();',
        'selectImage(rotation);',
        'saveAs("Tiff", dir + "3D rotation.tif");',
        'print("Saved 3D rotation.tif from time point 1.");',
        'if (headless) setBatchMode(false);',
        'else run("Start Animation");',
        '',
    ])


def _stack_position(roi: Roi, channel: int, plane: int, stack_shape: tuple) -> Roi:
    # A Z-only stack with one channel uses ImageJ's ordinary slice position.
    if stack_shape[0] == stack_shape[2] == 1:
        return replace(roi, frame=plane, z_slice=None)
    return replace(roi, channel=channel, z_slice=plane, hyperstack=True)


def _write_stack(path: Path, stack: np.ndarray, px: float, spatial: bool, dt: float,
                 temporal: bool, depth: float | None, overlay: list[bytes]) -> None:
    import tifffile

    from .io import _refuse_over_decode_budget

    # Feed planes to the writer so transposing time/Z/channels and converting
    # unsupported types does not require another volume in memory.
    dtype = stack.dtype.newbyteorder("=")
    if dtype not in (np.dtype("uint8"), np.dtype("uint16"), np.dtype("int16")):
        dtype = np.dtype("float32")
    _refuse_over_decode_budget(path.name, stack.nbytes, math.prod(stack.shape[-2:]) * dtype.itemsize)
    meta = {"axes": "TZCYX", "unit": "um" if spatial else "pixel"}
    if depth is not None:
        meta["spacing"] = depth
        if not spatial:
            meta["zunit"] = "um"
    if temporal:
        meta.update(finterval=dt, tunit="sec")
    if overlay:
        meta["Overlays"] = overlay
    planes = (np.ascontiguousarray(stack[t, z, c], dtype=dtype)
              for t, z, c in np.ndindex(stack.shape[:3]))
    tifffile.imwrite(path, planes, shape=stack.shape, dtype=dtype, imagej=True,
                     resolution=(1 / px, 1 / px), metadata=meta)


def write_bundle(result, directory, *, result_path=None, movie_path=None, no_movie=False,
                 marks=None, kymographs=()) -> Path:
    """Write a Fiji folder from a tracking result and optional separate records."""
    import tifffile

    from .interop import _source_interval_s, observed_points, write_export_columns
    from .io import _csv_calibration_axes, _load_fiji_stack, movie_sha256
    from .movie_find import find_movie, missing_movie_line
    from .types import AnalysisRegion

    source = result.source
    load = result.params.get("load") or {}
    shape = (int(load.get("source_n_frames") or source.n_frames),
             source.height_px, source.width_px)
    if not all(size > 0 for size in shape):
        raise ValueError("ImageJ export needs the source frame count and image size")
    if ((result.params.get("preprocess") or {}).get("drift") or {}).get("applied"):
        raise ValueError("ImageJ export needs source-pixel tracks. Track without drift correction.")
    if load.get("pixel_resample"):
        raise ValueError("ImageJ export needs square source pixels. Track a square-pixel movie.")
    override = source.axes_override
    if no_movie and override is not None:
        original = Path(movie_path or source.filename or "").name.lower()
        # The macro can relabel a plain TIFF's page stack as time.
        relabel_stack = (override == "TYX" and source.raw_axes in {"ZYX", "QYX", "IYX"}
                         and original.endswith((".tif", ".tiff"))
                         and not original.endswith((".ome.tif", ".ome.tiff")))
        if not (relabel_stack or (override == source.raw_axes and override.endswith("YX"))):
            raise ValueError(f"--no-movie cannot replay the {override} axis override in Fiji. "
                             "Export the full bundle with the movie.")
    destination = Path(directory).expanduser()
    if (destination.is_symlink() or destination.is_file()
            or (destination.exists() and any(destination.iterdir()))):
        raise FileExistsError(f"choose a new or empty ImageJ export folder: {destination}")

    frames = stack = depth = plane = stack_name = None
    planes = load.get("source_n_z_planes", 1)
    source_name = Path(source.filename or "movie.tif").name
    stem = Path(source_name).stem.removesuffix(".ome")
    stem = _UNSAFE_FILENAME.sub("_", _MACRO_CONTROL.sub("_", stem)).strip(". ")
    # Bound the UTF-8 bytes as well as the character count for portable folders.
    stem = stem.encode("utf-8")[:100].decode("utf-8", errors="ignore") or "movie"
    movie_name = f"{stem}_tracks.tif"
    if no_movie and movie_path is not None:
        original = Path(movie_path).expanduser()
        if not original.is_file():
            raise FileNotFoundError(f"--movie is not a readable file: {original}")
        if source.sha256 and not _same_digest(movie_sha256(original), source.sha256):
            raise ValueError("--movie is a different file from the tracking result (SHA-256 mismatch)")
        # Keep the bundle movable and avoid recording the machine's absolute path.
        source_name = os.path.relpath(original.resolve(), destination.resolve())
    elif not no_movie:
        movie_path = movie_path or source.path or find_movie(source.filename, source.sha256, [result_path])
        if movie_path is None:
            raise ValueError(missing_movie_line(source.filename))
        movie_path = Path(movie_path).expanduser()
        frames, planes, plane = _bundle_movie(result, load, shape, movie_path)
        if planes > 1:
            stack, depth = _load_fiji_stack(movie_path, source, load)
            if stack.shape[1] != planes or (len(stack), *stack.shape[-2:]) != shape:
                raise ValueError("the Z stack does not match the tracking result's movie")
            stack_name = f"{stem}_stack.tif"

    spatial, temporal = _csv_calibration_axes(result)
    px = float(result.calib.pixel_size_um) if spatial else 1.0
    dt = _source_interval_s(result) if temporal else 1.0
    points = observed_points(result)
    rois = []
    stack_rois = []
    overlay_properties = f"{_ROI_ROLE_PROPERTY}: {_OVERLAY_ROLE}\n"
    for tid, group in points.groupby("track_id"):
        yx = tuple(group[["y_px", "x_px"]].itertuples(index=False, name=None))
        if stack is not None and plane is not None:
            for i, frame in enumerate(group["frame"].iloc[1:], 1):
                stack_rois.append(Roi("polyline", yx[i - 1:i + 1], name=f"track {tid} frame {frame}",
                                      frame=int(frame), properties=overlay_properties))
        elif len(yx) > 1:
            # Fiji stores at most 65535 polyline vertices per ROI.
            for start in range(0, len(yx) - 1, 65534):
                rois.append(Roi("polyline", yx[start:start + 65535], name=f"track {tid}",
                                properties=overlay_properties))
    for frame, group in points.groupby("frame"):
        yx = tuple(group[["y_px", "x_px"]].itertuples(index=False, name=None))
        rois.append(Roi("point", yx, name=f"comets frame {frame}", frame=int(frame),
                        properties=overlay_properties))
    if result.params.get("roi"):
        region = AnalysisRegion.from_record(result.params["roi"])
        for index, (kind, polygon) in enumerate(zip(region.shapes, region.polygons), 1):
            if kind == "rectangle":
                polygon = (tuple(map(min, zip(*polygon))), tuple(map(max, zip(*polygon))))
            area = Roi(kind, polygon, name=f"analysis region {index}", properties=overlay_properties)
            rois.append(_track_area_roi(area, shape[1:]))
    if marks:
        from .events import polygon_mask

        for roi in _mark_rois(marks, result, shape[0]):
            mark_plane = roi.z_slice
            if mark_plane is not None and (planes <= 1 or mark_plane >= planes):
                raise ValueError(f"{roi.name} records Fiji Z plane {mark_plane + 1}, outside this stack")
            if roi.kind == "polygon":
                roi = mask_roi(polygon_mask(roi.points_yx, *shape[1:]), name=roi.name,
                               frame=roi.frame, properties=roi.properties)
            elif roi.kind == "rectangle":
                roi = _track_area_roi(roi, shape[1:])
            if stack is not None and (mark_plane is not None or plane is not None):
                stack_rois.append(replace(roi, z_slice=plane if mark_plane is None else mark_plane))
            elif mark_plane is None or mark_plane == load.get("source_z_index"):
                rois.append(replace(roi, z_slice=None))
            else:
                raise ValueError(f"{roi.name} is on Fiji Z plane {mark_plane + 1}. Export the full stack to keep it.")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".mtrack-fiji-", dir=destination.parent) as folder:
        stage = Path(folder)
        kymo_names = []
        for name, line, image, resolution, metadata in _bundle_kymographs(kymographs, result, load, shape):
            tifffile.imwrite(stage / name, image, imagej=True, resolution=resolution, metadata=metadata)
            kymo_names.append(name)
            rois.append(replace(line, properties=overlay_properties))
        encoded = [encode_roi(roi) for roi in rois] if plane is None else []
        roi_name = None
        if stack is not None:
            if plane is not None:
                stack_rois.extend(rois)
            stack_rois = [_stack_position(roi, source.channel, plane if roi.z_slice is None else roi.z_slice,
                                          stack.shape) for roi in stack_rois]
            stack_encoded = [encode_roi(roi) for roi in stack_rois]
            _write_stack(stage / stack_name, stack, px, spatial, dt, temporal, depth, stack_encoded)
            (stage / _ROTATION_MACRO).write_text(_rotation_macro(stack_name, source.channel, spatial and depth is not None),
                                                  encoding="utf-8")
            if stack_encoded:
                stack_zip = f"{stem}_RoiSet.zip" if plane is not None else f"{stem}_stack_selections.zip"
                _write_roi_set(stage / stack_zip, ((roi.name, data) for roi, data in zip(stack_rois, stack_encoded)))
                if plane is not None:
                    roi_name = stack_zip
        if encoded and (stack is None or plane is None):
            roi_name = f"{stem}_RoiSet.zip"
            _write_roi_set(stage / roi_name, ((roi.name, data) for roi, data in zip(rois, encoded)))
        if frames is not None:
            meta = {"axes": "TYX", "unit": "um" if spatial else "pixel"}
            if encoded and (stack is None or plane is None):
                meta["Overlays"] = encoded
            if temporal:
                meta.update(finterval=dt, tunit="sec")
            tifffile.imwrite(stage / movie_name, frames, imagej=True,
                             resolution=(1 / px, 1 / px), metadata=meta)
        _write_trackmate(stage / f"{stem}_tracks.xml", points,
                         movie_name if frames is not None else source_name,
                         shape, px, dt, spatial, temporal)
        csv_path = stage / f"{stem}_tracks.csv"
        points.to_csv(csv_path, index=False, float_format="%.10g")
        write_export_columns(csv_path, "tracks-csv")
        (stage / "open_in_fiji.ijm").write_text(
            _fiji_macro(stack_name if plane is not None else movie_name if frames is not None else None, source_name,
                        roi_name, kymo_names, shape,
                        channel=source.channel, z_reduction=source.z_reduction, load=load,
                        px=px, dt=dt, spatial=spatial, temporal=temporal, stack_name=stack_name, plane=plane),
            encoding="utf-8",
        )
        readme = ["In Fiji, run open_in_fiji.ijm from Plugins > Macros > Run."]
        if no_movie:
            readme.append("Use desktop Fiji. The macro opens the original movie or asks you to choose it.")
        if roi_name is not None:
            readme.append(f"To edit selections, open {roi_name} in ROI Manager.")
        if stack_name is not None:
            readme.append(f"{stack_name} holds all Z planes, times and channels.")
            if plane is None:
                readme.append("Tracks are on the merged movie. Selections with a Z position are on the stack.")
                if stack_rois:
                    readme.append(f"To edit stack selections, open {stack_zip} in ROI Manager.")
            else:
                readme.append(f"Tracks are on Fiji Z plane {plane + 1}. The tracks TIFF is the plane for TrackMate.")
            if depth is None:
                readme.append("The file gave no usable Z spacing. Set the voxel depth in Image > Properties.")
            readme.append(f"Run {_ROTATION_MACRO} to turn the first time point and save 3D rotation.tif.")
        (stage / "README.txt").write_text("\n".join(readme) + "\n", encoding="utf-8")
        stage.rename(destination)
    return destination

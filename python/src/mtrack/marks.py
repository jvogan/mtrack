"""Marks drawn on source movie pixels, and their clipboard representation."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, TYPE_CHECKING
from unicodedata import category

from .io import _atomic_write_bytes, _load_json_file
from .types import MAX_SAFE_INTEGER

if TYPE_CHECKING:
    from .imagej import Roi

SCHEMA = "mtrack.marks.v1"
ROI_RESULT_PROPERTY = "mtrack result"
_SEP = " · "
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
# Cf additions in Unicode 14 and 15, absent from Python 3.10's Unicode 13 data.
_NEW_FORMAT = re.compile(r"[\u0890\u0891\U00013439-\U0001343f]")
_ID = r"[^\s·]+"
_FIJI_NAME = re.compile(r"(?!m[0-9]+$)[A-Za-z][A-Za-z0-9_-]{0,15}")
_HASH = r"[0-9a-f]{64}"
_PREFIX = r"[0-9a-f]{12}"
_INT = r"(?:0|[1-9][0-9]{0,15})"
_DEC = r"-?(?:0|[1-9][0-9]*)\.[0-9]"
_XY = rf"x ({_DEC}), y ({_DEC})"
_HEADER = re.compile(rf"mtrack mark ({_ID})")
_START = re.compile(r"mtrack mark(?![A-Za-z0-9_])")
_FENCE = re.compile(r"```[A-Za-z0-9_-]*")
_COPY_AGAIN = "Copy the mark again from the viewer and paste it unchanged."
_FRAME = re.compile(rf"frame ({_INT}) \(Fiji ({_INT})\)(?:, ({_DEC}) s)?")
_VERTEX = rf"x {_DEC}, y {_DEC}"
_LINE = re.compile(rf"({_VERTEX}(?: to {_VERTEX})+) px \(({_DEC}) px(?:, ({_DEC}) µm)?\)")
_RECTANGLE = re.compile(rf"rectangle x ({_DEC}) to ({_DEC}), y ({_DEC}) to ({_DEC}) px")
_MAX_MARKS = 500
_MAX_VERTICES = 2000  # Paste marks limit.
_MAX_TRACK_IDS = 5000
_MAX_REGION_VERTICES = 500  # mt_regions polygon input limit.
_MAX_NOTE = 2000
_DIRECT_FIJI_REGION = "use mt_regions with the Fiji selection file, which counts Fiji's pixels directly"
_EMPTY_FIJI_AREA = "the area covers no pixel of the image. Redraw it to cover at least one pixel centre."
_RECTANGULAR_PIXELS = (
    "This movie has rectangular pixels, so Fiji's coordinates and mtrack's differ. "
    "Marks from Fiji are not supported for it yet."
)


class FijiOutlineTooDetailed(ValueError):
    """A single area that should go directly to regions as a Fiji file."""


def _object(value: Any, where: str, required: set[str], optional: set[str]) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    missing = required - value.keys()
    if missing:
        raise ValueError(f"{where}.{sorted(missing)[0]} is required")
    for key in value:
        if key not in required and key not in optional:
            raise ValueError(f"{where} has an unknown field {key!r}")


def _one_line(value: Any) -> bool:
    return isinstance(value, str) and not _CONTROL.search(value) and not _SURROGATE.search(value)


def _without_format(value: str) -> str:
    return "".join(char for char in _NEW_FORMAT.sub("", value) if category(char) != "Cf")


def _clipboard_line(value: str) -> str:
    return re.sub(r" +", " ", _CONTROL.sub(" ", _without_format(value)).replace("\u00a0", " "))


def _clipboard_name(value: str) -> str:
    trimmed = re.sub(r"^[\s.·]+|[\s.·]+$", "", _clipboard_line(value))
    return re.sub(r"(?<= )·(?= )", "-", trimmed)


def _movie_name(name: Any, where: str) -> None:
    if (not _one_line(name) or not name.strip() or name in (".", "..")
            or "/" in name or "\\" in name or _SEP in name):
        raise ValueError(f"{where} must be a file name without a path or ' · '")


def _whole(value: Any, where: str) -> None:
    if type(value) is not int or not 0 <= value <= MAX_SAFE_INTEGER:
        raise ValueError(f"{where} must be a nonnegative safe integer")


def _finite(value: Any, where: str) -> float:
    if type(value) in (int, float):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError(f"{where} must be a finite number")


def _corners(x0: float, x1: float, y0: float, y1: float) -> list[list[float]]:
    return [[y0, x0], [y0, x1], [y1, x1], [y1, x0]]


def _rectangle_axis(low: float, high: float) -> bool:
    return low < high or (low == high and float(low).is_integer())


def _note_length(note: str) -> int:
    # Match the one-line note and character count used by the viewer.
    return len(_clipboard_line(note).strip().encode("utf-16-le")) // 2


def _validate_mark(mark: Any, where: str, *, label: str) -> None:
    _object(mark, where, {"id", "kind", "frame", "points_yx"},
            {"shape", "track_ids", "note", "time_s", "length_um", "z_index"})
    if (not _one_line(mark["id"]) or not re.fullmatch(_ID, mark["id"])
            or _without_format(mark["id"]) != mark["id"]):
        raise ValueError(f"{where}.id must be one word")
    if mark["frame"] is not None:
        _whole(mark["frame"], f"{where}.frame")
    if "z_index" in mark:
        _whole(mark["z_index"], f"{where}.z_index")
    if "time_s" in mark:
        if mark["frame"] is None:
            raise ValueError(f"{where}.time_s is only for marks on a single frame")
        _finite(mark["time_s"], f"{where}.time_s")
    if "note" in mark:
        note = mark["note"]
        if not isinstance(note, str) or _SURROGATE.search(note):
            raise ValueError(f"{where}.note must be valid text")
    if "track_ids" in mark:
        ids = mark["track_ids"]
        if not isinstance(ids, list):
            raise ValueError(f"{label}'s track numbers must be a list.")
        if len(ids) > _MAX_TRACK_IDS:
            raise ValueError(f"{where}.track_ids supports at most {_MAX_TRACK_IDS} track IDs")
        for index, track_id in enumerate(ids):
            _whole(track_id, f"{where}.track_ids[{index}]")
        if len(set(ids)) != len(ids):
            raise ValueError(f"{where}.track_ids repeats a track ID")

    kind = mark["kind"]
    shape = mark.get("shape")
    if kind not in ("point", "line", "area"):
        raise ValueError(f"{where}.kind must be point, line, or area")
    if "length_um" in mark:
        if kind != "line":
            raise ValueError(f"{where}.length_um is only for lines")
        if _finite(mark["length_um"], f"{where}.length_um") <= 0:
            raise ValueError(f"{where}.length_um must be positive")
    if kind == "area" and shape not in ("rectangle", "polygon"):
        raise ValueError(f"{where}.shape must be rectangle or polygon for an area")
    if kind != "area" and "shape" in mark:
        raise ValueError(f"{where}.shape is only for areas")
    points = mark["points_yx"]
    if not isinstance(points, list):
        raise ValueError(f"{where}.points_yx must be an array of [y, x] pairs")
    if len(points) > _MAX_VERTICES:
        raise ValueError(f"{where}.points_yx has too many points (at most {_MAX_VERTICES})")
    minimum, maximum = {"point": (1, 1), "line": (2, None),
                        "rectangle": (4, 4), "polygon": (3, None)}[shape or kind]
    if len(points) < minimum or (maximum is not None and len(points) > maximum):
        expected = str(minimum) if maximum is not None else f"at least {minimum}"
        raise ValueError(f"{where}.points_yx must have {expected} pairs")
    for index, point in enumerate(points):
        field = f"{where}.points_yx[{index}]"
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError(f"{field} must be a [y, x] pair")
        _finite(point[0], f"{field}[0]")
        _finite(point[1], f"{field}[1]")
    if shape == "rectangle":
        ys, xs = zip(*points)
        corners = _corners(min(xs), max(xs), min(ys), max(ys))
        cycle = corners + corners
        if not (_rectangle_axis(min(xs), max(xs)) and _rectangle_axis(min(ys), max(ys))) or not any(
            points == cycle[start:start + 4] or points == cycle[start:start + 4][::-1]
            for start in range(4)
        ):
            raise ValueError(f"{where}.points_yx must trace the four corners of an axis-aligned rectangle")
        _shape_text(mark)


def _validate_document(document: Any, *, clipboard: bool = False) -> str:
    _object(document, "marks document", {"schema", "movie", "marks"}, {"result_id"})
    if document["schema"] != SCHEMA:
        raise ValueError(f"marks document.schema must be {SCHEMA}")
    movie = document["movie"]
    _object(movie, "movie", {"name"}, {"sha256"})
    name = movie["name"]
    if clipboard and isinstance(name, str):
        name = _clipboard_name(name)
    _movie_name(name, "movie.name")
    if "sha256" in movie and (
        not isinstance(movie["sha256"], str) or not re.fullmatch(_HASH, movie["sha256"])
    ):
        raise ValueError("movie.sha256 must be 64 lowercase hex digits")
    if "result_id" in document and (
        not isinstance(document["result_id"], str)
        or not re.fullmatch(rf"(?:(?:sha256:)?{_HASH}|{_PREFIX})", document["result_id"])
    ):
        raise ValueError("result_id must be a SHA-256 result identity or its 12-digit prefix")
    if not isinstance(document["marks"], list):
        raise ValueError("marks must be an array")
    if len(document["marks"]) > _MAX_MARKS:
        raise ValueError(f"marks: more than {_MAX_MARKS} marks")
    ids: set[str] = set()
    for index, mark in enumerate(document["marks"]):
        where = f"marks[{index}]"
        _validate_mark(mark, where, label=f"Mark {index + 1}")
        if "note" in mark and _note_length(mark["note"]) > _MAX_NOTE:
            raise ValueError(f"Mark {index + 1}'s note exceeds {_MAX_NOTE:,} characters.")
        if mark["id"] in ids:
            raise ValueError(f"{where}.id repeats mark ID {mark['id']!r}")
        ids.add(mark["id"])
    return name


def validate(document: Any) -> dict[str, Any]:
    """Validate a marks document and return it without changing it."""
    _validate_document(document)
    return document


def load(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read and validate a JSON sidecar."""
    return validate(_load_json_file(path, label="marks", reject_nonfinite=False))


def load_for_movie(
    path: str | os.PathLike[str], *, name: str | None, sha256: str | None,
    result_ids: Sequence[str | None], label: str, bounds: tuple[int, int, int] | None = None,
    rebind_to: str | None = None,
) -> dict[str, Any]:
    """Read marks and check the movie and optional result they identify."""
    document = load(path)
    movie = document["movie"]
    result_digest = document.get("result_id", "").removeprefix("sha256:")
    if "sha256" in movie:
        if movie["sha256"] != (sha256 or "").removeprefix("sha256:"):
            raise ValueError(f"{label} belongs to a different movie (SHA-256 mismatch)")
    elif name and movie["name"] != name:
        # A viewer normalizes its clipboard caption in both text and saved
        # sidecars. Without a movie checksum, only the exact result can prove
        # that this normalized name refers to the expected source.
        same_result = len(result_digest) == 64 and any(
            (result_id or "").removeprefix("sha256:") == result_digest for result_id in result_ids
        )
        if not same_result or movie["name"] != _clipboard_name(name):
            raise ValueError(f"{label} names a different movie")
    if "result_id" in document:
        if not any((result_id or "").removeprefix("sha256:").startswith(result_digest)
                   for result_id in result_ids):
            if rebind_to is None or "sha256" not in movie:
                raise ValueError(f"{label} belongs to another tracking result")
            # The movie was verified above. The viewer finds the tracks again
            # using the shape and frame, just as it does for a newly drawn mark.
            document["result_id"] = rebind_to
            for mark in document["marks"]:
                mark.pop("track_ids", None)
    if bounds is not None:
        frames, height, width = bounds
        for index, mark in enumerate(document["marks"], 1):
            frame = mark["frame"]
            if frame is not None and frame >= frames:
                raise ValueError(f"Mark {index} is on frame {frame}, past the movie's last frame ({frames - 1}).")
            for point, (y, x) in enumerate(mark["points_yx"], 1):
                if not (-0.5 <= y <= height - 0.5 and -0.5 <= x <= width - 0.5):
                    raise ValueError(f"Mark {index}'s point {point} is outside the {width} by {height} px image.")
    return document


def save(document: dict[str, Any], path: str | os.PathLike[str]) -> Path:
    """Validate and atomically write a UTF-8 JSON sidecar."""
    payload = json.dumps(validate(document), ensure_ascii=False, indent=2, allow_nan=False)
    return _atomic_write_bytes(path, (payload + "\n").encode("utf-8"))


def _vertices(text: str, separator: str, minimum: int) -> list[list[float]]:
    points = []
    for vertex in text.split(separator):
        xy = re.fullmatch(_XY, vertex)
        if xy is None:
            raise ValueError("each vertex must be written 'x X, y Y' with one decimal place")
        x, y = map(float, xy.groups())
        points.append([y, x])
    if len(points) < minimum:
        raise ValueError(f"this shape needs at least {minimum} vertices")
    return points


def _geometry(text: str, mark: dict[str, Any]) -> None:
    if text.startswith("point ") and text.endswith(" px"):
        mark.update(kind="point", points_yx=_vertices(text[6:-3], "\n", 1))
    elif text.startswith("polygon ") and text.endswith(" px"):
        mark.update(kind="area", shape="polygon", points_yx=_vertices(text[8:-3], "; ", 3))
    elif rectangle := _RECTANGLE.fullmatch(text):
        x0, x1, y0, y1 = map(float, rectangle.groups())
        if not (_rectangle_axis(x0, x1) and _rectangle_axis(y0, y1)):
            raise ValueError("rectangle bounds must increase or name a single pixel centre")
        mark.update(kind="area", shape="rectangle", points_yx=_corners(x0, x1, y0, y1))
    elif text.startswith("line ") and (line := _LINE.fullmatch(text[5:])):
        vertices, length_px, length_um = line.groups()
        if _finite(float(length_px), "line length in px") < 0:
            raise ValueError("line length in px must be nonnegative")
        mark.update(kind="line", points_yx=_vertices(vertices, " to ", 2))
        if length_um is not None:
            mark["length_um"] = float(length_um)
    else:
        raise ValueError("expected point, line, rectangle, or polygon geometry with one decimal place")


def _detail(text: str, mark: dict[str, Any]) -> None:
    parts = text.split(_SEP)
    if len(parts) not in (2, 3):
        raise ValueError("expected frame, shape, and optional track IDs separated by ' · '")
    when = parts[0]
    if plane := re.search(rf", Fiji Z plane ({_INT})$", when):
        mark["z_index"] = int(plane[1]) - 1
        when = when[:plane.start()]
    if when == "all frames":
        mark["frame"] = None
    elif frame := _FRAME.fullmatch(when):
        mark["frame"] = int(frame[1])
        if int(frame[2]) != mark["frame"] + 1:
            raise ValueError("the Fiji frame must be the source frame plus one")
        if frame[3] is not None:
            mark["time_s"] = float(frame[3])
    else:
        raise ValueError("expected 'all frames' or 'frame F (Fiji F+1)' with optional seconds")
    _geometry(parts[1], mark)
    if len(parts) == 3:
        tracks = re.fullmatch(rf"(track|tracks) ({_INT}(?:, {_INT})*)", parts[2])
        if tracks is None:
            raise ValueError("expected 'track ID' or 'tracks ID, ID, ...'")
        ids = [int(value) for value in tracks[2].split(", ")]
        if (tracks[1] == "track") != (len(ids) == 1):
            raise ValueError("use 'track' for one ID and 'tracks' for several")
        mark["track_ids"] = ids


def _paste_lines(text: str) -> list[str]:
    if not isinstance(text, str):
        raise ValueError("marks paste must be text")
    if _SURROGATE.search(text):
        raise ValueError("marks paste contains invalid Unicode")
    lines = text.replace("\r\n", "\n").replace("\u00a0", " ").strip("\n").split("\n")
    # A whole paste may be quoted and fenced, in either order.
    quoted = fenced = False
    for _ in range(2):
        if not quoted and lines[0].startswith("> "):
            if not all(not line or line.startswith("> ") or line == ">" for line in lines):
                raise ValueError("a quote prefix must cover the whole paste")
            lines = [line[2:] for line in lines]
            quoted = True
        elif not fenced:
            inner = _fenced_after_sentences(lines)
            if inner is None:
                if _FENCE.fullmatch(lines[0]):
                    raise ValueError("a code fence must surround the whole paste")
                break
            lines = inner
            fenced = True
        else:
            break
    return lines


def _looks_like_mark_or_wrapper(line: str) -> bool:
    stripped = _CONTROL.sub(" ", _without_format(line)).lstrip()
    return stripped.startswith((">", "```")) or _START.match(stripped) is not None


def _fenced_after_sentences(lines: list[str]) -> list[str] | None:
    # Plain sentences can surround the fenced request. Nothing outside it may
    # start like a mark, quote or fence.
    opening = next((i for i, line in enumerate(lines) if _FENCE.fullmatch(line)), None)
    if opening is None:
        return None
    closing = next((i for i in range(opening + 1, len(lines)) if lines[i] == "```"), None)
    if closing is None or closing < opening + 2:
        return None
    if any(map(_looks_like_mark_or_wrapper, lines[:opening] + lines[closing + 1:])):
        return None
    return lines[opening + 1:closing]


def parse_text(text: str) -> dict[str, Any]:
    """Read clipboard blocks with optional chat quoting and prose around a fence."""
    try:
        return _parse_text(_paste_lines(text))
    except ValueError as exc:
        raise ValueError(f"{exc}. {_COPY_AGAIN}") from exc


def _parse_text(lines: list[str]) -> dict[str, Any]:
    document: dict[str, Any] = {"schema": SCHEMA, "marks": []}
    ids: set[str] = set()
    for index, line in enumerate(lines):
        where = f"marks paste line {index + 1}"
        if not _START.match(line):
            if _looks_like_mark_or_wrapper(line):
                raise ValueError(f"{where}: unexpected text before a mark or outside its code fence")
            continue
        if _CONTROL.search(line):
            raise ValueError(f"{where}: control or line-break character in header")
        if _without_format(line) != line:
            raise ValueError(f"{where}: format character in header")
        header = line.split(_SEP)
        match = _HEADER.fullmatch(header[0])
        if match is None or len(header) not in (2, 3):
            raise ValueError(f"{where}: expected 'mtrack mark ID · MOVIE' and optional 12-digit result prefix")
        mark_id, name = match[1], header[1]
        _movie_name(name, f"{where}: movie.name")
        result_id = None
        if len(header) == 3:
            prefix = re.fullmatch(rf"result ({_PREFIX})", header[2])
            if prefix is None:
                raise ValueError(f"{where}: result must have a 12-digit hex prefix")
            result_id = prefix[1]
        if document["marks"]:
            if name != document["movie"]["name"] or result_id != document.get("result_id"):
                raise ValueError(f"{where}: all marks must name the same movie and result")
        else:
            document["movie"] = {"name": name}
            if result_id is not None:
                document["result_id"] = result_id
        if mark_id in ids:
            raise ValueError(f"{where}: repeated mark ID {mark_id!r}")
        if len(document["marks"]) >= _MAX_MARKS:
            raise ValueError(f"{where}: more than {_MAX_MARKS} marks")
        mark: dict[str, Any] = {"id": mark_id}
        if index + 1 >= len(lines) or not lines[index + 1]:
            raise ValueError(f"{where}: missing frame and shape line")
        try:
            if _CONTROL.search(lines[index + 1]):
                raise ValueError("control or line-break character in frame and shape")
            if _without_format(lines[index + 1]) != lines[index + 1]:
                raise ValueError("format character in frame and shape")
            _detail(lines[index + 1], mark)
        except ValueError as exc:
            raise ValueError(f"marks paste line {index + 2} ({mark_id}): {exc}") from exc
        note_line = lines[index + 2] if index + 2 < len(lines) else ""
        cleaned_note = _without_format(note_line)
        if cleaned_note.startswith("note:"):
            if _CONTROL.search(note_line):
                raise ValueError(f"marks paste line {index + 3} ({mark_id}): control or line-break character in note")
            if not cleaned_note.startswith("note: "):
                raise ValueError(f"marks paste line {index + 3} ({mark_id}): expected 'note: TEXT'")
            mark["note"] = cleaned_note[6:]
        _validate_mark(mark, f"{where} ({mark_id})", label=f"Mark {len(document['marks']) + 1}")
        ids.add(mark_id)
        document["marks"].append(mark)
    if not document["marks"]:
        raise ValueError("marks paste contains no 'mtrack mark' blocks")
    return document


def _decimal(value: float) -> str:
    # Match JavaScript toFixed at binary half ties (for example 1.25).
    with localcontext() as context:
        context.prec = 325  # one decimal even at the largest finite float
        rounded = Decimal.from_float(float(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return str(rounded if rounded else abs(rounded))


def _xy(point: list[float]) -> str:
    y, x = point
    return f"x {_decimal(x)}, y {_decimal(y)}"


def _shape_text(mark: dict[str, Any]) -> str:
    points = mark["points_yx"]
    if mark["kind"] == "point":
        return f"point {_xy(points[0])} px"
    if mark["kind"] == "line":
        printed = [[float(_decimal(value)) for value in point] for point in points]
        px = 0.0
        for (y0, x0), (y1, x1) in zip(printed, printed[1:]):
            high, low = sorted((abs(y1 - y0), abs(x1 - x0)), reverse=True)
            if high:
                ratio = low / high
                px += high * math.sqrt(1 + ratio * ratio)
        px = _finite(px, "line length")
        length = f"{_decimal(px)} px"
        if "length_um" in mark:
            # Keep the displayed value positive so the text can be parsed back.
            length += f", {_decimal(max(mark['length_um'], 0.1))} µm"
        return "line " + " to ".join(map(_xy, points)) + f" px ({length})"
    if mark["shape"] == "polygon":
        return "polygon " + "; ".join(map(_xy, points)) + " px"
    ys, xs = zip(*points)
    if any(min(axis) != max(axis) and _decimal(min(axis)) == _decimal(max(axis)) for axis in (xs, ys)):
        raise ValueError(f"mark {mark['id']}: rectangle is too small at one decimal place")
    return (f"rectangle x {_decimal(min(xs))} to {_decimal(max(xs))}, "
            f"y {_decimal(min(ys))} to {_decimal(max(ys))} px")


def format_text(document: dict[str, Any]) -> str:
    """Write canonical clipboard text at one decimal place."""
    name = _validate_document(document, clipboard=True)
    result_id = document.get("result_id", "").removeprefix("sha256:")
    blocks = []
    for mark in document["marks"]:
        header = f"mtrack mark {mark['id']}{_SEP}{name}"
        if result_id:
            header += f"{_SEP}result {result_id[:12]}"
        frame = mark["frame"]
        when = "all frames" if frame is None else f"frame {frame} (Fiji {frame + 1})"
        if "time_s" in mark:
            when += f", {_decimal(mark['time_s'])} s"
        if "z_index" in mark:
            when += f", Fiji Z plane {mark['z_index'] + 1}"
        detail = when + _SEP + _shape_text(mark)
        ids = mark.get("track_ids", [])
        if ids:
            detail += _SEP + ("track " if len(ids) == 1 else "tracks ")
            detail += ", ".join(map(str, ids))
        block = [header, detail]
        if "note" in mark:
            note = _clipboard_line(mark["note"]).strip()
            if note:
                block.append(f"note: {note}")
        blocks.append("\n".join(block))
    return "\n\n".join(blocks)


def _rectangle_centres(roi: Roi, height: int, width: int) -> list[list[float]] | None:
    (top, left), (bottom, right) = roi.points_yx
    # ROI coordinates have already been shifted by half a pixel. For a
    # whole-pixel box, move its edges to the centres of its included pixels.
    if all((edge + 0.5).is_integer() for edge in (top, left, bottom, right)):
        x0, x1 = max(0, left + 0.5), min(width - 1, right - 0.5)
        y0, y1 = max(0, top + 0.5), min(height - 1, bottom - 0.5)
        if x0 > x1 or y0 > y1:
            raise ValueError(_EMPTY_FIJI_AREA)
        return _corners(x0, x1, y0, y1)
    return None


def _area_outline(roi: Roi, height: int, width: int) -> tuple:
    from .imagej import _pixel_outline, roi_mask

    paths = _pixel_outline(roi_mask(roi, (height, width)))
    if not paths:
        raise ValueError(_EMPTY_FIJI_AREA)
    outline = paths[0]
    if len(paths) != 1 or len(set(outline)) != len(outline):
        raise ValueError(f"the area cannot be drawn as one outline without holes. To count it, {_DIRECT_FIJI_REGION}.")
    if len(outline) > _MAX_REGION_VERTICES:
        raise ValueError(
            f"the area has too many corners for a mark to send to regions. To count it, {_DIRECT_FIJI_REGION}."
        )
    return outline


def _line_vertices(roi: Roi, height: int, width: int, frames: int) -> list[tuple[float, float]]:
    from .kymograph import MAX_FLOAT_CELLS_PER_ROI, kymograph_sample_count

    # Use the same coordinates in the returned call as in the pasted mark.
    vertices: list[tuple[float, float]] = []
    for y, x in roi.points_yx:
        point = (float(_decimal(y)), float(_decimal(x)))
        if not vertices or point != vertices[-1]:
            vertices.append(point)
    if len(vertices) < 2:
        raise ValueError("the line would round to the same point when copied. Draw a longer line in Fiji.")
    if len(vertices) > _MAX_VERTICES:
        raise ValueError(f"the line exceeds the viewer's {_MAX_VERTICES}-vertex limit")
    if any(not (0 <= y <= height - 1 and 0 <= x <= width - 1) for y, x in vertices):
        raise ValueError("draw the line with every vertex on or between source pixel centres")
    if any(max(point) > 1_000_000 for point in vertices):
        raise ValueError("one of the line's coordinates is too large for a kymograph")
    if frames * kymograph_sample_count(vertices) > MAX_FLOAT_CELLS_PER_ROI:
        raise ValueError("the line is too long for the kymograph size limit. Draw a shorter line in Fiji.")
    return vertices


def _returned_rectangle_fields(roi: Roi, result_id: str | None) -> dict[str, Any]:
    """Recover an area mark's metadata using the rectangle export convention."""
    from .imagej import _ROI_ROLE_PATTERN

    match = re.fullmatch(rf"mark ({_ID})", roi.name)
    if not match or not _one_line(roi.name) or _without_format(roi.name) != roi.name:
        return {}
    if not any(role and role[1] == "mark" for role in map(_ROI_ROLE_PATTERN.fullmatch, roi.properties.splitlines())):
        return {}
    fields: dict[str, Any] = {"id": match[1]}
    properties = dict(line.split(": ", 1) for line in roi.properties.splitlines() if ": " in line)
    if "note" in properties:
        fields["note"] = _clipboard_line(properties["note"]).strip()
    track_ids = properties.get("track_ids", "")
    digest = (result_id or "").removeprefix("sha256:")
    recorded_digest = properties.get(ROI_RESULT_PROPERTY, "").removeprefix("sha256:")
    if (re.fullmatch(_HASH, digest) and digest == recorded_digest
            and re.fullmatch(rf"{_INT}(?:, {_INT})*", track_ids)):
        ids = list(map(int, track_ids.split(", ")))
        if max(ids) <= MAX_SAFE_INTEGER and len(ids) <= _MAX_TRACK_IDS and len(set(ids)) == len(ids):
            fields["track_ids"] = ids
    return fields


def _fiji_plane_notice(recorded: int | None, z: int | str | None, planes: int | None) -> str | None:
    if recorded is None:
        return None
    fiji_plane = recorded + 1
    if planes is not None and recorded >= planes:
        raise ValueError(f"Fiji Z plane {fiji_plane} is outside this movie's {planes} Z planes")
    if z in ("max", "mean"):
        method = "maximum" if z == "max" else "mean"
        return f"Fiji Z plane {fiji_plane} is included in the {method} projection of all Z planes."
    return None


def import_rois(
    path: str | os.PathLike[str], *, movie: dict[str, str], height: int, width: int,
    frames: int, result_id: str | None = None, pixel_size_um: float | None = None,
    frame_interval_s: float | None = None, frame_times_s: Sequence[float | None] | None = None,
    channel: int = 0, stack_channels: int | None = None, stack_planes: int | None = None,
    z: int | str | None = None, rectangular_pixels: bool = False, used_mark_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Turn Fiji selections into marks, retaining their source frame and Z."""
    if rectangular_pixels:
        raise ValueError(_RECTANGULAR_PIXELS)

    from .imagej import _AREAS, _LINES, read_rois, require_channel, resolve_point_position

    document: dict[str, Any] = {"schema": SCHEMA, "movie": dict(movie), "marks": []}
    if not _one_line(movie["name"]) or _SEP in movie["name"]:
        document["movie"]["name"] = _clipboard_name(movie["name"])
    if result_id is not None:
        document["result_id"] = result_id
    marks = document["marks"]
    notices = []
    line_widths_px = {}
    used_ids = set(used_mark_ids)
    imported_ids: set[str] = set()
    next_fiji_number = 1

    def skipped(name: str, reason: str) -> None:
        notices.append([name, f"Skipped: {reason}"])

    skipped_overlays = 0

    def note_overlay() -> None:
        nonlocal skipped_overlays
        skipped_overlays += 1

    rois = read_rois(path, max_entries=_MAX_MARKS, on_overlay=note_overlay,
                    on_invalid=lambda name, error: skipped(_clipboard_line(name), str(error)))
    retrack = "channel in mt_track, then give that tracking result"
    stacked_positions = (stack_channels or 1) > 1 or (stack_planes or 1) > 1
    tracked_plane = stack_planes // 2 if z == "middle" and stack_planes is not None else z
    for roi in rois:
        name = _clipboard_line(roi.name).strip() or _clipboard_line(Path(roi.entry).stem).strip()
        if roi.kind == "composite":
            skipped(name, f"a composite selection cannot be represented as a mark. To count it, {_DIRECT_FIJI_REGION}.")
            continue
        if roi.kind == "point":
            positions = roi.point_positions or (0,) * len(roi.points_yx)
            geometries = (((point,), position) for point, position in zip(roi.points_yx, positions))
            kind = "point"
        elif roi.kind in _LINES:
            geometries = [(roi.points_yx, 0)]
            kind = "line"
        elif roi.kind in _AREAS:
            geometries = [(roi.points_yx, 0)]
            kind = "area"
        else:
            skipped(name, f"a {roi.kind} selection cannot be represented as a mark")
            continue

        for index, (vertices, position) in enumerate(geometries, 1):
            label = f"{name} (point {index})" if kind == "point" and len(roi.points_yx) > 1 else name
            if len(marks) >= _MAX_MARKS:
                skipped(name, f"the viewer accepts at most {_MAX_MARKS} marks per paste")
                break
            roi_channel, plane, frame = roi.channel, roi.z_slice, roi.frame
            try:
                # Fiji's ROI Manager can save zero for each point while the
                # selection header still records where it was drawn.
                if position:
                    roi_channel, plane, frame = resolve_point_position(
                        position, channels=stack_channels, planes=stack_planes, frames=frames,
                    )
                elif (stacked_positions and frame is not None
                      and roi_channel is None and plane is None and not roi.hyperstack):
                    roi_channel, plane, frame = resolve_point_position(
                        frame + 1, channels=stack_channels, planes=stack_planes, frames=frames,
                        label="Fiji ROI",
                    )
                require_channel(roi_channel, channel, "This point" if kind == "point" else "This ROI",
                                input_name=retrack)
                projection_notice = _fiji_plane_notice(plane, z, stack_planes)
            except ValueError as exc:
                skipped(label, str(exc))
                continue
            if frame is not None and frame >= frames:
                skipped(label, f"Fiji frame {frame + 1} is outside the {frames}-frame movie")
                continue
            shape = None
            returned = {}
            try:
                if kind == "area":
                    if len(vertices) > _MAX_REGION_VERTICES:
                        raise FijiOutlineTooDetailed(
                            f"This one outline is too detailed for one reply. To count it, {_DIRECT_FIJI_REGION}."
                        )
                    centres = _rectangle_centres(roi, height, width) if roi.kind == "rectangle" else None
                    if centres is None:
                        vertices = _area_outline(roi, height, width)
                        shape = "polygon"
                    else:
                        vertices, shape = centres, "rectangle"
                    if centres is not None or roi.kind == "polygon":
                        returned = _returned_rectangle_fields(roi, result_id)
                elif kind == "line":
                    vertices = _line_vertices(roi, height, width, frames)
            except ValueError as exc:
                if isinstance(exc, FijiOutlineTooDetailed) and len(rois) == 1 and not notices:
                    raise
                skipped(label, str(exc))
                continue
            if any(not (-0.5 <= y <= height - 0.5 and -0.5 <= x <= width - 0.5)
                   for y, x in vertices):
                skipped(label, f"coordinates are outside the {width} × {height} px movie")
                continue
            mark_id = returned.get("id")
            note = returned.get("note")
            # A returned viewer area keeps its existing mark name.
            if mark_id is None or mark_id in imported_ids:
                if _FIJI_NAME.fullmatch(roi.name) and roi.name not in used_ids:
                    mark_id = roi.name
                else:
                    while f"fiji{next_fiji_number}" in used_ids:
                        next_fiji_number += 1
                    mark_id = f"fiji{next_fiji_number}"
                    fiji_note = f"Fiji: {name}"
                    note = f"{note} · {fiji_note}" if note else fiji_note
            if note is not None and _note_length(note) > _MAX_NOTE:
                skipped(label, f"the note would exceed the viewer's {_MAX_NOTE}-character limit")
                continue
            mark = {"id": mark_id, "kind": kind, "frame": frame,
                    "points_yx": [[float(y), float(x)] for y, x in vertices]}
            if plane is not None and stack_planes != 1:
                mark["z_index"] = plane
            if note is not None:
                mark["note"] = note
            if "track_ids" in returned and ("z_index" not in mark or plane == tracked_plane):
                mark["track_ids"] = returned["track_ids"]
            if shape is not None:
                mark["shape"] = shape
            if frame is not None:
                stamp = frame_times_s[frame] if frame_times_s is not None and frame < len(frame_times_s) else None
                if stamp is not None:
                    mark["time_s"] = stamp
                elif frame_interval_s is not None:
                    mark["time_s"] = frame * frame_interval_s
            if kind == "line" and pixel_size_um is not None:
                length = sum(math.dist(a, b) for a, b in zip(vertices, vertices[1:])) * pixel_size_um
                if length > 0:
                    mark["length_um"] = length
            try:
                _shape_text(mark)
            except ValueError as exc:
                skipped(label, str(exc))
                continue
            marks.append(mark)
            used_ids.add(mark_id)
            imported_ids.add(mark_id)
            if projection_notice:
                notices.append([label, projection_notice])
            if roi.stroke_width_px is not None:
                line_widths_px[mark_id] = roi.stroke_width_px
    return {"document": validate(document), "text": format_text(document), "notices": notices,
            "skipped_overlays": skipped_overlays, "line_widths_px": line_widths_px}


def main() -> int:
    """Read marks for the connector. A paste travels on standard input."""
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--path")
    source.add_argument("--text", action="store_true")
    source.add_argument("--roi-file")
    args = parser.parse_args()
    try:
        if args.roi_file:
            document = import_rois(args.roi_file, **json.load(sys.stdin))
        else:
            document = load(args.path) if args.path else validate(parse_text(sys.stdin.buffer.read().decode("utf-8")))
        print(json.dumps(document, ensure_ascii=True, allow_nan=False, separators=(",", ":")))
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

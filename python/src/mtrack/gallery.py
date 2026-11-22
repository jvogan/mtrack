"""Tiled review page: many movies on one self-contained HTML page.

:func:`write_html` lays out many movies as tiles with one shared time control.
A reviewer plays them together, opens one tile at a time for its flags and
numbers, marks each movie keep, needs fix or exclude, and exports those marks
as CSV or JSON. The page is presentation only. Every number on it comes from a
tracking result computed in Python; the browser formats numbers and computes
none.

Tiles are previews. Each movie is downsampled to at most ``max_tile_px`` on its
long side and to at most ``max_frames`` frames, contrast-scaled over its own
stack, and JPEG-encoded with the tracking viewer's sprite-sheet encoder
(:func:`mtrack.viewer.encode_movie_with_report`). The page states the preview
size and frame step, and the embedded data records them per movie.

Typical use from a Python cell::

    from mtrack import gallery
    items = [gallery.from_result(r, label=name, group="control")
             for name, r in results.items()]
    items += gallery.z_planes("stack.tif", axes="TZYX",
                              track={"method": "dog"})
    gallery.write_html(items, "review.html", title="EB3, 12 cells")

From a shell, or from the connector::

    python -m mtrack.gallery review.html a.bundle.json b.bundle.json
    python -m mtrack.gallery review.html --spec items.json

A spec file lists the items. Relative paths resolve against the spec's own
folder::

    {"title": "EB3 review", "max_frames": 60,
     "items": [
       {"bundle": "cell01.bundle.json", "label": "cell 1", "group": "control",
        "viewer_html": "cell01.viewer.html"},
       {"result": "cell02.result.json", "movie": "cell02.tif"},
       {"movie": "cell03.tif", "pixel_size_um": 0.107, "frame_interval_s": 2},
       {"z_planes": "stack.tif", "axes": "TZYX", "planes": [0, 1, 2]},
       {"channels": "two-colour.tif"}]}

Each item names one of ``bundle``, ``result`` (with ``movie``), ``movie``,
``z_planes`` or ``channels``, plus optional ``label`` and ``group``. Bundle and
result items also take ``viewer_html``. Movie, plane and channel items take the
loader options ``channel``, ``series``, ``z``, ``axes``, ``pixel_size_um``,
``frame_interval_s`` and ``frame_range``; plane and channel items also take
``planes``. A key on an item kind that does not use it is refused. Top-level
options are ``title``, ``theme`` (``light`` by default, ``dark``, or ``auto``
to follow the reader's system), ``max_tile_px``, ``max_frames``, ``quality``
and ``max_bytes_mb``; command-line flags override them. The output name must
end in ``.html`` and must not name an input. The command line never runs
tracking.

Tracking in mtrack is two-dimensional: on one z plane or on a projection.
:func:`z_planes` makes one tile per plane, and the page says on every such tile
that its tracks belong to that plane alone and are not linked across planes.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import hashlib
import html
import io as _io
import json
import math
from pathlib import Path
import re
from statistics import median
import sys
from typing import Any, Callable, Iterable, Optional, Sequence

import numpy as np

from .types import SCHEMA_RESULT, SCHEMA_VIEWER, Movie, Result

__all__ = [
    "SCHEMA_GALLERY",
    "SCHEMA_TRIAGE",
    "GalleryItem",
    "as_item",
    "build_payload",
    "channels",
    "from_bundle",
    "from_file",
    "from_movie",
    "from_result",
    "main",
    "template_sha256",
    "write_html",
    "z_planes",
]

#: Schema of the data embedded in the page.
SCHEMA_GALLERY = "mtrack.gallery.v1"
#: Schema of the review sheet the page exports.
SCHEMA_TRIAGE = "mtrack.gallery.triage.v1"

THEMES = ("light", "dark", "auto")
DEFAULT_MAX_TILE_PX = 144
DEFAULT_MAX_FRAMES = 60
DEFAULT_QUALITY = 60
DEFAULT_MAX_BYTES_MB = 12.0
#: A page with more tiles than this is slow to scan and to open; split it.
MAX_ITEMS = 200
#: Rows of the per-track list embedded for each movie. The full tracking
#: viewer lists every track; the gallery is for triage.
MAX_TRACK_ROWS = 500
#: Frames of history drawn behind each comet head.
TAIL_FRAMES = 8
MAX_LABEL_CHARS = 200
#: Largest frame array a viewer bundle may decode into: ``n_frames * tile_h_px
#: * tile_w_px`` bytes, checked before it is allocated. Sheets are decoded one
#: at a time, so they are not added to it. Real movies through the viewer's
#: defaults (``viewer.encode_movie_with_report``, 24 MB byte budget) decode to
#: 4.3 (EB3, 127 x 512 x 512) and 8.8 (CIL:40366, 93 x 515 x 650) bytes of
#: frames per encoded byte, so a full 24 MB page holds 0.10 to 0.21 GiB and
#: 2 GiB is ten times that. Blank frames compress further: a uniform 1024 px
#: movie fits 255 full sheets, 4.0 GiB of frames, in 24 MiB at the default
#: JPEG quality, and such a page is refused with the remedy.
MAX_BUNDLE_FRAME_BYTES = 2 << 30

_TEMPLATE = Path(__file__).with_name("_gallery.html")
#: The 3D view a z-stack's plane gallery adds (mtrack.volume); other pages never carry it.
_TEMPLATE_3D = Path(__file__).with_name("_gallery_3d.html")
_SEVERITY = {"error": 3, "warn": 2, "info": 1}
_KNOWN = frozenset({"metadata", "user"})
_LEGACY_KNOWN = frozenset({"metadata", "user", "provided"})
# A relative link to an HTML file: no scheme, no absolute path, no query or
# fragment, no backslash or control character. The page applies the same test
# before it sets an href.
_SAFE_LINK = re.compile(
    r"^(?![A-Za-z][A-Za-z0-9+.\-]*:)(?![/\\\s])[^\\?#\x00-\x1f\x7f]{1,1024}\.html?$"
)

MARKS = {
    "keep": "Keep: the tracking looks right for this movie.",
    "needs_fix": "Needs fix: worth keeping after correction (curation, re-tracking or parameters).",
    "exclude": "Exclude: leave this movie out of the analysis.",
}


def template_text() -> str:
    """Return the page template that :func:`write_html` fills."""
    return _TEMPLATE.read_text(encoding="utf-8")


def template_sha256() -> str:
    """Identify the page template; every page carries it in a meta tag."""
    return hashlib.sha256(_TEMPLATE.read_bytes()).hexdigest()


# ─────────────────────────────────────────────────────────────────────────────
# items
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GalleryItem:
    """One tile: one view of one movie, with or without a tracking result.

    Build items with :func:`from_result`, :func:`from_movie`,
    :func:`from_file`, :func:`from_bundle`, :func:`z_planes` or
    :func:`channels` rather than by hand.

    ``frames`` are the pixels the tile shows, ``(T, Y, X)``. ``result`` is the
    canonical ``mtrack.result.v1`` document, or ``None`` for a movie that has
    not been tracked. ``source`` carries the movie's identity and calibration
    as recorded at load time. ``frame_step`` is the number of acquired frames
    per frame of ``frames``; it is 1 except for a viewer bundle that already
    kept every n-th frame. ``display_ready`` marks frames that are already
    contrast-mapped to 0–255. ``movie`` keeps the loaded :class:`Movie` when
    there is one, so an untracked plane can be tracked later.
    """

    label: Optional[str]
    frames: np.ndarray = field(repr=False)
    result: Optional[dict[str, Any]] = field(default=None, repr=False)
    source: dict[str, Any] = field(default_factory=dict, repr=False)
    group: Optional[str] = None
    viewer_html: Optional[str] = None
    plane: Optional[dict[str, Any]] = None
    frame_step: int = 1
    display_ready: bool = False
    movie: Optional[Movie] = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "label", _clean_text(self.label, "label", optional=True))
        object.__setattr__(self, "group", _clean_text(self.group, "group", optional=True))
        object.__setattr__(self, "viewer_html", _check_link(self.viewer_html))
        object.__setattr__(self, "plane", _check_plane(self.plane))
        frames = self.frames
        if not isinstance(frames, np.ndarray) or frames.ndim != 3 or min(frames.shape) < 1:
            raise ValueError("GalleryItem.frames must be a non-empty (T, Y, X) array")
        if (
            isinstance(self.frame_step, bool)
            or not isinstance(self.frame_step, (int, np.integer))
            or int(self.frame_step) < 1
        ):
            raise ValueError("GalleryItem.frame_step must be a positive integer")
        object.__setattr__(self, "frame_step", int(self.frame_step))
        if self.result is not None and not isinstance(self.result, dict):
            raise ValueError("GalleryItem.result must be an mtrack.result.v1 dict or None")
        if not isinstance(self.source, dict):
            raise ValueError("GalleryItem.source must be a dict")

    @property
    def tracked(self) -> bool:
        """True when the tile has a tracking result."""
        return self.result is not None


def _clean_text(value: Any, name: str, *, optional: bool) -> Optional[str]:
    if value is None:
        if optional:
            return None
        raise ValueError(f"{name} is required")
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string; got {type(value).__name__}")
    text = " ".join(value.split())
    if not text:
        if optional:
            return None
        raise ValueError(f"{name} must not be empty")
    if len(text) > MAX_LABEL_CHARS:
        raise ValueError(f"{name} must be at most {MAX_LABEL_CHARS} characters")
    return text


def _check_link(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not _SAFE_LINK.match(value) or value != value.strip():
        raise ValueError(
            "viewer_html must be a relative path to an .html file, such as "
            "'viewers/cell-01.viewer.html': no scheme, no leading slash, no query, "
            f"no backslash; got {value!r}"
        )
    return value


def _check_plane(value: Any) -> Optional[dict[str, Any]]:
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("axis") not in ("z", "channel"):
        raise ValueError("plane must be {'axis': 'z' | 'channel', 'index': int, 'count': int | None}")
    index, count = value.get("index"), value.get("count")
    if isinstance(index, bool) or not isinstance(index, (int, np.integer)) or int(index) < 0:
        raise ValueError("plane index must be a nonnegative integer")
    if count is not None and (
        isinstance(count, bool) or not isinstance(count, (int, np.integer)) or int(count) <= int(index)
    ):
        raise ValueError("plane count must be an integer larger than the index, or None")
    return {"axis": value["axis"], "index": int(index), "count": None if count is None else int(count)}


def _stem(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    stem = Path(str(name)).name
    for suffix in (".viewer.json", ".bundle.json", "_result.json", ".result.json", ".json",
                   ".ome.tiff", ".ome.tif", ".tiff", ".tif", ".npy", ".stk"):
        if stem.lower().endswith(suffix):
            return stem[: -len(suffix)] or stem
    return Path(stem).stem or stem


#: File stems that name nothing: what ``mtrack synth`` calls its outputs
#: (``result.json``, ``result.viewer.json``).
_GENERIC_STEMS = frozenset({"result"})


def _file_label(path: Path, doc: Any) -> Optional[str]:
    """The default label for an item read from ``path``: the file's stem.

    ``mtrack synth`` tracks an array in memory, so its result records no movie
    file name, and it saves the run as ``result.viewer.json``: every synth
    tile would read "result". For such a file the folder's name goes in
    front, ``mtrack-synth-realistic_tirf-seed7/result``. A stem the user chose
    is kept as it is.
    """
    stem = _stem(path.name)
    source = doc.get("source") if isinstance(doc, dict) and isinstance(doc.get("source"), dict) else {}
    folder = Path(path).expanduser().absolute().parent.name
    label = f"{folder}/{stem}"
    if source.get("filename") and stem and stem.lower() in _GENERIC_STEMS:
        return _stem(source["filename"])
    if (source.get("filename") or not stem or stem.lower() not in _GENERIC_STEMS or not folder
            or len(" ".join(label.split())) > MAX_LABEL_CHARS):
        return stem
    return label


def _movie_source(movie: Movie) -> dict[str, Any]:
    source = movie.meta.to_dict(movie.calib)
    source["path"] = None
    return source


def _load(source: Any, **load_kw: Any) -> Movie:
    from .io import load_movie

    return load_movie(source, **load_kw)


def from_movie(
    movie: Any,
    *,
    label: Optional[str] = None,
    group: Optional[str] = None,
    plane: Optional[dict[str, Any]] = None,
    **load_kw: Any,
) -> GalleryItem:
    """A tile for a movie with no tracking result yet.

    ``movie`` is a :class:`Movie`, a path, or an array; paths and arrays go
    through :func:`mtrack.load_movie` with ``load_kw`` (``channel``, ``z``,
    ``axes``, ``pixel_size_um``, ``frame_interval_s`` and so on). The tile says
    that the movie is not tracked and how to track it.
    """
    if not isinstance(movie, Movie):
        if load_kw.get("axes") is None and isinstance(movie, np.ndarray) and movie.ndim >= 3:
            raise ValueError("an array with three or more dimensions needs axes=, for example 'TYX'")
        movie = _load(movie, **load_kw)
    elif load_kw:
        raise ValueError(f"load options {sorted(load_kw)} apply to a path or array, not a loaded Movie")
    source = _movie_source(movie)
    return GalleryItem(
        label=label if label is not None else _stem(source.get("filename")),
        frames=movie.frames, result=None, source=source, group=group, plane=plane,
        movie=movie,
    )


def _checked_document(doc: Any, where: str) -> dict[str, Any]:
    """Validate an ``mtrack.result.v1`` dict and its identity; return it unchanged."""
    import tempfile

    from .io import _document_result_identity, read_result

    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_RESULT:
        raise ValueError(f"{where} is not an {SCHEMA_RESULT} document")
    declared = doc.get("result_id")
    if declared is not None and declared != _document_result_identity(doc):
        raise ValueError(
            f"{where}: result_id does not match the result content; refuse to show a "
            "stale or modified result"
        )
    # The strict reader is the one structural validator; use it rather than a
    # second, weaker one here.
    with tempfile.TemporaryDirectory(prefix="mtrack-gallery-") as scratch:
        target = Path(scratch) / "result.json"
        target.write_text(json.dumps(doc, allow_nan=False, ensure_ascii=False), encoding="utf-8")
        read_result(target)
    return doc


def _load_record(doc: Optional[dict[str, Any]]) -> dict[str, Any]:
    params = doc.get("params") if doc and isinstance(doc.get("params"), dict) else {}
    return params.get("load") if isinstance(params.get("load"), dict) else {}


def _pair_movie(doc: dict[str, Any], movie: Any) -> Movie:
    """Load or accept the movie for ``doc`` and refuse one that contradicts it."""
    from .viewer import _movie_identity_mismatches

    source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
    if not isinstance(movie, Movie):
        z = source.get("z_reduction")
        load_kw: dict[str, Any] = {}
        # A result tracked on a frame window describes those frames only;
        # reload the same window, as regions._movie_for_result does.
        frame_range = _load_record(doc).get("frame_range")
        if isinstance(frame_range, (list, tuple)):
            load_kw["frame_range"] = tuple(frame_range)
        from .io import refuse_other_replayed_image, replay_series

        load_kw["series"] = replay_series(_load_record(doc))
        movie = _load(
            movie,
            channel=int(source.get("channel") or 0),
            z="max" if z is None else z,
            axes=source.get("axes_override"),
            **load_kw,
        )
        refuse_other_replayed_image(movie, source, _load_record(doc))
    report = {
        "n_source_frames": int(movie.frames.shape[0]),
        "source_h_px": int(movie.frames.shape[1]),
        "source_w_px": int(movie.frames.shape[2]),
    }
    mismatches = _movie_identity_mismatches(source, report, movie, _load_record(doc))
    if mismatches:
        raise ValueError(
            "the movie does not match the result it illustrates ("
            + "; ".join(mismatches)
            + "); pass the movie that was tracked"
        )
    return movie


def from_result(
    result: Any,
    *,
    movie: Any = None,
    label: Optional[str] = None,
    group: Optional[str] = None,
    viewer_html: Optional[str] = None,
    plane: Optional[dict[str, Any]] = None,
) -> GalleryItem:
    """A tile for a tracking result and the movie it was tracked on.

    ``result`` is a :class:`Result` (tracked with ``keep_movie=True``, or with
    ``movie=`` passed here) or an ``mtrack.result.v1`` dict. ``movie`` is a
    :class:`Movie` or a path; a path is loaded with the channel, z and axes the
    result records. A movie whose frame count, size, file digest or channel
    contradicts the result is refused.

    ``viewer_html`` is the path of this movie's full tracking-viewer page,
    relative to where the gallery page will be written. The tile name and the
    focus view link to it.
    """
    if isinstance(result, Result):
        from .viewer import result_to_dict

        if movie is None:
            movie = result.movie
        if movie is None:
            raise ValueError(
                "this Result carries no movie: track with keep_movie=True, or pass movie="
            )
        doc = result_to_dict(result, include_detections=False)
    elif isinstance(result, dict):
        if movie is None:
            raise ValueError("a result document needs the movie it was tracked on: pass movie=")
        doc = _checked_document(result, "result")
        doc = dict(doc)
        doc.pop("detections", None)
    elif isinstance(result, (str, Path)):
        return from_file(result, movie=movie, label=label, group=group,
                         viewer_html=viewer_html, plane=plane)
    else:
        raise TypeError(f"result must be a Result, a result dict or a path; got {type(result).__name__}")
    movie = _pair_movie(doc, movie)
    source = dict(doc["source"])
    if plane is None:
        plane = _plane_from_source(source, _load_record(doc))
    return GalleryItem(
        label=label if label is not None else _stem(source.get("filename")),
        frames=movie.frames, result=doc, source=source, group=group,
        viewer_html=viewer_html, plane=plane, movie=movie,
    )


def _sheet_payload(uri: Any, where: str) -> bytes:
    if not isinstance(uri, str) or not uri.startswith("data:image/") or ";base64," not in uri:
        raise ValueError(f"{where}: a sprite sheet is not a base64 image data URI")
    try:
        return base64.b64decode(uri.split(",", 1)[1], validate=True)
    except ValueError as exc:
        raise ValueError(f"{where}: a sprite sheet could not be decoded ({exc})") from exc


def _check_sheet_side(size: tuple[int, int]) -> None:
    from .viewer import MAX_SHEET_SIDE_PX

    if max(size) > MAX_SHEET_SIDE_PX:
        raise ValueError(
            f"{size[0]} x {size[1]} px exceeds the "
            f"{MAX_SHEET_SIDE_PX} px sheet side the viewer writes"
        )


def _sheet_size(uri: Any, where: str) -> tuple[int, int]:
    """A sprite sheet's width and height from its header; no pixel is decoded."""
    from PIL import Image

    raw = _sheet_payload(uri, where)
    try:
        with Image.open(_io.BytesIO(raw)) as image:
            size = (int(image.size[0]), int(image.size[1]))
        _check_sheet_side(size)
        return size
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"{where}: a sprite sheet could not be decoded ({exc})") from exc


def _decode_sheet(uri: Any, where: str) -> np.ndarray:
    from PIL import Image

    raw = _sheet_payload(uri, where)
    try:
        with Image.open(_io.BytesIO(raw)) as image:
            _check_sheet_side(image.size)
            return np.asarray(image.convert("L"))
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"{where}: a sprite sheet could not be decoded ({exc})") from exc


def _bundle_geometry_field(block: dict[str, Any], key: str, where: str) -> int:
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(
            f"{where}: the movie block's {key} must be a positive whole number, "
            f"not {value!r}. Export the bundle again with mtrack.viewer."
        )
    return value


def _bundle_frames(block: dict[str, Any], where: str) -> np.ndarray:
    """Decode a bundle's sprite sheets into one ``(n, tile_h, tile_w)`` array.

    Everything the allocation depends on is checked first: positive whole
    geometry, the sheet count, the viewer's sheet side, the size of the frame
    array, and every sheet image's header against the grid it must hold.
    """
    n = _bundle_geometry_field(block, "n_frames", where)
    tile_w = _bundle_geometry_field(block, "tile_w_px", where)
    tile_h = _bundle_geometry_field(block, "tile_h_px", where)
    cols = _bundle_geometry_field(block, "cols", where)
    per_sheet = _bundle_geometry_field(block, "frames_per_sheet", where)
    rows = _bundle_geometry_field(block, "rows", where) if "rows" in block else None
    sheets = block.get("sheets")
    if not isinstance(sheets, list):
        raise ValueError(f"{where}: the movie block has no list of sprite sheets")
    if math.ceil(n / per_sheet) != len(sheets):
        raise ValueError(f"{where}: {len(sheets)} sheets cannot hold {n} frames of {per_sheet} per sheet")
    # The viewer never writes a sheet wider or taller than MAX_SHEET_SIDE_PX,
    # so a grid that needs more is not from the viewer.
    from .viewer import MAX_SHEET_SIDE_PX

    grid_rows = math.ceil(min(n, per_sheet) / cols)
    if cols * tile_w > MAX_SHEET_SIDE_PX or grid_rows * tile_h > MAX_SHEET_SIDE_PX:
        raise ValueError(
            f"{where}: a {cols * tile_w} x {grid_rows * tile_h} px sheet grid exceeds "
            f"the {MAX_SHEET_SIDE_PX} px sheet side the viewer writes"
        )
    if rows is not None and cols * rows != per_sheet:
        raise ValueError(
            f"{where}: the movie block declares {cols} columns by {rows} rows "
            f"but {per_sheet} frames per sheet. Export the bundle again with "
            "mtrack.viewer."
        )
    frame_bytes = n * tile_h * tile_w
    if frame_bytes > MAX_BUNDLE_FRAME_BYTES:
        raise ValueError(
            f"{where}: {n} frames of {tile_w} x {tile_h} px would decode to "
            f"{frame_bytes:,} bytes, more than the {MAX_BUNDLE_FRAME_BYTES:,} a "
            "gallery tile reads from one bundle. Export the bundle again with "
            "fewer frames (max_frames) or smaller tiles (max_side_px)."
        )
    for s, uri in enumerate(sheets):
        count = min(per_sheet, n - s * per_sheet)
        need_w = min(count, cols) * tile_w
        need_h = math.ceil(count / cols) * tile_h
        width, height = _sheet_size(uri, f"{where}: sheet {s}")
        if width < need_w or height < need_h:
            raise ValueError(
                f"{where}: sheet {s} is {width} x {height} px, smaller than the "
                f"{need_w} x {need_h} px grid of its {count} frames. Export the "
                "bundle again with mtrack.viewer."
            )
    frames = np.empty((n, tile_h, tile_w), dtype=np.uint8)
    for s, uri in enumerate(sheets):
        sheet = _decode_sheet(uri, f"{where}: sheet {s}")
        for k in range(s * per_sheet, min(n, (s + 1) * per_sheet)):
            r, c = divmod(k - s * per_sheet, cols)
            tile = sheet[r * tile_h:(r + 1) * tile_h, c * tile_w:(c + 1) * tile_w]
            if tile.shape != (tile_h, tile_w):
                raise ValueError(f"{where}: sheet {s} is smaller than its declared grid")
            frames[k] = tile
    return frames


def from_bundle(
    bundle: Any,
    *,
    label: Optional[str] = None,
    group: Optional[str] = None,
    viewer_html: Optional[str] = None,
    plane: Optional[dict[str, Any]] = None,
) -> GalleryItem:
    """A tile from an ``mtrack.viewer.v1`` bundle (a path or a parsed dict).

    The bundle's own sprite sheets supply the frames, so no movie file is
    needed. A bundle that already kept every n-th frame is accepted; the page
    numbers frames as acquired frames and says what the bundle dropped.
    """
    where = "viewer bundle"
    bundle_path: Optional[Path] = None
    if isinstance(bundle, (str, Path)):
        from .io import _load_json_file

        bundle_path = Path(bundle)
        where = bundle_path.name
        bundle = _load_json_file(bundle, label="viewer bundle", reject_nonfinite=False)
    if not isinstance(bundle, dict) or bundle.get("schema") != SCHEMA_VIEWER:
        raise ValueError(f"{where} is not an {SCHEMA_VIEWER} bundle")
    block = bundle.get("movie")
    if not isinstance(block, dict):
        raise ValueError(
            f"{where} carries no movie frames; pass its result with the movie file "
            "(from_result(result, movie=...)) instead"
        )
    doc = _checked_document(bundle.get("result"), where)
    doc = dict(doc)
    doc.pop("detections", None)
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    viewer_params = params.get("viewer") if isinstance(params.get("viewer"), dict) else {}
    stride = viewer_params.get("frame_stride", 1)
    if isinstance(stride, bool) or not isinstance(stride, int) or stride < 1:
        raise ValueError(f"{where}: params.viewer.frame_stride must be a positive integer")
    frames = _bundle_frames(block, where)
    source = dict(doc["source"])
    if frames.shape[0] != int(source.get("n_frames") or frames.shape[0]):
        raise ValueError(f"{where}: the movie block and the result disagree on the frame count")
    if not source.get("height_px"):
        source["height_px"] = int(block.get("source_h_px") or frames.shape[1])
    if not source.get("width_px"):
        source["width_px"] = int(block.get("source_w_px") or frames.shape[2])
    if stride > 1:
        adaptation = doc.get("qc", {}).get("viewer_adaptation")
        if not isinstance(adaptation, dict) or adaptation.get("frame_stride") != stride:
            raise ValueError(f"{where}: a strided bundle must mirror its stride under qc.viewer_adaptation")
        source["n_frames_acquired"] = int(adaptation.get("n_source_frames") or frames.shape[0] * stride)
        source["analysis_result_id"] = adaptation.get("source_result_id")
    if plane is None:
        plane = _plane_from_source(source, _load_record(doc))
    if label is None:
        label = _stem(source.get("filename")) or (
            _file_label(bundle_path, doc) if bundle_path is not None else _stem(where)
        )
    return GalleryItem(
        label=label,
        frames=frames, result=doc, source=source, group=group, viewer_html=viewer_html,
        plane=plane, frame_step=stride, display_ready=True,
    )


def from_file(
    path: Any,
    *,
    movie: Any = None,
    label: Optional[str] = None,
    group: Optional[str] = None,
    viewer_html: Optional[str] = None,
    plane: Optional[dict[str, Any]] = None,
    **load_kw: Any,
) -> GalleryItem:
    """A tile from a file: a viewer bundle, a result JSON, or a movie.

    * ``*.json`` declaring ``mtrack.viewer.v1``: the bundle supplies frames
      and tracks (or pass ``movie=`` when the bundle has no movie block).
    * ``*.json`` declaring ``mtrack.result.v1``: needs ``movie=``.
    * anything else is loaded as a movie with no tracking result.
    """
    path = Path(path).expanduser()
    if path.suffix.lower() == ".json":
        from .io import _load_json_file, read_result

        document = _load_json_file(path, label="gallery input", reject_nonfinite=False)
        schema = document.get("schema") if isinstance(document, dict) else None
        if load_kw:
            raise ValueError(f"load options {sorted(load_kw)} apply to a movie file, not {path.name}")
        if schema == SCHEMA_VIEWER:
            if isinstance(document.get("movie"), dict) or movie is None:
                return from_bundle(document,
                                   label=label if label is not None else _file_label(path, document.get("result")),
                                   group=group, viewer_html=viewer_html, plane=plane)
            return from_result(document["result"], movie=movie, label=label, group=group,
                               viewer_html=viewer_html, plane=plane)
        if schema == SCHEMA_RESULT:
            if movie is None:
                raise ValueError(
                    f"{path.name} is a result without imagery; pass movie= (the movie that was "
                    "tracked) or use its viewer bundle instead"
                )
            result = read_result(path)
            return from_result(result, movie=movie,
                               label=label if label is not None else _file_label(path, document),
                               group=group, viewer_html=viewer_html, plane=plane)
        from .io import describe_document_schema

        raise ValueError(
            f"{path.name} declares schema {describe_document_schema(document)}; "
            f"expected {SCHEMA_VIEWER} or {SCHEMA_RESULT}"
        )
    if movie is not None:
        raise ValueError("movie= applies to a result JSON; a movie path is already the movie")
    return from_movie(path, label=label, group=group, plane=plane, **load_kw)


def as_item(value: Any) -> GalleryItem:
    """Coerce a GalleryItem, Result, Movie, bundle dict or path to an item."""
    if isinstance(value, GalleryItem):
        return value
    if isinstance(value, Result):
        return from_result(value)
    if isinstance(value, Movie):
        return from_movie(value)
    if isinstance(value, dict) and value.get("schema") == SCHEMA_VIEWER:
        return from_bundle(value)
    if isinstance(value, (str, Path)):
        return from_file(value)
    raise TypeError(
        "each gallery item must be a GalleryItem, a Result with its movie, a Movie, "
        f"a viewer bundle or a path; got {type(value).__name__}"
    )


def _microscope_suffixes() -> frozenset[str]:
    from .io import _MICROSCOPE_SUFFIXES

    return frozenset(_MICROSCOPE_SUFFIXES)


def _axis_count(source: Any, letter: str, axes: Optional[str], series: Any = None) -> int:
    """Length of the Z or C axis of an array or a TIFF/NPY file, before loading."""
    if isinstance(source, np.ndarray):
        if axes is None:
            raise ValueError("an array needs axes=, for example 'TZYX'")
        shape, labels = source.shape, axes.upper()
        where = "the array"
    else:
        path = Path(source).expanduser()
        suffix = path.suffix.lower()
        where = path.name
        if suffix in (".tif", ".tiff", ".stk"):
            from .io import _normalise_series, _open_tiff, _tiff_series

            with _open_tiff(path) as handle:
                chosen, _record = _tiff_series(handle, path, _normalise_series(series))
                shape, labels = tuple(chosen.shape), (axes or chosen.axes).upper()
        elif suffix == ".npy":
            if axes is None:
                raise ValueError(f"{where} needs axes=, for example 'TZYX'")
            from .io import _open_npy

            shape, labels = _open_npy(path).shape, axes.upper()
        elif suffix in _microscope_suffixes():
            from .io import _microscope_image_layout

            # The image the series chooses, as the loader describes it.
            raw_axes, shape = _microscope_image_layout(path, series)
            labels = (axes or raw_axes).upper()
        else:
            raise ValueError(f"cannot count planes in {where}; pass the plane indices explicitly")
    if len(labels) != len(shape):
        raise ValueError(f"axes {labels!r} has {len(labels)} labels for {where} with {len(shape)} dimensions")
    if letter not in labels:
        name = "Z" if letter == "Z" else "channel (C)"
        raise ValueError(
            f"{where} has axes {labels!r} and no {name} axis. If the file mislabels its "
            "axes, pass axes=, for example 'TZYX'."
        )
    return int(shape[labels.index(letter)])


def _plane_items(
    source: Any, axis: str, indices: Optional[Sequence[int]], *, axes: Optional[str],
    label: Optional[str], group: Optional[str], track: Optional[dict[str, Any]],
    load_kw: dict[str, Any],
) -> list[GalleryItem]:
    letter = "Z" if axis == "z" else "C"
    if "keep_movie" in (track or {}) or "z" in (track or {}) or "channel" in (track or {}):
        raise ValueError("track= holds tracking parameters only; the plane is chosen here")
    count: Optional[int]
    try:
        count = _axis_count(source, letter, axes, load_kw.get("series"))
    except ValueError:
        if indices is None:
            raise
        count = None
    if indices is None:
        indices = range(int(count or 0))
    indices = [int(i) for i in indices]
    if not indices:
        raise ValueError(f"no {axis} planes to show")
    if count is not None and any(not 0 <= i < count for i in indices):
        raise ValueError(f"{axis} indices must lie in 0..{count - 1}; got {indices}")
    base = label or (_stem(str(source)) if isinstance(source, (str, Path)) else None) or "Stack"
    if group is None:
        group = f"{base}: {'z planes' if axis == 'z' else 'channels'}"
    items = []
    for index in indices:
        kw = dict(load_kw, axes=axes)
        kw["z" if axis == "z" else "channel"] = index
        movie = _load(source, **kw)
        plane = {"axis": axis, "index": index, "count": count}
        # The group heading names the file; the tile names the plane.
        name = f"{'z plane' if axis == 'z' else 'channel'} {index}" + (f" of {count}" if count else "")
        if track is None:
            items.append(from_movie(movie, label=name, group=group, plane=plane))
        else:
            from .cli import track as run_track

            result = run_track(movie, keep_movie=True, **track)
            items.append(from_result(result, label=name, group=group, plane=plane))
    return items


def z_planes(
    source: Any,
    *,
    planes: Optional[Sequence[int]] = None,
    axes: Optional[str] = None,
    label: Optional[str] = None,
    group: Optional[str] = None,
    track: Optional[dict[str, Any]] = None,
    **load_kw: Any,
) -> list[GalleryItem]:
    """One tile per z plane of a stack, grouped together.

    Each plane is loaded with ``mtrack.load_movie(source, z=index, ...)``.
    ``planes`` picks plane indices (default: all). ``source`` is a path or an
    array; an array needs ``axes`` such as ``"TZYX"``. ``load_kw`` passes
    calibration and channel options to the loader.

    ``track`` is ``None`` for untracked tiles, or a dict of explicit tracking
    parameters (for example ``{"method": "dog"}``) to run
    :func:`mtrack.track` on each plane separately. Tracking is
    two-dimensional: each plane's tracks belong to that plane, and nothing
    links them across planes.
    """
    return _plane_items(source, "z", planes, axes=axes, label=label, group=group,
                        track=track, load_kw=load_kw)


def channels(
    source: Any,
    *,
    channels: Optional[Sequence[int]] = None,
    axes: Optional[str] = None,
    label: Optional[str] = None,
    group: Optional[str] = None,
    track: Optional[dict[str, Any]] = None,
    **load_kw: Any,
) -> list[GalleryItem]:
    """One tile per channel of a multi-channel movie, grouped together.

    Each channel is loaded with ``mtrack.load_movie(source, channel=index,
    ...)``; a Z axis, if any, is reduced by ``load_kw["z"]`` (default
    ``"max"``). Other arguments are as for :func:`z_planes`.
    """
    return _plane_items(source, "channel", channels, axes=axes, label=label, group=group,
                        track=track, load_kw=load_kw)


def _plane_from_source(
    source: dict[str, Any], load: Optional[dict[str, Any]] = None
) -> Optional[dict[str, Any]]:
    z = source.get("z_reduction")
    if isinstance(z, int) and not isinstance(z, bool) and z >= 0:
        count = _integer((load or {}).get("source_n_z_planes"))
        return {"axis": "z", "index": z, "count": count}
    return None


# ─────────────────────────────────────────────────────────────────────────────
# payload
# ─────────────────────────────────────────────────────────────────────────────


def _axes_known(source: dict[str, Any], qc: dict[str, Any]) -> tuple[bool, bool]:
    """Spatial and temporal calibration availability, as ``io`` decides it for CSV."""
    if source.get("calibration_source") in _KNOWN:
        return True, True
    ps = source.get("pixel_size_calibration_source")
    fi = source.get("frame_interval_calibration_source")
    if ps is not None or fi is not None:
        return ps in _KNOWN, fi in _KNOWN
    return (qc.get("pixel_size_calibration") in _LEGACY_KNOWN,
            qc.get("frame_interval_calibration") in _LEGACY_KNOWN)


def _number(value: Any, digits: int = 4) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if number == 0:
        return 0.0
    return float(f"{number:.{digits}g}")


def _integer(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    return int(value)


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _flags(doc: dict[str, Any]) -> list[dict[str, str]]:
    """QC flags de-duplicated by code: most severe first, then the longer message."""
    qc = doc.get("qc") if isinstance(doc.get("qc"), dict) else {}
    raw = qc.get("flags") if isinstance(qc.get("flags"), list) else []
    best: dict[str, dict[str, str]] = {}
    order: list[str] = []
    for flag in raw:
        if not isinstance(flag, dict) or not isinstance(flag.get("code"), str):
            continue
        level = flag.get("level") if flag.get("level") in _SEVERITY else "info"
        entry = {"level": level, "code": flag["code"][:128], "message": str(flag.get("message") or "")[:4000]}
        code = entry["code"]
        if code not in best:
            best[code] = entry
            order.append(code)
            continue
        old = best[code]
        if (_SEVERITY[level], len(entry["message"])) > (_SEVERITY[old["level"]], len(old["message"])):
            best[code] = entry
    return sorted((best[c] for c in order), key=lambda f: -_SEVERITY[f["level"]])


def _verdict(flags: Sequence[dict[str, str]]) -> str:
    """The connector's rule: any error flag fails, any warn flag warns."""
    if any(f["level"] == "error" for f in flags):
        return "fail"
    if any(f["level"] == "warn" for f in flags):
        return "warn"
    return "pass"


def _units(space: bool, time: bool) -> str:
    if space and time:
        return "µm/min"
    if time:
        return "px/min"
    if space:
        return "µm/frame"
    return "px/frame"


def _is_curated(doc: dict[str, Any]) -> bool:
    """Whether a result went through curation: the one test for every count and tag.

    Curation records itself in ``params.curation`` and raises ``human_curated``;
    a verified or rejected status shows it too. A curation that only adds
    tracks leaves every status ``unreviewed``, so statuses alone miss it.
    """
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    tracks = doc.get("tracks") if isinstance(doc.get("tracks"), list) else []
    return (
        isinstance(params.get("curation"), dict)
        or any(f["code"] == "human_curated" for f in _flags(doc))
        or any(isinstance(t, dict) and t.get("status") in ("verified", "rejected") for t in tracks)
    )


#: Trust statuses under which a quantity's number may be printed.
_PRINTABLE = ("usable", "usable_with_caveats")


#: What a page prints in place of a status it cannot read.
UNREADABLE = "unreadable"


def read_trust_block(qc: Any) -> tuple[str, Optional[dict[str, Any]], str]:
    """``qc.trust`` as the three result pages read it: ``(state, block, problem)``.

    ``state`` is ``"absent"`` for a result written before ``qc.trust``
    existed, ``"unreadable"`` for a block of the wrong shape, and
    ``"present"`` otherwise. A block passes when ``mtrack.trust.is_trust_block``
    accepts it and each quantity is withheld exactly when it lists a blocking
    reason, every reason has a sentence, and every line has words. The
    tracking page applies the same rule (``parseTrust`` in
    ``viewer/src/model.js``), so the tracking page, the gallery and the region
    page agree on every file. Nothing is recomputed: a block the page cannot
    read prints no number, because recomputing it here could disagree with
    the tracking page, which cannot recompute.
    """
    from .trust import QUANTITIES, is_trust_block

    qc = qc if isinstance(qc, dict) else {}
    block = qc.get("trust")
    if block is None:
        return "absent", None, ""
    if not is_trust_block(block):
        return UNREADABLE, None, "qc.trust does not have the shape of a trust block"
    for quantity in QUANTITIES:
        entry = block[quantity]
        if not entry["line"].strip():
            return UNREADABLE, None, f"qc.trust.{quantity}.line is empty"
        lists = {}
        for key in ("blocking", "caveats"):
            items = entry.get(key, [])
            if not isinstance(items, list) or not all(
                isinstance(item, dict) and isinstance(item.get("reason"), str) for item in items
            ):
                return UNREADABLE, None, f"qc.trust.{quantity}.{key} is not a list of reasons"
            lists[key] = items
        if (entry["status"] == "withheld") != bool(lists["blocking"]):
            return (UNREADABLE, None,
                    f"qc.trust.{quantity} is withheld exactly when it has a blocking reason")
    if not all(isinstance(code, str) for code in block["routine_notes"]):
        return UNREADABLE, None, "qc.trust.routine_notes is not a list of flag codes"
    return "present", block, ""


def unreadable_line(problem: str) -> str:
    """The sentence a page prints for a ``qc.trust`` block it cannot read."""
    return (f"Status unreadable: this result's trust status cannot be read ({problem}), "
            "so the page prints no growth rate. Track the movie again with this version of mtrack.")


def _tile_trust(doc: dict[str, Any]) -> Optional[dict[str, Any]]:
    """What the result's ``qc.trust`` says, in the form a tile prints it.

    Nothing is decided here: each status and line is copied from
    ``qc.trust``, and the growth-rate median is copied from ``summary`` only
    when that status says the number can be used. A result written before
    ``qc.trust`` existed gives None, and the page says so rather than judging
    the result by a rule of its own (docs/CONTRACT.md, "Trust per quantity").
    A block of the wrong shape (:func:`read_trust_block`) gives the status
    ``"unreadable"`` for both quantities and no median.
    """
    state, block, problem = read_trust_block(doc.get("qc"))
    if state == "absent":
        return None
    if block is None:
        line = unreadable_line(problem)[:1000]
        return {
            "growth_rate": {"status": UNREADABLE, "line": line, "median": None, "unit": None},
            "event_rates": {"status": UNREADABLE, "line": line},
        }
    out: dict[str, Any] = {
        quantity: {"status": block[quantity]["status"], "line": block[quantity]["line"][:1000]}
        for quantity in ("growth_rate", "event_rates")
    }
    # A block stored under older trust rules shows the current rules' words
    # when they decide the same statuses from the same reasons, as the
    # tracking page does (mtrack.viewer._refreshed_trust).
    from .viewer import _refreshed_trust  # noqa: PLC0415

    fresh = _refreshed_trust(doc, doc)
    if fresh is not None and all(
        fresh[quantity]["status"] == out[quantity]["status"]
        for quantity in ("growth_rate", "event_rates")
    ):
        for quantity in ("growth_rate", "event_rates"):
            out[quantity]["line"] = fresh[quantity]["line"][:1000]
    summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
    growth = summary.get("growth_rate_um_min") if isinstance(summary.get("growth_rate_um_min"), dict) else {}
    median = _number(growth.get("median"), 6) if out["growth_rate"]["status"] in _PRINTABLE else None
    out["growth_rate"]["median"] = median
    out["growth_rate"]["unit"] = "µm/min" if median is not None else None
    return out


def _calibration_blocked(doc: dict[str, Any]) -> bool:
    """Whether a blocking reason of a readable ``qc.trust`` names the calibration."""
    _, block, _ = read_trust_block(doc.get("qc"))
    if block is None:
        return False
    return any(
        isinstance(reason, dict) and reason.get("source") == "calibration"
        for quantity in ("growth_rate", "event_rates")
        for reason in block[quantity].get("blocking") or []
    )


def _path_speed_shown(doc: dict[str, Any]) -> bool:
    """Whether a tile may print a path-speed median.

    The path speed rests on the tracks the growth rate does, so it is not
    printed beside a rate withheld for any reason but its calibration, nor
    beside a block the page cannot read. The tracking page applies the same
    rule (``pathSpeedSummaryShown`` in ``viewer/src/result.js``).
    """
    state, block, _ = read_trust_block(doc.get("qc"))
    if state == "absent":
        return True
    if block is None:
        return False
    growth = block["growth_rate"]
    if growth.get("status") != "withheld":
        return True
    return all(
        isinstance(reason, dict) and reason.get("source") == "calibration"
        for reason in growth.get("blocking") or []
    )


def _px_per_frame(doc: dict[str, Any]) -> Optional[float]:
    """The factor from µm/min, as the result computed it, back to px/frame."""
    source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
    pixel = _number(source.get("pixel_size_um"))
    interval = _number(source.get("frame_interval_s"))
    if pixel is None or interval is None or pixel <= 0 or interval <= 0:
        return None
    return interval / 60.0 / pixel


def _facts(doc: dict[str, Any], space: bool, time: bool) -> list[dict[str, Any]]:
    summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
    trust = _tile_trust(doc)
    tracks = doc.get("tracks") if isinstance(doc.get("tracks"), list) else []
    statuses = [t.get("status") for t in tracks if isinstance(t, dict)]
    rejected = statuses.count("rejected")
    # A review can add tracks. Label the tile with the total and rejected counts.
    curated = _is_curated(doc)
    facts: list[dict[str, Any]] = [
        {"label": "Tracks in result", "value": len(tracks), "unit": None,
         "detail": f"{rejected} rejected" if curated else "tracks that passed the length filter"},
    ]
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    link = params.get("link") if isinstance(params.get("link"), dict) else {}
    # summary.n_tracks is the pre-filter count only on a tracking run; a curated
    # summary recounts it as the non-rejected tracks. The link record keeps the
    # pre-filter count either way.
    linked = _integer(link.get("n_tracks_before_filter"))
    for key, label, detail, value in (
        ("n_tracks_analysed", "Analysed tracks", "used for the summary statistics", None),
        ("n_tracks", "Linked tracks", "before the minimum-length filter", linked),
        ("n_detections", "Detections", "spots found in all frames", None),
    ):
        if value is None and not (key == "n_tracks" and curated):
            value = _integer(summary.get(key))
        if value is not None:
            facts.append({"label": label, "value": value, "unit": None, "detail": detail})
    growth = summary.get("growth_rate_um_min")
    status = trust["growth_rate"]["status"] if trust else None
    if status is not None and status not in _PRINTABLE:
        # qc.trust withholds the number, or found none to measure; the stored
        # median stays in the result but is not printed (docs/CONTRACT.md).
        # The page prints the trust line, which says why, under the title.
        facts.append({"label": "Growth rate, median",
                      "value": {"withheld": None, "not_measured": "not measured"}.get(
                          status, "status unreadable"),
                      "unit": None, "detail": ""})
    elif isinstance(growth, dict) and _number(growth.get("median")) is not None:
        iqr = growth.get("iqr") if isinstance(growth.get("iqr"), list) else [None, None]
        detail = []
        if len(iqr) == 2 and _number(iqr[0]) is not None and _number(iqr[1]) is not None:
            detail.append(f"IQR {_number(iqr[0]):.1f}–{_number(iqr[1]):.1f} µm/min")
        if _integer(growth.get("n")) is not None:
            detail.append(f"{_integer(growth.get('n'))} growth segments")
        if _integer(growth.get("n_tracks_contributing")) is not None:
            detail.append(f"{_integer(growth.get('n_tracks_contributing'))} tracks with growth")
        if trust is None:
            detail.append("this result predates the record of whether its numbers can be used")
        facts.append({"label": "Growth rate, median", "value": _number(growth.get("median")),
                      "unit": "µm/min", "detail": " · ".join(detail)})
    qc = doc.get("qc") if isinstance(doc.get("qc"), dict) else {}
    report = qc.get("path_speed_report") if isinstance(qc.get("path_speed_report"), dict) else None
    # Path speed is not the growth rate; say so where the page prints no
    # growth rate. A calibration a blocking reason rejects gives speeds in
    # px/frame, as the tracking page shows them.
    not_growth = "" if status is None or status in _PRINTABLE else "; not the growth rate"
    to_px_frame = _px_per_frame(doc) if _calibration_blocked(doc) else None
    if not _path_speed_shown(doc):
        pass  # Withheld beside the growth rate; the trust line says why.
    elif to_px_frame is not None:
        speed = None
        if report is not None and "reportable_median_um_min" in report:
            speed = _number(report.get("reportable_median_um_min"))
        if speed is None:
            speed = _number(summary.get("median_path_speed_um_min"))
        if speed is not None:
            facts.append({"label": "Path speed, median", "value": _number(speed * to_px_frame, 6),
                          "unit": "px/frame",
                          "detail": "path length over elapsed time, per track; a check rejects the "
                                    "calibration, so the speed is in pixels per frame" + not_growth})
    elif not (space and time):
        pass  # µm/min needs both axes; the "Physical rates" fact below says which is unknown.
    elif report is not None and "reportable_median_um_min" in report:
        # The QC-qualified median leaves out tracks whose path speed QC judged
        # unreliable; the raw summary median does not (docs/CONTRACT.md).
        # A null reportable median (every track excluded) stays null; it is
        # never replaced by the raw median.
        eligible, considered = _integer(report.get("n_tracks_eligible")), _integer(report.get("n_tracks_considered"))
        counted = f"; {eligible} of {considered} tracks pass path-speed QC" if eligible is not None and considered is not None else ""
        facts.append({"label": "Path speed, median", "value": _number(report.get("reportable_median_um_min")),
                      "unit": "µm/min", "detail": "path length over elapsed time, per track" + counted + not_growth})
    else:
        speed = _number(summary.get("median_path_speed_um_min"))
        if speed is not None:
            facts.append({"label": "Path speed, raw median", "value": speed, "unit": "µm/min",
                          "detail": "path length over elapsed time, per track; not QC-qualified" + not_growth})
    duration = _number(summary.get("mean_track_duration_s"))
    if duration is not None:
        facts.append({"label": "Track duration, mean", "value": duration, "unit": "s", "detail": ""})
    if not (space and time):
        missing = " and ".join(
            name for name, known in (("pixel size", space), ("frame interval", time)) if not known
        )
        facts.append({"label": "Physical rates", "value": None, "unit": None,
                      "detail": f"withheld: the {missing} {'is' if ' and ' not in missing else 'are'} unknown"})
    contract = params.get("measurement_contract") if isinstance(params.get("measurement_contract"), dict) else {}
    mode = contract.get("marker_mode")
    if isinstance(mode, str):
        notes = {"comet": "EB comets mark growth only",
                 "labelled_tip": "labelled tips show growth and shrinkage"}
        facts.append({"label": "Marker mode", "value": mode[:40], "unit": None,
                      "detail": notes.get(mode, "")})
    return facts


def _track_table(doc: dict[str, Any], step: int, space: bool, time: bool) -> dict[str, Any]:
    tracks = [t for t in (doc.get("tracks") or []) if isinstance(t, dict)]
    tracks.sort(key=lambda t: _integer(t.get("id")) if _integer(t.get("id")) is not None else -1)
    shown = tracks[:MAX_TRACK_ROWS]
    columns: dict[str, list[Any]] = {"id": [], "start": [], "end": [], "points": [], "gaps": [],
                                     "duration_s": [], "speed": [], "speed_excluded": [],
                                     "status": []}
    # Path-speed QC leaves these tracks out of its median (docs/CONTRACT.md,
    # "Raw path measurements and QC eligibility"). The raw speed stays in the
    # list for audit and is marked, as the tracking viewer marks it.
    qc = doc.get("qc") if isinstance(doc.get("qc"), dict) else {}
    raw_ids = qc.get("path_speed_unreliable_track_ids")
    unreliable = {_integer(v) for v in raw_ids} if isinstance(raw_ids, list) else set()
    # A calibration that a blocking reason rejects: speeds back in px/frame.
    to_px_frame = _px_per_frame(doc) if _calibration_blocked(doc) else None
    any_status = False
    for track in shown:
        tid = _integer(track.get("id"))
        columns["id"].append(tid)
        start, end = _integer(track.get("start_frame")), _integer(track.get("end_frame"))
        columns["start"].append(None if start is None else start * step)
        columns["end"].append(None if end is None else end * step)
        columns["points"].append(_integer(track.get("n_points")))
        columns["gaps"].append(_integer(track.get("n_gaps")))
        columns["duration_s"].append(_number(track.get("duration_s")) if time else None)
        speed = _number(track.get("mean_speed_um_min")) if space and time else None
        if speed is not None and to_px_frame is not None:
            speed = _number(speed * to_px_frame)
        columns["speed"].append(speed)
        columns["speed_excluded"].append(speed is not None and tid is not None and tid in unreliable)
        status = track.get("status") if isinstance(track.get("status"), str) else None
        any_status = any_status or status not in (None, "unreviewed")
        columns["status"].append(status[:32] if status else None)
    if not any_status:
        columns.pop("status")
    if not any(columns["speed_excluded"]):
        columns.pop("speed_excluded")
    rejected = sum(1 for t in tracks if t.get("status") == "rejected")
    return {"n": len(tracks), "rejected": rejected, "shown": len(shown),
            "speed_unit": ("px/frame" if to_px_frame is not None else "µm/min") if space and time else None,
            "columns": columns}


def _overlay(doc: dict[str, Any], step: int) -> dict[str, Any]:
    """Track points as flat columns sorted by track then frame, in acquired frames."""
    ids, frames, xs, ys, gaps, rejected = [], [], [], [], [], []
    tracks = [t for t in (doc.get("tracks") or []) if isinstance(t, dict)]
    tracks.sort(key=lambda t: _integer(t.get("id")) if _integer(t.get("id")) is not None else -1)
    for track in tracks:
        tid = _integer(track.get("id"))
        points = [p for p in (track.get("points") or []) if isinstance(p, dict)]
        points.sort(key=lambda p: _integer(p.get("frame")) if _integer(p.get("frame")) is not None else -1)
        is_rejected = track.get("status") == "rejected"
        for point in points:
            frame, y, x = _integer(point.get("frame")), _number(point.get("y_px"), 9), _number(point.get("x_px"), 9)
            if tid is None or frame is None or y is None or x is None:
                continue
            ids.append(tid)
            frames.append(frame * step)
            ys.append(round(y, 2))
            xs.append(round(x, 2))
            gaps.append(1 if point.get("gap") is True else 0)
            rejected.append(1 if is_rejected else 0)
    out: dict[str, Any] = {"t": ids, "f": frames, "x": xs, "y": ys}
    if any(gaps):
        out["g"] = gaps
    if any(rejected):
        out["r"] = rejected
    return out


def _overlay_growth_speeds(
    doc: dict[str, Any], overlay: dict[str, Any], *, source_step: int,
) -> list[Optional[float]]:
    """Median fitted speed of each drawn track's segments counted for the rate."""
    from .dynamics import COUNTS_FOR_GROWTH_RATE, GROWTH_SPEED_BASIS

    ids = dict.fromkeys(overlay["t"])
    tracks = [t for t in doc["tracks"] if t["id"] in ids and t.get("status") != "rejected"]
    rows = [dict(s, track_id=t["id"]) for t in tracks for s in t.get("segments", [])
            if s["kind"] == "growth"]
    legacy = [s for s in rows if COUNTS_FOR_GROWTH_RATE not in s]
    if legacy and source_step == 1:
        # Old results sometimes record the estimator and minimum but no flags.
        # Strided bundles have moved detections, so only their stored flags work.
        summary = doc["summary"]
        dynamics = summary.get("dynamics")
        rate = dynamics.get("growth_rate") if isinstance(dynamics, dict) else None
        if isinstance(rate, dict) and rate.get("segment_speed") == GROWTH_SPEED_BASIS:
            import pandas as pd

            from .dynamics import mark_growth_rate_segments

            points = pd.DataFrame([
                {"track_id": t["id"], "frame": p["frame"], "gap": p.get("gap", False)}
                for t in tracks for p in t["points"]
            ])
            segments = pd.DataFrame(legacy)
            if mark_growth_rate_segments(segments, points, summary):
                for row, counted in zip(legacy, segments[COUNTS_FOR_GROWTH_RATE]):
                    row[COUNTS_FOR_GROWTH_RATE] = counted
    speeds: dict[int, list[float]] = {}
    for row in rows:
        # The fitted speed is what dynamics.growth_segment_speeds reads.
        if row.get(COUNTS_FOR_GROWTH_RATE) is not True:
            continue
        speed = _number(row.get("speed_um_min"), 17)
        if speed is not None:
            speeds.setdefault(row["track_id"], []).append(speed)
    for tid, values in speeds.items():
        # Stored segment speeds have six decimal places. A median can add one.
        ids[tid] = round(median(values), 7)
    return list(ids.values()) if speeds else []


def _identity(item: GalleryItem) -> dict[str, Any]:
    source, doc = item.source, item.result
    frames_sha = None
    if item.movie is not None:
        frames = np.ascontiguousarray(item.movie.frames, dtype=np.float32)
        frames_sha = "sha256:" + hashlib.sha256(frames.tobytes()).hexdigest()
    filename = source.get("filename")
    return {
        "filename": filename if isinstance(filename, str) else None,
        "source_sha256": source.get("sha256") if isinstance(source.get("sha256"), str) else None,
        "frames_sha256": frames_sha,
        "result_id": doc.get("result_id") if doc else None,
        "analysis_result_id": source.get("analysis_result_id"),
        "channel": _integer(source.get("channel")),
        "z_reduction": source.get("z_reduction") if isinstance(source.get("z_reduction"), (str, int)) else None,
        "effective_axes": source.get("effective_axes") if isinstance(source.get("effective_axes"), str) else None,
    }


def _item_payload(index: int, item: GalleryItem, *, max_tile_px: int, max_frames: int,
                  quality: int) -> dict[str, Any]:
    from .viewer import encode_movie_with_report

    contrast: dict[str, Any] = (
        {"contrast": "manual", "lo": 0.0, "hi": 255.0} if item.display_ready else {}
    )
    block, report = encode_movie_with_report(
        item.frames, max_frames=max_frames, max_side_px=max_tile_px,
        byte_budget_mb=1e6, encoding="jpeg", quality=quality, **contrast,
    )
    doc = item.result
    source = item.source
    qc = doc.get("qc") if doc and isinstance(doc.get("qc"), dict) else {}
    space, time = _axes_known(source, qc)
    step = item.frame_step
    preview_step = int(report["frame_stride"]) * step
    n_shown = int(item.frames.shape[0])
    n_acquired = int(source.get("n_frames_acquired") or (n_shown - 1) * step + 1)
    height = int(source.get("height_px") or item.frames.shape[1])
    width = int(source.get("width_px") or item.frames.shape[2])
    pixel_size = _number(source.get("pixel_size_um"), 6) if space else None
    interval = _number(source.get("frame_interval_s"), 6) if time else None
    # Where each axis came from, for the review sheet's calibration lines (as
    # io writes them into every table): metadata or user is known, anything
    # else is written as unknown.
    pixel_source = source.get("pixel_size_calibration_source") or source.get("calibration_source")
    interval_source = source.get("frame_interval_calibration_source") or source.get("calibration_source")
    calibration_text = " · ".join([
        f"{pixel_size:g} µm/px" if pixel_size is not None else "pixel size unknown",
        f"{interval:g} s/frame" if interval is not None else "frame interval unknown",
    ])
    flags = _flags(doc) if doc else []
    trust = _tile_trust(doc) if doc else None
    overlay = _overlay(doc, step) if doc else None
    if overlay and overlay["t"] and trust and trust["growth_rate"]["median"] is not None:
        speeds = _overlay_growth_speeds(doc, overlay, source_step=step)
        if speeds:
            overlay["growth_speed"] = speeds
    statuses = [t.get("status") for t in (doc.get("tracks") or []) if isinstance(t, dict)] if doc else []
    curated = _is_curated(doc) if doc else False
    notes: list[str] = []
    if preview_step > 1:
        notes.append(
            f"The preview shows every {_ordinal(preview_step)} acquired frame "
            f"({int(report['n_encoded_frames'])} of {n_acquired}); the overlay is drawn for the frame shown."
        )
    if step > 1:
        notes.append(
            f"This viewer bundle already kept every {_ordinal(step)} frame, so its result was "
            "displayed on that coarser timeline; frame numbers here are acquired frames."
        )
    if (block["tile_w_px"], block["tile_h_px"]) != (width, height):
        notes.append(f"The preview is {block['tile_w_px']}×{block['tile_h_px']} px of a {width}×{height} px movie.")
    window = _load_record(doc).get("source_frame_indices")
    if _load_record(doc).get("frame_range") is not None and isinstance(window, list) and window:
        first, last = _integer(window[0]), _integer(window[-1])
        if first is not None and last is not None:
            notes.append(
                f"The result covers a window of the source movie: frame 0 here is source frame {first}, "
                f"and frame {len(window) - 1} is source frame {last}."
            )
    plane = item.plane
    axes_text = (source.get("effective_axes") or source.get("raw_axes") or "")
    projection = None
    if plane is None and "Z" in str(axes_text).upper() and isinstance(source.get("z_reduction"), str):
        n_z = _integer(_load_record(doc).get("source_n_z_planes"))
        planes = f"{n_z} planes" if n_z else "all planes"
        projection = (f"{planes} merged (brightest pixel)" if source["z_reduction"] == "max"
                      else f"{planes} merged ({source['z_reduction']})")
        notes.append(
            f"Tracked on a {source['z_reduction']} projection of the z stack: tracks are 2-D and "
            "carry no depth."
        )
    if plane is not None and plane["axis"] == "z":
        count = f" of {plane['count']}" if plane["count"] else ""
        notes.append(
            f"z plane {plane['index']}{count} (loaded with z={plane['index']}). "
            + ("Tracked on this plane alone; its tracks are not linked to tracks in other planes."
               if doc else "Not tracked yet; tracking runs on one plane at a time.")
        )
    if plane is not None and plane["axis"] == "channel":
        count = f" of {plane['count']}" if plane["count"] else ""
        notes.append(f"Channel {plane['index']}{count} (loaded with channel={plane['index']}).")
    stem = _stem(source.get("filename")) or (
        re.sub(r"[^a-z0-9]+", "-", (item.label or "").lower()).strip("-")[:60] or f"movie-{index + 1:02d}"
    )
    if doc is None:
        instruction = (
            "This movie has no tracking result yet. Track it in a Python cell with "
            "mtrack.track(movie, method=\"dog\", keep_movie=True), or with the connector tool "
            "mt_track, then rebuild this page."
        )
    elif item.viewer_html:
        instruction = (
            "If the link does not open inside this host, open the file named above from the folder "
            "that holds this page."
        )
    else:
        instruction = (
            "No full viewer page was attached. In a Python cell run "
            f"mtrack.viewer.write_html(result, \"{stem}.viewer.html\", movie=movie); in Claude "
            "Science, call the connector tool mt_export_viewer with this movie's viewer bundle "
            "or result JSON."
        )
    payload: dict[str, Any] = {
        "id": f"item-{index + 1:02d}",
        "index": index,
        "label": item.label or f"Movie {index + 1}",
        "group": item.group,
        "plane": plane,
        "projection": projection,
        "tracked": doc is not None,
        "identity": _identity(item),
        "timeline": {
            "n_frames": n_acquired, "source_step": step, "frame_interval_s": interval,
            "pixel_size_um": pixel_size, "time_known": time, "space_known": space,
            "pixel_size_source": pixel_source if isinstance(pixel_source, str) else None,
            "frame_interval_source": interval_source if isinstance(interval_source, str) else None,
            "units": _units(space, time), "calibration_text": calibration_text,
            "height_px": height, "width_px": width,
        },
        "preview": {
            "tile_w": int(block["tile_w_px"]), "tile_h": int(block["tile_h_px"]),
            "cols": int(block["cols"]), "frames_per_sheet": int(block["frames_per_sheet"]),
            "n": int(block["n_frames"]), "step": preview_step,
            "contrast": [block["contrast"]["lo"], block["contrast"]["hi"]],
            "contrast_mode": "bundle display mapping" if item.display_ready else "1st–99.7th percentile of this movie",
            "bytes": int(block["bytes"]),
            "sheets": [uri.split(",", 1)[1] for uri in block["sheets"]],
        },
        "qc": {"verdict": _verdict(flags) if doc else None, "flags": flags},
        "trust": trust,
        "curation": {"curated": curated,
                     "n_verified": sum(s == "verified" for s in statuses),
                     "n_rejected": sum(s == "rejected" for s in statuses)},
        "facts": _facts(doc, space, time) if doc else [],
        "tracks": _track_table(doc, step, space, time) if doc else None,
        "overlay": overlay,
        "viewer_html": item.viewer_html,
        "viewer_instruction": instruction,
        "notes": notes,
    }
    return payload


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def build_payload(
    items: Iterable[Any],
    *,
    title: str = "Review gallery",
    max_tile_px: int = DEFAULT_MAX_TILE_PX,
    max_frames: int = DEFAULT_MAX_FRAMES,
    quality: int = DEFAULT_QUALITY,
    max_bytes_mb: float = DEFAULT_MAX_BYTES_MB,
    generated_at: Optional[str] = None,
) -> dict[str, Any]:
    """The ``mtrack.gallery.v1`` document that :func:`write_html` embeds.

    ``gallery_id`` is the SHA-256 of the document without ``generated_at``, so
    the same inputs and parameters give the same identity.
    """
    from . import __version__
    from .types import _generated_at_now

    title = _clean_text(title, "title", optional=False)
    if isinstance(max_bytes_mb, bool) or not isinstance(max_bytes_mb, (int, float)) or not (
        math.isfinite(max_bytes_mb) and max_bytes_mb > 0
    ):
        raise ValueError("max_bytes_mb must be a positive number")
    for name, value, low, high in (("max_tile_px", max_tile_px, 32, 1024),
                                   ("max_frames", max_frames, 1, 2000),
                                   ("quality", quality, 30, 95)):
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or not low <= int(value) <= high:
            raise ValueError(f"{name} must be an integer from {low} to {high}; got {value!r}")
    resolved = [as_item(item) for item in items]
    if not resolved:
        raise ValueError("a gallery needs at least one item")
    if len(resolved) > MAX_ITEMS:
        raise ValueError(f"a gallery holds at most {MAX_ITEMS} items; got {len(resolved)}. Split it.")
    entries = [
        _item_payload(i, item, max_tile_px=int(max_tile_px), max_frames=int(max_frames),
                      quality=int(quality))
        for i, item in enumerate(resolved)
    ]
    has_z = any(e["plane"] and e["plane"]["axis"] == "z" for e in entries)
    has_projection = any(e["projection"] for e in entries)
    notes = {
        "previews": (
            f"Previews show up to {int(max_tile_px)} px and {int(max_frames)} frames. "
            "Longer movies skip frames. Contrast is scaled per tile, so brightness is not comparable."
        ),
        "measurement": (
            "Every number on this page comes from a tracking result computed in Python. The page "
            "computes no measurement. Open a movie's full tracking viewer for frame-by-frame "
            "review and curation."
        ),
        "planes": (
            "Tracking in mtrack is two-dimensional. Each z-plane tile was loaded with z=<index> "
            "and, if tracked, tracked on that plane alone; projection tiles were tracked on the "
            "projection. Tracks are not linked across planes: one comet seen in two planes "
            "appears in both."
        ) if (has_z or has_projection) else None,
        "marks": (
            "Marks and notes are the reviewer's judgements made on previews. They are not "
            "measurements and change no result."
        ),
    }
    payload: dict[str, Any] = {
        "schema": SCHEMA_GALLERY,
        "gallery_id": None,
        "generated_at": None,
        "title": title,
        "mtrack_version": __version__,
        "triage_schema": SCHEMA_TRIAGE,
        "marks": MARKS,
        "preview": {"max_tile_px": int(max_tile_px), "max_frames": int(max_frames),
                    "quality": int(quality), "encoding": "jpeg", "tail_frames": TAIL_FRAMES,
                    "playback_fps_at_1x": 12, "max_bytes": int(max_bytes_mb * 1e6)},
        "notes": notes,
        "items": entries,
    }
    hashed = {k: v for k, v in payload.items() if k not in ("gallery_id", "generated_at")}
    payload["gallery_id"] = "sha256:" + hashlib.sha256(_canonical(hashed).encode("ascii")).hexdigest()
    payload["generated_at"] = generated_at or _generated_at_now()
    return payload


def _render(
    payload: dict[str, Any],
    theme: str,
    *,
    best_plane: Optional[int] = None,
    plane_summary: str = "",
    volume: Optional[dict[str, Any]] = None,
) -> str:
    serialized = _script_json(payload)
    replacements = {
        "__MTRACK_TITLE__": html.escape(payload["title"], quote=True),
        "__MTRACK_DATA__": serialized,
        "__MTRACK_THEME__": theme,
        "__MTRACK_TEMPLATE_SHA__": template_sha256(),
        "__MTRACK_GALLERY_ID__": html.escape(payload["gallery_id"], quote=True),
        "__MTRACK_BEST_PLANE__": "" if best_plane is None else html.escape(str(best_plane), quote=True),
        "__MTRACK_PLANE_SUMMARY__": html.escape(plane_summary),
    }
    # Single-pass substitution never re-reads placeholder-like text in the data.
    page = re.sub(r"__MTRACK_(?:TITLE|DATA|THEME|TEMPLATE_SHA|GALLERY_ID|BEST_PLANE|PLANE_SUMMARY)__",
                  lambda match: replacements[match.group()], template_text())
    return page if volume is None else _with_volume(page, volume)


def _with_volume(page: str, volume: dict[str, Any]) -> str:
    """The page with its 3D view.

    The view goes in after the page's own script, so a page without it keeps
    the template's bytes.
    """
    extra = {"__MTRACK_VOLUME__": _script_json(volume),
             "__MTRACK_3D_SHA__": hashlib.sha256(_TEMPLATE_3D.read_bytes()).hexdigest()}
    fragment = re.sub(r"__MTRACK_(?:VOLUME|3D_SHA)__", lambda match: extra[match.group()],
                      _TEMPLATE_3D.read_text(encoding="utf-8"))
    cut = page.rindex("</body>")
    return page[:cut] + fragment + page[cut:]


def _script_json(value: Any) -> str:
    """JSON for a script element: data, never executable source.

    ensure_ascii already escapes U+2028/U+2029; escape the HTML-significant
    characters too, so no string in the data can close the script element or
    open a comment.
    """
    return _canonical(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _size_error(payload: dict[str, Any], total: int, ceiling: int) -> ValueError:
    rows = []
    for entry in payload["items"]:
        size = len(_canonical(entry))
        preview = sum(len(s) for s in entry["preview"]["sheets"])
        rows.append((size, preview, entry))
    rows.sort(key=lambda row: -row[0])
    lines = []
    for size, preview, entry in rows[:5]:
        p = entry["preview"]
        overlay = entry["overlay"]["t"] if entry["overlay"] else []
        lines.append(
            f"  {entry['label']!r}: {size / 1e6:.2f} MB — preview {preview / 1e6:.2f} MB "
            f"({p['n']} frames of {p['tile_w']}×{p['tile_h']} px), tracks "
            f"{(size - preview) / 1e6:.2f} MB ({len(overlay)} points)"
        )
    prev = payload["preview"]
    return ValueError(
        f"the gallery page would be {total / 1e6:.1f} MB, over the {ceiling / 1e6:.1f} MB "
        f"ceiling (max_bytes_mb). Largest items:\n" + "\n".join(lines)
        + f"\nShrink previews with max_tile_px (now {prev['max_tile_px']}) or max_frames "
        f"(now {prev['max_frames']}), lower quality (now {prev['quality']}), split the items "
        "across several pages, or raise max_bytes_mb."
    )


def write_html(
    items: Iterable[Any],
    path: str | Path,
    *,
    title: str = "Review gallery",
    theme: str = "light",
    max_tile_px: int = DEFAULT_MAX_TILE_PX,
    max_frames: int = DEFAULT_MAX_FRAMES,
    quality: int = DEFAULT_QUALITY,
    max_bytes_mb: float = DEFAULT_MAX_BYTES_MB,
    best_plane: Optional[int] = None,
    plane_summary: str = "",
    volume: Optional[dict[str, Any]] = None,
    volume_room_mb: float = 0.0,
    volume_left_out: Optional[Callable[[str], None]] = None,
) -> tuple[Path, int]:
    """Write one self-contained review page for many movies.

    ``items`` holds :class:`GalleryItem` objects or anything :func:`as_item`
    accepts: a :class:`Result` tracked with ``keep_movie=True``, a
    :class:`Movie`, a viewer bundle, or a path.

    ``max_tile_px`` caps the long side of each preview, ``max_frames`` the
    frames per movie (a longer movie shows every n-th frame), ``quality`` the
    JPEG quality. ``max_bytes_mb`` caps the whole page; a page over it is not
    written, and the error names the largest items and the parameter to
    shrink. ``theme`` is ``"light"`` (default), ``"dark"``, or ``"auto"`` to
    follow the reader's system setting; the imagery sits on black in every
    theme.

    The planes report can supply its zero-based ``best_plane`` and
    ``plane_summary`` for display, and a :func:`mtrack.volume.build` block as
    ``volume`` for the page's 3D view. These do not affect the review-sheet identity.
    ``max_bytes_mb`` applies to the page without the 3D view; the view may add
    up to ``volume_room_mb`` on top. A page that would be over that with the
    view is written without it, and ``volume_left_out`` (if given) receives a
    sentence saying so and why. The 3D view never stops the page being written.

    Returns the path written and its size in bytes. The same inputs and
    parameters give the same bytes apart from the ``generated_at`` field.
    ``path`` must not be a file that an item was given as, or that an item's
    movie was read from; that call raises ``ValueError`` and writes nothing.
    """
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}; got {theme!r}")
    if isinstance(volume_room_mb, bool) or not isinstance(volume_room_mb, (int, float)) or not (
        math.isfinite(volume_room_mb) and volume_room_mb >= 0
    ):
        raise ValueError("volume_room_mb must be a number of 0 or more")
    items = list(items)
    _refuse_writing_over(path, _item_paths(items))
    payload = build_payload(items, title=title, max_tile_px=max_tile_px,
                            max_frames=max_frames, quality=quality, max_bytes_mb=max_bytes_mb)
    page = _render(payload, theme, best_plane=best_plane, plane_summary=plane_summary)
    data = page.encode("utf-8")
    ceiling = payload["preview"]["max_bytes"]
    if len(data) > ceiling:
        raise _size_error(payload, len(data), ceiling)
    if volume is not None:
        with_3d = _with_volume(page, volume).encode("utf-8")
        room = int(volume_room_mb * 1e6)
        if len(with_3d) <= ceiling + room:
            data = with_3d
        elif volume_left_out is not None:
            volume_left_out(
                f"The gallery page was written without its 3D view: with it the page would be "
                f"{len(with_3d) / 1e6:.1f} MB, over the {(ceiling + room) / 1e6:.1f} MB ceiling "
                f"({ceiling / 1e6:.1f} MB for the tiles and {room / 1e6:.1f} MB for the 3D view)."
            )
    from .io import _atomic_write_bytes

    out = _atomic_write_bytes(path, data)
    return out, len(data)


# ─────────────────────────────────────────────────────────────────────────────
# command line
# ─────────────────────────────────────────────────────────────────────────────

_SPEC_KEYS = {"bundle", "result", "movie", "z_planes", "channels", "label", "group",
              "viewer_html", "channel", "z", "axes", "pixel_size_um", "frame_interval_s",
              "planes", "frame_range", "series"}


def _spec_items(spec: Any, base: Path) -> tuple[list[GalleryItem], dict[str, Any]]:
    if isinstance(spec, list):
        spec = {"items": spec}
    if not isinstance(spec, dict) or not isinstance(spec.get("items"), list):
        raise ValueError("the spec must be a list of items or an object with an 'items' list")
    options = {k: v for k, v in spec.items() if k != "items"}
    unknown = set(options) - {"title", "theme", "max_tile_px", "max_frames", "quality", "max_bytes_mb"}
    if unknown:
        raise ValueError(f"unknown spec option(s): {sorted(unknown)}")

    def resolve(value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError(f"paths in the spec must be strings; got {value!r}")
        path = Path(value).expanduser()
        return path if path.is_absolute() else base / path

    items: list[GalleryItem] = []
    for n, entry in enumerate(spec["items"], 1):
        if not isinstance(entry, dict):
            raise ValueError(f"spec item {n} must be an object")
        unknown = set(entry) - _SPEC_KEYS
        if unknown:
            raise ValueError(f"spec item {n} has unknown key(s) {sorted(unknown)}")
        kinds = [k for k in ("bundle", "result", "z_planes", "channels") if k in entry]
        if len(kinds) > 1 or (not kinds and "movie" not in entry):
            raise ValueError(
                f"spec item {n} needs exactly one of 'bundle', 'result' (with 'movie'), "
                "'movie', 'z_planes' or 'channels'"
            )
        common = {k: entry[k] for k in ("label", "group") if k in entry}
        load_kw = {k: entry[k] for k in ("channel", "z", "axes", "pixel_size_um",
                                         "frame_interval_s", "frame_range", "series")
                   if k in entry}
        if "frame_range" in load_kw and isinstance(load_kw["frame_range"], list):
            load_kw["frame_range"] = tuple(load_kw["frame_range"])
        kind = kinds[0] if kinds else "movie"
        if kind in ("bundle", "result") and load_kw:
            raise ValueError(f"spec item {n}: load options apply to 'movie', 'z_planes' or 'channels'")
        if "planes" in entry and kind not in ("z_planes", "channels"):
            raise ValueError(f"spec item {n}: 'planes' applies to 'z_planes' or 'channels'")
        if "viewer_html" in entry and kind == "movie":
            raise ValueError(f"spec item {n}: 'viewer_html' applies to 'bundle' or 'result' items")
        if kind == "bundle":
            items.append(from_bundle(resolve(entry["bundle"]), viewer_html=entry.get("viewer_html"), **common))
        elif kind == "result":
            if "movie" not in entry:
                raise ValueError(f"spec item {n}: 'result' needs 'movie', the movie that was tracked")
            items.append(from_file(resolve(entry["result"]), movie=resolve(entry["movie"]),
                                   viewer_html=entry.get("viewer_html"), **common))
        elif kind == "movie":
            items.append(from_movie(resolve(entry["movie"]), **common, **load_kw))
        else:
            if "viewer_html" in entry:
                raise ValueError(f"spec item {n}: viewer_html applies to one movie, not to a plane set")
            maker = z_planes if kind == "z_planes" else channels
            picks = entry.get("planes")
            kw = {"planes" if kind == "z_planes" else "channels": picks}
            items.extend(maker(resolve(entry[kind]), **kw, **common, **load_kw))
    return items, options


def _check_output_path(
    output: str, inputs: Sequence[Any], *, prog: str = "python -m mtrack.gallery"
) -> None:
    """Refuse an output that is not an HTML name or that names an input file.

    ``python -m mtrack.gallery a.tif b.tif`` (output name forgotten) would
    otherwise replace ``a.tif`` with a page and exit 0. ``prog`` is the command
    the user typed, for the usage line.
    """
    out = Path(output).expanduser()
    if out.suffix.lower() not in (".html", ".htm"):
        raise ValueError(
            f"the first argument is the page to write and must end in .html; got {output}. "
            f"Usage: {prog} OUT.html INPUT..."
        )
    _refuse_writing_over(output, inputs)


def _refuse_writing_over(output: str | Path, inputs: Sequence[Any]) -> None:
    """Refuse an output that is the same file as any input: the command line,
    the connector (which runs the command line) and :func:`write_html` share it."""
    out = Path(output).expanduser()
    if not out.exists():
        return
    for value in inputs:
        path = Path(value).expanduser()
        try:
            same = path.exists() and out.samefile(path)
        except OSError:
            same = False
        if same:
            raise ValueError(f"the output {output} is also an input; mtrack.gallery will not write over an input")


def _item_paths(items: Sequence[Any]) -> list[str | Path]:
    """The files the Python API's items name: a path given as an item, or the
    file a kept movie was read from. Loaded items keep no other path."""
    paths: list[str | Path] = []
    for item in items:
        if isinstance(item, (str, Path)):
            paths.append(item)
            continue
        movie = item if isinstance(item, Movie) else getattr(item, "movie", None)
        source = getattr(getattr(movie, "meta", None), "path", None)
        if isinstance(source, str) and source:
            paths.append(source)
    return paths


def _spec_paths(spec: Any, base: Path) -> list[Path]:
    """Every file path a parsed spec names, resolved against the spec's folder."""
    entries = spec if isinstance(spec, list) else spec.get("items", []) if isinstance(spec, dict) else []
    paths = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for key in ("bundle", "result", "movie", "z_planes", "channels"):
            value = entry.get(key)
            if isinstance(value, str):
                path = Path(value).expanduser()
                paths.append(path if path.is_absolute() else base / path)
    return paths


def main(
    argv: Optional[Sequence[str]] = None, *, prog: str = "python -m mtrack.gallery"
) -> int:
    """Command-line entry: ``python -m mtrack.gallery OUT.html INPUT... [--spec FILE]``.

    ``prog`` is the command the user typed: ``mtrack gallery`` passes its own
    name, so help and usage lines name the command that was run.
    """
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Write one self-contained review page that tiles many movies with shared playback. "
            "Each INPUT is a movie-bearing mtrack.viewer.v1 bundle or a movie file (shown as not "
            "tracked). Use --spec for results with separate movie files, z planes, channels, "
            "labels and groups. Tracking does not run here: track in a visible Python cell or "
            "with mt_track first."
        ),
    )
    parser.add_argument("output", help="the HTML file to write")
    parser.add_argument("inputs", nargs="*", help="viewer bundles or movie files")
    parser.add_argument(
        "--spec", metavar="FILE",
        help="a JSON file listing the items, with their movies, z planes, channels, "
             "labels and groups; run 'python -m pydoc mtrack.gallery' for the format",
    )
    parser.add_argument("--title", help="page title (default 'Review gallery')")
    parser.add_argument("--theme", choices=THEMES,
                        help="page theme: light (default), dark, or auto to follow the reader's system setting")
    parser.add_argument("--max-tile-px", type=int, metavar="PX",
                        help=f"longest side of a tile preview in pixels, 32 to 1024 (default {DEFAULT_MAX_TILE_PX})")
    parser.add_argument("--max-frames", type=int, metavar="N",
                        help=f"frames kept per tile, 1 to 2000; a longer movie shows every n-th frame (default {DEFAULT_MAX_FRAMES})")
    parser.add_argument("--quality", type=int, metavar="Q",
                        help=f"JPEG quality of tile frames, 30 to 95 (default {DEFAULT_QUALITY})")
    parser.add_argument("--max-mb", type=float, metavar="MB",
                        help=f"ceiling for the whole page in MB (default {DEFAULT_MAX_BYTES_MB:g})")
    parser.add_argument("--json", action="store_true", help="print a JSON summary on stdout")
    args = parser.parse_args(argv)

    from .io import MovieAnswer

    items: list[GalleryItem] = []
    options: dict[str, Any] = {}
    try:
        _check_output_path(
            args.output, [*args.inputs, *([args.spec] if args.spec else [])], prog=prog
        )
        if args.spec:
            from .io import _load_json_file

            spec_path = Path(args.spec).expanduser().resolve()
            spec = _load_json_file(spec_path, label="gallery spec")
            _check_output_path(
                args.output, _spec_paths(spec, spec_path.parent), prog=prog
            )
            items, options = _spec_items(spec, spec_path.parent)
        for value in args.inputs:
            items.append(from_file(value))
        if not items:
            parser.error("give at least one INPUT or a --spec file")
        def pick(given: Any, key: str, default: Any) -> Any:
            # A given 0 is a value to check, not a missing option.
            if given is not None:
                return given
            return options[key] if options.get(key) is not None else default

        settings = {
            "title": args.title or options.get("title") or "Review gallery",
            "theme": args.theme or options.get("theme") or "light",
            "max_tile_px": pick(args.max_tile_px, "max_tile_px", DEFAULT_MAX_TILE_PX),
            "max_frames": pick(args.max_frames, "max_frames", DEFAULT_MAX_FRAMES),
            "quality": pick(args.quality, "quality", DEFAULT_QUALITY),
            "max_bytes_mb": pick(args.max_mb, "max_bytes_mb", DEFAULT_MAX_BYTES_MB),
        }
        out, size = write_html(items, args.output, **settings)
    except MovieAnswer as answer:
        from .cli import print_answer

        return print_answer(answer)
    except (ValueError, TypeError, OSError, NotImplementedError) as exc:
        print(f"mtrack.gallery: {exc}", file=sys.stderr)
        return 2
    page = out.read_text(encoding="utf-8")
    gallery_id = re.search(r'<meta name="mtrack-gallery-id" content="([^"]+)">', page)
    tracked = sum(item.tracked for item in items)
    from .io import series_selection_line

    selections = [getattr(item.movie.meta, "_series", None) if item.movie is not None else None for item in items]
    selections = [record if series_selection_line(record) else None for record in selections]
    if args.json:
        print(json.dumps({
            "path": str(out), "bytes": size,
            "gallery_id": gallery_id.group(1) if gallery_id else None,
            "n_items": len(items), "n_tracked": tracked,
            **({"series": selections} if any(selections) else {}),
        }))
    else:
        print(f"wrote {out} ({size / 1e6:.2f} MB): {len(items)} movies, {tracked} tracked")
        for tile, record in enumerate(selections, 1):
            if selected := series_selection_line(record):
                print(f"Tile {tile}: {selected}")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess tests
    raise SystemExit(main())

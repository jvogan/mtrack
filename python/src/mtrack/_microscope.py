"""Readers for microscope files: .lsm, .nd2, .czi, .lif, .oib and .oif.

Each format has one opener that lists the file's images without reading any
pixels. An image carries its axes (tifffile letters: T, C, Z, Y, X, S), its
shape and dtype, a function that reads only the planes a load selects, and the
calibration fields exactly as the file states them. :func:`mtrack.io.load_movie`
does everything else (series choice, axis checks, plane selection, the decode
budget, reduction to ``(T, Y, X)`` and calibration) with the code it uses for
TIFF and OME-TIFF. The frame-clock tests are the same; per-frame stamps from
``.lsm``, ``.nd2``, ``.czi`` subblocks and ``.oib``/``.oif`` planes can also
replace a declared interval shorter than their mean, which an OME-TIFF's
``DeltaT`` cannot (docs/SCIENCE.md, "Microscope files").

The reader packages are optional (the ``microscope`` extra) and
are imported only inside the opener for their format, so ``import mtrack`` and
every TIFF route work without them. ``.lsm`` needs no extra package: tifffile,
a core dependency, reads it.
"""

from __future__ import annotations

import itertools
import math
import re
import sys
import warnings
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np


@dataclass(frozen=True)
class Format:
    """One microscope format: its name, its reader package and that package's limits."""

    name: str
    package: Optional[str]
    min_version: Optional[str] = None
    min_python: tuple[int, int] = (3, 10)
    #: The first version mtrack does not read with, or None.
    below_version: Optional[str] = None

    def requirement(self) -> str:
        """The pip requirement for this format's reader."""
        bounds = [f">={self.min_version}"] if self.min_version else []
        if self.below_version:
            bounds.append(f"<{self.below_version}")
        return f"{self.package}{','.join(bounds)}"

    def install_command(self) -> str:
        """The command that installs this format's reader into the running Python.

        It names the reader itself, so it works in any install of mtrack.
        """
        return f'python -m pip install "{self.requirement()}"'


#: The microscope formats load_movie reads, by suffix. ``package`` is None
#: where a core dependency reads the format.
FORMATS: dict[str, Format] = {
    ".lsm": Format("Zeiss LSM", None),
    # The ND2 chunk check reads nd2's internal chunk map, which only the
    # 0.12 releases are known to keep in the form it reads.
    ".nd2": Format("Nikon ND2", "nd2", "0.12.0", below_version="0.13"),
    ".czi": Format("Zeiss CZI", "czifile", "2026.11.12", (3, 12)),
    ".lif": Format("Leica LIF", "liffile", "2026.11.12", (3, 12)),
    ".oib": Format("Olympus OIB", "oiffile", "2026.10.15", (3, 12)),
    ".oif": Format("Olympus OIF", "oiffile", "2026.10.15", (3, 12)),
}

@dataclass
class Calibration:
    """Calibration fields as one image of the file states them.

    Lengths are in ``length_unit`` and every time stamp is in seconds.
    ``stamps`` is either one time per time point (``per="timepoint"``) or one
    time per (channel, z, time point) plane (``per="plane"``). ``*_field``
    names the file field each value came from, for the result's provenance.
    """

    pixel_x: Optional[float] = None
    pixel_y: Optional[float] = None
    length_unit: str = "µm"
    pixel_field: Optional[str] = None
    nominal_interval_s: Optional[float] = None
    stamps_per: Optional[str] = None
    stamps: Any = None
    interval_field: Optional[str] = None
    interval_withheld: Optional[str] = None
    pixel_z: Optional[float] = None
    z_unit: Optional[str] = None


@dataclass
class Image:
    """One image of a microscope file, described before any pixel is read."""

    index: int
    name: Optional[str]
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype
    read: Callable[[Sequence[Any]], np.ndarray]
    calibration: Callable[[], Calibration]
    refusal: Optional[str] = None
    aliases: tuple[str, ...] = ()


@dataclass
class Opened:
    """An open microscope file: its images and the reader that opened it."""

    format: Format
    package_version: Optional[str]
    images: list[Image]
    stack: ExitStack = field(default_factory=ExitStack)

    def __enter__(self) -> "Opened":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stack.close()


#: The exit status of every command-line entry point when it stops on a
#: :class:`MovieAnswer`. No other outcome uses it.
ANSWER_EXIT_STATUS = 3

#: An image list shows at most this many images, then one line for the rest.
MAX_LISTED_IMAGES = 40

#: An answer's text stays under this many characters.
MAX_ANSWER_CHARS = 8000

#: A name read from a file is cut at this many characters when shown.
MAX_NAME_CHARS = 80


class MovieAnswer(ValueError):
    """A movie file cannot be opened as asked until the person chooses or acts.

    Raised when a file holds several images and no ``series`` chooses one,
    when ``series`` names no image, for a layout mtrack does not measure, when
    the reader package is missing, unsupported or needs a newer Python, and
    for a file its reader cannot parse. The text is complete in itself, holds
    at most :data:`MAX_LISTED_IMAGES` image rows and stays under
    :data:`MAX_ANSWER_CHARS` characters; names read from the file are escaped
    and quoted. Every command-line entry point prints it last on stderr and
    exits with :data:`ANSWER_EXIT_STATUS`.

    ``kind`` is one of ``"choose_series"``, ``"no_such_series"``, ``"layout"``,
    ``"reader"`` and ``"unreadable"``. ``images`` lists the images the text
    shows, as dicts, and ``n_images`` counts every image the file holds.
    """

    def __init__(
        self,
        text: str,
        kind: str = "unreadable",
        images: Optional[list[dict[str, Any]]] = None,
        n_images: Optional[int] = None,
    ) -> None:
        text = str(text)
        if len(text) >= MAX_ANSWER_CHARS:
            text = text[: MAX_ANSWER_CHARS - 2] + "…"
        super().__init__(text)
        self.kind = kind
        self.images = list(images or [])
        self.n_images = n_images

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (str(self), self.kind, self.images, self.n_images))

    def record(self) -> dict[str, Any]:
        """The answer as JSON: its kind, text and the images it lists."""
        return {
            "kind": self.kind, "text": str(self), "n_images": self.n_images,
            "images": self.images,
        }


class ReaderMissing(MovieAnswer):
    """The reader package for a format is absent, unsupported, or needs a newer Python."""

    def __init__(self, text: str, kind: str = "reader", *args: Any) -> None:
        super().__init__(text, kind, *args)


def _escape_char(char: str) -> str:
    import unicodedata

    if char == '"':
        return '\\"'
    if char == "\\":
        return "\\\\"
    short = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(char)
    if short:
        return short
    if unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
        code = ord(char)
        return f"\\x{code:02x}" if code < 0x100 else (
            f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"
        )
    return char


def escaped(text: Any, limit: int = MAX_NAME_CHARS) -> str:
    """``text`` with control characters, quotes and backslashes escaped, cut to ``limit``.

    The cut never splits an escape, and a cut text ends in "…".
    """
    out: list[str] = []
    used = 0
    for char in str(text):
        piece = _escape_char(char)
        if used + len(piece) > limit:
            out.append("…")
            break
        out.append(piece)
        used += len(piece)
    return "".join(out)


def quoted_name(text: Any) -> str:
    """A name read from a file, escaped, cut and in double quotes.

    The quotes keep a name from reading as part of mtrack's own sentence.
    """
    return f'"{escaped(text)}"'


def file_label(name: Any) -> str:
    """A file's base name for a message: control characters escaped, cut at 200."""
    text = str(name)
    if all(_escape_char(char) == char or char in '"\\' for char in text) and len(text) <= 200:
        return text
    return "".join(
        char if char in '"\\' else _escape_char(char) for char in text
    )[:200]


def image_rows(images: Sequence[Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """The listed rows of an image list and the same images as dicts.

    At most :data:`MAX_LISTED_IMAGES` rows; the rest become one line with
    how many more there are, their index range and, when all of them share
    axes and shape, that layout.
    """
    lines: list[str] = []
    listed: list[dict[str, Any]] = []
    shown = list(images[:MAX_LISTED_IMAGES])
    for image in shown:
        index = int(image.index)
        axes = escaped(image.axes, 16)
        shape = [int(v) for v in image.shape]
        label = quoted_name(image.name) if image.name else "(no name)"
        number = f"{index} (Fiji series {index + 1})" if len(images) > 1 else str(index)
        lines.append(
            f"  {number}  {label}  axes {axes}  shape "
            + " x ".join(str(v) for v in shape)
        )
        listed.append({
            "index": index,
            "name": None if not image.name else escaped(image.name),
            "axes": axes, "shape": shape,
        })
    rest = list(images[MAX_LISTED_IMAGES:])
    if rest:
        first, last = int(rest[0].index), int(rest[-1].index)
        line = (f"  … {len(rest)} more images, index {first} to {last}"
                f" (Fiji series {first + 1} to {last + 1})")
        layouts = {(str(image.axes), tuple(int(v) for v in image.shape)) for image in rest}
        if len(layouts) == 1:
            axes, shape = layouts.pop()
            line += f", each axes {escaped(axes, 16)}  shape " + " x ".join(str(v) for v in shape)
        lines.append(line)
    return lines, listed


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in re.split(r"[.+-]", str(text)):
        if not piece.isdigit():
            break
        parts.append(int(piece))
    return tuple(parts)


def _import_reader(fmt: Format, name: str) -> Any:
    """Import the reader package for ``fmt``, or say exactly how to get it."""
    assert fmt.package is not None
    lead = f"{name} is a {fmt.name} file. mtrack reads it with the {fmt.package} package"
    if sys.version_info[:2] < fmt.min_python:
        need = ".".join(str(part) for part in fmt.min_python)
        have = ".".join(str(part) for part in sys.version_info[:3])
        raise ReaderMissing(
            f"{lead}, which needs Python {need} or newer; this is Python {have}. "
            f"Run mtrack under Python {need} or newer, then install the reader: "
            f"{fmt.install_command()}"
        )
    try:
        module = __import__(fmt.package)
    except ImportError:
        raise ReaderMissing(
            f"{lead}, which is not installed in this Python. Install it: "
            f"{fmt.install_command()}"
        ) from None
    version = getattr(module, "__version__", None)
    too_old = (
        fmt.min_version is not None
        and version is not None
        and _version_tuple(version) < _version_tuple(fmt.min_version)
    )
    too_new = (
        fmt.below_version is not None
        and version is not None
        and _version_tuple(version) >= _version_tuple(fmt.below_version)
    )
    if too_old or too_new:
        wanted = (
            f"version {fmt.min_version} or newer and older than {fmt.below_version}"
            if fmt.below_version else f"version {fmt.min_version} or newer"
        )
        raise ReaderMissing(
            f"{lead}, {wanted}; this Python has {fmt.package} "
            f"{escaped(version, 40)}. Install a version mtrack reads with: "
            f"{fmt.install_command()}"
        )
    return module


def _unreadable(fmt: Format, name: str, exc: BaseException) -> MovieAnswer:
    reason = escaped(" ".join(str(exc).split()) or type(exc).__name__, 200)
    return MovieAnswer(
        f"{name} is not a readable {fmt.name} file: {reason}. Check that the "
        "path names the file you meant."
    )


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------


def _index_list(size: int, selector: Any) -> list[int]:
    if selector is None:
        return list(range(int(size)))
    if isinstance(selector, int):
        return [selector]
    return [int(value) for value in selector]


def _inner_index(selector: Any) -> Any:
    if selector is None:
        return slice(None)
    if isinstance(selector, int):
        return selector
    values = list(selector)
    if len(values) == 1:
        return slice(values[0], values[0] + 1)
    return slice(values[0], values[-1] + 1, values[1] - values[0])


def gather(
    shape: Sequence[int],
    selectors: Sequence[Any],
    n_outer: int,
    read_one: Callable[[tuple[int, ...]], np.ndarray],
    dtype: Any,
    name: str,
) -> np.ndarray:
    """Read the selected planes one at a time into one array.

    The first ``n_outer`` axes are iterated (``read_one`` gets their indices
    and returns the remaining axes); an int selector drops its axis, a list
    keeps the listed indices in order, ``None`` keeps the whole axis. The
    remaining axes are selected after each read. The output is allocated from
    the declared ``shape`` and ``dtype``, the ones the decode budget was
    checked against, and a plane the reader returns in another shape or dtype
    is refused, naming the file.
    """
    lists = [_index_list(size, sel) for size, sel in zip(shape[:n_outer], selectors[:n_outer])]
    kept = [not isinstance(sel, int) for sel in selectors[:n_outer]]
    inner = tuple(_inner_index(sel) for sel in selectors[n_outer:])
    plane_shape = tuple(int(v) for v in shape[n_outer:])
    dtype = np.dtype(dtype)
    lead_shape = tuple(len(values) for values, keep in zip(lists, kept) if keep)
    inner_shape = np.empty(plane_shape, dtype=np.bool_)[inner].shape if plane_shape else ()
    out = np.empty(lead_shape + inner_shape, dtype=dtype)
    for combo in itertools.product(*[list(enumerate(values)) for values in lists]):
        position = tuple(i for (i, _), keep in zip(combo, kept) if keep)
        plane = np.asarray(read_one(tuple(value for _, value in combo)))
        if plane.shape != plane_shape or (plane.dtype.kind, plane.dtype.itemsize) != (
            dtype.kind, dtype.itemsize
        ):
            raise ValueError(
                f"{name}: the reader returned a plane of shape {plane.shape} and "
                f"type {plane.dtype} where the file declares {plane_shape} and "
                f"{dtype}. The file is damaged or its header is wrong."
            )
        out[position] = plane[inner]
    return out


#: Axis letters :func:`mtrack.io.load_movie` analyses. A file axis outside
#: these, with more than one entry, makes its image unmeasurable.
_MEASURABLE = set("TCZYXS")


def _refuse_axes(
    name: str, index: int, sizes: dict[str, int], meanings: dict[str, str]
) -> Optional[str]:
    """Why an image with these axes cannot be measured, or None."""
    for letter, count in sizes.items():
        if count <= 1 or letter in _MEASURABLE:
            continue
        if letter == "M":
            return (
                f"{name}, image {index}: holds {count} mosaic tiles. mtrack "
                "measures one field of view and does not stitch tiles. Export "
                "the stitched image, or one tile, as its own file."
            )
        meaning = meanings.get(letter, "unrecognised")
        return (
            f"{name}, image {index}: has {count} {meaning} planes (axis {letter}), "
            "which mtrack does not analyse as time, z or channel. Export one of "
            "them as its own file."
        )
    return None


def _drop_single(sizes: dict[str, int], keep: str = "YX") -> dict[str, int]:
    """Remove axes of size 1, except the ones named in ``keep``."""
    return {k: v for k, v in sizes.items() if v > 1 or k in keep}


def _seconds_from_datetimes(values: Any) -> Optional[np.ndarray]:
    try:
        ticks = np.asarray(values).astype("datetime64[ns]").astype(np.int64)
    except (TypeError, ValueError):
        return None
    if ticks.size == 0:
        return None
    return (ticks - ticks.min()).astype(np.float64) / 1e9


def _regular_step(values: Sequence[float]) -> Optional[float]:
    """A coordinate array's step, when its values are evenly spaced."""
    arr = np.asarray(values, dtype=np.float64)
    if arr.size < 2 or not np.all(np.isfinite(arr)):
        return None
    diffs = np.diff(arr)
    step = float((arr[-1] - arr[0]) / (arr.size - 1))
    if step <= 0 or not np.allclose(diffs, step, rtol=1e-6, atol=0.0):
        return None
    return step


# --------------------------------------------------------------------------
# .lsm (tifffile)
# --------------------------------------------------------------------------


def _open_lsm(path: Path, fmt: Format, stack: ExitStack) -> tuple[Optional[str], list[Image]]:
    import tifffile

    from . import io as mio

    try:
        tif = stack.enter_context(tifffile.TiffFile(path, _multifile=False))
    except tifffile.TiffFileError:
        # tifffile's own message quotes the file's first bytes; this names none.
        empty = path.stat().st_size == 0
        raise ValueError(
            f"{path.name} is not a readable {fmt.name} file: "
            + ("it is empty (0 bytes)" if empty else
               "it does not start with a TIFF header, or the header is damaged")
            + ". Check that the path names the file you meant."
        ) from None
    if not tif.is_lsm or tif.lsm_metadata is None:
        raise ValueError(
            f"{path.name} is not a readable {fmt.name} file: it is a TIFF without "
            "the Zeiss LSM header. If it is an ordinary TIFF, rename it to .tif."
        )
    series = tif.series[0]
    lsm = tif.lsm_metadata
    full_axes = series.axes.upper()
    full_shape = tuple(int(v) for v in series.shape)

    def calibration() -> Calibration:
        x = float(lsm.get("VoxelSizeX") or 0.0)
        y = float(lsm.get("VoxelSizeY") or 0.0)
        calib = Calibration(
            pixel_x=x if x > 0 else None,
            pixel_y=y if y > 0 and x > 0 else None,
            pixel_z=lsm.get("VoxelSizeZ"),
            length_unit="m",
            pixel_field="CZ_LSMINFO VoxelSizeX/VoxelSizeY",
        )
        n_t = full_shape[full_axes.index("T")] if "T" in full_axes else 1
        nominal = float(lsm.get("TimeIntervall") or 0.0)
        if n_t > 1:
            fields = []
            if math.isfinite(nominal) and nominal > 0:
                calib.nominal_interval_s = nominal
                fields.append("TimeIntervall")
            stamps = lsm.get("TimeStamps")
            stamps = np.asarray(stamps, dtype=np.float64) if stamps is not None else None
            if stamps is not None and stamps.ndim == 1 and stamps.size == n_t:
                calib.stamps_per = "timepoint"
                calib.stamps = list(stamps - stamps[0])
                fields.insert(0, "TimeStamps")
            elif stamps is not None and stamps.size:
                # Stamps that do not cover every frame cannot verify the
                # declared interval, so neither is used.
                calib.interval_withheld = (
                    f"the LSM TimeStamps table holds {stamps.size} stamps for {n_t} "
                    "frames, so the file's time stamps are incomplete"
                )
            # Only the fields used: "CZ_LSMINFO TimeStamps and TimeIntervall".
            calib.interval_field = ("CZ_LSMINFO " + " and ".join(fields)) if fields else None
        return calib

    def reader(position: Optional[int]) -> Callable[[Sequence[Any]], np.ndarray]:
        def read(selectors: Sequence[Any]) -> np.ndarray:
            full = list(selectors)
            if position is not None:
                full.insert(full_axes.index("P"), position)
            remaining = "".join(
                axis for axis, sel in zip(full_axes, full) if not isinstance(sel, int)
            )
            projecting = "Z" in remaining
            return mio._read_tiff_planes(
                tif, series, path, full_axes, full_shape, full, remaining, projecting
            )
        return read

    sizes = dict(zip(full_axes, full_shape))
    refusal = _refuse_axes(path.name, 0, {k: v for k, v in sizes.items() if k != "P"},
                           {"M": "mosaic"})
    axes = full_axes.replace("P", "")
    shape = tuple(v for a, v in zip(full_axes, full_shape) if a != "P")
    name = str(lsm.get("Name") or series.name or "") or None
    positions = sizes.get("P", 1) if "P" in full_axes else None
    images: list[Image] = []
    for index in range(positions or 1):
        images.append(Image(
            index=index,
            name=(f"{name} position {index + 1}" if name else f"position {index + 1}")
            if positions else name,
            axes=axes, shape=shape, dtype=np.dtype(series.dtype),
            read=reader(index if positions else None),
            calibration=calibration,
            refusal=refusal.replace("image 0", f"image {index}") if refusal else None,
        ))
    return tifffile.__version__, images


# --------------------------------------------------------------------------
# .nd2 (nd2)
# --------------------------------------------------------------------------


def _open_nd2(path: Path, fmt: Format, stack: ExitStack) -> tuple[Optional[str], list[Image]]:
    nd2 = _import_reader(fmt, path.name)
    try:
        f = stack.enter_context(nd2.ND2File(path))
        sizes = {str(k).upper(): int(v) for k, v in f.sizes.items()}
    except Exception as exc:  # noqa: BLE001 - any reader failure is an unreadable file
        raise _unreadable(fmt, path.name, exc) from None
    # nd2 can open a damaged header and report sizes no image has (a negative
    # width, millions of channels); refuse them before anything is allocated.
    bad = {axis: size for axis, size in sizes.items() if size < 1}
    if bad or "Y" not in sizes or "X" not in sizes:
        found = ", ".join(f"{axis} {size}" for axis, size in sizes.items())
        raise ValueError(
            f"{path.name} is not a readable {fmt.name} file: its header gives the "
            f"sizes {found}, which describe no image. Check that the path names "
            "the file you meant."
        )
    try:
        dtype = np.dtype(f.dtype)
    except Exception as exc:  # noqa: BLE001
        raise _unreadable(fmt, path.name, exc) from None
    declared = math.prod(sizes.values()) * dtype.itemsize
    file_bytes = max(1, path.stat().st_size)
    if declared > _MAX_DECLARED_RATIO * file_bytes:
        raise ValueError(
            f"{path.name} is not a readable {fmt.name} file: its header declares "
            f"{declared:,} bytes of pixels in a {file_bytes:,}-byte file. Check that "
            "the path names the file you meant."
        )
    legacy = bool(getattr(f, "is_legacy", False))
    loop_indices = list(f.loop_indices)
    # Frames are found through the loops alone. Loops that describe another
    # number of frames than the file holds come from an acquisition stopped
    # early, which loads for the part that exists, or from a wrong count, which
    # reads other z planes as time points; a load says so. Legacy files keep a
    # count their loops do not match, so only modern files are compared.
    try:
        counted = f.attributes.sequenceCount
    except Exception:  # noqa: BLE001 - a header without the count is not compared
        counted = None
    loops_disagree = (
        f"{file_label(path.name)}: its loops describe {len(loop_indices):,} frames and "
        f"the file holds {counted:,}. mtrack takes the frames in the file's order, so "
        "check that the number of time points is the number acquired."
        if not legacy and isinstance(counted, int) and counted != len(loop_indices)
        else None
    )
    frame_bytes = math.prod(v for a, v in sizes.items() if a in ("C", "Y", "X", "S")) * dtype.itemsize
    check_chunk = _nd2_chunk_check(f, path, stack, fmt, legacy, frame_bytes)

    loop_letters = [a for a in sizes if a not in ("C", "Y", "X", "S")]
    seq_of: dict[tuple[int, ...], int] = {}
    for seq, coords in enumerate(loop_indices):
        coords = {str(k).upper(): int(v) for k, v in dict(coords).items()}
        seq_of[tuple(coords.get(a, 0) for a in loop_letters)] = seq
    meanings = {"P": "stage position"}
    n_pos = sizes.get("P", 1)
    axes = "".join(a for a in sizes if a != "P")
    shape = tuple(sizes[a] for a in axes)
    loops_in_image = [a for a in loop_letters if a != "P"]
    n_outer = len(loops_in_image)
    position_names = _nd2_position_names(f, n_pos)

    def reader(p: int) -> Callable[[Sequence[Any]], np.ndarray]:
        def read_one(index: tuple[int, ...]) -> np.ndarray:
            coords = dict(zip(loops_in_image, index))
            if "P" in loop_letters:
                coords["P"] = p
            key = tuple(coords.get(a, 0) for a in loop_letters)
            seq = seq_of.get(key)
            if seq is None:
                raise ValueError(f"{path.name} has no frame for {coords}; the file is incomplete.")
            frame = check_chunk(seq)
            return np.asarray(f.read_frame(seq)) if frame is None else frame

        def read(selectors: Sequence[Any]) -> np.ndarray:
            if loops_disagree:
                warnings.warn(loops_disagree, UserWarning, stacklevel=2)
            return gather(shape, selectors, n_outer, read_one, dtype, path.name)
        return read

    def calibration(p: int) -> Callable[[], Calibration]:
        def compute() -> Calibration:
            if legacy:
                return Calibration(interval_withheld=(
                    "this is a legacy (version 1) ND2 file, whose calibration the nd2 "
                    "reader does not read reliably, so neither its pixel size nor its "
                    "frame interval was used"
                ))
            return _nd2_calibration(f, sizes, loop_letters, seq_of, p)
        return compute

    refusal_sizes = {k: v for k, v in sizes.items() if k != "P"}
    images = []
    for p in range(n_pos):
        refusal = _refuse_axes(path.name, p, refusal_sizes, meanings)
        images.append(Image(
            index=p, name=position_names[p], axes=axes, shape=shape, dtype=dtype,
            read=reader(p), calibration=calibration(p), refusal=refusal,
        ))
    return getattr(nd2, "__version__", None), images


#: A header may declare at most this many bytes of pixels per byte of file,
#: the bound the TIFF path uses (``io._MAX_TIFF_DECODE_RATIO``).
_MAX_DECLARED_RATIO = 4096

#: nd2 reads an uncompressed frame from its chunk offset plus this many bytes,
#: which holds when the writer padded the chunk name to fill a 4096-byte header.
_ND2_ASSUMED_PIXEL_OFFSET = 24 + 4072
_ND2_CHUNK_MAGIC = 0x0ABECEDA
#: A chunk header is magic (4 bytes), name length (4), payload length (8); the
#: payload of an image chunk is an 8-byte time stamp and then the pixels.
_ND2_CHUNK_HEADER = 16
_ND2_STAMP_BYTES = 8
#: The name length that puts the pixels where nd2 reads them.
_ND2_PADDED_NAME = _ND2_ASSUMED_PIXEL_OFFSET - _ND2_CHUNK_HEADER - _ND2_STAMP_BYTES
#: NIS-Elements pads each row of pixels to the next multiple of this many
#: bytes (a 247-pixel 16-bit row of 494 bytes is stored in 496).
_ND2_ROW_ALIGNMENT = 4
#: Longest chunk name read: writers pad names to at most 4072 bytes.
_ND2_MAX_NAME = 1 << 16


def _nd2_chunk_check(
    f: Any, path: Path, stack: ExitStack, fmt: Format, legacy: bool, frame_bytes: int
) -> Callable[[int], Optional[np.ndarray]]:
    """A check, run before each frame is read, that nd2 reads that frame's pixels.

    nd2 takes frame n from the offset its chunk map gives for the chunk named
    ``ImageDataSeq|n!`` and, uncompressed, reads the pixels a fixed 4096 bytes
    into that chunk. Nothing in nd2 checks that the chunk there is frame n's,
    that it is long enough, or that a chunk with a shorter name keeps its
    pixels at 4096. So before each frame the check reads the chunk's own
    header and refuses the frame unless the chunk at that offset is named for
    that frame, declares a payload of exactly the time stamp and the frame the
    header describes, with rows padded at most to the next 4-byte boundary,
    and ends inside the file. A compressed frame passes the same checks of its
    header and name, and its pixels are decompressed here to check that they
    fill exactly the frame the header describes, because nd2 accepts a longer
    buffer; nd2 then reads it. Legacy frames are read another way and are not
    checked.

    The check returns None when nd2 may read the frame. A writer that pads no
    chunk name (Exception9_e3.nd2 in the OME sample archive) keeps the pixels
    right after the name and time stamp, where nd2 does not read. The check
    reads such a frame itself, and returns it in the order nd2 gives, only
    when every metadata chunk of the file is unpadded too and the frame's
    name is exactly ``ImageDataSeq|n!``. In any other file each frame's name
    must have the padded length nd2 reads after; a frame that fits neither
    layout is refused.

    From nd2 this relies on the chunk map (``ND2File._rdr.chunkmap``, internal:
    chunk name to ``(offset, size)``), on nd2 0.12 reading an uncompressed
    frame 4096 bytes past that offset, and on the public ``attributes``
    (``heightPx``, ``widthPx``, ``widthBytes``, ``componentCount``,
    ``bitsPerComponentInMemory``, ``compressionType``). An nd2 version without
    the chunk map cannot be checked, so its frames are refused.
    """
    import struct
    import zlib

    def refuse(reason: str) -> Callable[[int], Optional[np.ndarray]]:
        def refused(seq: int) -> Optional[np.ndarray]:
            raise ValueError(reason)
        return refused

    if legacy:
        return lambda seq: None
    try:
        attributes = f.attributes
        compressed = getattr(attributes, "compressionType", None) == "lossless"
    except Exception:  # noqa: BLE001
        attributes, compressed = None, False
    try:
        chunkmap = f._rdr.chunkmap
    except Exception:  # noqa: BLE001
        chunkmap = None
    if not isinstance(chunkmap, dict):
        return refuse(
            f"{path.name}: mtrack checks where the nd2 reader takes each frame's "
            "pixels from, and this nd2 version keeps no chunk map to check "
            "against. Install the version it was checked with: "
            f"{fmt.install_command()}"
        )
    def whole(name: str) -> int:
        value = getattr(attributes, name, None)
        return int(value) if isinstance(value, (int, np.integer)) and value > 0 else 0

    height, width = whole("heightPx"), whole("widthPx")
    components = whole("componentCount")
    component_bytes = whole("bitsPerComponentInMemory") // 8
    row = width * components * component_bytes
    stride = whole("widthBytes") or row
    channels = whole("channelCount") or 1
    try:
        dtype = np.dtype(f.dtype)
    except Exception:  # noqa: BLE001
        dtype = None
    if (
        not (height and row) or stride < row or height * row != frame_bytes
        or components % channels or dtype is None or dtype.itemsize != component_bytes
    ):
        return refuse(
            f"{path.name}: its header describes frames of {height} rows of {width} "
            f"pixels with {components} values each, in rows of {stride} bytes, "
            f"which disagrees with the {frame_bytes:,} bytes per frame its sizes "
            "give, so mtrack cannot check where the pixels are. The file is damaged."
        )
    aligned = -(-row // _ND2_ROW_ALIGNMENT) * _ND2_ROW_ALIGNMENT
    if stride != aligned:
        # Rows are padded only to the alignment; any other surplus is what a
        # header that understates the width or the bits per value gives, and
        # would read part of each row.
        return refuse(
            f"{path.name}: its header stores rows of {row} bytes of pixels {stride} "
            f"bytes apart. A row is padded only to the next multiple of "
            f"{_ND2_ROW_ALIGNMENT} bytes, {aligned} here, so the header's width or bit "
            "depth is wrong and each row would be read in part. The file is damaged. "
            "Copy the file again."
        )
    need = height * stride
    # nd2 numbers frames by the text between "ImageDataSeq|" and "!", in the
    # chunk map's sorted order; two names for one frame leave it ambiguous.
    offsets: dict[int, int] = {}
    aliased: set[int] = set()
    for key, entry in sorted(chunkmap.items()):
        if not (isinstance(key, bytes) and key.startswith(b"ImageDataSeq|")):
            continue
        try:
            number = int(key[13:-1])
            offset = int(entry[0])
        except (TypeError, ValueError, IndexError):
            return refuse(
                f"{path.name}: its chunk map lists an image chunk named "
                f"{key[:40]!r}, which names no frame, so the file is damaged."
            )
        if number in offsets:
            aliased.add(number)
        offsets[number] = offset
    handle = stack.enter_context(open(path, "rb"))
    file_bytes = path.stat().st_size

    def unpadded_chunk(key: Any, entry: Any) -> bool:
        try:
            handle.seek(int(entry[0]))
        except (TypeError, ValueError, IndexError, OSError):
            return False
        header = handle.read(_ND2_CHUNK_HEADER + len(key))
        if len(header) < _ND2_CHUNK_HEADER + len(key):
            return False
        magic, name_length, _ = struct.unpack_from("<IIQ", header)
        return (
            magic == _ND2_CHUNK_MAGIC and name_length == len(key)
            and header[_ND2_CHUNK_HEADER:] == key
        )

    # A writer pads every chunk name so the data starts at 4096 bytes, or pads
    # none. The metadata chunks show which, independently of any frame; a
    # file counts as unpadded only when every one of them is.
    metadata = [
        (key, entry) for key, entry in chunkmap.items()
        if isinstance(key, bytes) and not key.startswith(b"ImageDataSeq|")
    ]
    unpadded = bool(metadata) and all(unpadded_chunk(key, entry) for key, entry in metadata)
    checked: set[int] = set()
    #: Frames read here rather than by nd2: frame number to its pixels' offset.
    own: dict[int, int] = {}

    def read_own(seq: int) -> np.ndarray:
        handle.seek(own[seq])
        data = handle.read(need)
        if len(data) < need:
            raise ValueError(f"{path.name} is truncated: frame {seq} ends past the file.")
        per_channel = components // channels
        planes = np.ndarray(
            shape=(height, width, channels, per_channel),
            dtype=dtype.newbyteorder("<"),
            buffer=data,
            strides=(stride, components * component_bytes, per_channel * component_bytes,
                     component_bytes),
        )
        # nd2's own order: channels first, then rows and columns, size-1 axes dropped.
        return planes.astype(dtype, copy=True).transpose(2, 0, 1, 3).squeeze()

    def check_inflated(seq: int, data_at: int, payload: int) -> None:
        # nd2 shapes the decompressed bytes without checking their length, so
        # a longer frame would load as its first rows; they must fill exactly
        # the frame the header describes. nd2 decompresses them again to read.
        handle.seek(data_at + _ND2_STAMP_BYTES)
        stream = handle.read(max(0, payload - _ND2_STAMP_BYTES))
        inflater = zlib.decompressobj()
        try:
            pixels = inflater.decompress(stream, need + 1)
        except zlib.error:
            pixels = None
        if pixels is None or (len(pixels) == need and not inflater.eof):
            raise ValueError(
                f"{path.name}: frame {seq}'s compressed pixels cannot be decompressed, "
                "so the file is damaged. Copy the file again."
            )
        if len(pixels) == need:
            return
        amount = (
            f"more than {need:,} bytes, the frame its header describes" if len(pixels) > need
            else f"{len(pixels):,} bytes, and the frame its header describes takes {need:,}"
        )
        raise ValueError(
            f"{path.name}: frame {seq}'s compressed pixels expand to {amount}, so the "
            "file is damaged. Copy the file again."
        )

    def check(seq: int) -> Optional[np.ndarray]:
        if seq in own:
            return read_own(seq)
        if seq in checked:
            return None
        offset = offsets.get(seq)
        if offset is None:
            raise ValueError(
                f"{path.name} has no image data for frame {seq}; the file is incomplete."
            )
        if seq in aliased:
            raise ValueError(
                f"{path.name}: its chunk map lists two image chunks for frame {seq}, "
                "so the file is damaged and mtrack cannot tell which holds its pixels."
            )
        handle.seek(offset)
        header = handle.read(_ND2_CHUNK_HEADER)
        if len(header) < _ND2_CHUNK_HEADER:
            raise ValueError(f"{path.name} is truncated: frame {seq} ends past the file.")
        magic, name_length, payload = struct.unpack("<IIQ", header)
        expected = f"ImageDataSeq|{seq}!".encode()
        name = handle.read(min(name_length, _ND2_MAX_NAME)) if magic == _ND2_CHUNK_MAGIC else b""
        # The name ends at its "!"; bytes past it are padding, or, when the
        # name length is damaged, the time stamp and pixels.
        label = name[:name.index(b"!") + 1] if b"!" in name else name.rstrip(b"\0")
        if magic != _ND2_CHUNK_MAGIC or label != expected:
            found = label[:40].decode("ascii", "replace") if label else None
            where = f"a chunk named {found!r}" if found else "no chunk"
            raise ValueError(
                f"{path.name}: its chunk map places frame {seq} at byte {offset:,}, "
                f"where it finds {where}, so the file is damaged and the frame would "
                "take another frame's pixels. Copy the file again."
            )
        chunk_end = offset + _ND2_CHUNK_HEADER + name_length + payload
        if compressed:
            if chunk_end > file_bytes:
                raise ValueError(
                    f"{path.name} is truncated: frame {seq} ends past the end of the "
                    "file. Copy the file again."
                )
            check_inflated(seq, offset + _ND2_CHUNK_HEADER + name_length, payload)
            checked.add(seq)
            return None
        # A name length other than the layout's would move every pixel; nd2
        # reads after a padded name, and mtrack after an unpadded one.
        if name_length != (len(expected) if unpadded else _ND2_PADDED_NAME):
            where = (
                f"where this file's unpadded names take {len(expected)}" if unpadded
                else f"where the nd2 reader expects {_ND2_PADDED_NAME:,}"
            )
            raise ValueError(
                f"{path.name}: frame {seq}'s chunk gives its name {name_length:,} bytes, "
                f"{where}, so where its pixels start is not certain. The file is "
                "damaged. Copy the file again."
            )
        if name.rstrip(b"\0") != expected:
            raise ValueError(
                f"{path.name}: frame {seq}'s chunk holds other bytes than padding after "
                f"its name, {expected.decode()!r}, so the file is damaged. Copy the "
                "file again."
            )
        if payload != _ND2_STAMP_BYTES + need:
            # Every frame chunk holds its time stamp and pixels and nothing
            # else; a longer one means the header describes a smaller frame.
            raise ValueError(
                f"{path.name}: frame {seq}'s chunk declares {payload:,} bytes, and its "
                f"time stamp and pixels need {_ND2_STAMP_BYTES + need:,}, so the file "
                "is damaged. Copy the file again."
            )
        pixels_at = _ND2_CHUNK_HEADER + name_length + _ND2_STAMP_BYTES
        if offset + pixels_at + need > file_bytes:
            # nd2 returns a frame of zeros when its pixels run past the end.
            raise ValueError(
                f"{path.name} is truncated: frame {seq} ends past the end of the "
                "file. Copy the file again."
            )
        if unpadded:
            own[seq] = offset + pixels_at
            return read_own(seq)
        checked.add(seq)
        return None

    return check


def _nd2_position_names(f: Any, n_pos: int) -> list[Optional[str]]:
    names: list[Optional[str]] = [None] * n_pos
    try:
        for loop in f.experiment or []:
            if type(loop).__name__ == "XYPosLoop" or getattr(loop, "type", "") == "XYPosLoop":
                points = getattr(getattr(loop, "parameters", None), "points", None) or []
                for i, point in enumerate(points[:n_pos]):
                    label = getattr(point, "name", None)
                    names[i] = str(label) if label else None
    except Exception:  # noqa: BLE001 - names are a convenience, never required
        pass
    return [name if name else (f"position {i + 1}" if n_pos > 1 else None)
            for i, name in enumerate(names)]


def _nd2_calibration(
    f: Any, sizes: dict[str, int], loop_letters: list[str],
    seq_of: dict[tuple[int, ...], int], p: int,
) -> Calibration:
    calib = Calibration(length_unit="µm")
    try:
        volume = f.metadata.channels[0].volume
        calibrated = tuple(volume.axesCalibrated)
        x, y = float(volume.axesCalibration[0]), float(volume.axesCalibration[1])
    except Exception:  # noqa: BLE001 - a file without the record is uncalibrated
        calibrated, x, y = (False, False), 0.0, 0.0
    if calibrated[0] and x > 0:
        calib.pixel_x = x
        calib.pixel_y = y if calibrated[1] and y > 0 else None
        calib.pixel_field = "metadata.channels[0].volume.axesCalibration"
    if len(calibrated) > 2 and calibrated[2]:
        calib.pixel_z = volume.axesCalibration[2]

    n_t = sizes.get("T", 1)
    if n_t < 2:
        return calib
    loops = []
    try:
        loops = list(f.experiment or [])
    except Exception:  # noqa: BLE001
        loops = []
    time_loops = [loop for loop in loops if type(loop).__name__ in ("TimeLoop", "NETimeLoop")
                  or getattr(loop, "type", "") in ("TimeLoop", "NETimeLoop")]
    fields = []
    if len(time_loops) == 1 and (
        type(time_loops[0]).__name__ == "TimeLoop" or getattr(time_loops[0], "type", "") == "TimeLoop"
    ):
        period = getattr(getattr(time_loops[0], "parameters", None), "periodMs", None)
        try:
            period = float(period) if period is not None else None
        except (TypeError, ValueError):
            period = None
        if period is not None and math.isfinite(period) and period > 0:
            calib.nominal_interval_s = period / 1000.0
            fields.append("experiment TimeLoop periodMs")

    n_c = sizes.get("C", 1)
    n_z = sizes.get("Z", 1)
    stamps: dict[tuple[int, int, int], float] = {}
    missing = 0
    # Whether any channel of any frame gave a time, kept apart from whether
    # every frame did: a frame stamped on one channel only still shows that
    # the file carries per-frame stamps.
    seen = False
    for t in range(n_t):
        for z in range(n_z):
            coords = {"T": t, "Z": z, "P": p}
            key = tuple(coords.get(a, 0) for a in loop_letters)
            seq = seq_of.get(key)
            if seq is None:
                missing += 1
                continue
            try:
                channels = list(f.frame_metadata(seq).channels)
            except Exception:  # noqa: BLE001 - legacy files keep no per-frame times
                missing += 1
                continue
            times: list[Optional[float]] = []
            for ch in channels:
                try:
                    times.append(float(ch.time.relativeTimeMs))
                except Exception:  # noqa: BLE001 - this channel records no time
                    times.append(None)
            seen = seen or any(ms is not None for ms in times)
            if len(times) != n_c or any(ms is None for ms in times):
                missing += 1
                continue
            for c, ms in enumerate(times):
                stamps[(c, z, t)] = ms / 1000.0
    if seen and missing:
        # A declared interval stands alone only in a file with no per-frame
        # stamps: stamps with gaps cannot verify it, so neither is used.
        calib.interval_withheld = (
            f"{missing} of the {n_t * n_z} frames of this ND2 position lack a time "
            "stamp, so the file's time stamps are incomplete"
        )
    elif stamps:
        calib.stamps_per = "plane"
        calib.stamps = stamps
        fields.append("frame_metadata channels[].time.relativeTimeMs")
    if fields:
        calib.interval_field = " and ".join(fields)
    return calib


# --------------------------------------------------------------------------
# .czi (czifile)
# --------------------------------------------------------------------------

#: CZI dimension letters that are not tifffile's. czifile's own ``I``
#: (illumination) is not tifffile's "generic image sequence", so every CZI
#: letter is renamed or refused here, before io.py reads it.
_CZI_MEANINGS = {
    "H": "phase", "R": "rotation", "I": "illumination", "V": "view",
    "B": "acquisition block", "A": "sample", "M": "mosaic",
}

#: CZI TimeStamps values at or above this cannot be told apart from OLE
#: Automation dates, which count days since 1899-12-30; a time stamp in seconds
#: from the start of acquisition is far below it for the first frame.
_CZI_OLE_DATE_FLOOR = 1e4


def _open_czi(path: Path, fmt: Format, stack: ExitStack) -> tuple[Optional[str], list[Image]]:
    czifile = _import_reader(fmt, path.name)
    try:
        f = stack.enter_context(czifile.CziFile(path))
        scenes = list(f.scenes.items())
    except Exception as exc:  # noqa: BLE001
        raise _unreadable(fmt, path.name, exc) from None
    try:
        attachment = f.timestamps
    except Exception:  # noqa: BLE001
        attachment = None
    images = []
    for index, (scene_key, image) in enumerate(scenes):
        dims = tuple(str(d).upper() for d in image.dims)
        shape_all = tuple(int(v) for v in image.shape)
        sizes = dict(zip(dims, shape_all))
        refusal = _refuse_axes(path.name, index, sizes, _CZI_MEANINGS)
        if refusal is None:
            tiles = _czi_mosaic_tiles(image)
            if tiles > 1:
                refusal = _refuse_axes(path.name, index, {"M": tiles}, _CZI_MEANINGS)
        kept = [d for d in dims if sizes[d] > 1 or d in "YX"]
        axes = "".join(kept)
        shape = tuple(sizes[d] for d in kept)
        starts = dict(zip(dims, (int(v) for v in image.start)))
        images.append(Image(
            index=index,
            name=str(image.name) if getattr(image, "name", None) else f"scene {scene_key}",
            axes=axes, shape=shape, dtype=np.dtype(image.dtype),
            read=_czi_reader(image, dims, axes, shape, starts),
            calibration=_czi_calibration(f, image, sizes, attachment),
            refusal=refusal,
        ))
    return getattr(czifile, "__version__", None), images


def _czi_mosaic_tiles(image: Any) -> int:
    try:
        indices = {int(entry.mosaic_index) for entry in image.directory_entries}
    except Exception:  # noqa: BLE001
        return 0
    indices.discard(-1)
    return len(indices)


def _czi_reader(
    image: Any, dims: tuple[str, ...], axes: str, shape: tuple[int, ...],
    starts: dict[str, int],
) -> Callable[[Sequence[Any]], np.ndarray]:
    """Read the selected planes of one scene, and only those.

    czifile selects by absolute file coordinates, so each index is offset by
    the scene's start along that axis. Every non-spatial axis is named in
    ``axes`` order, which is the order czifile returns them in; an axis of
    size 1 that ``axes`` leaves out is fixed at its start, which drops it.
    """
    def read(selectors: Sequence[Any]) -> np.ndarray:
        # czifile returns the whole extent a list spans, gaps included, so a
        # strided selection is read as contiguous runs and joined.
        selectors = list(selectors)
        for i, (axis, sel) in enumerate(zip(axes, selectors)):
            if axis in "YXS" or sel is None or isinstance(sel, int):
                continue
            values = [int(v) for v in sel]
            runs: list[list[int]] = []
            for value in values:
                if runs and value == runs[-1][-1] + 1:
                    runs[-1].append(value)
                else:
                    runs.append([value])
            if len(runs) > 1:
                position = sum(1 for other in selectors[:i] if not isinstance(other, int))
                return np.concatenate(
                    [read_run([*selectors[:i], run, *selectors[i + 1:]]) for run in runs],
                    axis=position,
                )
        return read_run(selectors)

    def read_run(selectors: Sequence[Any]) -> np.ndarray:
        chosen = dict(zip(axes, selectors))
        selection: dict[str, Any] = {}
        for axis in dims:
            if axis in "YXS" or axis in axes:
                continue
            selection[axis] = starts.get(axis, 0)
        spatial = []
        for axis in axes:
            sel = chosen[axis]
            if axis in "YXS":
                spatial.append(_inner_index(sel))
                continue
            start = starts.get(axis, 0)
            if sel is None:
                selection[axis] = None
            elif isinstance(sel, int):
                selection[axis] = start + sel
            else:
                selection[axis] = [start + int(v) for v in sel]
        array = np.asarray(image(**selection).asarray(maxworkers=1))
        # czifile drops every axis of size 1 from its output, including one a
        # one-frame selection keeps; put them back where the selection has them.
        expected = tuple(
            size if sel is None else len(sel)
            for size, sel in zip(shape, selectors) if not isinstance(sel, int)
        )
        if array.shape != expected and array.size == math.prod(expected):
            array = array.reshape(expected)
        n_spatial = len(spatial)
        return array[(slice(None),) * (array.ndim - n_spatial) + tuple(spatial)]
    return read


def _czi_plane_times(
    czi: Any, image: Any, starts: dict[str, int]
) -> tuple[Optional[dict[tuple[int, int, int], float]], Optional[str]]:
    """Each plane's acquisition time, from its subblock's ``AcquisitionTime``.

    This is the per-plane time Bio-Formats reports as OME ``DeltaT``, and it
    belongs to this scene, where the file's TimeStamps attachment is shared by
    every scene. Returns ``(None, None)`` when no subblock gives a time, and
    ``(None, reason)`` when two subblocks of one plane disagree or when some
    give a time and others give none, cannot be read, or give one that is not
    a date: a declared interval stands alone only without per-plane stamps.
    """
    found: dict[tuple[int, int, int], Any] = {}
    unstamped = 0
    unreadable = 0
    try:
        entries = list(image.directory_entries)
    except Exception:  # noqa: BLE001 - without readable subblock times, use the attachment
        return None, None
    for entry in entries:
        if getattr(entry, "is_pyramid", False):
            continue
        try:
            where = dict(zip((str(d).upper() for d in entry.dims), entry.start))
            key = tuple(
                int(where.get(axis, starts.get(axis, 0))) - int(starts.get(axis, 0))
                for axis in ("C", "Z", "T")
            )
            stamp = entry.read_segment_data(czi).datetime
            differs = stamp is not None and key in found and bool(found[key] != stamp)
        except Exception:  # noqa: BLE001 - judged below, once it is known whether any subblock gave a time
            unreadable += 1
            continue
        if stamp is None:
            unstamped += 1
            continue
        if differs:
            return None, (
                "two subblocks of one plane in the CZI give different "
                "acquisition times, so its time stamps were not used"
            )
        found[key] = stamp
    if not found:
        return None, None
    if unreadable:
        return None, (
            f"{unreadable} subblocks of this CZI scene could not be read, so its "
            "time stamps are incomplete"
        )
    if unstamped:
        return None, (
            f"{unstamped} subblocks of this CZI scene carry no acquisition time, so "
            "its time stamps are incomplete"
        )
    keys = list(found)
    seconds = _seconds_from_datetimes([found[key] for key in keys])
    if seconds is None:
        return None, (
            "the acquisition times of this CZI scene's subblocks could not be read "
            "as dates, so its time stamps were not used"
        )
    return {key: float(value) for key, value in zip(keys, seconds)}, None


def _czi_calibration(czi: Any, image: Any, sizes: dict[str, int], attachment: Any) -> Callable[[], Calibration]:
    def compute() -> Calibration:
        calib = Calibration(length_unit="m")
        scales = dict(getattr(image, "coord_scales", {}) or {})
        units = dict(getattr(image, "coord_units", {}) or {})
        x, y = scales.get("X"), scales.get("Y")
        if units.get("Z") == "meter":
            calib.pixel_z = scales.get("Z")
        if x and units.get("X") == "meter":
            calib.pixel_x = float(x)
            if y and units.get("Y") == "meter":
                calib.pixel_y = float(y)
            calib.pixel_field = "Metadata/Scaling/Items/Distance (X, Y)"
        n_t = sizes.get("T", 1)
        if n_t < 2:
            return calib
        fields = []
        t_scale = scales.get("T")
        if t_scale and units.get("T") == "second" and float(t_scale) > 0:
            calib.nominal_interval_s = float(t_scale)
            fields.append("T interval metadata")
        starts = dict(zip(tuple(str(d).upper() for d in image.dims), image.start))
        start_t = starts.get("T", 0)
        planes, why_not = _czi_plane_times(czi, image, starts)
        if planes is not None:
            calib.stamps_per = "plane"
            calib.stamps = planes
            fields.append("subblock AcquisitionTime")
            calib.interval_field = " and ".join(fields)
            return calib
        if why_not:
            calib.interval_withheld = why_not
            if fields:
                calib.interval_field = " and ".join(fields)
            return calib
        stamps = None if attachment is None else np.asarray(attachment, dtype=np.float64)
        if stamps is not None and stamps.ndim == 1 and 0 < stamps.size < int(start_t) + n_t:
            calib.interval_withheld = (
                f"the CZI TimeStamps attachment holds {stamps.size} stamps, fewer than "
                f"the {int(start_t) + n_t} this scene's frames need, so the file's "
                "time stamps are incomplete"
            )
        elif stamps is not None and stamps.ndim == 1 and int(start_t) + n_t <= stamps.size:
            own = stamps[int(start_t): int(start_t) + n_t]
            if np.all(np.isfinite(own)) and float(own[0]) >= _CZI_OLE_DATE_FLOOR:
                calib.interval_withheld = (
                    f"the CZI TimeStamps attachment starts at {float(own[0]):g}, which "
                    "could be seconds or an OLE date in days, so its time stamps were "
                    "not used"
                )
            else:
                calib.stamps_per = "timepoint"
                calib.stamps = list(own - own[0])
                fields.append("TimeStamps attachment")
        if fields:
            calib.interval_field = " and ".join(fields)
        return calib
    return compute


# --------------------------------------------------------------------------
# .lif (liffile)
# --------------------------------------------------------------------------

_LIF_MEANINGS = {"M": "mosaic", "N": "unrecognised", "Λ": "wavelength", "L": "wavelength"}
_LIF_DIM_IDS = {1: "X", 2: "Y", 3: "Z", 4: "T"}


def _open_lif(path: Path, fmt: Format, stack: ExitStack) -> tuple[Optional[str], list[Image]]:
    liffile = _import_reader(fmt, path.name)
    try:
        f = stack.enter_context(liffile.LifFile(path))
        found = list(f.images)
    except Exception as exc:  # noqa: BLE001
        raise _unreadable(fmt, path.name, exc) from None
    bare_names: dict[str, int] = {}
    for image in found:
        bare_names[str(image.name)] = bare_names.get(str(image.name), 0) + 1
    images = []
    for index, image in enumerate(found):
        dims = tuple(str(d) for d in image.dims)
        shape_all = tuple(int(v) for v in image.shape)
        sizes = dict(zip(dims, shape_all))
        refusal = None
        if getattr(image, "is_flim", False):
            refusal = (
                f"{path.name}, image {index}: is a FLIM photon histogram, not an "
                "intensity image. Export the intensity image as its own file."
            )
        refusal = refusal or _refuse_axes(path.name, index, sizes, _LIF_MEANINGS)
        frame_axes = [d for d in dims if d in ("Y", "X", "S")]
        outer = [d for d in dims if d not in frame_axes]
        kept = [d for d in dims if sizes[d] > 1 or d in "YX"]
        axes = "".join(kept)
        shape = tuple(sizes[d] for d in kept)
        path_name = str(getattr(image, "path", "") or image.name)
        aliases = (str(image.name),) if bare_names.get(str(image.name)) == 1 and str(image.name) != path_name else ()
        images.append(Image(
            index=index, name=path_name, axes=axes, shape=shape,
            dtype=np.dtype(image.dtype),
            read=_lif_reader(image, kept, outer, sizes, path.name),
            calibration=_lif_calibration(image, dims, sizes),
            refusal=refusal, aliases=aliases,
        ))
    return getattr(liffile, "__version__", None), images


def _lif_reader(
    image: Any, kept: list[str], outer: list[str], sizes: dict[str, int], name: str
) -> Callable[[Sequence[Any]], np.ndarray]:
    kept_outer = [d for d in kept if d in outer]
    dropped = {d: 0 for d in outer if d not in kept}
    shape = tuple(sizes[d] for d in kept)

    def read_one(index: tuple[int, ...]) -> np.ndarray:
        coords = dict(dropped)
        coords.update(dict(zip(kept_outer, index)))
        return np.asarray(image.frame(**coords))

    def read(selectors: Sequence[Any]) -> np.ndarray:
        return gather(shape, selectors, len(kept_outer), read_one, image.dtype, name)
    return read


def _lif_dimensions(image: Any) -> dict[str, tuple[int, float, str]]:
    """DimID -> (NumberOfElements, Length, Unit) from the image's XML."""
    out: dict[str, tuple[int, float, str]] = {}
    element = getattr(image, "xml_element", None)
    if element is None:
        return out
    for dim in element.findall("./Data/Image/ImageDescription/Dimensions/DimensionDescription"):
        try:
            letter = _LIF_DIM_IDS.get(int(dim.attrib["DimID"]))
            if letter is None:
                continue
            out[letter] = (int(dim.attrib["NumberOfElements"]),
                           float(dim.attrib["Length"]), str(dim.attrib.get("Unit", "")))
        except (KeyError, ValueError):
            continue
    return out


def _lif_calibration(image: Any, dims: tuple[str, ...], sizes: dict[str, int]) -> Callable[[], Calibration]:
    def compute() -> Calibration:
        calib = Calibration()
        found = _lif_dimensions(image)
        x, y = found.get("X"), found.get("Y")
        z = found.get("Z")
        if z and z[0] == sizes.get("Z", 1) and z[0] > 1:
            calib.pixel_z, calib.z_unit = abs(z[1]) / (z[0] - 1), z[2]
        if x and x[0] > 1 and x[1] > 0 and x[2]:
            calib.length_unit = x[2]
            calib.pixel_x = x[1] / (x[0] - 1)
            if y and y[0] > 1 and y[1] > 0 and y[2] == x[2]:
                calib.pixel_y = y[1] / (y[0] - 1)
            calib.pixel_field = "DimensionDescription Length / (NumberOfElements - 1), X and Y"
        n_t = sizes.get("T", 1)
        if n_t < 2:
            return calib
        fields = []
        t = found.get("T")
        if t and t[0] == n_t and t[1] > 0 and t[2] in ("s", "S"):
            calib.nominal_interval_s = t[1] / (t[0] - 1)
            fields.append("DimensionDescription T Length / (NumberOfElements - 1)")
        try:
            raw = image.timestamps
        except Exception:  # noqa: BLE001
            raw = None
        has_raw = raw is not None and np.asarray(raw).size > 0
        seconds = _seconds_from_datetimes(raw) if has_raw else None
        outer = [d for d in dims if d not in ("Y", "X", "S")]
        n_planes = math.prod(sizes[d] for d in outer) if outer else 1
        if has_raw and (seconds is None or seconds.size != n_planes):
            # A declared interval stands alone only when the image keeps no
            # stamps: a table that does not match the planes verifies nothing.
            held = "unreadable" if seconds is None else f"{seconds.size} stamps"
            calib.interval_withheld = (
                f"the LIF TimeStampList holds {held} for {n_planes} planes, so the "
                "file's time stamps are incomplete"
            )
        elif seconds is not None and seconds.size == n_planes and "T" in outer:
            grid = seconds.reshape(tuple(sizes[d] for d in outer))
            others = [d for d in outer if d not in ("T", "Z", "C")]
            if all(sizes[d] == 1 for d in others):
                stamps: dict[tuple[int, int, int], float] = {}
                for position in itertools.product(*[range(sizes[d]) for d in outer]):
                    where = dict(zip(outer, position))
                    stamps[(where.get("C", 0), where.get("Z", 0), where["T"])] = float(grid[position])
                calib.stamps_per = "plane"
                calib.stamps = stamps
                fields.append("TimeStampList")
        if fields:
            calib.interval_field = " and ".join(fields)
        return calib
    return compute


# --------------------------------------------------------------------------
# .oib and .oif (oiffile)
# --------------------------------------------------------------------------

_OIF_MEANINGS = {"A": "angle", "L": "wavelength", "P": "point"}


def _fluoview_number(value: Any) -> Optional[float]:
    """A number from a FluoView settings value.

    FluoView writes some decimals with a comma and a trailing ``.0``
    (``'0,207.0'`` for 0.207), which ``float`` cannot read. Only that exact
    spelling is accepted; any other text is not a number.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    match = re.fullmatch(r"(-?\d+),(\d+)\.0", text)
    if match:
        return float(f"{match.group(1)}.{match.group(2)}")
    try:
        return float(text)
    except ValueError:
        return None


#: The companion files an Olympus .oif read uses: its plane TIFFs and their settings.
OIF_COMPANION_SUFFIXES = (".tif", ".pty")


def oif_companion_files(path: Path) -> list[Path]:
    """The plane and settings files of an Olympus .oif, in name order.

    FluoView writes them in a folder named after the file plus ``.files``.
    The folder must be a real folder beside the file, not a link, and each
    ``.tif`` and ``.pty`` in it a regular file, not a link, so a read touches
    nothing outside that folder. Checked before the reader opens anything.
    """
    name = file_label(path.name)
    folder = path.with_name(path.name + ".files")
    try:
        info = folder.lstat()
    except FileNotFoundError:
        raise MovieAnswer(
            f"{name} is not a readable Olympus OIF file: the folder "
            f"{file_label(folder.name)} that holds its planes is missing beside it. "
            "Copy the whole acquisition again, the folder with the file."
        ) from None
    import stat as _stat

    if _stat.S_ISLNK(info.st_mode) or not _stat.S_ISDIR(info.st_mode):
        raise MovieAnswer(
            f"{name}: {file_label(folder.name)} is a link or not a folder. mtrack reads "
            "an Olympus OIF's planes only from the real folder beside it; copy the "
            "folder itself, not a link to it."
        )
    found: list[Path] = []
    for entry in sorted(folder.iterdir(), key=lambda item: item.name):
        if not entry.name.lower().endswith(OIF_COMPANION_SUFFIXES):
            continue
        entry_info = entry.lstat()
        if _stat.S_ISLNK(entry_info.st_mode) or not _stat.S_ISREG(entry_info.st_mode):
            raise MovieAnswer(
                f"{name}: {file_label(folder.name)}/{file_label(entry.name)} is a link "
                "or not a regular file. mtrack reads an Olympus OIF's planes only from "
                "files inside its folder; copy the acquisition without links."
            )
        found.append(entry)
    return found


def _open_oif(path: Path, fmt: Format, stack: ExitStack) -> tuple[Optional[str], list[Image]]:
    oiffile = _import_reader(fmt, path.name)
    if path.suffix.lower() == ".oif":
        oif_companion_files(path)
    try:
        f = stack.enter_context(oiffile.OifFile(path))
        axes_all = str(f.axes).upper()
        shape_all = tuple(int(v) for v in f.shape)
        series = f.series[0] if f.series else None
    except Exception as exc:  # noqa: BLE001
        raise _unreadable(fmt, path.name, exc) from None
    if series is None or tuple(str(a).upper() for a in series.axes) != tuple(axes_all[:-2]):
        raise ValueError(
            f"{path.name} is not a readable {fmt.name} file: its plane files do not "
            f"match the axes {axes_all} its settings declare. Check that the path "
            "names the file you meant."
        )
    sizes = dict(zip(axes_all, shape_all))
    refusal = _refuse_axes(path.name, 0, sizes, _OIF_MEANINGS)
    files = {tuple(int(v) for v in index): name for index, name in zip(series.indices, series._files)}
    seq_axes = axes_all[:-2]
    kept = [a for a in axes_all if sizes[a] > 1 or a in "YX"]
    axes = "".join(kept)
    shape = tuple(sizes[a] for a in kept)
    kept_seq = [a for a in kept if a in seq_axes]
    dtype = _oif_plane_dtype(f, files) or np.dtype(f.dtype)

    def read_one(index: tuple[int, ...]) -> np.ndarray:
        where = dict(zip(kept_seq, index))
        key = tuple(where.get(a, 0) for a in seq_axes)
        name = files.get(key)
        if name is None:
            # oiffile fills a missing plane with zeros; a measurement must not.
            missing = ", ".join(f"{a} {i}" for a, i in zip(seq_axes, key))
            raise ValueError(
                f"{path.name} has no plane file for {missing}. The file set is "
                "incomplete; copy the whole acquisition again."
            )
        return np.asarray(f.asarray(name))

    plane_shape = tuple(sizes[a] for a in axes_all[-2:])

    def check_header(index: tuple[int, ...]) -> None:
        """Refuse a plane TIFF that declares another size before anything is decoded."""
        import tifffile

        where = dict(zip(kept_seq, index))
        key = tuple(where.get(a, 0) for a in seq_axes)
        name = files.get(key)
        if name is None:
            return
        handle = f.open_file(name)
        try:
            with tifffile.TiffFile(handle) as tif:
                page = tif.pages[0]
                declared = (tuple(int(v) for v in page.shape), np.dtype(page.dtype))
        finally:
            handle.close()
        if declared != (plane_shape, dtype):
            raise MovieAnswer(
                f"{path.name}: the plane file {escaped(name, 120)} declares "
                f"{declared[0]} pixels of type {declared[1]} where the settings "
                f"declare {plane_shape} and {dtype}. The file set is damaged or "
                "mixed; copy the whole acquisition again."
            )

    def read(selectors: Sequence[Any]) -> np.ndarray:
        lists = [_index_list(size, sel) for size, sel in zip(shape[: len(kept_seq)], selectors)]
        for index in itertools.product(*lists):
            check_header(tuple(index))
        return gather(shape, selectors, len(kept_seq), read_one, dtype, path.name)

    def calibration() -> Calibration:
        calib = _oif_calibration(f.mainfile, sizes, path.name)
        if sizes.get("T", 1) >= 2:
            stamps = _oif_plane_times(oiffile, f, files, seq_axes)
            if stamps is not None:
                calib.stamps_per, calib.stamps = "plane", stamps
                calib.interval_withheld = None
                calib.interval_field = "each plane's .pty [Axis n Parameters] AbsPositionValue for T"
                # The T axis span ends at the last plane (N - 1 steps) or after
                # it (N steps), and the settings do not say which. The planes'
                # own times choose: the reading nearer their median step is the
                # nominal, and the clock check then holds the planes to it.
                span = _oif_time_span_s(f.mainfile)
                step = _median_step(stamps)
                if span is not None and step is not None:
                    n_t = sizes["T"]
                    after, at_last = span / n_t, span / (n_t - 1)
                    if abs(at_last - step) < abs(after - step):
                        calib.nominal_interval_s = at_last
                        calib.interval_field += " and the T axis span / (MaxSize - 1)"
                    else:
                        calib.nominal_interval_s = after
                        calib.interval_field += " and the T axis span / MaxSize"
        return calib

    image = Image(
        index=0, name=None, axes=axes, shape=shape, dtype=dtype,
        read=read, calibration=calibration, refusal=refusal,
    )
    return getattr(oiffile, "__version__", None), [image]


def _median_step(stamps: dict[tuple[int, int, int], float]) -> Optional[float]:
    """The median step between time points of the first channel and z plane's stamps."""
    if not stamps:
        return None
    channel, plane = min((c, z) for c, z, _ in stamps)
    times = [stamps[key] for key in sorted(k for k in stamps if k[:2] == (channel, plane))]
    if len(times) < 2:
        return None
    return float(np.median(np.diff(np.asarray(times, dtype=np.float64))))


def _oif_plane_dtype(f: Any, files: dict[tuple[int, ...], str]) -> Optional[np.dtype]:
    """The pixel type the plane TIFFs store, read from one header.

    The settings give only a bit depth, which oiffile maps to 8 or 16 bits;
    the plane files say what they hold.
    """
    import tifffile

    if not files:
        return None
    first = files[min(files)]
    try:
        handle = f.open_file(first)
        try:
            with tifffile.TiffFile(handle) as tif:
                return np.dtype(tif.pages[0].dtype)
        finally:
            handle.close()
    except Exception:  # noqa: BLE001 - fall back to the settings' bit depth
        return None


def _oif_axis_number(mainfile: Any, code: str) -> Optional[int]:
    for i in range(16):
        entry = mainfile.get(f"Axis {i} Parameters Common")
        if entry is not None and str(entry.get("AxisCode", "")).upper() == code:
            return i
    return None


def _oif_plane_times(
    oiffile: Any, f: Any, files: dict[tuple[int, ...], str], seq_axes: str
) -> Optional[dict[tuple[int, int, int], float]]:
    """Each plane's time, from the ``.pty`` settings file beside its TIFF.

    FluoView writes the plane's position on every axis there; the T axis
    entry (``[Axis n Parameters] AbsPositionValue``) is its time in the T
    axis's unit. Returns None unless every plane has one.
    """
    number = _oif_axis_number(f.mainfile, "T")
    axis = _oif_axis(f.mainfile, "T")
    if number is None or axis is None:
        return None
    unit = _TIME_UNITS_TO_S.get(str(axis.get("UnitName", "")).strip().lower())
    if unit is None:
        return None
    stamps: dict[tuple[int, int, int], float] = {}
    for index, name in files.items():
        if not name.lower().endswith(".tif"):
            return None
        settings_name = name[:-4] + ".pty"
        try:
            handle = f.open_file(settings_name)
            try:
                settings = oiffile.SettingsFile(handle, name=settings_name)
            finally:
                handle.close()
            value = _fluoview_number(settings[f"Axis {number} Parameters"]["AbsPositionValue"])
        except Exception:  # noqa: BLE001 - a plane without its time leaves time unknown
            return None
        if value is None or not math.isfinite(value):
            return None
        where = dict(zip(seq_axes, index))
        stamps[(where.get("C", 0), where.get("Z", 0), where.get("T", 0))] = value * unit
    return stamps or None


def _oif_axis(mainfile: Any, code: str) -> Optional[dict[str, Any]]:
    for i in range(16):
        entry = mainfile.get(f"Axis {i} Parameters Common")
        if entry is None:
            continue
        if str(entry.get("AxisCode", "")).upper() == code:
            return dict(entry)
    return None


def _oif_calibration(mainfile: Any, sizes: dict[str, int], name: str = "movie") -> Calibration:
    """Pixel size from FluoView's settings, accepted only when two fields agree.

    ``Reference Image Parameter`` states the pixel size directly
    (``WidthConvertValue`` in ``WidthUnit``), and each spatial axis states its
    extent (``EndPosition - StartPosition`` over ``MaxSize - 1`` pixels in
    ``UnitName``). The two are read independently, and a pixel size is used
    only when they agree to 1 %, so a number misread in one of the two fields
    is caught. A Y axis without both fields is taken as equal to X; one
    whose two fields disagree contradicts the file, so neither axis is
    calibrated and a warning gives both values, as for X.
    """
    from .io import _length_to_um

    # Each axis states its own unit, so each value is converted to µm on its
    # own before the two readings are compared or stored.
    calib = Calibration(length_unit="µm")
    reference = dict(mainfile.get("Reference Image Parameter", {}) or {})
    fields = {"X": ("WidthConvertValue", "WidthUnit"), "Y": ("HeightConvertValue", "HeightUnit")}

    def axis_size(code: str) -> tuple[Optional[float], Optional[str]]:
        """The axis's pixel size in µm, and why it disagrees when it does."""
        convert_key, unit_key = fields[code]
        axis = _oif_axis(mainfile, code)
        direct = _fluoview_number(reference.get(convert_key))
        if axis is None or direct is None or direct <= 0:
            return None, None
        direct_um = _length_to_um(direct, str(reference.get(unit_key, "")))
        start = _fluoview_number(axis.get("StartPosition"))
        end = _fluoview_number(axis.get("EndPosition"))
        count = _fluoview_number(axis.get("MaxSize"))
        if start is None or end is None or count is None or count < 2 or direct_um is None:
            return None, None
        spanned_um = _length_to_um(abs(end - start) / (count - 1), str(axis.get("UnitName", "")))
        if spanned_um is None:
            return None, None
        if not math.isclose(spanned_um, direct_um, rel_tol=0.01):
            return None, (
                f"Reference Image Parameter {convert_key} gives {direct_um:g} µm per "
                f"pixel along {code}, and the {code} axis's StartPosition/EndPosition "
                f"give {spanned_um:g} µm"
            )
        return direct_um, None

    x, x_disagrees = axis_size("X")
    y, y_disagrees = axis_size("Y")
    disagreement = x_disagrees or y_disagrees
    if disagreement:
        warnings.warn(
            f"{name}: {disagreement}. The file contradicts itself, so its pixel size was not "
            "used and the result is flagged no_calibration. Pass pixel_size_um "
            "explicitly.",
            UserWarning,
            stacklevel=2,
        )
    elif x is not None:
        calib.pixel_x = x
        calib.pixel_y = y
        calib.pixel_field = (
            "Reference Image Parameter WidthConvertValue/HeightConvertValue, "
            "checked against each axis's StartPosition/EndPosition"
        )
    z = _oif_axis(mainfile, "Z")
    if z and sizes.get("Z", 1) > 1:
        start = _fluoview_number(z.get("StartPosition"))
        end = _fluoview_number(z.get("EndPosition"))
        count = _fluoview_number(z.get("MaxSize"))
        if start is not None and end is not None and count == sizes["Z"]:
            calib.pixel_z, calib.z_unit = abs(end - start) / (count - 1), str(z.get("UnitName", ""))
    n_t = sizes.get("T", 1)
    span = _oif_time_span_s(mainfile)
    if n_t >= 2 and span is not None:
        # The span can end at the last frame's start (N - 1 steps) or after it
        # (N steps), and the settings do not say which; the two readings differ
        # by 1/N, so without the planes' own times neither is taken.
        calib.interval_withheld = (
            f"the FluoView T axis spans {span:g} s over {n_t} frames, which is "
            f"{span / (n_t - 1):.6g} s per frame if the span ends at the last "
            f"frame and {span / n_t:.6g} s if it ends after it; the file does "
            "not say which, so neither was used"
        )
    return calib


def _oif_time_span_s(mainfile: Any) -> Optional[float]:
    """The T axis's EndPosition - StartPosition, in seconds, or None."""
    axis = _oif_axis(mainfile, "T")
    if axis is None:
        return None
    start = _fluoview_number(axis.get("StartPosition"))
    end = _fluoview_number(axis.get("EndPosition"))
    seconds = _TIME_UNITS_TO_S.get(str(axis.get("UnitName", "")).strip().lower())
    if start is None or end is None or seconds is None or not end > start:
        return None
    return (end - start) * seconds


#: FluoView time units, in seconds.
_TIME_UNITS_TO_S = {"ms": 1e-3, "s": 1.0, "sec": 1.0, "us": 1e-6, "min": 60.0}


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

_OPENERS: dict[str, Callable[[Path, Format, ExitStack], tuple[Optional[str], list[Image]]]] = {
    ".lsm": _open_lsm,
    ".nd2": _open_nd2,
    ".czi": _open_czi,
    ".lif": _open_lif,
    ".oib": _open_oif,
    ".oif": _open_oif,
}


def open_file(path: Path, suffix: str) -> Opened:
    """Open a microscope file and describe its images; read no pixels."""
    fmt = FORMATS[suffix]
    stack = ExitStack()
    try:
        version, images = _OPENERS[suffix](path, fmt, stack)
    except BaseException:
        stack.close()
        raise
    return Opened(format=fmt, package_version=version, images=images, stack=stack)

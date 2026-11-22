"""Movie loading, calibration discovery, and serialisation of results.

This module is the only place in ``mtrack`` that touches the filesystem or
vendor file formats. Everything downstream sees a :class:`~mtrack.types.Movie`
of float32 ``(T, Y, X)`` pixels plus a :class:`~mtrack.types.Calibration`, and
everything upstream of publication sees the ``mtrack.result.v1`` JSON document
defined in ``docs/CONTRACT.md``.

Calibration policy
------------------
``pixel_size_um`` and ``frame_interval_s`` are the two numbers that turn pixel
measurements into publishable ones, so where they came from is recorded rather
than assumed. Precedence is **user > file metadata > default**, and
``Calibration.source`` is set to:

``"user"``
    every value the caller supplied explicitly (and nothing fell back to a
    default),
``"metadata"``
    every value was read out of the file,
``"assumed"``
    *at least one* value fell back to the built-in default.

The conservative "one guess poisons the pair" rule is deliberate: the QC layer
raises ``no_calibration`` on ``"assumed"``, and a half-calibrated movie yields
speeds that are wrong by an unknown factor, which is worse than being told the
calibration is missing.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import functools
import hashlib
import json
import math
import mmap
import operator
import os
import re
import stat
import subprocess
import tempfile
import threading
import warnings
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Optional, Sequence

import numpy as np
import pandas as pd

from . import __version__
from ._microscope import ANSWER_EXIT_STATUS, MovieAnswer
from ._provenance import execution_receipt
from .types import (
    COMET_MEASUREMENT_COLUMNS,
    DETECTION_COLUMNS,
    MAX_AXES_OVERRIDE_LENGTH,
    MAX_SAFE_INTEGER,
    POINT_COLUMNS,
    SCHEMA_RESULT,
    SEGMENT_COLUMNS,
    SEGMENT_DIAGNOSTIC_COLUMNS,
    TRACK_STAT_COLUMNS,
    Calibration,
    Flag,
    Movie,
    Result,
    SourceMeta,
    _positive_bytes_from_env,
    _safe_value_repr,
    _validate_utc_timestamp,
    empty_frame,
)

__all__ = [
    "MTRACK_VERSION",
    "load_movie",
    "write_result",
    "read_result",
    "result_identity",
    "write_csv",
    "to_napari",
    "to_ctc",
    "to_trackmate_csv",
    "sha256_file",
    "MovieAnswer",
    "ANSWER_EXIT_STATUS",
]

#: Version stamped into every result document. The package runtime declaration
#: is the single Python source so serialisation cannot drift from ``mtrack``.
MTRACK_VERSION = __version__

#: On-disk JSON is an untrusted process boundary just like movie metadata, so
#: every Python reader bounds bytes, values and nesting before schema
#: validation walks the document. The defaults admit a large honest result:
#: 2,000 frames with 150 comets each is 300,000 detections and about 270,000
#: linked points, which ``write_result`` wrote as 105 MB and 5.1 million JSON
#: values (10 per detection, about 8 per point); ``read_result`` peaked at
#: 1.0 GB reading it. Parsing costs up to about 180 bytes of memory per value
#: (measured 2026-11-14: 181 for nested one-key objects, 95 to 141 for flat
#: arrays and objects), so the value cap also bounds the memory a compact
#: hostile document can claim: 25,000,000 values is about 4.5 GB.
#: ``MTRACK_MAX_INPUT_BYTES`` (the name the connector reads for the same
#: limit) and ``MTRACK_MAX_JSON_VALUES`` override them; see
#: :func:`_json_byte_limit` and :func:`_json_value_limit`.
_MAX_JSON_BYTES = 256 << 20
_MAX_JSON_NODES = 25_000_000
_MAX_JSON_DEPTH = 64
JSON_BYTES_ENV = "MTRACK_MAX_INPUT_BYTES"
JSON_VALUES_ENV = "MTRACK_MAX_JSON_VALUES"
#: The connector refuses to start when ``MTRACK_MAX_INPUT_BYTES`` is above
#: this (``connector/src/limits.ts``), so a larger JSON document can be read
#: only by mtrack run outside the connector. Advice that names a larger value
#: says so.
_CONNECTOR_MAX_INPUT_BYTES = 512 << 20


#: Rounding used by :func:`write_result`. Pixel coordinates get 4 decimals
#: (~0.1 nm at a 100 nm pixel — far below any real localisation precision) and
#: derived physical quantities get 6, which is enough for µm/min to be exact to
#: well under a part per million. Rounding at all is what makes the document
#: diffable and byte-reproducible across machines with different FPU orders.
ROUND_PX = 4
ROUND_DERIVED = 6

#: Formats tifffile reads directly. ``.stk`` is MetaMorph, which is a TIFF
#: underneath — and is how a good deal of published EB3 data is distributed, so
#: rejecting it by extension would lock out real files for no reason. It stores
#: every plane in a **single IFD**, so a loader that walks the IFD chain sees one
#: frame and silently discards the movie; tifffile's resolved ``series[0]``
#: reports the true ``(T, Y, X)``, which is what :func:`_load_tiff` uses.
_TIFF_SUFFIXES = {".tif", ".tiff", ".ome.tif", ".ome.tiff", ".stk"}
_VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv", ".m4v", ".wmv"}
#: Microscope files read through :mod:`mtrack._microscope`, which lists each
#: file's images and reads only the planes a load selects; everything after
#: that is the TIFF path. Every reader except tifffile's (``.lsm``) is an
#: optional package of the ``microscope`` extra, imported only when
#: such a file is opened.
_MICROSCOPE_SUFFIXES = {".lsm", ".nd2", ".czi", ".lif", ".oib", ".oif"}

#: Decodes up to this size are exempt from the ratio check. Read the selected frames,
#: channel and Z plane wherever the layout allows. A compressed single-block stack decodes
#: whole under the byte budget.
_MAX_UNSAFE_TIFF_MATERIALIZE_BYTES = 512 << 20

#: A TIFF header states the decoded size of every page, and nothing ties that
#: claim to the bytes in the file: 763 bytes can declare a 65536 x 65536 frame.
#: Above 512 MiB, the pixels to decode may be at most this many times the
#: file's size in bytes. The TIFF codecs microscopes write top out near
#: 1000:1 on constant data (deflate at 1032:1, LZW about 1300:1) and camera
#: noise compresses a few times at most, so a real movie never comes close.
_MAX_TIFF_DECODE_RATIO = 4096

#: Environment variable holding the decode budget in bytes. Unset, the budget
#: is this machine's physical memory (:func:`_decode_budget`).
DECODE_BUDGET_ENV = "MTRACK_MAX_DECODE_BYTES"

#: Everything :func:`load_movie` dispatches to a reader, assembled rather than
#: restated so there is exactly one answer to "what does mtrack read". Several
#: surfaces advertise this list — the CLI's ``--help``, the connector's tool
#: schemas, the skill, the docs — and they had drifted apart, so the test module
#: ``test_formats`` holds every one of them to this set. ``.npy`` is written
#: inline because there is only one spelling of it.
_READABLE_SUFFIXES = _TIFF_SUFFIXES | {".npy"} | _VIDEO_SUFFIXES | _MICROSCOPE_SUFFIXES

#: Length units that show up in ImageJ ``unit`` fields and OME ``*Unit``
#: attributes, expressed as micrometres per unit. ImageJ writes the micron sign
#: three different ways depending on the version and platform encoding, hence
#: the several spellings of the same thing.
_LENGTH_UNITS_UM = {
    "um": 1.0,
    "µm": 1.0,           # U+00B5 MICRO SIGN
    "μm": 1.0,           # U+03BC GREEK SMALL LETTER MU
    "micron": 1.0,
    "microns": 1.0,
    "micrometer": 1.0,
    "micrometers": 1.0,
    "micrometre": 1.0,
    "micrometres": 1.0,
    "nm": 1e-3,
    "nanometer": 1e-3,
    "nanometers": 1e-3,
    "nanometre": 1e-3,
    "mm": 1e3,
    "millimeter": 1e3,
    "millimeters": 1e3,
    "millimetre": 1e3,
    "cm": 1e4,
    "centimeter": 1e4,
    "centimetre": 1e4,
    "m": 1e6,
    "meter": 1e6,
    "metre": 1e6,
}

#: ImageJ writes ``unit="inch"`` when **no** spatial calibration was ever set —
#: it is the TIFF default, not a measurement. Reading it as a real unit turns a
#: missing calibration into a confident wrong one: a 300 dpi default becomes
#: 84.67 µm per pixel, which is roughly a whole cell in one pixel and ~2000x the
#: true value of a real EB3 stack. Inch is therefore treated as *uncalibrated*
#: rather than converted. A genuine light-microscopy pixel size is never
#: expressed in inches, so nothing real is lost.
_UNCALIBRATED_UNITS = {
    "", "pixel", "pixels", "px", "none", "unit", "a.u.", "arb",
    "inch", "inches", "in",
}

#: Plausible range for a light-microscopy pixel size, in µm. The lower bound is
#: well below any real objective (a 100x/1.49 objective on a 6.5 µm camera pixel
#: gives 65 nm; 10 nm is beyond even heavy over-sampling), and the upper bound is
#: a low-magnification widefield pixel. A parsed value outside this range is a
#: misread unit or a corrupt tag, not a measurement, and is discarded rather than
#: carried into every µm and µm/min in the result.
MIN_PIXEL_SIZE_UM = 0.01
MAX_PIXEL_SIZE_UM = 10.0

#: Plausible range for a Z step, in µm, used to decide whether an ImageJ
#: ``spacing`` value is a real optical section or a leftover default. The axial
#: PSF of even a high-NA objective is several hundred nanometres, so a 3 nm step
#: is not a section; and a 50 µm step is not a stack anyone acquired of a cell.
MIN_Z_SPACING_UM = 0.02
MAX_Z_SPACING_UM = 50.0

#: Time units seen in OME ``TimeIncrementUnit`` and ImageJ ``tunit``, in seconds
#: per unit. ImageJ's time unit is free text typed into Image > Properties, so
#: its common abbreviations (``msec``, ``usec``, ``µsec``) are listed alongside
#: the OME spellings. A unit missing from this table is never guessed: the
#: interval is withheld and the caller is told to pass ``frame_interval_s``.
_TIME_UNITS_S = {
    "s": 1.0,
    "sec": 1.0,
    "secs": 1.0,
    "second": 1.0,
    "seconds": 1.0,
    "ms": 1e-3,
    "msec": 1e-3,
    "millisecond": 1e-3,
    "milliseconds": 1e-3,
    "µs": 1e-6,           # U+00B5 MICRO SIGN
    "μs": 1e-6,           # U+03BC GREEK SMALL LETTER MU
    "us": 1e-6,
    "µsec": 1e-6,
    "μsec": 1e-6,
    "usec": 1e-6,
    "microsecond": 1e-6,
    "microseconds": 1e-6,
    "min": 60.0,
    "mins": 60.0,
    "minute": 60.0,
    "minutes": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "hrs": 3600.0,
    "hour": 3600.0,
    "hours": 3600.0,
}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


#: Matches a literal, un-decoded ``\uXXXX`` escape sequence in a unit string.
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _norm_unit(unit: Any) -> str:
    """Normalise a unit string for table lookup.

    Lower-cases and strips, and — the part that matters — **decodes literal
    ``\\uXXXX`` escape sequences**. ImageJ 1.54p writes the micron sign into the
    TIFF as the six ASCII characters ``\\u00B5`` followed by ``m``, rather than
    as the character itself. Without decoding, the unit fails every lookup and a
    perfectly good calibration is discarded: a real deposit
    (Zenodo 15069626) carries ``XResolution = 12.5`` px per unit with exactly
    this escaped unit, which is 0.08 µm/px and matches its own published
    methods — and we were falling back to the 0.1 µm placeholder instead.
    """
    if unit is None:
        return ""
    text = str(unit).strip()
    if "\\u" in text:
        text = _UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)
    return text.lower()




def _length_to_um(value: float, unit: Any) -> Optional[float]:
    """Convert ``value`` expressed in ``unit`` to micrometres.

    Returns ``None`` when the unit is missing, non-physical (ImageJ writes
    ``"pixel"`` or an empty string for uncalibrated stacks), or unrecognised —
    guessing here would silently scale every reported speed.

    ``inch`` is treated as uncalibrated rather than converted. ImageJ writes
    ``unit=inch`` as its *default when no spatial calibration was ever set*, so
    on a fluorescence stack it means "nobody calibrated this", not "calibrated
    in inches". Converting it turns a missing measurement into a confident
    wrong one: a real deposited EB3 stack carries ``unit=inch`` with a spacing
    that converts to 84.67 µm per pixel — roughly a whole cell in one pixel,
    and about 2000x the true 43 nm. A genuine inch-calibrated fluorescence
    movie does not exist; a flatbed scan is not our input.
    """
    key = _norm_unit(unit)
    if key in _UNCALIBRATED_UNITS:
        return None
    factor = _LENGTH_UNITS_UM.get(key)
    if factor is None:
        return None
    return float(value) * factor


def _plausible_pixel_size_um(value: Optional[float]) -> Optional[float]:
    """Gate a parsed pixel size on physical plausibility.

    The backstop behind :func:`_length_to_um`'s unit handling, for the cases a
    unit table cannot catch: a resolution tag holding a byte offset rather than
    a value, a rational parsed upside-down, a stack calibrated in the wrong
    field. Returns ``None`` for anything outside the believable range, so the
    caller falls back to the documented default and reports
    ``calibration_source="assumed"`` rather than quoting a fabricated number.

    Same rule the QC layer follows: a value that has not been bounds-checked
    may not be quoted.
    """
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value) or value <= 0.0:
        return None
    if not (MIN_PIXEL_SIZE_UM <= value <= MAX_PIXEL_SIZE_UM):
        return None
    return value


#: Two spatial axes whose pixel sizes differ by more than this fraction are
#: genuinely anisotropic. Below it the difference is a rounding artefact of the
#: rational TIFF resolution tags, not a difference in sampling.
PIXEL_ASPECT_TOLERANCE = 1e-3


def _single_pixel_size_um(
    x_um: Optional[float],
    y_um: Optional[float],
    origin: str,
    found: dict[str, Any],
    y_declared_um: Optional[float] = None,
) -> Optional[float]:
    """Reduce a source's two spatial scales to the one number mtrack holds.

    :class:`~mtrack.types.Calibration` carries a single ``pixel_size_um`` and
    every consumer multiplies both a Y and an X displacement by it. Adopting X
    for a file with different sampling along Y -- which is what reading only
    ``XResolution`` did -- scales every distance with a Y component by the
    pixel aspect ratio while still reporting ``calibration_source="metadata"``.

    So a declared anisotropy is resolved by resampling, not by choosing an
    axis: this returns the finer of the two sizes and records
    ``found["pixel_resample"]``, and :func:`load_movie` interpolates the
    coarser axis onto that spacing (linear, no extrapolation) before anything
    measures a distance. A Y size that is declared (``y_declared_um``) but
    implausible is a contradiction, not an absence: the metadata pixel size is
    withheld rather than X being used for both. Each axis's source is kept in
    ``found["pixel_size_axes"]``; ``"assumed_equal_to_x"`` marks a file that
    gives X only.
    """
    if x_um is None:
        return None
    if y_um is None and y_declared_um is not None:
        found["pixel_size_axes"] = {
            "x_um": x_um, "x_source": "metadata",
            "y_um": float(y_declared_um), "y_source": "implausible",
        }
        warnings.warn(
            f"This file declares {x_um:g} µm along X but {y_declared_um:g} µm along "
            f"Y ({origin}), outside the plausible range {MIN_PIXEL_SIZE_UM:g}-"
            f"{MAX_PIXEL_SIZE_UM:g} µm. The file contradicts itself, so X was not "
            "assumed for both axes: the metadata pixel size was withheld and the "
            "result is flagged no_calibration. Pass pixel_size_um explicitly.",
            UserWarning,
            stacklevel=4,
        )
        return None
    found["pixel_size_axes"] = {
        "x_um": x_um, "x_source": "metadata",
        "y_um": y_um if y_um is not None else x_um,
        "y_source": "metadata" if y_um is not None else "assumed_equal_to_x",
    }
    if y_um is not None and abs(x_um - y_um) > PIXEL_ASPECT_TOLERANCE * max(x_um, y_um):
        found["pixel_size_anisotropic"] = {"x_um": x_um, "y_um": y_um}
        fine = min(x_um, y_um)
        axis = "Y" if y_um > x_um else "X"
        factor = max(x_um, y_um) / fine
        found["pixel_resample"] = {
            "axis": axis,
            "factor": factor,
            "from_x_um": x_um,
            "from_y_um": y_um,
            "to_um": fine,
            "method": f"linear interpolation along {axis}",
        }
        warnings.warn(
            f"This file declares non-square pixels ({origin}: {x_um:g} µm along X, "
            f"{y_um:g} µm along Y). mtrack resampled {axis} by {factor:.4g}x with "
            f"linear interpolation to square {fine:g} µm pixels, so distances are "
            "right in every direction. params.load.pixel_resample records it.",
            UserWarning,
            stacklevel=4,
        )
        return fine
    return x_um


def _resample_to_square_pixels(
    frames: np.ndarray, record: dict[str, Any], name: str
) -> np.ndarray:
    """Interpolate a ``(T, Y, X)`` movie's coarser axis onto the finer spacing.

    New sample ``j`` sits at source position ``j * fine / coarse`` (sample 0
    stays on source pixel 0) and takes the linear interpolation of its two
    neighbours; the grid stops at the last source pixel, so nothing is
    extrapolated. Linear rather than cubic: it cannot overshoot, so it adds no
    intensity a detector could read as signal. Records the shapes in
    ``record``.
    """
    axis = 1 if record["axis"] == "Y" else 2
    coarse = record["from_y_um"] if axis == 1 else record["from_x_um"]
    ratio = float(record["to_um"]) / float(coarse)
    n = int(frames.shape[axis])
    n_new = int(math.floor((n - 1) / ratio + 1e-9)) + 1
    _refuse_over_decode_budget(
        name, int(frames.nbytes), int(frames.size // max(n, 1) * n_new) * 4,
        working_copy="the square-pixel copy mtrack analyses",
    )
    position = np.arange(n_new, dtype=np.float64) * ratio
    lower = np.minimum(np.floor(position).astype(np.intp), n - 1)
    upper = np.minimum(lower + 1, n - 1)
    weight = (position - lower).astype(np.float32)
    shape = [1, 1, 1]
    shape[axis] = n_new
    weight = weight.reshape(shape)
    out = (
        np.take(frames, lower, axis=axis) * (np.float32(1.0) - weight)
        + np.take(frames, upper, axis=axis) * weight
    )
    record["source_shape_yx"] = [int(frames.shape[1]), int(frames.shape[2])]
    record["shape_yx"] = [int(out.shape[1]), int(out.shape[2])]
    return np.ascontiguousarray(out, dtype=np.float32)


def _time_to_s(value: float, unit: Any) -> Optional[float]:
    key = _norm_unit(unit)
    if key == "":
        return float(value)  # OME defaults TimeIncrementUnit to seconds
    factor = _TIME_UNITS_S.get(key)
    if factor is None:
        return None
    return float(value) * factor


#: How the source SHA-256 of an Olympus .oif covers its plane files.
OIF_SOURCE_RULE = (
    "SHA-256 of one line per file, '<name> <SHA-256 of the file>' and a newline: "
    "the .oif file, then each .tif and .pty file of its .files folder in name order"
)


def movie_sha256(path: str | os.PathLike[str]) -> str:
    """The source SHA-256 of a movie: every file its read uses.

    For most formats that is the file itself. An Olympus .oif keeps its pixels
    in the plane files of the folder beside it, so its digest covers the .oif
    file and those files (:data:`OIF_SOURCE_RULE`): a changed plane changes it.
    """
    p = Path(path)
    if p.suffix.lower() != ".oif":
        return sha256_file(p)
    from ._microscope import oif_companion_files

    companions = oif_companion_files(p)
    lines = [f"{p.name} {sha256_file(p)}\n"]
    lines += [f"{p.name}.files/{item.name} {sha256_file(item)}\n" for item in companions]
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def movie_source_files(path: str | os.PathLike[str]) -> Optional[dict[str, Any]]:
    """What :func:`movie_sha256` hashed, for ``params.load.source_files``; None for one file."""
    p = Path(path)
    if p.suffix.lower() != ".oif":
        return None
    from ._microscope import oif_companion_files

    return {
        "rule": OIF_SOURCE_RULE,
        "folder": p.name + ".files",
        "n_files": 1 + len(oif_companion_files(p)),
    }


def sha256_file(path: str | os.PathLike[str], chunk_bytes: int = 1 << 20) -> str:
    """SHA-256 of a file, read in 1 MiB chunks.

    Streamed rather than slurped because movies are routinely multi-gigabyte and
    the digest is computed for provenance, not for speed.
    """
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk_bytes)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _rat_to_float(value: Any) -> Optional[float]:
    """TIFF RATIONAL tags come back as ``(numerator, denominator)``."""
    if value is None:
        return None
    if isinstance(value, tuple) and len(value) == 2:
        num, den = value
        if den == 0:
            return None
        return float(num) / float(den)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round(value: Any, ndigits: Optional[int]) -> Any:
    """Round for serialisation, mapping non-finite floats to ``None``.

    ``ndigits=None`` keeps the value as it is: a supplied detector's score,
    where rounding could join two scores that a threshold separates.

    JSON has no NaN or Infinity. ``json.dump`` will happily emit the literal
    tokens ``NaN``/``Infinity``, which are not valid JSON and which every strict
    parser (including ``JSON.parse`` in the viewer) rejects. Missing values
    become ``null`` instead.
    """
    if value is None:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    try:
        f = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(f):
        return None
    return f if ndigits is None else round(f, ndigits)


def _measurement_digits(column: str) -> Optional[int]:
    """Decimals a comet measurement keeps: positions ROUND_PX, a score all."""
    return None if column == "score" else ROUND_PX


def _jsonify(obj: Any) -> Any:
    """Recursively convert numpy scalars/arrays and NaN into JSON-safe values."""
    if obj is pd.NA or obj is pd.NaT:
        return None
    if isinstance(obj, dict):
        return {str(k): _jsonify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonify(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [_jsonify(v) for v in obj.tolist()]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer, int)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return None if not math.isfinite(f) else round(f, ROUND_DERIVED)
    if isinstance(obj, (np.str_, str)):
        return str(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Flag):
        return obj.to_dict()
    if obj is None:
        return None
    return obj


def _apply_output_mode(path: Path, vacant_temp: Path) -> None:
    """Apply normal creation permissions without changing the process umask.

    An empty file at the vacated random temporary name measures the user's
    umask. O_EXCL refuses a leaf another process created in the meantime.
    """
    fd = os.open(vacant_temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        os.chmod(path, os.fstat(fd).st_mode & 0o777)
    finally:
        os.close(fd)
        vacant_temp.unlink(missing_ok=True)


def _atomic_write_bytes(path: str | os.PathLike[str], data: bytes) -> Path:
    """Atomically replace ``path`` with private bytes from the same directory.

    Writing the temporary file beside the destination keeps ``os.replace`` on
    one filesystem. The temporary file stays private while it is written;
    the published file gets normal open() permissions under the user's umask.
    A destination symlink is replaced as a leaf rather than followed.
    """
    out = Path(path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_temp = tempfile.mkstemp(
        dir=out.parent,
        prefix=f".{out.name}.",
        suffix=".tmp",
    )
    temp = Path(raw_temp)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, out)
        _apply_output_mode(out, temp)
    finally:
        temp.unlink(missing_ok=True)
    return out


_OUTPUT_LOCK_STATE = threading.local()


@contextmanager
def _cross_process_output_locks(
    paths: Sequence[str | os.PathLike[str]],
) -> Iterator[None]:
    """Serialize overlapping output sets across processes on POSIX systems."""
    try:
        import fcntl  # noqa: PLC0415
    except ImportError:  # pragma: no cover - Windows has no fcntl
        # Individual leaf publication remains atomic on platforms without
        # flock.  The supported Claude Science/macOS and Linux paths take the
        # cross-process branch below.
        yield
        return

    identities = sorted(
        {
            os.path.normcase(os.path.realpath(Path(path).expanduser()))
            for path in paths
        }
    )
    if not identities:
        yield
        return

    pid = os.getpid()
    state_pid = getattr(_OUTPUT_LOCK_STATE, "pid", None)
    held: dict[str, list[int]] = getattr(_OUTPUT_LOCK_STATE, "held", {})
    if state_pid != pid:
        # A fork inherits descriptors and thread-local memory. Close the
        # child's copies before establishing independent ownership; otherwise
        # it can mistake the parent's locks for a reentrant acquisition.
        for descriptor, _depth in held.values():
            try:
                os.close(descriptor)
            except OSError:
                pass
        held = {}
        _OUTPUT_LOCK_STATE.pid = pid
        _OUTPUT_LOCK_STATE.held = held

    lock_root = Path(tempfile.gettempdir()) / f"mtrack-output-locks-{os.getuid()}"
    try:
        lock_root.mkdir(mode=0o700)
    except FileExistsError:
        pass
    root_info = os.lstat(lock_root)
    if (
        not stat.S_ISDIR(root_info.st_mode)
        or root_info.st_uid != os.getuid()
        or root_info.st_mode & 0o077
    ):
        raise OSError(
            f"refusing unsafe cross-process output lock directory: {lock_root}"
        )

    acquired: list[str] = []
    try:
        for identity in identities:
            current = held.get(identity)
            if current is not None:
                current[1] += 1
                acquired.append(identity)
                continue
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            lock_path = lock_root / f"{digest}.lock"
            flags = os.O_RDWR | os.O_CREAT
            if hasattr(os, "O_CLOEXEC"):
                flags |= os.O_CLOEXEC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(lock_path, flags, 0o600)
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
            ):
                os.close(descriptor)
                raise OSError(
                    f"refusing unsafe cross-process output lock: {lock_path}"
                )
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            except BaseException:
                os.close(descriptor)
                raise
            held[identity] = [descriptor, 1]
            acquired.append(identity)
        yield
    finally:
        for identity in reversed(acquired):
            descriptor, depth = held[identity]
            if depth > 1:
                held[identity][1] = depth - 1
                continue
            del held[identity]
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)


@contextmanager
def _output_transaction_unlocked(
    paths: Sequence[str | os.PathLike[str]],
) -> Iterator[None]:
    """Restore a set of output leaves when one operation in the set raises.

    Each existing leaf is renamed to a private sibling before publication.  A
    symlink or hardlink is therefore preserved as a *leaf* for rollback rather
    than followed into unrelated data.  On success the private backups are
    removed; on a Python exception every newly published leaf is removed and
    the originals are renamed back.  This provides raised-error transaction
    semantics for multi-file exports.  Like an individual ``os.replace``, it
    cannot promise recovery from power loss between filesystem operations.

    Callers must finish computation/serialization before entering where
    practical, so valid outputs remain continuously available during that
    work.  Only regular-file and symlink leaves are accepted; moving a directory
    or special file aside would turn an output error into destructive cleanup.
    """
    outputs = [Path(path).expanduser() for path in paths]
    identities = [
        os.path.normcase(os.path.abspath(os.fspath(path))) for path in outputs
    ]
    if len(identities) != len(set(identities)):
        raise ValueError("output transaction contains the same path more than once")

    prepared: list[Path] = []
    backups: dict[Path, Path] = {}
    succeeded = False
    try:
        for output in outputs:
            output.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(output):
                info = os.lstat(output)
                if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                    raise OSError(
                        f"refusing non-file output leaf in transaction: {output}"
                    )
                fd, raw_backup = tempfile.mkstemp(
                    dir=output.parent,
                    prefix=f".{output.name}.",
                    suffix=".rollback",
                )
                os.close(fd)
                backup = Path(raw_backup)
                backup.unlink()
                os.replace(output, backup)
                backups[output] = backup
            prepared.append(output)

        yield
        succeeded = True
    except BaseException as exc:
        rollback_errors: list[str] = []
        for output in reversed(prepared):
            backup = backups.get(output)
            try:
                if os.path.lexists(output):
                    info = os.lstat(output)
                    if not (
                        stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    ):
                        raise OSError(
                            f"refusing to remove non-file rollback leaf {output}"
                        )
                    output.unlink()
                if backup is not None and os.path.lexists(backup):
                    os.replace(backup, output)
            except OSError as rollback_exc:
                rollback_errors.append(f"{output}: {rollback_exc}")
        if rollback_errors and hasattr(exc, "add_note"):
            exc.add_note(
                "output rollback was incomplete; private backups were retained: "
                + "; ".join(rollback_errors)
            )
        raise
    finally:
        if succeeded:
            for backup in backups.values():
                backup.unlink(missing_ok=True)


@contextmanager
def _output_transaction(
    paths: Sequence[str | os.PathLike[str]],
    *,
    require_absent: bool = False,
) -> Iterator[None]:
    """Publish a leaf set with rollback and cross-process isolation.

    Overlapping transactions acquire stable per-leaf OS locks in canonical
    order before any existing output is moved aside.  This prevents two CLI or
    API processes from committing a tracks/points/segments mixture.  The locks
    are advisory and process-scoped: a killed process releases them, while the
    private backup transaction restores outputs for ordinary raised errors.
    ``require_absent`` repeats a caller's no-overwrite preflight while those
    locks are held, closing the race where two processes both observed absent
    leaves before either one published.
    """
    outputs = tuple(paths)
    with _cross_process_output_locks(outputs):
        if require_absent:
            existing = [path for path in outputs if os.path.lexists(path)]
            if existing:
                raise FileExistsError(
                    "output exists: "
                    + ", ".join(os.fspath(path) for path in existing)
                )
        with _output_transaction_unlocked(outputs):
            yield


# --------------------------------------------------------------------------
# metadata extraction
# --------------------------------------------------------------------------


def _imagej_frame_interval(meta: dict[str, Any], found: dict[str, Any]) -> None:
    """Read the acquisition interval from an ImageJ header into ``found``.

    ``finterval`` is expressed in ``tunit``, which ImageJ omits from the header
    when it is its default, seconds. Reading ``finterval`` as seconds regardless
    of ``tunit`` turned ``finterval=2000, tunit=ms`` into a 2000 s interval and
    ``finterval=0.0333, tunit=min`` into 0.0333 s, every rate wrong by 1000x or
    60x while the provenance said "metadata". An unrecognised ``tunit`` is not
    guessed: the interval is withheld with the reason recorded.

    ``fps`` is not an acquisition rate. ImageJ stores the stack's animation
    playback speed there: ``ij/plugin/Animator.java`` writes the "Speed
    (0.1-1000 fps)" field of Image > Stacks > Animation Options into
    ``Calibration.fps``, and ``FileSaver.getDescriptionString`` saves it next
    to ``loop=``. Image > Properties also sets ``fps = 1/interval`` for a
    seconds interval between 1/30 s and 2 s, but then ``finterval`` is written
    as well, so ``fps`` is never needed to recover a real interval. mtrack's
    video loader ignores container frame rates for the same reason. A header
    with ``fps`` and no ``finterval`` therefore leaves the time axis
    uncalibrated, and the reason tells the caller to pass ``frame_interval_s``.
    ``tunit`` is written only when it is not ``"sec"``, and ``yunit``/``zunit``
    only when they differ from ``unit`` (``FileSaver.getDescriptionString``).

    Sets ``found["frame_interval_s"]`` on success, otherwise
    ``found["frame_interval_withheld"]`` when there was something to explain.
    """
    raw = meta.get("finterval")
    try:
        interval = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        interval = None
    # ImageJ writes no finterval (or finterval=0) for stacks with no time
    # information.
    if interval is not None and math.isfinite(interval) and interval > 0:
        tunit = meta.get("tunit")
        if _norm_unit(tunit) == "":
            found["frame_interval_s"] = interval
            return
        seconds = _time_to_s(interval, tunit)
        if seconds is not None and math.isfinite(seconds) and seconds > 0:
            found["frame_interval_s"] = seconds
            return
        found["frame_interval_withheld"] = (
            f"the ImageJ header gives finterval={interval:g} in tunit={tunit!r}, "
            "a time unit mtrack does not recognise, so the interval was not "
            "converted to seconds and the time axis is flagged no_calibration. "
            "Pass frame_interval_s explicitly."
        )
        return

    fps = meta.get("fps")
    if fps is not None:
        found["frame_interval_withheld"] = (
            f"the ImageJ header has no frame interval (finterval), only "
            f"fps={fps!r}. ImageJ stores the animation playback speed there "
            "(Image > Stacks > Animation Options), not the acquisition rate, so "
            "it was not used and the time axis is flagged no_calibration. Pass "
            "frame_interval_s explicitly."
        )


def _calib_from_imagej(tif, page: Any = None, *, include_z: bool = False) -> dict[str, Any]:
    """Pull pixel size and frame interval out of an ImageJ TIFF.

    ImageJ stores the frame interval in ``imagej_metadata['finterval']``,
    expressed in ``['tunit']`` (seconds when absent); see
    :func:`_imagej_frame_interval`, which also explains why ``['fps']`` is not
    read as an interval. The spatial scale is in the standard TIFF
    ``XResolution``/``YResolution`` tags (pixels per unit), with the unit names
    in ``['unit']`` and, when Y differs from X, ``['yunit']``. ``page`` is
    the first page of the series being loaded when the file holds several;
    by default, the file's first page.
    """
    found: dict[str, Any] = {}
    meta = getattr(tif, "imagej_metadata", None) or {}

    _imagej_frame_interval(meta, found)
    if include_z and (depth := _axial_spacing_um(meta.get("spacing"), meta.get("zunit") or meta.get("unit"))):
        found["z_spacing_um"] = depth

    page = tif.pages[0] if page is None else page
    tags = getattr(page, "tags", {})
    xres = _rat_to_float(tags["XResolution"].value if "XResolution" in tags else None)
    yres = _rat_to_float(tags["YResolution"].value if "YResolution" in tags else None)
    if xres and xres > 0:
        # XResolution is *pixels per unit*, so the pixel size is its reciprocal.
        size_in_unit = 1.0 / xres
        unit = meta.get("unit")
        if unit is None and "ResolutionUnit" in tags:
            # 1=none, 2=inch, 3=centimetre (TIFF6 spec).
            code = int(getattr(tags["ResolutionUnit"].value, "value", tags["ResolutionUnit"].value))
            unit = {1: None, 2: "inch", 3: "cm"}.get(code)
        # ImageJ writes yunit only when Y is calibrated in a different unit from
        # X; YResolution is then pixels per yunit. Reading it in X's unit hid
        # real anisotropy: X 0.065 µm with Y 130 nm became "Y = 130 µm",
        # failed the plausibility gate, and X was adopted for both axes.
        y_unit = meta.get("yunit") if _norm_unit(meta.get("yunit")) else unit
        parsed = _length_to_um(size_in_unit, unit)
        plausible = _plausible_pixel_size_um(parsed)
        y_declared = _length_to_um(1.0 / yres, y_unit) if yres and yres > 0 else None
        y_um = _plausible_pixel_size_um(y_declared)
        px_um = _single_pixel_size_um(
            plausible, y_um, "XResolution/YResolution", found, y_declared
        )
        if px_um and px_um > 0:
            found["pixel_size_um"] = px_um
        elif plausible is None and parsed is not None:
            # Parsed successfully but physically impossible. Say so rather than
            # falling back silently: the user is the only one who can supply the
            # real number, and they will not know to unless told.
            warnings.warn(
                f"This file reports a pixel size of {parsed:g} µm (unit={unit!r}), "
                f"outside the plausible range {MIN_PIXEL_SIZE_UM:g}-"
                f"{MAX_PIXEL_SIZE_UM:g} µm for light microscopy. It was discarded "
                "rather than propagated into every reported distance and speed; the "
                "result is flagged no_calibration. Pass pixel_size_um explicitly.",
                UserWarning,
                stacklevel=4,
            )
    return found


def _axial_spacing_um(value: Any, unit: Any) -> Optional[float]:
    spacing = _rat_to_float(value)
    if spacing is None:
        return None
    spacing_um = _length_to_um(spacing, unit)
    if spacing_um is not None and MIN_Z_SPACING_UM <= spacing_um <= MAX_Z_SPACING_UM:
        return spacing_um
    return None


#: Refuse to parse an OME header larger than this. A legitimate OME-XML block
#: for a 10^4-plane acquisition is a few MB; anything past this is a decompression
#: bomb rather than metadata.
_MAX_OME_XML_BYTES = 64 << 20


def _parse_xml_safely(xml_text: str) -> Optional[ET.Element]:
    """Parse untrusted XML from a movie file.

    A TIFF is attacker-controlled data as far as this library is concerned, and
    ``xml.etree.ElementTree`` expands internal entities, so a crafted OME header
    can mount a billion-laughs memory exhaustion. DTD and entity declarations
    are rejected before parsing. ``defusedxml`` supplies additional checks when
    installed. OME-XML is XSD-schema-based and does not carry a ``DOCTYPE``.
    """
    if len(xml_text) > _MAX_OME_XML_BYTES:
        warnings.warn(
            "OME-XML header exceeds 64 MB; ignoring it rather than parsing. "
            "Pass pixel_size_um / frame_interval_s explicitly.",
            UserWarning,
            stacklevel=3,
        )
        return None
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml_text, re.IGNORECASE):
        warnings.warn(
            "OME-XML header declares a DTD, which valid OME never does; "
            "ignoring the embedded metadata. Pass pixel_size_um / "
            "frame_interval_s explicitly.",
            UserWarning,
            stacklevel=3,
        )
        return None
    try:
        from defusedxml.ElementTree import fromstring as _fromstring  # type: ignore
    except ImportError:
        _fromstring = ET.fromstring
    try:
        return _fromstring(xml_text)
    except ET.ParseError:
        return None


def _resolve_time_axis(
    axes: str, shape: tuple[int, ...], imagej_meta: Optional[dict]
) -> tuple[str, Optional[str]]:
    """Refuse an ImageJ ``Z`` axis that could equally be time.

    **ImageJ writes a time series as ``slices=N`` whenever the T dimension was
    never explicitly set**, which is the default for a great deal of acquisition
    software. tifffile faithfully reports the axes as ``ZYX``, and a loader that
    then projects Z — as this one does for genuine volumes — collapses the entire
    movie into one frame. That is silent, total data loss: a real deposit
    (Zenodo 15069626, 300 timepoints of a plant cortical array) came back as
    ``(1, 370, 354)`` with no error and no warning, and no value of ``z``
    recovered it.

    A believable physical ``spacing`` supports the file's Z declaration. With
    no such evidence the two interpretations are observationally
    indistinguishable: a true uncalibrated volume and an ImageJ time series
    written as ``slices=N`` have the same metadata. Choosing either can create
    plausible but nonexistent biology, so analysis must stop until the caller
    supplies ``axes='TYX'`` or ``axes='ZYX'``.

    Applies to ImageJ files only. OME states ``SizeZ`` and ``SizeT`` separately
    and is never ambiguous, so its axes are taken as given.

    Returns ``(axes, note)`` for unambiguous input and raises on the ambiguous
    ImageJ spelling. ``note`` is retained for API compatibility but is currently
    always null.
    """
    if not imagej_meta or "T" in axes or "Z" not in axes:
        return axes, None
    n_z = shape[axes.index("Z")] if axes.index("Z") < len(shape) else 1
    if n_z <= 1:
        return axes, None

    spacing = imagej_meta.get("spacing")
    try:
        spacing = float(spacing) if spacing is not None else None
    except (TypeError, ValueError):
        spacing = None

    # A spacing is only evidence of a real volume if it is expressed in a unit
    # worth believing AND lands on a physically possible optical section. Both
    # halves are load-bearing. A real deposit carries spacing=0.00333 with
    # unit='inch' — that is 1/300 inch, ImageJ's *uncalibrated default* written
    # into the spacing field, not a Z step. Taken at face value it says "genuine
    # volume" and costs 167 timepoints. Read in its own unit it is 84.7 µm per
    # slice, which is not an optical section either.
    #
    # ``spacing`` is in ``zunit`` when ImageJ wrote one (it does so only when Z
    # is calibrated in a different unit from X/Y), otherwise in ``unit``.
    z_unit = (
        imagej_meta.get("zunit")
        if _norm_unit(imagej_meta.get("zunit"))
        else imagej_meta.get("unit")
    )
    spacing_um = _length_to_um(spacing, z_unit) if spacing else None
    if spacing_um is not None and MIN_Z_SPACING_UM <= spacing_um <= MAX_Z_SPACING_UM:
        return axes, None

    if spacing:
        why = (
            f"ImageJ recorded {n_z} planes as 'slices' with spacing={spacing:g} "
            f"in unit={z_unit!r}, which is not a believable "
            "optical section thickness"
        )
    else:
        why = f"ImageJ recorded {n_z} planes as 'slices' with no Z spacing"
    raise ValueError(
        f"ambiguous ImageJ axis interpretation: {why}. The same header can "
        "describe a time series written as slices or a true uncalibrated "
        "Z-stack, and choosing would fabricate either motion or a projection. "
        + _axes_advice(
            axes.replace("Z", "T"), "to analyse the planes as time",
            axes, "to project them as depth",
        )
    )


def _stk_calibration(stk_meta: Optional[dict]) -> dict[str, Any]:
    """Pixel size and frame interval from MetaMorph ``.stk`` tags.

    Two things worth knowing about this format.

    ``DatetimeCreated`` is a per-plane timestamp array, and it is where the frame
    interval actually lives — MetaMorph does not write a nominal interval
    anywhere. Taking the **median** successive difference makes it robust to a
    dropped frame, and the spread is checked before the series is reduced to a
    single number: a deliberately irregular acquisition (a burst, a
    stimulus-triggered series) must not be reported as though it had a uniform
    interval.

    ``SpatialCalibration=1`` is a *claim*, not a calibration. Real files set it
    while leaving ``XCalibration=1.0`` and ``CalibrationUnits`` empty, which
    means "uncalibrated" dressed up as its opposite. The unit is what decides;
    the flag is ignored.
    """
    found: dict[str, Any] = {}
    if not stk_meta:
        return found

    x_cal = stk_meta.get("XCalibration")
    y_cal = stk_meta.get("YCalibration")
    unit = stk_meta.get("CalibrationUnits")
    if x_cal:
        try:
            px_um = _length_to_um(float(x_cal), unit)
        except (TypeError, ValueError):
            px_um = None
        px_um = _plausible_pixel_size_um(px_um)
        try:
            y_declared = _length_to_um(float(y_cal), unit) if y_cal else None
        except (TypeError, ValueError):
            y_declared = None
        y_um = _plausible_pixel_size_um(y_declared)
        px_um = _single_pixel_size_um(
            px_um, y_um, "XCalibration/YCalibration", found, y_declared
        )
        if px_um:
            found["pixel_size_um"] = px_um

    stamps = stk_meta.get("DatetimeCreated")
    if stamps is not None:
        arr = np.asarray(stamps)
        if arr.size >= 2:
            try:
                ticks = arr.astype("datetime64[ns]").astype(np.int64)
            except (TypeError, ValueError):
                ticks = None
            if ticks is not None:
                found.update(_stk_interval_from_ticks(ticks))
    return found


#: Every per-frame clock (MetaMorph ``.stk`` stamps, OME ``DeltaT`` and the
#: microscope readers) is reduced to one frame interval only when two tests
#: hold on the first-plane clock and on every contributing plane:
#:
#: * no gap: every frame-to-frame interval lies within ``FRAME_CLOCK_RTOL`` of
#:   the median interval, plus an allowance for the stamps' resolution of at
#:   most ``FRAME_CLOCK_ATOL_S`` and never more than the fractional term itself,
#:   so at a 1 ms interval a doubled step is refused;
#: * no structure: over every run of ``FRAME_CLOCK_MIN_RUN`` or more
#:   consecutive intervals, the mean interval lies within
#:   ``FRAME_CLOCK_RUN_RTOL`` of the interval reported. Two steps (three
#:   points) is the shortest segment mtrack fits a speed to, so a step, a
#:   drift, a long frame or millisecond rounding cannot mistime any fitted
#:   speed by more than 2 %. A clock with one interval is judged on the first
#:   test alone.
#:
#: The interval reported is the mean, elapsed time over steps. A declared
#: interval agrees with the stamps within ``FRAME_CLOCK_NOMINAL_RTOL`` of that
#: mean. docs/SCIENCE.md ("Frame clocks") gives the error each test bounds.
FRAME_CLOCK_RTOL = 0.05
FRAME_CLOCK_ATOL_S = 1e-3
FRAME_CLOCK_RUN_RTOL = 0.02
FRAME_CLOCK_MIN_RUN = 2
FRAME_CLOCK_NOMINAL_RTOL = 0.02
STK_INTERVAL_RTOL = FRAME_CLOCK_RTOL
STK_TIMESTAMP_RESOLUTION_S = FRAME_CLOCK_ATOL_S


def _frame_clock_tolerance_s(median: float) -> float:
    """The no-gap band around a median interval, in seconds."""
    fraction = FRAME_CLOCK_RTOL * median
    return fraction + min(FRAME_CLOCK_ATOL_S, fraction)


def _stamp_roundoff_s(clocks: Sequence[np.ndarray]) -> float:
    """Rounding error a difference of float64 stamps can carry, in seconds.

    Decimal stamps such as 3.051 s are not exact binary numbers, so a clock
    exactly on a limit would otherwise fall outside it by a few units in the
    last place of its largest stamp.
    """
    largest = max((float(np.max(np.abs(c))) for c in clocks if c.size), default=0.0)
    return 16.0 * float(np.finfo(np.float64).eps) * max(largest, 1.0)


def _largest_run_deviation(times: np.ndarray, reported: float) -> Optional[float]:
    """Largest departure of a run's mean interval from ``reported``, as a fraction.

    Runs of ``FRAME_CLOCK_MIN_RUN`` (m) or more consecutive intervals; None for
    a clock with fewer. A run of m or more splits into consecutive runs of m
    to 2m - 1 intervals, and its mean is a weighted mean of theirs, so those
    lengths bound every longer run. Each run's span is a difference of two
    stamps, not a sum of rounded steps.
    """
    n_intervals = times.size - 1
    shortest = FRAME_CLOCK_MIN_RUN
    if n_intervals < shortest:
        return None
    worst = 0.0
    for length in range(shortest, min(2 * shortest - 1, n_intervals) + 1):
        spans = times[length:] - times[:-length]
        worst = max(worst, float(np.max(np.abs(spans / length - reported))))
    return worst / reported


def _clock_measures(clocks: Sequence[np.ndarray]) -> dict[str, Any]:
    """The no-gap and no-structure tests on a clock and its contributing planes.

    ``clocks[0]`` is the clock that times the movie (the first plane of each
    volume); every array holds one stamp per frame, in seconds, in frame order.
    The median and the mean come from ``clocks[0]``; every clock's intervals
    are measured against that median and its runs against that mean.
    """
    times = clocks[0]
    diffs = np.diff(times)
    median = float(np.median(diffs))
    mean = float((times[-1] - times[0]) / diffs.size)
    slack = _stamp_roundoff_s(clocks)
    positive = bool(median > 0 and all(np.all(np.diff(c) > 0) for c in clocks))
    tolerance = _frame_clock_tolerance_s(median) if median > 0 else None
    worst = max(float(np.max(np.abs(np.diff(c) - median))) for c in clocks)
    run = None
    if positive and diffs.size >= FRAME_CLOCK_MIN_RUN:
        run = max(_largest_run_deviation(c, mean) for c in clocks)
    single_ok = positive and tolerance is not None and worst <= tolerance + slack
    run_ok = diffs.size < FRAME_CLOCK_MIN_RUN or (
        run is not None and run <= FRAME_CLOCK_RUN_RTOL + slack / mean
    )
    return {
        "median": median,
        "mean": mean,
        "positive": positive,
        "max_deviation_s": worst,
        "tolerance_s": tolerance,
        "max_run_deviation": run,
        "regular": bool(single_ok and run_ok),
        "slack": slack,
    }


def _run_record(measures: dict[str, Any]) -> dict[str, Any]:
    """The structure test's fields of a clock record."""
    return {
        "max_run_deviation": measures["max_run_deviation"],
        "run_tolerance": FRAME_CLOCK_RUN_RTOL,
        "min_run_intervals": FRAME_CLOCK_MIN_RUN,
    }


def _stk_interval_from_ticks(ticks: np.ndarray) -> dict[str, Any]:
    """Reduce per-plane MetaMorph timestamps to one interval, or refuse.

    The tests are on every interval and every run of intervals, not on their
    spread. The standard deviation of N intervals barely moves when one of them
    is long, so a test on it would pass a 3.5 s pause in a 200-frame, 1 s/frame
    acquisition, or a dropped frame in a 2000-frame stream, and every frame
    after the event would be assigned the wrong time.

    The representative interval is the mean, (last - first) / (N - 1): with
    millisecond timestamps a 50.9 ms clock records 50 and 51 ms steps, whose
    median is 51 ms, while the mean recovers 50.9 ms.
    """
    # Difference in integer nanoseconds *before* converting to float. A
    # ns-since-epoch value is ~1.7e18, which float64 resolves only to ~256 ns,
    # so dividing first loses more precision than the quantity being measured.
    diffs = np.diff(ticks).astype(np.float64) / 1e9
    if not diffs.size or not np.all(np.isfinite(diffs)):
        return {}
    if np.all(diffs == 0):
        # Every plane carries one timestamp: no timing information, which is
        # "uncalibrated", not "irregular".
        return {}
    # Seconds from the first stamp, from integer nanoseconds.
    times = (ticks - ticks[0]).astype(np.float64) / 1e9
    measures = _clock_measures([times])
    if measures["regular"]:
        return {"frame_interval_s": float(ticks[-1] - ticks[0]) / 1e9 / diffs.size}
    return {
        "frame_interval_irregular": {
            "median_s": measures["median"],
            "mean_s": measures["mean"],
            "sd_s": float(np.std(diffs)),
            "min_s": float(np.min(diffs)),
            "max_s": float(np.max(diffs)),
            "max_deviation_s": measures["max_deviation_s"],
            "tolerance_s": measures["tolerance_s"],
            **_run_record(measures),
            "n_intervals": int(diffs.size),
        }
    }


#: The band of an exactly regular clock: every frame interval lies within this
#: fraction of the median interval (plus ``OME_INTERVAL_ATOL_S``), and a nominal
#: interval stated beside the time stamps agrees with that median as closely.
#: One part per thousand accommodates decimal formatting of a regular clock.
#: Inside it the interval is the nominal one or the median; a clock outside it
#: that passes the ``FRAME_CLOCK_*`` tests is accepted with its mean interval.
OME_INTERVAL_RTOL = 1e-3
OME_INTERVAL_ATOL_S = 1e-9


def _metadata_pixel_size(
    x_um: Optional[float],
    y_declared_um: Optional[float],
    origin: str,
    found: dict[str, Any],
) -> None:
    """Record a file's X and Y pixel sizes, in µm, as one calibration.

    Each size passes the plausibility gate; unequal sizes are resolved by
    :func:`_single_pixel_size_um`, which records both axes' sources. Sets
    ``found["pixel_size_um"]`` only for a believable X.
    """
    px_um = _plausible_pixel_size_um(x_um)
    y_um = _plausible_pixel_size_um(y_declared_um)
    px_um = _single_pixel_size_um(px_um, y_um, origin, found, y_declared_um)
    if px_um and px_um > 0:
        found["pixel_size_um"] = px_um


def _verify_frame_clock(
    stamps_by_t: Optional[dict[int, dict[int, float]]],
    *,
    nominal_dt: Optional[float],
    size_t: int,
    z_indices: Sequence[int] | range | set[int],
    projecting: bool,
    size_z: int,
    timestamp_parse_failed: bool = False,
    rtol: float = OME_INTERVAL_RTOL,
    atol_s: float = OME_INTERVAL_ATOL_S,
    stamps_override_nominal: bool = False,
    neighbour_clocks: Sequence[
        tuple[dict[str, Any], dict[int, dict[int, float]], Sequence[int] | range | set[int]]
    ] = (),
    stamps_elsewhere: bool = False,
) -> dict[str, Any]:
    """Decide whether time stamps describe one regular frame interval.

    ``stamps_by_t`` maps each time index to the stamp of every contributing
    z plane, in seconds; ``None`` means the selection has no per-plane stamps.
    With stamps, the time indices must run 0 to ``size_t - 1`` with every
    contributing plane present and every interval positive. Then:

    * each plane's own clock and the first-plane clock within ``rtol`` and
      ``atol_s`` of the median, and a nominal interval, if given, as close to
      that median: the interval is the nominal one or the median
      (``nominal_verified_by_delta_t``, ``delta_t_regular``);
    * otherwise, the no-gap and no-structure tests (``FRAME_CLOCK_*``) on the
      first-plane clock and every plane's clock, and a nominal interval, if
      given, within ``FRAME_CLOCK_NOMINAL_RTOL`` of the first-plane clock's
      mean: the interval is that mean, elapsed time over steps
      (``delta_t_within_tolerance``);
    * with ``stamps_override_nominal``, a clock that passes both tests and
      runs slower than a nominal interval that does not agree: the mean
      again, as ``delta_t_supersedes_nominal``. A microscope file's stamps
      record when each frame was taken and its nominal interval is the
      requested setting, which hardware can lag but not beat; an exported
      OME-TIFF can carry either field stale, so there a disagreement stays a
      conflict;
    * otherwise the interval is withheld (``conflict``).

    A selection without stamps beside other stamped planes of the same image
    (``stamps_elsewhere``) is judged on the first of ``neighbour_clocks``,
    ``(label, stamps_by_t, z_indices)`` in order of preference, whose stamps
    are complete: a nominal interval that clock verifies is accepted
    (``nominal_verified_by_neighbour_delta_t``); anything else is withheld. A
    file with no stamps anywhere keeps its nominal interval (``nominal_only``).

    Returns ``frame_interval_s`` or ``frame_interval_irregular``, the
    ``frame_interval_verification`` record, and a projection's
    ``volume_scan_s``. The OME-TIFF path and every microscope reader call it.
    """
    found: dict[str, Any] = {}
    if not stamps_by_t and stamps_elsewhere:
        return _verify_by_neighbour(
            neighbour_clocks, nominal_dt=nominal_dt, size_t=size_t, rtol=rtol, atol_s=atol_s
        )
    if stamps_by_t is None:
        if nominal_dt is not None:
            found["frame_interval_s"] = nominal_dt
            found["frame_interval_verification"] = {
                "status": "nominal_only",
                "nominal_s": nominal_dt,
                "delta_t_interval_s": None,
            }
        return found

    t_indices = np.asarray(sorted(stamps_by_t), dtype=np.int64)
    expected_indices = np.arange(size_t, dtype=np.int64)
    complete = bool(
        not timestamp_parse_failed
        and size_t >= 2
        and np.array_equal(t_indices, expected_indices)
        # Every stored plane passed the membership test above, so equal counts
        # mean equal sets.
        and all(len(planes_at_t) == len(z_indices) for planes_at_t in stamps_by_t.values())
    )
    # Retain each contributing plane's clock before reducing to the earliest
    # time. A regular first-plane clock or constant volume span can otherwise
    # hide an irregular interior plane, including the one carrying the signal.
    plane_times = [
        np.asarray([stamps_by_t[t][plane_z] for t in t_indices], dtype=np.float64)
        for plane_z in sorted(z_indices)
    ] if complete else []
    plane_diffs = [np.diff(times) for times in plane_times]
    collapsed: list[tuple[int, float]] = []
    volume_spans: list[float] = []
    for the_t, planes_at_t in sorted(stamps_by_t.items()):
        values_s = list(planes_at_t.values())
        representative = min(values_s)
        volume_spans.append(max(values_s) - representative)
        collapsed.append((the_t, representative))

    times_s = np.asarray([item[1] for item in collapsed], dtype=np.float64)
    diffs = np.diff(times_s)
    finite_positive = bool(
        diffs.size and np.all(np.isfinite(diffs)) and np.all(diffs > 0)
    )
    if complete and finite_positive:
        # Marks can show the recorded time even when rates use a scalar interval.
        # This vector stays on the loaded movie, outside the result document.
        found["source_frame_times_s"] = times_s.tolist()
    median = float(np.median(diffs)) if diffs.size else float("nan")
    regular = bool(
        complete
        and finite_positive
        and np.allclose(diffs, median, rtol=rtol, atol=atol_s)
        and all(np.all(intervals > 0)
                and np.allclose(intervals, median, rtol=rtol, atol=atol_s)
                for intervals in plane_diffs)
    )
    agrees = bool(
        regular
        and nominal_dt is not None
        and math.isclose(nominal_dt, median, rel_tol=rtol, abs_tol=atol_s)
    )
    exact = regular and (nominal_dt is None or agrees)
    verification = {
        "status": (
            "nominal_verified_by_delta_t"
            if agrees
            else ("delta_t_regular" if regular and nominal_dt is None else "conflict")
        ),
        "nominal_s": nominal_dt,
        "delta_t_interval_s": median if math.isfinite(median) else None,
        "complete_time_indices": complete,
        "n_timepoints": int(len(collapsed)),
        "n_plane_timestamps": int(sum(len(v) for v in stamps_by_t.values())),
    }
    tolerated = False
    if not exact:
        # Outside the exact band above: the no-gap and no-structure tests.
        # Inside it, the record and the interval stay as they are.
        measures = (
            _clock_measures([times_s, *plane_times])
            if complete and finite_positive else None
        )
        clock_ok = bool(measures and measures["regular"])
        mean = measures["mean"] if measures else None
        nominal_ok = nominal_dt is None or (
            mean is not None
            and abs(nominal_dt - mean)
            <= FRAME_CLOCK_NOMINAL_RTOL * mean + measures["slack"]
        )
        # Stamps supersede a declaration only when the acquisition ran slower
        # than it asked: hardware can lag a requested setting, but stamps
        # shorter than the declaration point to a unit or channel mix-up.
        supersedes = bool(
            stamps_override_nominal and mean is not None and nominal_dt is not None
            and mean > nominal_dt
        )
        tolerated = bool(clock_ok and (nominal_ok or supersedes))
        if tolerated:
            verification["status"] = (
                "delta_t_within_tolerance" if nominal_ok else "delta_t_supersedes_nominal"
            )
        verification["delta_t_mean_s"] = mean
        if nominal_dt is not None and mean is not None:
            verification["nominal_difference_s"] = nominal_dt - mean
        verification["max_deviation_s"] = (
            measures["max_deviation_s"] if measures and measures["positive"] else None
        )
        verification["tolerance_s"] = (
            _frame_clock_tolerance_s(median) if math.isfinite(median) and median > 0 else None
        )
        verification.update(_run_record(
            measures or {"max_run_deviation": None}
        ))
    if projecting and size_z > 1:
        verification["timepoint_reference"] = "first_plane"
        verification["volume_span_s"] = volume_spans
        if complete and volume_spans:
            # A projection stamps every pixel at the volume's first plane, so a
            # step between volumes is uncertain by up to the scan time. Carried
            # to the calibration record (params.load) and the kymograph source.
            found["volume_scan_s"] = float(max(volume_spans))
    found["frame_interval_verification"] = verification
    if exact:
        found["frame_interval_s"] = nominal_dt if nominal_dt is not None else median
    elif tolerated:
        found["frame_interval_s"] = verification["delta_t_mean_s"]
    else:
        every = [diffs, *plane_diffs] if diffs.size else []
        found["frame_interval_irregular"] = {
            **verification,
            "min_s": min(float(np.min(d)) for d in every) if every else None,
            "max_s": max(float(np.max(d)) for d in every) if every else None,
        }
    return found


def _verify_by_neighbour(
    neighbour_clocks: Sequence[
        tuple[dict[str, Any], dict[int, dict[int, float]], Sequence[int] | range | set[int]]
    ],
    *,
    nominal_dt: Optional[float],
    size_t: int,
    rtol: float,
    atol_s: float,
) -> dict[str, Any]:
    """Judge a selection without stamps on another stamped clock of its image.

    The channels and planes of one image are taken on one acquisition cycle,
    so their stamps show a pause the selection's frames share. The first
    neighbour with complete stamps is judged as a single-plane clock; when
    it verifies the nominal interval, the selection takes the interval that
    check gives the neighbour: the nominal one inside the exact band, the
    neighbour's mean outside it, so a borrowed clock keeps the same bound on
    every fitted window as the clock itself. A neighbour that is irregular,
    disagrees with the nominal interval, or has nothing to verify leaves the
    interval withheld, as does an image whose other stamps are all
    incomplete.
    """
    verification: dict[str, Any] = {
        "status": "conflict",
        "nominal_s": nominal_dt,
        "delta_t_interval_s": None,
        "complete_time_indices": False,
        "n_timepoints": 0,
        "n_plane_timestamps": 0,
        "neighbour_clock": None,
    }
    found: dict[str, Any] = {}
    for label, stamps, planes in neighbour_clocks:
        judged = _verify_frame_clock(
            stamps,
            nominal_dt=nominal_dt,
            size_t=size_t,
            z_indices=planes,
            projecting=False,
            size_z=1,
            rtol=rtol,
            atol_s=atol_s,
        )
        record = judged.get("frame_interval_verification") or {}
        if not record.get("complete_time_indices"):
            continue
        verification["neighbour_clock"] = {**label, **record}
        if nominal_dt is not None and record["status"] in (
            "nominal_verified_by_delta_t",
            "delta_t_within_tolerance",
        ):
            verification["status"] = "nominal_verified_by_neighbour_delta_t"
            found["frame_interval_s"] = judged["frame_interval_s"]
        break
    found["frame_interval_verification"] = verification
    if "frame_interval_s" not in found:
        found["frame_interval_irregular"] = {**verification, "min_s": None, "max_s": None}
    return found


def _neighbour_label(detail: dict[str, Any]) -> str:
    """'channel 0' or 'channel 0, z plane 2': the clock that judged a selection."""
    neighbour = detail["neighbour_clock"]
    words = f"channel {neighbour['channel']}"
    if neighbour.get("z") is not None:
        words += f", z plane {neighbour['z']}"
    return words


def _irregular_clock_reason(detail: dict[str, Any]) -> str:
    """Why time stamps were not reduced to one interval, as one clause.

    Reads either ``frame_interval_irregular`` record: the one from
    :func:`_verify_frame_clock` (``delta_t_interval_s``) or the MetaMorph one
    from :func:`_stk_interval_from_ticks` (``median_s``).
    """
    if "neighbour_clock" in detail:
        if detail["neighbour_clock"] is None:
            return (
                "the selected channel and z plane carry no time stamps, and the "
                "file's other stamps are incomplete"
            )
        source = _neighbour_label(detail)
        if detail.get("nominal_s") is None:
            return (
                f"the selected channel and z plane carry no time stamps, and the "
                f"file declares no interval for the stamps of {source} to verify"
            )
        return (
            f"the selected channel and z plane carry no time stamps, and the "
            f"stamps of {source} do not verify the declared interval: "
            f"{_irregular_clock_reason(detail['neighbour_clock'])}"
        )
    if detail.get("complete_time_indices") is False:
        if detail.get("n_timepoints", 0) == 1:
            return "only one frame carries a time stamp, so no interval can be measured"
        return "some frames' time stamps are missing, repeated or unreadable"
    median = detail.get("median_s", detail.get("delta_t_interval_s"))
    low = detail.get("min_s", 1.0 if detail.get("max_deviation_s") is not None else None)
    worst = detail.get("max_deviation_s")
    tolerance = detail.get("tolerance_s")
    # The deviation is measured only when every interval of every contributing
    # plane is positive, so a missing one means some clock steps back or stalls.
    if median is None or low is None or not low > 0 or worst is None:
        return "the time stamps do not increase at every frame"
    mean = detail.get("mean_s", detail.get("delta_t_mean_s"))
    nominal = detail.get("nominal_s")
    also = ""
    if nominal is not None and mean and abs(nominal - mean) > FRAME_CLOCK_NOMINAL_RTOL * mean:
        also = (
            f"; the declared interval {nominal:.6g} s also differs from the "
            f"stamps' mean {mean:.6g} s by {abs(nominal - mean) / mean:.1%}"
        )
    if tolerance is not None and worst > tolerance:
        return (
            f"intervals differ from the median {median:.6g} s by up to "
            f"{worst:.3g} s, more than the {tolerance:.3g} s tolerance{also}"
        )
    run = detail.get("max_run_deviation")
    if run is not None and run > detail.get("run_tolerance", FRAME_CLOCK_RUN_RTOL):
        return (
            f"over a run of {detail.get('min_run_intervals', FRAME_CLOCK_MIN_RUN)} "
            f"or more steps the mean interval differs from the movie's mean "
            f"{mean:.6g} s by {run:.1%}, more than "
            f"{detail.get('run_tolerance', FRAME_CLOCK_RUN_RTOL):.0%}{also}"
        )
    if nominal is not None and mean is not None:
        return (
            f"the declared interval {nominal:.6g} s differs from the stamps' mean "
            f"{mean:.6g} s by {abs(nominal - mean) / mean:.1%}, more than "
            f"{FRAME_CLOCK_NOMINAL_RTOL:.0%}"
        )
    return "the time stamps do not describe one regular interval"


def _calib_from_ome(
    xml_text: str,
    *,
    channel: int = 0,
    z: str | int = "max",
    image: int = 0,
    expected_shape: Optional[dict[str, int]] = None,
    include_z: bool = False,
) -> dict[str, Any]:
    """Pull pixel size and frame interval out of an OME-XML header.

    A nominal ``TimeIncrement`` is never allowed to hide contradictory
    per-plane ``DeltaT`` evidence. Whenever ``DeltaT`` exists it is accepted
    only when the selected C/Z planes have complete ``TheT`` indices and
    regular intervals. Every contributing Z plane must share that interval
    before a projection uses each volume's first plane time; its within-volume
    acquisition span is recorded alongside the interval. A selection without
    stamps of its own, beside stamped planes of the same image, is judged on
    one of them. A simultaneous nominal interval must agree within tolerance. The object
    model has one scalar frame interval, not a timestamp vector, so a burst
    acquisition or a series with a dropped frame is withheld rather than
    silently regularised. :func:`_verify_frame_clock` makes that decision.

    ``image`` picks the OME Image whose ``Pixels`` are read, for a file that
    holds several. ``expected_shape`` maps axis letters to the sizes of the
    series being loaded; a ``Pixels`` element that states other sizes
    describes another image, so nothing is taken from it.
    """
    found: dict[str, Any] = {}
    root = _parse_xml_safely(xml_text)
    if root is None:
        return found

    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    pixels = None
    seen = 0
    for el in root.iter():
        if _local(el.tag) == "Pixels":
            if seen == image:
                pixels = el
                break
            seen += 1
    if pixels is None:
        return found
    for letter, size in (expected_shape or {}).items():
        stated = pixels.get(f"Size{letter}")
        if stated is not None and stated.strip() != str(int(size)):
            warnings.warn(
                f"OME-XML image {image} states Size{letter}={stated}, but the "
                f"series being loaded has {int(size)}; its calibration describes "
                "another image and was not used. Pass pixel_size_um / "
                "frame_interval_s explicitly.",
                UserWarning,
                stacklevel=3,
            )
            return found

    psx = pixels.get("PhysicalSizeX")
    psy = pixels.get("PhysicalSizeY")
    if include_z and (depth := _axial_spacing_um(
        pixels.get("PhysicalSizeZ"), pixels.get("PhysicalSizeZUnit", "µm")
    )):
        found["z_spacing_um"] = depth
    if psx:
        try:
            px_um = _length_to_um(float(psx), pixels.get("PhysicalSizeXUnit", "µm"))
        except ValueError:
            px_um = None
        try:
            y_declared = (
                _length_to_um(float(psy), pixels.get("PhysicalSizeYUnit", "µm"))
                if psy
                else None
            )
        except ValueError:
            y_declared = None
        _metadata_pixel_size(px_um, y_declared, "PhysicalSizeX/Y", found)

    nominal_dt: Optional[float] = None
    inc = pixels.get("TimeIncrement")
    if inc:
        try:
            nominal_dt = _time_to_s(
                float(inc), pixels.get("TimeIncrementUnit", "s")
            )
        except ValueError:
            nominal_dt = None
        if nominal_dt is not None and (
            not math.isfinite(nominal_dt) or nominal_dt <= 0
        ):
            nominal_dt = None

    try:
        size_z = int(pixels.get("SizeZ", "1"))
    except ValueError:
        size_z = 0
    selected_z = size_z // 2 if z == "middle" else z
    projecting = selected_z in ("max", "mean")
    # A range, not a set: SizeZ is read from the XML, so a huge value must not
    # allocate. Only planes present in the XML are ever stored below.
    z_indices = range(size_z) if projecting else {int(selected_z)}
    stamps_by_t: dict[int, dict[int, float]] = {}
    timestamp_parse_failed = False
    delta_t_present = False
    unplaced_stamp = False
    other_stamps: dict[tuple[int, int], dict[int, float]] = {}
    other_bad: set[tuple[int, int]] = set()
    for plane in pixels:
        if _local(plane.tag) != "Plane":
            continue
        # Sequential C/Z acquisition offsets are separate clocks, not
        # contradictory repeats of one timestamp. Ignore other selections
        # before parsing their times, including an irregular unused channel.
        raw = plane.get("DeltaT")
        try:
            the_c = int(plane.get("TheC", "0"))
            the_z = int(plane.get("TheZ", "0"))
        except ValueError:
            timestamp_parse_failed = True
            # A stamp whose channel or plane cannot be read may be the
            # selection's own, so the selection cannot count as unstamped.
            unplaced_stamp = unplaced_stamp or raw is not None
            continue
        if the_c != channel or the_z not in z_indices:
            # Another channel or plane is a separate clock. It times the
            # selection only when the selection has no stamps of its own.
            if raw is not None:
                _collect_neighbour_stamp(plane, raw, (the_c, the_z), other_stamps, other_bad)
            continue
        delta_t_present = delta_t_present or raw is not None
        if raw is None:
            continue
        try:
            the_t = int(plane.get("TheT", ""))
            val = _time_to_s(float(raw), plane.get("DeltaTUnit", "s"))
        except (TypeError, ValueError):
            timestamp_parse_failed = True
            val = None
        if val is not None and math.isfinite(val) and the_t >= 0:
            planes_at_t = stamps_by_t.setdefault(the_t, {})
            if the_z in planes_at_t:
                timestamp_parse_failed = True
            planes_at_t[the_z] = val
        else:
            timestamp_parse_failed = True

    try:
        size_t = int(pixels.get("SizeT", ""))
    except (TypeError, ValueError):
        size_t = 0
    stamps_elsewhere = (
        not delta_t_present and not unplaced_stamp and bool(other_stamps or other_bad)
    )
    found.update(_verify_frame_clock(
        stamps_by_t if delta_t_present or unplaced_stamp else None,
        nominal_dt=nominal_dt,
        size_t=size_t,
        z_indices=z_indices,
        projecting=projecting,
        size_z=size_z,
        timestamp_parse_failed=timestamp_parse_failed,
        stamps_elsewhere=stamps_elsewhere,
        neighbour_clocks=_neighbour_clocks(
            other_stamps, other_bad, channel=channel, z_indices=z_indices,
            projecting=projecting,
        ) if stamps_elsewhere else (),
    ))
    return found


def _collect_neighbour_stamp(
    plane: Any,
    raw: str,
    key: tuple[int, int],
    other_stamps: dict[tuple[int, int], dict[int, float]],
    other_bad: set[tuple[int, int]],
) -> None:
    """Store one OME plane's ``DeltaT`` under its channel and z plane.

    A stamp that cannot be read, or a repeated time index, spoils that
    plane's clock for verification and nothing else.
    """
    try:
        the_t = int(plane.get("TheT", ""))
        value = _time_to_s(float(raw), plane.get("DeltaTUnit", "s"))
    except (TypeError, ValueError):
        other_bad.add(key)
        return
    clock = other_stamps.setdefault(key, {})
    if not math.isfinite(value) or the_t < 0 or the_t in clock:
        other_bad.add(key)
        return
    clock[the_t] = value


def _neighbour_clocks(
    other_stamps: dict[tuple[int, int], dict[int, float]],
    other_bad: set[tuple[int, int]],
    *,
    channel: int,
    z_indices: Sequence[int] | range | set[int],
    projecting: bool,
) -> list[tuple[dict[str, Any], dict[int, dict[int, float]], Sequence[int] | range | set[int]]]:
    """Other stamped clocks of one image, in the order they are preferred.

    Another channel on the selection's own z planes first, then another z
    plane of the selected channel, then any other plane. Each is
    ``(label, stamps_by_t, z_indices)`` for :func:`_verify_frame_clock`.
    """
    usable = {key: clock for key, clock in other_stamps.items() if key not in other_bad}
    channels = sorted({c for c, _ in usable} - {channel})
    candidates: list[tuple[dict[str, Any], dict[int, dict[int, float]], Any]] = []
    for the_c in channels:
        by_t: dict[int, dict[int, float]] = {}
        for (c, z), clock in usable.items():
            if c == the_c and z in z_indices:
                for the_t, value in clock.items():
                    by_t.setdefault(the_t, {})[z] = value
        if by_t:
            label_z = None if projecting else next(iter(z_indices))
            candidates.append(({"channel": the_c, "z": label_z}, by_t, z_indices))
    singles = sorted(usable, key=lambda key: (key[0] != channel, key[0], key[1]))
    for the_c, the_z in singles:
        by_t = {the_t: {the_z: value} for the_t, value in usable[(the_c, the_z)].items()}
        candidates.append(({"channel": the_c, "z": the_z}, by_t, {the_z}))
    return candidates


def _resolve_calibration(
    user_px: Optional[float],
    user_dt: Optional[float],
    meta: dict[str, Any],
) -> Calibration:
    """Apply the user > metadata > default precedence documented at module top."""
    defaults = Calibration()
    origin: dict[str, str] = {}

    def positive_finite(value: Any, label: str) -> float:
        if isinstance(value, (bool, np.bool_)) or not isinstance(
            value, (int, float, np.integer, np.floating)
        ):
            raise ValueError(
                f"{label} must be a positive finite number; "
                f"got {_safe_value_repr(value)}"
            )
        try:
            out = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"{label} must be a positive finite number; "
                f"got {_safe_value_repr(value)}"
            ) from exc
        if not math.isfinite(out) or out <= 0:
            raise ValueError(
                f"{label} must be a positive finite number; "
                f"got {_safe_value_repr(value)}"
            )
        return out

    if user_px is not None:
        px = positive_finite(user_px, "pixel_size_um")
        origin["px"] = "user"
    elif meta.get("pixel_size_um") is not None:
        px = positive_finite(meta["pixel_size_um"], "metadata pixel_size_um")
        origin["px"] = "metadata"
    else:
        px, origin["px"] = defaults.pixel_size_um, "assumed"

    if user_dt is not None:
        dt = positive_finite(user_dt, "frame_interval_s")
        origin["dt"] = "user"
    elif meta.get("frame_interval_s") is not None:
        dt = positive_finite(meta["frame_interval_s"], "metadata frame_interval_s")
        origin["dt"] = "metadata"
    else:
        dt, origin["dt"] = defaults.frame_interval_s, "assumed"

    sources = set(origin.values())
    if "assumed" in sources:
        source = "assumed"
    elif "user" in sources:
        source = "user"
    else:
        source = "metadata"
    return Calibration(
        pixel_size_um=px,
        frame_interval_s=dt,
        source=source,
        pixel_size_source=origin["px"],
        frame_interval_source=origin["dt"],
    )


# --------------------------------------------------------------------------
# axis handling
# --------------------------------------------------------------------------


def _normalise_z_reduction(z: str | int) -> str | int:
    if isinstance(z, (int, np.integer)) and not isinstance(z, bool):
        value = int(z)
        if value < 0:
            raise ValueError("z slice index must be nonnegative")
        return value
    if isinstance(z, str) and z in {"max", "mean", "middle"}:
        return str(z)
    raise ValueError(f"z must be 'max', 'mean', 'middle' or an int; got {z!r}")


def _source_z_index(axes: str, shape: Sequence[int], z: str | int) -> Optional[int]:
    """The original Z plane selected before reduction; projections have none."""
    if "Z" not in axes or z in ("max", "mean"):
        return None
    return int(shape[axes.index("Z")]) // 2 if z == "middle" else int(z)


def _stack_counts(axes: str, shape: Sequence[int]) -> dict[str, int]:
    """The source file's Z planes and channels, for the reply and the viewer.

    ``params.load.source_n_z_planes`` and ``source_n_channels``: present only
    when the file has that axis, so a plain movie's result is unchanged.
    """
    axes = axes.upper()
    counts: dict[str, int] = {}
    for letter, key in (("Z", "source_n_z_planes"), ("C", "source_n_channels")):
        if letter in axes and axes.index(letter) < len(shape):
            counts[key] = int(shape[axes.index(letter)])
    return counts


def _out_of_range(kind: str, value: int, count: int) -> str:
    """A refusal for a channel or z plane the file lacks, in tool-call words.

    It names the valid values and says that counting starts at 0, so the
    same sentence serves a command line, a Python call and a tool call.
    """
    noun = "channel" if kind == "channel" else "z plane"
    if count == 1:
        valid = f"Its only {noun} is 0"
    elif count == 2:
        valid = f"Choose {noun} 0 or 1"
    else:
        valid = f"Choose {noun} 0 to {count - 1}"
    if kind == "z":
        valid += ", or leave z out to merge them"
    return f"No {noun} {value}: this file has {count}, counted from 0. {valid}."


def _axes_advice(
    first: str, first_why: str, second: Optional[str] = None, second_why: str = ""
) -> str:
    """Name an axes choice in words that fit a command line, Python and a tool call."""
    text = f"Give axes {first} {first_why}"
    if second:
        text += f", or axes {second} {second_why}"
    return text + "."


class _AmbiguousAxes(ValueError):
    """An unlabelled image sequence whose interpretation needs an axes choice."""

    def cli_text(self) -> str:
        return re.sub(r'axes="([A-Z]+)"', r"--axes \1", str(self))


def _ambiguous_axes(axes: str, letter: str) -> _AmbiguousAxes:
    time = axes.replace(letter, "T")
    advice = f'Pass axes="{time}" for time points'
    if "Z" not in axes:
        depth = axes.replace(letter, "Z")
        advice += f' or axes="{depth}" for z planes'
    return _AmbiguousAxes(f"Axis {letter!r} is ambiguous. {advice}.")


def _assert_single_movie_axes(axes: str, full_axes: Optional[str] = None) -> None:
    """Require the axes left after C/Z/S selection to describe one movie.

    ``full_axes`` is the series' complete axis string, used to name the
    override that resolves a single unlabelled axis.
    """
    remaining = set(axes)
    if remaining not in ({"Y", "X"}, {"T", "Y", "X"}) or len(axes) not in (2, 3):
        extras = "".join(axis for axis in axes if axis not in "TYX") or axes
        message = (
            f"Cannot reduce axes {axes!r} to one movie: unresolved axis/axes "
            f"{extras!r} would have to be concatenated into time, and unknown Q "
            "axes are never treated as time."
        )
        full = (full_axes or axes).upper()
        letter = extras if len(extras) == 1 and extras not in "TYX" else None
        if letter is not None and full.count(letter) == 1 and "T" not in full:
            as_time = full.replace(letter, "T")
            as_depth = full.replace(letter, "Z") if "Z" not in full else None
            message += (
                f" If the {letter} axis holds time points, give axes {as_time}"
                + (
                    f"; if it holds z planes, give axes {as_depth}"
                    if as_depth else ""
                )
                + ". If it holds positions, scenes or repeats, select or export "
                "one of them explicitly."
            )
        else:
            message += (
                " Select or export one position, scene, repeat, or series "
                "explicitly, or give the axes, one letter per dimension."
            )
        raise ValueError(message)


def _colour_export_message(
    name: str, axes: str, n_samples: int, dtype: Any = np.uint8
) -> str:
    """Why a colour (samples-per-pixel) image is refused, and the explicit route.

    An 8-bit RGB or RGBA TIFF, such as Fiji's Image > Type > RGB Color, holds
    display values: after contrast adjustment and lookup tables. Its samples
    are equal for a grey rendering and differ for a merge; neither is the
    camera's intensity, so neither is analysed unless the user chooses one
    sample as a channel. A 16-bit RGB TIFF or a 2-sample acquisition is not
    said to be a display export; it is refused because mtrack analyses one
    intensity per pixel and will not choose a sample itself.
    """
    n = int(n_samples)
    if np.dtype(dtype).itemsize == 1 and n in (3, 4):
        message = (
            f"{name} is a colour ({'RGB' if n == 3 else 'RGBA'}) image: each "
            f"pixel holds {n} colour samples (axes {axes!r}). A colour export, "
            "such as Fiji's Image > Type > RGB Color, holds display values "
            "(8-bit, after contrast adjustment), not the intensities the camera "
            "recorded. Analyse the original grey-scale acquisition instead."
        )
    else:
        message = (
            f"{name} holds {n} {np.dtype(dtype).name} samples in each pixel "
            f"(axes {axes!r}). mtrack analyses one intensity per pixel and does "
            "not choose among them."
        )
    if "C" in axes:
        message += (
            " This file also has a separate channel axis, so mtrack cannot "
            "relabel the samples as channels. If this file is all you have, "
            "export the one channel you want as a greyscale TIFF (Fiji: Image "
            "> Color > Split Channels) and load that."
        )
    else:
        chosen = axes.replace("S", "C")
        unlabelled = [axis for axis in chosen if axis in "QI"]
        if "T" not in chosen and len(unlabelled) == 1:
            chosen = chosen.replace(unlabelled[0], "T")
        colour = np.dtype(dtype).itemsize == 1 and n in (3, 4)
        which = (
            "channel 0 (red), 1 (green) or 2 (blue)"
            if colour
            else f"a channel from 0 to {n - 1}"
        )
        message += (
            f" If this is all you have, give axes {chosen} and {which}, counted from 0."
        )
    # tifffile labels a single unlabelled 3- or 4-plane image as colour. A
    # file with another unlabelled axis (I or Q: several pages) is not that
    # image, and reading its samples as time would leave that axis unresolved.
    if "T" not in axes and n in (3, 4) and not any(axis in "IQ" for axis in axes):
        as_time = axes.replace("S", "T")
        message += (
            f" If these {n} samples are really timepoints that the "
            "writer stored as colour (tifffile does this to an unlabelled 3- or "
            f"4-plane stack), give axes {as_time} instead."
        )
    return message


def _sample_plane(array: np.ndarray, axis: int, index: int) -> np.ndarray:
    """A view of one sample along ``axis``, without the copy ``take`` makes."""
    selector: list[Any] = [slice(None)] * array.ndim
    selector[axis] = index
    return array[tuple(selector)]


def _colour_sample_count(n_samples: int) -> int:
    """How many leading samples carry intensity. RGBA's fourth is opacity."""
    return 3 if n_samples == 4 else n_samples


def _samples_identical(array: np.ndarray, axis: int) -> bool:
    """True when every colour sample along ``axis`` equals the first, exactly."""
    first = _sample_plane(array, axis, 0)
    return all(
        np.array_equal(first, _sample_plane(array, axis, k))
        for k in range(1, _colour_sample_count(array.shape[axis]))
    )


def _video_to_grey(frames: np.ndarray, name: str) -> np.ndarray:
    """Reduce decoded ``(T, Y, X, S)`` frames to ``(T, Y, X)``. For equal RGB samples
    return the first sample exactly. Otherwise warn that Rec. 709 luminance conversion
    combines the colour samples and name the single-channel alternative.
    """
    if _samples_identical(frames, -1):
        return frames[..., 0]
    if _colour_sample_count(frames.shape[-1]) != 3:
        raise ValueError(
            f"{name}: decoded video has {frames.shape[-1]} samples per pixel that "
            "differ, which is neither greyscale nor RGB. Convert it to a "
            "greyscale TIFF first."
        )
    colour = frames[..., :3]
    largest = max(int(np.max(np.ptp(frame, axis=-1))) for frame in colour)
    warnings.warn(
        f"{name} is colour video: its red, green and blue samples differ (by up "
        f"to {largest} grey levels). A video has no channel axis to select from, "
        "so each frame was converted to luminance (0.2125 R + 0.7154 G + "
        "0.0721 B). For a single-colour lookup table that only rescales "
        "intensity, but a multi-colour merge mixes fluorophores into one "
        "signal. To track one fluorophore, load the original TIFF with "
        "channel=, or split the video's channels (Fiji: Image > Color > Split "
        "Channels) and save the one you want as a greyscale TIFF.",
        UserWarning,
        stacklevel=4,
    )
    # Frame by frame into float32, so the luminance never exists as a whole
    # float64 movie next to the decoded frames.
    weights = np.array([0.2125, 0.7154, 0.0721], dtype=np.float64)
    grey = np.empty(colour.shape[:-1], dtype=np.float32)
    for index, frame in enumerate(colour):
        grey[index] = frame @ weights
    return grey


def _refuse_missing_axis_request(axes: str, channel: int, z: str | int) -> None:
    """Refuse a channel or Z request for a file without that axis.

    ``axes`` is the file's whole axis string, so the message names the axes
    the user can see, not the ones left after a selection.
    """
    if "C" not in axes and channel != 0:
        raise ValueError(
            f"No channel {channel}: this file has one channel (axes {axes}). "
            "Leave the channel out, or give axes with a C."
        )
    if "Z" not in axes and z != "max":
        raise ValueError(
            f"This file has no z axis (axes {axes}), so z={z} does not apply. "
            "Leave z out, or give axes with a Z."
        )


def _projects_by_frame(array: np.ndarray, axes: str) -> bool:
    """Whether :func:`_project_z_by_frame` gives the whole-array values here.

    It needs exactly T, Z, Y and X. numpy sums along Z pairwise when Z is the
    innermost axis it iterates, and in order otherwise; a time point taken
    from an array whose T is innermost leaves Z innermost, which changes the
    rounding of a float mean. A TIFF stores Y and X innermost, so every TIFF
    load qualifies.
    """
    if set(axes) != set("TZYX") or len(axes) != 4:
        return False
    strides = [abs(int(array.strides[axes.index(axis)])) for axis in "TZYX"]
    return strides[0] > min(strides[1:])


def _project_z_by_frame(array: np.ndarray, axes: str, z: str) -> np.ndarray:
    """Project Z one time point at a time into a float32 ``(T, Y, X)`` movie.

    Projecting the whole array at once made a second movie beside the
    planes: a float64 mean of a uint8 stack is eight times its size, and an
    8-bit 200 x 2 x 1024 x 1024 stack peaked at 3.3 GB. Each time point
    reduces with numpy's own ``max`` or ``mean``, so the values match a
    whole-array projection converted to float32 (:func:`_projects_by_frame`).
    """
    view = np.transpose(array, [axes.index(axis) for axis in "TZYX"])
    out = np.empty((view.shape[0], view.shape[2], view.shape[3]), dtype=np.float32)
    for index, planes in enumerate(view):
        out[index] = planes.max(axis=0) if z == "max" else planes.mean(axis=0)
    return out


def _reduce_to_tyx(
    array: np.ndarray,
    axes: str,
    channel: int,
    z: str | int,
    name: str = "this array",
) -> np.ndarray:
    """Select declared C/Z/S axes and reduce only an unambiguous movie.

    ``axes`` is a tifffile-style axis string such as ``"TZCYX"``. After the
    caller's C/Z/S policies are applied, the only valid remaining axes are YX
    or one each of T/Y/X. Position, repeat, scene and unknown Q axes are never
    concatenated into time.

    Channels are selected (never averaged — the channels of a two-colour movie
    are different fluorophores). A colour-sample axis ``S`` with more than one
    sample is refused, whether its samples are equal (a grey rendering) or
    differ (a merge): either way it holds display values, see
    :func:`_colour_export_message`. Relabelling ``S`` as ``C`` and choosing a
    channel is the explicit route. Z is projected because a comet that drifts
    through focus should still be tracked; the projection mode is the caller's
    choice.
    """
    axes = axes.upper()
    if len(axes) != array.ndim:
        raise ValueError(
            f"Cannot interpret axes {axes!r}: it has {len(axes)} labels for "
            f"an array with {array.ndim} dimensions"
        )

    repeated = sorted(
        axis for axis in set(axes) if axis != "Q" and axes.count(axis) > 1
    )
    if repeated:
        raise ValueError(
            f"Cannot interpret axes {axes!r}: repeated axis label(s) "
            f"{', '.join(repeated)}; only Q may repeat"
        )
    if axes.count("Y") != 1 or axes.count("X") != 1:
        raise ValueError(
            f"Cannot interpret axes {axes!r}: exactly one Y and one X are required"
        )
    _refuse_missing_axis_request(axes, channel, z)

    # A colour-sample axis is accepted only when it holds a single sample.
    if "S" in axes:
        n_samples = int(array.shape[axes.index("S")])
        if n_samples != 1:
            raise ValueError(_colour_export_message(name, axes, n_samples, array.dtype))
        array = _sample_plane(array, axes.index("S"), 0)
        axes = axes.replace("S", "")

    if "C" in axes:
        c_ax = axes.index("C")
        n_c = array.shape[c_ax]
        if not 0 <= channel < n_c:
            raise ValueError(_out_of_range("channel", channel, n_c))
        array = array.take(channel, axis=c_ax)
        axes = axes.replace("C", "")

    if "Z" in axes:
        z_ax = axes.index("Z")
        n_z = array.shape[z_ax]
        if isinstance(z, (int, np.integer)) and not isinstance(z, bool):
            idx = int(z)
            if not 0 <= idx < n_z:
                raise ValueError(_out_of_range("z", idx, n_z))
            array = array.take(idx, axis=z_ax)
            axes = axes.replace("Z", "")
        elif z in ("max", "mean") and _projects_by_frame(array, axes):
            array = _project_z_by_frame(array, axes, z)
            axes = "TYX"
        elif z == "max":
            array = array.max(axis=z_ax)
            axes = axes.replace("Z", "")
        elif z == "mean":
            array = array.mean(axis=z_ax)
            axes = axes.replace("Z", "")
        elif z == "middle":
            array = array.take(n_z // 2, axis=z_ax)
            axes = axes.replace("Z", "")
        else:
            raise ValueError(f"z must be 'max', 'mean', 'middle' or an int; got {z!r}")

    _assert_single_movie_axes(axes)

    if "T" in axes:
        array = np.transpose(
            array, [axes.index("T"), axes.index("Y"), axes.index("X")]
        )
    else:
        array = np.transpose(array, [axes.index("Y"), axes.index("X")])
        array = array[None, ...]
    return array


def _normalise_frame_range(
    frame_range: Optional[Sequence[int] | slice | range],
) -> tuple[Optional[slice], Optional[list[int]]]:
    if frame_range is None:
        return None, None
    if isinstance(frame_range, slice):
        sl = frame_range
    elif isinstance(frame_range, range):
        sl = slice(frame_range.start, frame_range.stop, frame_range.step)
    else:
        try:
            vals = list(frame_range)
        except TypeError as exc:
            raise ValueError(
                "frame_range must be a slice, a range, (start, stop) or "
                f"(start, stop, step); got {frame_range!r}"
            ) from exc
        if len(vals) == 2:
            sl = slice(vals[0], vals[1])
        elif len(vals) == 3:
            sl = slice(vals[0], vals[1], vals[2])
        else:
            raise ValueError(
                "frame_range must be a slice, a range, (start, stop) or "
                f"(start, stop, step); got {frame_range!r}"
            )

    def index(value: Any, name: str) -> Optional[int]:
        if value is None:
            return None
        if isinstance(value, (bool, np.bool_)) or not isinstance(
            value, (int, np.integer)
        ):
            raise ValueError(
                f"frame_range {name} must be an integer or None; got {value!r}"
            )
        integer = int(value)
        if abs(integer) > MAX_SAFE_INTEGER:
            raise ValueError(
                f"frame_range {name} must be a safe integer or None; "
                f"got {_safe_value_repr(value)}"
            )
        return integer

    sl = slice(index(sl.start, "start"), index(sl.stop, "stop"), index(sl.step, "step"))
    # A negative step loads the frames in reverse while `frame_interval_s` stays
    # positive, so time runs backwards and nothing in the result says so. Growth
    # reads as shrinkage, every velocity points the wrong way, and the numbers
    # are self-consistent enough that no QC flag fires. There is no acquisition
    # this describes, so it is refused rather than recorded.
    if sl.step is not None and sl.step <= 0:
        raise ValueError(
            f"frame_range {frame_range!r} has step {sl.step}, which would load "
            "frames in reverse or not at all. Time order is what makes a comet "
            "track a measurement; reverse the analysis, not the movie."
        )
    return sl, [sl.start, sl.stop, sl.step]


def _frame_indices(
    n_frames: int, frame_range: Optional[Sequence[int] | slice | range]
) -> tuple[list[int], Optional[list[int]]]:
    """Resolve a frame range without allocating an ``arange(n_frames)`` array."""
    sl, record = _normalise_frame_range(frame_range)
    if sl is None:
        return list(range(n_frames)), None
    indices = list(range(n_frames)[sl])
    if not indices:
        raise ValueError(f"frame_range {frame_range!r} selected zero frames")
    return indices, record


def _apply_frame_range(
    array: np.ndarray, frame_range: Optional[Sequence[int] | slice | range]
) -> tuple[np.ndarray, Optional[list[int]]]:
    sl, record = _normalise_frame_range(frame_range)
    if sl is None:
        return array, None
    out = array[sl]
    if out.shape[0] == 0:
        raise ValueError(f"frame_range {frame_range!r} selected zero frames")
    return out, record


# --------------------------------------------------------------------------
# loaders
# --------------------------------------------------------------------------


def _ome_other_files(ome_xml: str, own_name: str) -> list[str]:
    """File names an OME-XML header says hold some of this movie's planes.

    OME lets one file's header list planes stored in sibling files, each named
    by a ``<UUID FileName=...>`` element. A name is this file when it matches
    the file's own name or carries this file's UUID; every other name is a
    different file. A header that cannot be parsed safely (a DTD, or XML that
    is not well formed) is refused, because it could name other files that a
    tolerant reader would then skip.
    """
    unsafe = (
        "declares a DTD, which valid OME-XML never does"
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", ome_xml, re.IGNORECASE)
        else None
    )
    root_uuid: Optional[str]
    if unsafe is None and len(ome_xml) > _MAX_OME_XML_BYTES:
        # Too large to parse into a tree here; the UUID elements are found by
        # pattern instead, holding one match at a time. No scan may cross a
        # '<': a well-formed tag cannot contain one, and a pattern that could
        # would restart at every '<OME' and rescan to the next '>', which
        # took time in the square of the header's length (80 KB, 6.4 s).
        root_match = re.search(
            r"<(?:[A-Za-z_][\w.-]*:)?OME\b[^<>]*?\bUUID\s*=\s*"
            r"(?:\"([^\"<>]*)\"|'([^'<>]*)')",
            ome_xml,
        )
        root_uuid = (
            next(value for value in root_match.groups() if value is not None)
            if root_match else None
        )
        references = []
        for match in re.finditer(
            r"<(?:[A-Za-z_][\w.-]*:)?UUID\b([^<>]*)>([^<]*)<", ome_xml
        ):
            name = re.search(
                r"\bFileName\s*=\s*(?:\"([^\"<>]*)\"|'([^'<>]*)')", match.group(1)
            )
            if name is not None:
                file_name = next(value for value in name.groups() if value is not None)
                references.append((file_name, match.group(2).strip()))
    else:
        root = None
        if unsafe is None:
            with warnings.catch_warnings():
                # The calibration reader warns about the same header later.
                warnings.simplefilter("ignore")
                root = _parse_xml_safely(ome_xml)
            if root is None:
                unsafe = "is not well-formed XML"
        if root is None:
            # A header that cannot be read safely may still place planes in
            # other files; loading the local planes alone would analyse part
            # of the movie under the whole movie's name.
            raise ValueError(
                f"{own_name}: its OME-XML header {unsafe}, so mtrack cannot "
                "check whether some planes are stored in other files. Save the "
                "movie again as one TIFF (Fiji: File > Save As > Tiff) and load "
                "that file."
            )
        root_uuid = root.attrib.get("UUID")
        references = [
            (element.attrib["FileName"], (element.text or "").strip())
            for element in root.iter()
            if isinstance(element.tag, str)
            and element.tag.rsplit("}", 1)[-1] == "UUID"
            and "FileName" in element.attrib
        ]
    own = own_name.lower()
    local_ids = {root_uuid} | {
        uuid for name, uuid in references if name.lower() == own
    }
    local_ids.discard(None)
    local_ids.discard("")
    return sorted({
        name for name, uuid in references
        if name.lower() != own and uuid not in local_ids
    })


#: A refusal quotes at most this many file names from a TIFF's metadata, each
#: cut to this many characters: the names are the file's own text.
_QUOTED_NAMES = 3
_QUOTED_NAME_CHARS = 80


def _quoted_file_names(names: Sequence[str]) -> str:
    """Quote the first few names, each capped, and count the rest."""
    quoted = [
        repr(name if len(name) <= _QUOTED_NAME_CHARS
             else name[:_QUOTED_NAME_CHARS - 3] + "...")
        for name in names[:_QUOTED_NAMES]
    ]
    if len(names) > _QUOTED_NAMES:
        quoted.append(f"and {len(names) - _QUOTED_NAMES} more")
    return ", ".join(quoted)


def _refuse_other_tiff_files(tif: Any, series: Any, path: Path) -> None:
    """Refuse a TIFF whose planes would be read from files the caller did not name.

    OME-XML can point at sibling files, and Micro-Manager and NDTiff headers
    make tifffile gather planes from other files in the folder. The result
    records only the named file as its source, so pixels from anywhere else
    would be analysed under the wrong name.
    """
    others: set[str] = set()
    if tif.is_ome and tif.ome_metadata:
        others.update(_ome_other_files(tif.ome_metadata, path.name))
    for page in series.pages:
        parent = getattr(page, "parent", tif) if page is not None else tif
        if parent is not tif:
            others.add(str(getattr(parent, "filename", parent)))
    if others:
        listed = _quoted_file_names(sorted(others))
        raise ValueError(
            f"{path.name}: its metadata says some planes are stored in other "
            f"files ({listed}). mtrack reads only the file you name and does "
            "not open those. Save the movie as one TIFF and load that file."
        )


def _refuse_inflated_tiff(path: Path, decoded_bytes: int) -> None:
    """Refuse a decode the file's own size cannot account for."""
    file_bytes = max(1, path.stat().st_size)
    if (
        decoded_bytes > _MAX_UNSAFE_TIFF_MATERIALIZE_BYTES
        and decoded_bytes > file_bytes * _MAX_TIFF_DECODE_RATIO
    ):
        raise ValueError(
            f"{path.name}: the TIFF header declares "
            f"{decoded_bytes / (1 << 20):.1f} MiB of pixels in a "
            f"{file_bytes:,}-byte file, {decoded_bytes / file_bytes:,.0f} times "
            "its size. No microscope codec compresses better than "
            f"{_MAX_TIFF_DECODE_RATIO}:1, so the header is wrong or the file is "
            "damaged. mtrack refuses it rather than allocate that memory."
        )


def _decode_budget() -> tuple[Optional[int], str]:
    """Bytes one movie load may decode, and where that number came from.

    ``MTRACK_MAX_DECODE_BYTES`` when it is set; otherwise this machine's
    physical memory, because a load larger than that cannot finish without
    swapping the machine to a standstill. The ratio check in
    :func:`_refuse_inflated_tiff` still applies under either budget. Where
    physical memory cannot be read (``os.sysconf`` does not exist on Windows,
    and a container can refuse the query) there is no budget, and only that
    ratio check stands between a TIFF header and the allocation it declares.
    """
    configured = _positive_bytes_from_env(DECODE_BUDGET_ENV)
    if configured is not None:
        return configured, DECODE_BUDGET_ENV
    try:
        pages = int(os.sysconf("SC_PHYS_PAGES"))
        page_size = int(os.sysconf("SC_PAGE_SIZE"))
    except (AttributeError, OSError, ValueError):
        return None, "no budget: physical memory could not be read"
    if pages <= 0 or page_size <= 0:
        return None, "no budget: physical memory could not be read"
    return pages * page_size, "this machine's physical memory"


def _describe_bytes(count: int) -> str:
    if count >= 1 << 30:
        return f"{count:,} bytes ({count / (1 << 30):.1f} GiB)"
    if count >= 1 << 20:
        return f"{count:,} bytes ({count / (1 << 20):.1f} MiB)"
    return f"{count:,} bytes"


class DecodeBudgetExceeded(ValueError):
    """A load would decode more than the decode budget allows."""


def _refuse_over_decode_budget(
    name: str,
    decoded_bytes: int,
    working_bytes: int,
    *,
    advice: Optional[str] = None,
    subject: str = "this movie",
    working_copy: str = "the float32 copy mtrack analyses",
) -> None:
    """Refuse a load whose decoded pixels plus float32 copy exceed the budget.

    ``decoded_bytes`` is what the reader allocates in the file's own dtype and
    ``working_bytes`` the float32 ``(T, Y, X)`` copy :func:`load_movie` makes
    from it; both are alive at once at the end of the load. ``advice``
    replaces the default remedy where fewer frames would not help;
    ``subject`` and ``working_copy`` name what is loaded and its second copy
    for a reader other than :func:`load_movie`.
    """
    budget, source = _decode_budget()
    needed = int(decoded_bytes) + int(working_bytes)
    if budget is None or needed <= budget:
        return
    remedy = advice or (
        "Load fewer frames (--max-frames or --frames, frame_range in Python), "
        f"crop or bin the movie, or raise {DECODE_BUDGET_ENV} on a machine "
        "with more memory."
    )
    raise DecodeBudgetExceeded(
        f"{name}: loading {subject} needs {_describe_bytes(needed)}: "
        f"{_describe_bytes(int(decoded_bytes))} of decoded pixels plus "
        f"{_describe_bytes(int(working_bytes))} for {working_copy}. The "
        f"decode budget is {_describe_bytes(budget)}, from {source}. {remedy}"
    )


def _is_memory_mapped(array: np.ndarray) -> bool:
    base: Any = array
    while base is not None:
        if isinstance(base, (np.memmap, mmap.mmap)):
            return True
        base = getattr(base, "base", None)
    return False


@contextmanager
def _open_tiff(path: Path) -> Iterator[Any]:
    """Open a TIFF from that file alone, with a plain refusal for a non-TIFF.

    ``_multifile=False`` stops tifffile opening files an OME header names;
    :func:`_refuse_other_tiff_files` then refuses the movie instead of quietly
    reading a different layout from this one file. tifffile's own refusal
    quotes the file's first bytes (``header=b'This'``); this one names no
    content. A file tifffile cannot open is an answer (kind ``unreadable``):
    the person must name another file.
    """
    import tifffile

    try:
        handle = tifffile.TiffFile(path, _multifile=False)
    except PermissionError:
        raise _no_permission_answer(path) from None
    except tifffile.TiffFileError as exc:
        try:
            empty = path.stat().st_size == 0
        except OSError:
            empty = False
        if empty:
            raise _empty_file_answer(path) from None
        from ._microscope import file_label

        raise MovieAnswer(
            f"{file_label(path.name)} is not a TIFF image: it does not start with a TIFF "
            "header, or the header is damaged. Check that the path names the "
            "file you meant, or export the movie again as TIFF (Fiji: File > "
            "Save As > Tiff).",
            kind="unreadable",
        ) from exc
    with handle as tif:
        yield tif


def _no_permission_answer(path: Path) -> MovieAnswer:
    """The answer for a file the system does not let this user read."""
    from ._microscope import file_label

    return MovieAnswer(
        f"{file_label(path.name)} cannot be opened: the system does not let this "
        "user read it. Give this user read permission on the file, or share its "
        "folder with the app that runs mtrack, and try again.",
        kind="unreadable",
    )


def _empty_file_answer(path: Path) -> MovieAnswer:
    from ._microscope import file_label

    return MovieAnswer(
        f"{file_label(path.name)} is empty (0 bytes), so it holds no image. Check that the "
        "path names the file you meant.",
        kind="unreadable",
    )


def _open_npy(path: Path) -> np.ndarray:
    """Memory-map a .npy array, or an answer when the file is not one.

    ``np.load`` validates the header and, with pickles refused, reads no
    Python objects; a file it cannot read is an answer (kind ``unreadable``).
    """
    try:
        return np.load(path, allow_pickle=False, mmap_mode="r")
    except PermissionError:
        raise _no_permission_answer(path) from None
    except (ValueError, EOFError) as exc:
        try:
            empty = path.stat().st_size == 0
        except OSError:
            empty = False
        if empty:
            raise _empty_file_answer(path) from None
        from ._microscope import file_label

        raise MovieAnswer(
            f"{file_label(path.name)} is not a readable NumPy .npy array: it does not start "
            "with a NumPy array header, the header is damaged, or the array "
            "holds Python objects, which mtrack does not load. Check that the "
            "path names the file you meant, or save the movie with numpy.save "
            "as a numeric array.",
            kind="unreadable",
        ) from exc


def _read_whole_tiff(path: str | os.PathLike[str]) -> np.ndarray:
    """Read the first series of a TIFF from that file alone, within the size bound.

    The checks :func:`load_movie` applies to a movie, for TIFF readers that want
    the whole array: no planes from other files, and no decode the file's size
    cannot account for.
    """
    path = Path(path)
    with _open_tiff(path) as tif:
        series = tif.series[0]
        _refuse_other_tiff_files(tif, series, path)
        elements = math.prod(int(value) for value in series.shape)
        decoded = elements * int(np.dtype(series.dtype).itemsize)
        _refuse_inflated_tiff(path, decoded)
        # The caller stacks these planes and load_movie copies them to float32.
        _refuse_over_decode_budget(path.name, decoded, elements * 4)
        return series.asarray()


def _plane_selection(
    axes: str,
    shape: tuple[int, ...],
    channel: int,
    z: str | int,
    frame_range: Optional[Sequence[int] | slice | range],
) -> tuple[list[Any], str, str | int, Optional[list[int]], Optional[list[int]]]:
    """Which planes of a series one movie load needs, before any are read.

    Returns one selector per axis (an int drops the axis, a list of indices
    keeps it, ``None`` keeps all of it), the axes left after the int
    selectors, the ``z`` policy :func:`_reduce_to_tyx` still applies, the
    selected time indices and the frame-range record. A channel is one plane
    of C; ``z`` given as an index or ``"middle"`` is one plane of Z; ``"max"``
    and ``"mean"`` need every Z plane. Out-of-range requests are refused with
    the messages :func:`_reduce_to_tyx` gives.
    """
    _refuse_missing_axis_request(axes, channel, z)
    selectors: list[Any] = [None] * len(axes)
    z_after: str | int = z
    t_indices: Optional[list[int]] = None
    record: Optional[list[int]] = None
    if "C" in axes:
        n_c = int(shape[axes.index("C")])
        if not 0 <= channel < n_c:
            raise ValueError(_out_of_range("channel", channel, n_c))
        selectors[axes.index("C")] = int(channel)
    if "Z" in axes:
        n_z = int(shape[axes.index("Z")])
        if isinstance(z, (int, np.integer)) and not isinstance(z, bool):
            if not 0 <= int(z) < n_z:
                raise ValueError(_out_of_range("z", int(z), n_z))
            selectors[axes.index("Z")] = int(z)
            z_after = "max"
        elif z == "middle":
            selectors[axes.index("Z")] = n_z // 2
            z_after = "max"
    if "T" in axes and frame_range is not None:
        t_indices, record = _frame_indices(int(shape[axes.index("T")]), frame_range)
        selectors[axes.index("T")] = t_indices
    remaining = "".join(
        axis for axis, selector in zip(axes, selectors)
        if not isinstance(selector, int)
    )
    return selectors, remaining, z_after, t_indices, record


def _selected_shape(shape: Sequence[int], selectors: Sequence[Any]) -> tuple[int, ...]:
    """Shape of the planes the selectors keep, int-selected axes removed."""
    kept: list[int] = []
    for size, selector in zip(shape, selectors):
        if selector is None:
            kept.append(int(size))
        elif not isinstance(selector, int):
            kept.append(len(selector))
    return tuple(kept)


def _page_per_plane_lead(series: Any, shape: tuple[int, ...]) -> Optional[int]:
    """Number of leading axes indexed by page, when each page holds one plane.

    tifffile's ``key`` indexes the series' pages in order, so for a series
    whose pages are its planes in row-major order of the leading axes (an
    ImageJ hyperstack, an OME-TIFF, a page-per-frame stack), a plane's page is
    the flat index of its leading coordinates. A MetaMorph ``.stk`` or a
    Fiji stack over 4 GiB keeps every plane in one IFD and does not qualify.
    """
    pages = getattr(series, "pages", None)
    keyframe = getattr(series, "keyframe", None)
    if pages is None or keyframe is None or len(pages) < 2:
        return None
    page_shape = tuple(int(value) for value in keyframe.shape)
    lead = len(shape) - len(page_shape)
    if lead < 1 or shape[lead:] != page_shape:
        return None
    if math.prod(shape[:lead]) != len(pages):
        return None
    return lead


def _basic_index(selector: Any) -> Any:
    """One axis's selector as basic indexing, which numpy answers with a view.

    A list of indices is always an arithmetic run with a positive step
    (:func:`_frame_indices`), so a slice selects the same frames.
    """
    if selector is None:
        return slice(None)
    if isinstance(selector, int):
        return selector
    if len(selector) == 1:
        return slice(selector[0], selector[0] + 1)
    return slice(selector[0], selector[-1] + 1, selector[1] - selector[0])


def _working_bytes(
    axes: str, kept: Sequence[int], projecting: bool
) -> tuple[int, str]:
    """The float32 movie a load makes, plus one plane of a Z projection.

    :func:`_reduce_to_tyx` projects Z one time point at a time into the
    float32 movie, so a projection adds one (Y, X) plane, at most 8 bytes a
    pixel (a float64 mean), not a second whole movie.
    """
    t_y_x = y_x = 1
    for axis, size in zip(axes, kept):
        if axis in "TYX":
            t_y_x *= int(size)
        if axis in "YX":
            y_x *= int(size)
    if projecting:
        return (
            t_y_x * 4 + y_x * 8,
            "the float32 copy mtrack analyses and one plane of its Z projection",
        )
    return t_y_x * 4, "the float32 copy mtrack analyses"


def _resident_bytes(
    axes: str, shape: Sequence[int], selectors: Sequence[Any], itemsize: int
) -> int:
    """Bytes of a memory-mapped series that reading the selected planes touches.

    Reading picks whole rows: one sample of interleaved RGB (``YXC``) still
    reads every byte of each row, so axes after Y count in full.
    """
    y = axes.index("Y")
    total = itemsize
    for index, (size, selector) in enumerate(zip(shape, selectors)):
        if selector is None or index > y:
            total *= int(size)
        elif not isinstance(selector, int):
            total *= len(selector)
    return total


def _read_selected_planes(
    tif: Any,
    series: Any,
    path: Path,
    axes: str,
    shape: tuple[int, ...],
    selectors: list[Any],
    remaining: str,
    projecting: bool,
) -> tuple[Optional[np.ndarray], int]:
    """Read only the selected planes, or return ``(None, 0)`` for the caller.

    Two layouts are read selectively: a page-per-plane series by page index,
    and an uncompressed series stored contiguously (a Fiji stack over 4 GiB, a
    MetaMorph ``.stk``) by memory map and slice. Both are checked against the
    decode budget for the planes selected before any pixel is read; pages are
    also held to the ratio bound, and a memory map to the file's real length.
    A selector inside a page (one sample of an RGB page read as a channel) is
    applied after the page is decoded, and the whole page is counted. The
    second value is the decoded bytes counted against the budget.
    """
    itemsize = int(np.dtype(series.dtype).itemsize)
    working, working_copy = _working_bytes(
        remaining, _selected_shape(shape, selectors), projecting
    )

    lead = _page_per_plane_lead(series, shape)
    if lead is not None:
        index_lists = [
            list(range(int(size))) if selector is None
            else [selector] if isinstance(selector, int)
            else list(selector)
            for size, selector in zip(shape[:lead], selectors[:lead])
        ]
        decoded = (
            math.prod(len(values) for values in index_lists)
            * math.prod(shape[lead:]) * itemsize
        )
        _refuse_inflated_tiff(path, decoded)
        _refuse_over_decode_budget(
            path.name, decoded, working, working_copy=working_copy
        )
        _refuse_absent_planes(series, path, axes, shape, lead, index_lists)
        if all(selector is None for selector in selectors):
            return series.asarray(), decoded
        grids = np.meshgrid(*[np.asarray(values) for values in index_lists], indexing="ij")
        keys = np.ravel_multi_index(
            [grid.ravel() for grid in grids], [int(size) for size in shape[:lead]]
        )
        planes = series.asarray(key=[int(key) for key in keys])
        planes = planes.reshape(
            tuple(len(values) for values in index_lists) + tuple(shape[lead:])
        )
        chosen = tuple(
            0 if isinstance(selector, int) else slice(None)
            for selector in selectors[:lead]
        ) + tuple(_basic_index(selector) for selector in selectors[lead:])
        return planes[chosen], decoded

    offset = getattr(series, "dataoffset", None)
    if offset is None or not getattr(tif.filehandle, "is_file", False):
        return None, 0
    stored = math.prod(shape) * itemsize
    file_bytes = path.stat().st_size
    if int(offset) + stored > file_bytes:
        raise ValueError(
            f"{path.name}: the TIFF header says its pixels end at byte "
            f"{int(offset) + stored:,}, but the file has {file_bytes:,} bytes. "
            "The file is truncated or damaged; copy or export it again."
        )
    mapped = np.memmap(
        path,
        dtype=np.dtype(tif.byteorder + np.dtype(series.dtype).char),
        mode="r",
        offset=int(offset),
        shape=shape,
        order="C",
    )
    view = mapped[tuple(_basic_index(selector) for selector in selectors)]
    # The mapped pages the conversion reads count as decoded pixels: they are
    # resident while the float32 copy is made (a whole 8 GiB stack measured
    # 22 GB peak RSS when only the copy was counted).
    decoded = _resident_bytes(axes, shape, selectors, itemsize)
    _refuse_over_decode_budget(path.name, decoded, working, working_copy=working_copy)
    return view, decoded


def _refuse_absent_planes(
    series: Any,
    path: Path,
    axes: str,
    shape: tuple[int, ...],
    lead: int,
    index_lists: list[list[int]],
) -> None:
    """Refuse a selection that needs a plane the file declares and does not hold.

    An OME-TIFF from an acquisition that stopped early declares more planes
    than its pages hold; tifffile lists the missing ones as None and would
    read them as black frames. A selection inside the part that is there
    loads as usual.
    """
    # A series tifffile builds lazily keeps only its first page and reads the
    # rest from the file, so none of them can be missing.
    stored = getattr(series, "_pages", None)
    if not isinstance(stored, (list, tuple)) or len(stored) != len(series):
        return
    absent = {index for index, page in enumerate(stored) if page is None}
    if not absent:
        return
    grids = np.meshgrid(*[np.asarray(values) for values in index_lists], indexing="ij")
    keys = np.ravel_multi_index(
        [grid.ravel() for grid in grids], [int(size) for size in shape[:lead]]
    )
    if absent.isdisjoint(int(key) for key in keys):
        return
    from ._microscope import file_label

    declared = len(stored)
    text = (
        f"{file_label(path.name)} holds {declared - len(absent)} of the {declared} "
        "planes its header declares, as a file from an acquisition that stopped "
        "early does, and the frames asked for need planes it lacks. mtrack does "
        "not fill them with black frames."
    )
    complete = 0
    if axes[:1] == "T":
        per_time = math.prod(shape[1:lead])
        while complete < shape[0] and absent.isdisjoint(
            range(complete * per_time, (complete + 1) * per_time)
        ):
            complete += 1
    if complete:
        text += (
            f" Time points 0 to {complete - 1} are complete: load them with "
            f"--frames 0:{complete} (frame_range=(0, {complete}) in Python)."
        )
    else:
        text += (
            " Choose frames inside the part that is there with --frames "
            "(frame_range in Python)."
        )
    raise MovieAnswer(text, kind="unreadable")


def _read_tiff_planes(
    tif: Any,
    series: Any,
    path: Path,
    axes: str,
    shape: tuple[int, ...],
    selectors: list[Any],
    remaining: str,
    projecting: bool,
) -> np.ndarray:
    """The selected planes of a tifffile series, each read held to the budget.

    :func:`_read_selected_planes` reads a page-per-plane or contiguous series
    plane by plane. Anything else is a compressed single-block stack, which
    tifffile can only decode whole: the whole series (every axis, every
    position) is then held to the ratio bound and the decode budget before it
    is decoded, and the selection is a view of it. ``_load_tiff`` and the
    ``.lsm`` reader both read through here.
    """
    array, _decoded = _read_selected_planes(
        tif, series, path, axes, shape, selectors, remaining, projecting
    )
    if array is not None:
        return array
    estimated_bytes = math.prod(shape) * int(np.dtype(series.dtype).itemsize)
    working, working_copy = _working_bytes(
        remaining, _selected_shape(shape, selectors), projecting
    )
    _refuse_inflated_tiff(path, estimated_bytes)
    _refuse_over_decode_budget(
        path.name,
        estimated_bytes,
        working,
        working_copy=working_copy,
        advice=(
            "This TIFF stores its planes compressed in one block, which "
            "can only be decoded whole, so a frame range does not "
            "lower this. Save the movie again with one page per plane "
            "(Fiji: File > Save As > Tiff) and load a frame range of "
            f"that, or raise {DECODE_BUDGET_ENV} on a machine with more "
            "memory."
        ),
    )
    return series.asarray()[tuple(_basic_index(selector) for selector in selectors)]


def _interpret_axes(
    name: str,
    raw_axes: str,
    series_shape: tuple[int, ...],
    dtype: Any,
    axes_override: Optional[str],
    imagej_meta: Optional[dict],
) -> tuple[str, str]:
    """The axes one image is read with, and where they came from.

    Applies an axes override, refuses the ambiguous ImageJ Z-or-time
    spelling, a colour image, tifffile's unlabelled ``I`` axis, and any axis
    that cannot become one timeline, all before a pixel is read. Shared by
    TIFF and the microscope formats.
    """
    axes = raw_axes
    if axes_override:
        override = axes_override.upper()
        if len(override) != len(series_shape):
            raise ValueError(
                f"axes={axes_override!r} has {len(override)} entries but the "
                f"array is {len(series_shape)}-dimensional with shape "
                f"{series_shape}"
            )
        axes = override
        axis_interpretation_source = "user"
    else:
        axes, note = _resolve_time_axis(axes, series_shape, imagej_meta)
        axis_interpretation_source = "inferred" if note else "metadata"
        if note:
            warnings.warn(f"{name}: {note}", UserWarning, stacklevel=5)

    # A colour export is refused before anything else is said about its
    # axes: the position, scene and time advice below does not apply to it.
    if "S" in axes and series_shape[axes.index("S")] > 1:
        raise ValueError(_colour_export_message(
            name, axes, series_shape[axes.index("S")], dtype
        ))

    # tifffile's ``I`` means only "generic image sequence": its planes may
    # be timepoints, Z slices, positions, or pages. Refuse the guess before
    # allocating the pixels; an axes override resolves it explicitly.
    if axes.count("I") == 1 and "T" not in axes and set(axes) <= set("IYXCZS"):
        raise _ambiguous_axes(axes, "I")
    if "I" in axes:
        raise ValueError(
            f"{name} does not say whether its {series_shape[axes.index('I')]} "
            "images are time points or z planes. "
            + _axes_advice(
                axes.replace("I", "T"), "for time",
                axes.replace("I", "Z"), "for z planes",
            )
        )
    if axes.count("Q") == 1 and "T" not in axes and set(axes) <= set("QYXCZS"):
        raise _ambiguous_axes(axes, "Q")

    # Refuse unresolved position/repeat/Q axes before allocating the pixel
    # series. C, Z and S have explicit policies below; anything else cannot
    # safely become one timeline.
    _assert_single_movie_axes(
        "".join(axis for axis in axes if axis not in {"C", "Z", "S"}),
        full_axes=axes,
    )
    return axes, axis_interpretation_source


def _tiff_series(
    tif: Any, path: Path, series: Optional[int | str]
) -> tuple[Any, Optional[dict[str, Any]]]:
    """The tifffile series ``series`` names, and its record for ``params.load``.

    An OME-TIFF can hold several images (stage positions, say, after a
    multi-image microscope file is converted), and tifffile lists each as a
    series. Such a file is never opened by a silent pick: without ``series``
    the load fails and lists them, as a microscope file does. A file with one
    series returns no record, so its result is unchanged.
    """
    try:
        found = tif.series
        n_found = len(found)  # tifffile builds the list here
    except RuntimeError as exc:
        # tifffile stops listing a stack with a page of another width
        # ("incompatible keyframe") instead of splitting it.
        raise _odd_page_answer(tif, path, exc) from None
    if n_found == 1:
        if series not in (None, 0):
            raise _one_image_answer(path.name, series)
        return found[0], None
    primary = _primary_tiff_series(found)

    def page_indices(item: Any) -> list[int]:
        return [
            page.index for page in item.pages
            if page is not None and isinstance(getattr(page, "index", None), int)
        ]

    def described(item: Any) -> str:
        page = item.keyframe
        return f"{page.imagelength} x {page.imagewidth} pixels of {np.dtype(item.dtype)}"

    # tifffile splits a plain stack at a page of another size or pixel type:
    # the other pages become one series that skips it, so a frame after the
    # gap would be read one time point early. A thumbnail in the gap is not a
    # frame.
    for item in primary:
        own = page_indices(item)
        if str(getattr(item, "kind", "")) != "generic" or len(own) < 2:
            continue
        gap = set(range(min(own), max(own) + 1)).difference(own)
        for other in primary:
            odd = sorted(gap.intersection(page_indices(other))) if other is not item else []
            if odd:
                from ._microscope import file_label

                raise MovieAnswer(
                    f"{file_label(path.name)}: page {odd[0]} of its {len(tif.pages)} pages "
                    f"(counting from 0) is {described(other)} where the pages around it "
                    f"are {described(item)}. tifffile then splits the stack into images "
                    "that skip each other's pages, and mtrack cannot tell which time point "
                    "each of their frames belongs to, so the stack is refused as damaged. "
                    "Save it again with one page size and pixel type (Fiji: File > Save "
                    "As > Tiff) and load that file.",
                    kind="unreadable",
                )
    if len(primary) == 1:
        if series not in (None, 0):
            raise _one_image_answer(path.name, series)
        return primary[0], None
    images = [
        SimpleNamespace(
            index=index,
            name=str(item.name) if getattr(item, "name", None) else None,
            axes=str(item.axes).upper(),
            shape=tuple(int(value) for value in item.shape),
        )
        for index, item in enumerate(primary)
    ]
    image = _choose_image(path.name, images, series)
    return primary[image.index], {
        "index": int(image.index), "name": image.name, "count": len(images),
    }


def _missing_codec_answer(path: Path, series: Any, exc: BaseException) -> Optional[MovieAnswer]:
    """The answer for a TIFF whose compression needs imagecodecs, or None for another error.

    tifffile decodes LZW, Zstandard and most other compressions only with
    imagecodecs; without it, decoding raises a ValueError in tifffile's words
    below, or an ImportError for a codec it looks for elsewhere. Any route
    that decodes a TIFF's pixels passes its error here.
    """
    compression = getattr(getattr(series, "keyframe", None), "compression", 1)
    if not isinstance(exc, (ImportError, ValueError)) or int(compression) == 1 or (
        isinstance(exc, ValueError) and "requires the 'imagecodecs' package" not in str(exc)
    ):
        return None
    from ._microscope import file_label

    name = getattr(compression, "name", None)
    how = f"compressed with {name}" if name else "compressed"
    return MovieAnswer(
        f"{file_label(path.name)} is {how}, which tifffile decodes with the "
        "imagecodecs package, and imagecodecs is not installed in this Python. "
        "Install it: python -m pip install imagecodecs",
        kind="reader",
    )


def _refuse_odd_page(tif: Any, series: Any, path: Path) -> None:
    """Refuse a plain stack with one page of another size, pixel type, sample count or compression.

    tifffile judges a plain stack uniform from a few of its pages and then
    reads every page with the first page's layout, so one cropped, 8-bit or
    differently compressed page among them would load as a wrong frame. Its
    frames echo the first page's layout and a stored byte count can overstate
    a sound page, so every page's own entry is parsed and compared. Parsing
    reads no pixels, though it roughly doubles the time a long uncompressed
    stack takes to open.
    """
    if str(getattr(series, "kind", "")) not in ("uniform", "generic"):
        return
    key = getattr(series, "keyframe", None)
    if key is None or len(series) < 2:
        return

    def layout(page: Any) -> tuple[int, int, int, np.dtype, int]:
        return (int(page.imagelength), int(page.imagewidth),
                int(getattr(page, "samplesperpixel", 1)), np.dtype(page.dtype),
                int(getattr(page, "compression", 1)))

    expected = layout(key)
    odd = next((page for page in series.pages
                if page is not None and layout(page.aspage()) != expected), None)
    if odd is None:
        return
    from ._microscope import file_label

    found = layout(odd.aspage())
    name_compression = found[4] != expected[4]

    def described(page_layout: tuple[int, int, int, np.dtype, int]) -> str:
        height, width, samples, dtype, compression = page_layout
        each = f" with {samples} samples each" if samples > 1 else ""
        packed = f", {_compression_words(compression)}" if name_compression else ""
        return f"{height} x {width} pixels of {dtype}{each}{packed}"

    raise MovieAnswer(
        f"{file_label(path.name)}: page {odd.index} of its {len(tif.pages)} pages "
        f"(counting from 0) is {described(found)} where page {key.index} is "
        f"{described(expected)}. tifffile would read it with the layout of page "
        f"{key.index}, so the stack is refused as damaged. Save it again with one "
        "page size and pixel type (Fiji: File > Save As > Tiff) and load that file.",
        kind="unreadable",
    )


def _compression_words(code: int) -> str:
    """A TIFF compression code as words: "uncompressed" or "LZW compressed"."""
    import tifffile

    if code == 1:
        return "uncompressed"
    try:
        return f"{tifffile.COMPRESSION(code).name} compressed"
    except ValueError:
        return f"compressed with TIFF code {code}"


def _odd_page_answer(tif: Any, path: Path, exc: BaseException) -> MovieAnswer:
    """The answer for a stack tifffile cannot list, naming its odd page when one is found."""
    from collections import Counter

    from ._microscope import escaped, file_label

    label = file_label(path.name)
    try:
        # The failed listing leaves the pages in frame mode, where a page
        # echoes the first page's size; read each as a page in its own right.
        tif.pages.useframes = False
        layouts = []
        for index in range(len(tif.pages)):
            page = tif.pages[index].aspage()
            layouts.append((int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype)))
    except Exception:  # noqa: BLE001 - the answer then names no page
        layouts = []
    if layouts:
        usual = Counter(layouts).most_common(1)[0][0]
        odd = next((index for index, layout in enumerate(layouts) if layout != usual), None)
        if odd is not None:
            def described(layout: tuple[int, int, np.dtype]) -> str:
                return f"{layout[0]} x {layout[1]} pixels of {layout[2]}"

            return MovieAnswer(
                f"{label}: page {odd} of its {len(layouts)} pages (counting from 0) is "
                f"{described(layouts[odd])} where most pages are {described(usual)}. "
                "tifffile cannot read such a stack, so it is refused as damaged. Save "
                "it again with one page size and pixel type (Fiji: File > Save As > "
                "Tiff) and load that file.",
                kind="unreadable",
            )
    reason = escaped(" ".join(str(exc).split()) or type(exc).__name__, 200)
    return MovieAnswer(
        f"{label} could not be read as a stack of images: tifffile stops with "
        f'"{reason}". Check that the path names the file you meant, or export the '
        "movie again as TIFF (Fiji: File > Save As > Tiff).",
        kind="unreadable",
    )


def _one_image_answer(name: str, series: int | str) -> MovieAnswer:
    from ._microscope import file_label

    return MovieAnswer(
        f"{file_label(name)} holds one image, so series {_series_value(series)} does "
        "not apply. Leave series out, or give 0.",
        kind="no_such_series", n_images=1,
    )


#: Names tifffile gives the auxiliary images of a whole-slide file (an
#: overview, label or macro photograph, a thumbnail); in these kinds the name
#: comes from tifffile, not from the file's author.
_AUXILIARY_SERIES_NAMES = {"Thumbnail", "Label", "Macro", "Map", "Overview"}
_NAMED_AUXILIARY_KINDS = {"svs", "huron", "ndpi", "avs", "qpi", "bif"}
#: NewSubfileType bits: 1 a reduced-resolution copy, 4 a transparency mask.
_TIFF_REDUCED_IMAGE = 1
_TIFF_MASK = 4


def _primary_tiff_series(found: Sequence[Any]) -> list[Any]:
    """The series of a TIFF that are images in their own right.

    A reduced-resolution copy (a thumbnail, a preview, a pyramid level tifffile
    has not folded into its base image), a transparency mask, and the label,
    macro and overview pictures of a whole-slide file describe another image
    in the file, so choosing among them is not choosing an acquisition. A page
    tagged as a reduced copy counts as one only when it is smaller than a
    full-resolution image of the file: a mis-tagged image of full size stays
    a choice. When every series looks auxiliary, all of them are choices.
    """
    def kind(item: Any) -> tuple[int, bool]:
        try:
            subfiletype = int(item.keyframe.subfiletype)
        except Exception:  # noqa: BLE001 - an unreadable tag marks nothing
            subfiletype = 0
        named = (
            str(getattr(item, "kind", "")) in _NAMED_AUXILIARY_KINDS
            and str(getattr(item, "name", "")) in _AUXILIARY_SERIES_NAMES
        )
        return subfiletype, named

    def plane(item: Any) -> tuple[int, int]:
        axes = str(item.axes).upper()
        shape = tuple(int(value) for value in item.shape)
        return (
            shape[axes.index("Y")] if "Y" in axes else 0,
            shape[axes.index("X")] if "X" in axes else 0,
        )

    kinds = [kind(item) for item in found]
    full = [
        plane(item) for item, (subfiletype, named) in zip(found, kinds)
        if not named and not subfiletype & (_TIFF_REDUCED_IMAGE | _TIFF_MASK)
    ]
    largest = max(full, key=lambda yx: yx[0] * yx[1], default=None)

    def auxiliary(item: Any, subfiletype: int, named: bool) -> bool:
        if named or subfiletype & _TIFF_MASK:
            return True
        if subfiletype & _TIFF_REDUCED_IMAGE and largest is not None:
            y, x = plane(item)
            return y <= largest[0] and x <= largest[1] and (y, x) != largest
        return False

    primary = [
        item for item, (subfiletype, named) in zip(found, kinds)
        if not auxiliary(item, subfiletype, named)
    ]
    return primary or list(found)


def _ome_image_for_series(
    tif: Any,
    series: Any,
    path: Path,
    raw_axes: str,
    series_shape: tuple[int, ...],
    *,
    several: bool,
) -> Optional[dict[str, Any]]:
    """The OME ``Pixels`` element that calibrates ``series``, as options for
    :func:`_calib_from_ome`; None when the header does not identify one.

    tifffile builds a series only from an OME Image whose ``TiffData`` names
    pages of this file, and skips an Image without planes, so the n-th series
    need not be the n-th Image. The Image is found by the pages its
    ``TiffData`` elements name, read as tifffile reads them: an Image names
    at most its own SizeZ x SizeC x SizeT pages, and a UUID names this file
    when it is the root's or the header pairs it with this file's name.
    Exactly one Image may name any page of the series, and it must name all
    of them. A header with one Image calibrates the file's one series
    unchanged.
    """
    import bisect

    with warnings.catch_warnings():
        # _calib_from_ome warns about an unreadable header itself.
        warnings.simplefilter("ignore")
        root = _parse_xml_safely(tif.ome_metadata)
    if root is None:
        return {}

    def local(tag: Any) -> str:
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    pixels = [element for element in root.iter() if local(element.tag) == "Pixels"]
    if len(pixels) <= 1 and not several:
        return {}
    planes: list[int] = []
    for page in series.pages:
        if page is None:
            continue
        index = getattr(page, "index", None)
        if not isinstance(index, int) or getattr(page, "parent", tif) is not tif:
            planes = []
            break
        planes.append(index)
    planes = sorted(set(planes))
    n_pages = len(tif.pages)
    own = path.name.lower()
    # A UUID names this file when it is the root's, or when the header pairs it
    # with this file's name anywhere, as _ome_other_files and tifffile read it.
    local_ids = {(root.attrib.get("UUID") or "").strip()} | {
        (element.text or "").strip() for element in root.iter()
        if local(element.tag) == "UUID" and (element.attrib.get("FileName") or "").lower() == own
    }
    local_ids.discard("")

    def pages_named(element: Any) -> Optional[list[tuple[int, int]]]:
        """Half-open page ranges this Pixels' TiffData name in this file."""
        ranges = []
        try:
            # tifffile gives an Image no more pages than it has planes.
            n_planes = math.prod(
                int(element.attrib.get(size, 1)) for size in ("SizeZ", "SizeC", "SizeT")
            )
        except ValueError:
            return None
        for data in element:
            if local(data.tag) != "TiffData":
                continue
            attrib = data.attrib
            try:
                first = int(attrib.get("IFD", 0))
                count = int(attrib.get("NumPlanes", 1 if "IFD" in attrib else 0))
                count = int(attrib.get("PlaneCount", count))
            except ValueError:
                return None
            if first < 0 or count < 0:
                return None
            uuid = next((child for child in data if local(child.tag) == "UUID"), None)
            if uuid is not None:
                text = (uuid.text or "").strip()
                if (uuid.attrib.get("FileName") or "").lower() != own and text not in local_ids:
                    continue  # planes stored in another file
            # No count means every page from IFD on, as tifffile reads it.
            ranges.append((first, min(first + (count or n_pages), first + n_planes, n_pages)))
        return ranges

    def covered(ranges: list[tuple[int, int]]) -> set[int]:
        found: set[int] = set()
        for start, stop in ranges:
            found.update(planes[bisect.bisect_left(planes, start):bisect.bisect_left(planes, stop)])
        return found

    match = None
    named = [pages_named(element) for element in pixels]
    if planes and all(ranges is not None for ranges in named):
        touching = [k for k, ranges in enumerate(named) if covered(ranges)]
        if len(touching) == 1 and len(covered(named[touching[0]])) == len(planes):
            match = touching[0]
    if match is None:
        warnings.warn(
            f"{path.name}: its OME-XML header does not say which of its "
            f"{len(pixels)} images holds the planes being loaded, so no pixel size "
            "or frame interval was taken from the file. Pass pixel_size_um / "
            "frame_interval_s explicitly.",
            UserWarning,
            stacklevel=4,
        )
        return None
    return {
        "image": match,
        "expected_shape": {
            letter: series_shape[raw_axes.index(letter)]
            for letter in "TYX" if letter in raw_axes
        },
    }


def _load_tiff(
    path: Path,
    channel: int,
    z: str | int,
    axes_override: Optional[str] = None,
    frame_range: Optional[Sequence[int] | slice | range] = None,
    series: Optional[int | str] = None,
    *,
    keep_stack: bool = False,
) -> tuple[np.ndarray, dict, str, dict[str, Any]]:
    with _open_tiff(path) as tif:
        imagej_meta = tif.imagej_metadata if tif.is_imagej else None
        origin_xy = None
        if imagej_meta and ("xorigin" in imagej_meta or "yorigin" in imagej_meta):
            origin_xy = (imagej_meta.get("xorigin"), imagej_meta.get("yorigin"))
            # tifffile can use the origin to build its series coordinates.
            # Keep an unreadable origin for Results validation, but let the
            # TIFF reader open the pixels and the rest of the calibration.
            for key, value in zip(("xorigin", "yorigin"), origin_xy):
                number = _rat_to_float(value)
                if value is not None and (number is None or not math.isfinite(number)):
                    imagej_meta[key] = 0
        series, chosen = _tiff_series(tif, path, series)
        _refuse_other_tiff_files(tif, series, path)
        _refuse_odd_page(tif, series, path)
        series_shape = tuple(int(value) for value in series.shape)
        raw_axes = series.axes.upper()
        stk_meta = tif.stk_metadata if getattr(tif, "is_stk", False) else None

        axes, axis_interpretation_source = _interpret_axes(
            path.name, raw_axes, series_shape, series.dtype, axes_override, imagej_meta
        )

        dtype = str(series.dtype)
        # Select the requested frames, channel and Z plane before reading, so
        # a frame range of a stack larger than memory reads only those frames.
        selectors, remaining, z_after, t_indices, frame_range_used = _plane_selection(
            axes, series_shape, channel, z, frame_range
        )
        if keep_stack:
            # ImageJ uses C-fastest pages within each Z slice and time point.
            # Full export retains the original channel numbering for saved ROIs.
            selectors, remaining = [None] * len(axes), axes
        channel_after = 0 if "C" in axes else channel
        projecting = not keep_stack and "Z" in remaining and z_after in ("max", "mean")
        try:
            array = _read_tiff_planes(
                tif, series, path, axes, series_shape, selectors, remaining, projecting
            )
        except (MovieAnswer, DecodeBudgetExceeded):
            raise
        except (ImportError, ValueError) as exc:
            answer = _missing_codec_answer(path, series, exc)
            if answer is None:
                raise
            raise answer from None
        reduce_axes = remaining

        meta: dict[str, Any] = {}
        # True when the OME header cannot say which of its images this is: the
        # file then gives no calibration at all, as an uncalibrated TIFF.
        withheld = False
        if tif.is_ome and tif.ome_metadata:
            selected_z = selectors[axes.index("Z")] if "Z" in axes else None
            image_options = _ome_image_for_series(
                tif, series, path, raw_axes, series_shape, several=chosen is not None
            )
            if image_options is None:
                withheld = True
            else:
                meta.update(_calib_from_ome(
                    tif.ome_metadata,
                    channel=channel,
                    z=z if selected_z is None else selected_z,
                    include_z=keep_stack,
                    **image_options,
                ))
        # A file with a thumbnail or another image keeps the resolution tags of
        # this series on its own first page, not necessarily on the file's.
        first_page = series.pages[0] if len(tif.series) > 1 else None
        if tif.is_imagej and not withheld:
            # ImageJ values win over OME when both exist: a file that has been
            # through ImageJ carries the scale the user actually set there.
            meta.update(_calib_from_imagej(tif, first_page, include_z=keep_stack))
        elif not meta and not withheld:
            meta.update(_calib_from_imagej(tif, first_page, include_z=keep_stack))
        if stk_meta:
            meta.update(_stk_calibration(stk_meta))
        if origin_xy is not None:
            meta["imagej_origin_xy"] = origin_xy
        if keep_stack:
            return _as_tzcyx(array, axes, path.name), meta, dtype, {}
    reduced = _reduce_to_tyx(array, reduce_axes, channel_after, z_after, path.name)
    if _is_memory_mapped(reduced):
        # A memory-mapped view would leave the movie read-only and the file
        # open; this is the float32 copy load_movie would otherwise make.
        reduced = np.array(reduced, dtype=np.float32, order="C")
    source_n_frames = (
        series_shape[axes.index("T")] if "T" in axes else int(reduced.shape[0])
    )
    return reduced, meta, dtype, {
        "raw_axes": raw_axes,
        "effective_axes": axes,
        "axis_interpretation_source": axis_interpretation_source,
        "source_n_frames": int(source_n_frames),
        "source_frame_indices": t_indices,
        "source_z_index": _source_z_index(axes, series_shape, z),
        **_stack_counts(axes, series_shape),
        "frame_range": frame_range_used,
        "frame_range_applied": t_indices is not None,
        "frame_interval_verification": meta.get("frame_interval_verification"),
        **({"series": chosen} if chosen is not None else {}),
    }


def _as_tzcyx(array: np.ndarray, axes: str, name: str) -> np.ndarray:
    """Arrange the source pixels for ImageJ with no projection or channel selection."""
    if "S" in axes and array.shape[axes.index("S")] == 1:
        array = np.squeeze(array, axis=axes.index("S"))
        axes = axes.replace("S", "")
    if set(axes) - set("TZCYX"):
        raise ValueError(f"{name}: Fiji export needs time, Z, channel and image axes. Found {axes}.")
    for axis in "TZC":
        if axis not in axes:
            axes = axis + axes
            array = array[None, ...]
    return array.transpose(*(axes.index(axis) for axis in "TZCYX"))


def _load_npy(
    path: Path,
    channel: int,
    z: str | int,
    axes_override: Optional[str] = None,
) -> tuple[np.ndarray, dict, str, dict[str, Any]]:
    # Memory-map uncompressed NPY bytes so channel/Z/frame selection happens
    # before the final contiguous float32 copy. ``np.load`` still validates the
    # header and object arrays remain forbidden.
    array = _open_npy(path)
    dtype = str(array.dtype)
    if axes_override is not None:
        axes = axes_override.upper()
        if len(axes) != array.ndim:
            raise ValueError(
                f"axes={axes_override!r} has {len(axes)} entries but the array "
                f"is {array.ndim}-dimensional with shape {array.shape}"
            )
        axis_interpretation_source = "user"
    elif array.ndim == 2:
        axes = "YX"
        axis_interpretation_source = "inferred"
    elif array.ndim in (3, 4):
        raise ValueError(
            f"{path.name}: a {array.ndim}-D .npy array with shape {array.shape} "
            "does not store axis labels. "
            + _axes_advice(
                "TYX" if array.ndim == 3 else "TZYX", "for a time series",
                "ZYX" if array.ndim == 3 else "TCYX",
                "for a volume" if array.ndim == 3 else "for a multi-channel movie",
            )
            + " Give one letter per dimension."
        )
    else:
        raise ValueError(
            f"{path.name}: .npy arrays must be 2-4 dimensional; got shape {array.shape}"
        )
    return _reduce_to_tyx(array, axes, channel, z, path.name), {}, dtype, {
        "raw_axes": None,
        "effective_axes": axes,
        "axis_interpretation_source": axis_interpretation_source,
        "source_z_index": _source_z_index(axes, array.shape, z),
        **_stack_counts(axes, array.shape),
    }


# --------------------------------------------------------------------------
# microscope files
# --------------------------------------------------------------------------


class SeriesName(str):
    """An image name already read from series text, so it is never read again.

    ``name:index:1`` names the image called ``index:1``; once the prefix is
    stripped, the name must not be taken for the prefixed form a second time.
    """


#: The explicit prefixes of series text: ``index:N`` and ``name:TEXT``.
SERIES_INDEX_PREFIX = "index:"
SERIES_NAME_PREFIX = "name:"


def parse_series_text(text: str) -> int | str:
    """Read series text: ``index:N``, ``name:TEXT``, whole digits or a name.

    Whole digits are an index counted from 0, also with leading zeros; any
    other text is an image's name. ``name:`` reaches a name made of digits or
    one that starts with a prefix. Returns an int or a :class:`SeriesName`;
    a malformed prefixed value raises :class:`ValueError`. Fiji titles are
    resolved alongside file names when the images are known.
    """
    if isinstance(text, SeriesName):
        return text
    text = str(text)
    if text.startswith(SERIES_INDEX_PREFIX):
        digits = text[len(SERIES_INDEX_PREFIX):]
        if not (digits.isascii() and digits.isdigit()):
            raise ValueError(
                f"series {_safe_value_repr(text)}: index: takes an index counted "
                "from 0, as in index:0"
            )
        return int(digits)
    if text.startswith(SERIES_NAME_PREFIX):
        name = text[len(SERIES_NAME_PREFIX):]
        if not name.strip():
            raise ValueError("series name: takes the image's name, as in name:1")
        return SeriesName(name)
    if text.isascii() and text.isdigit():
        return int(text)
    if not text.strip():
        raise ValueError("series needs an image index counted from 0 or an image name")
    return SeriesName(text)


def series_text(series: int | str) -> str:
    """A Python series value as command-line text that reads back the same."""
    series = _normalise_series(series)
    if isinstance(series, int) and not isinstance(series, bool):
        return str(int(series))
    return SERIES_NAME_PREFIX + str(series)


def _normalise_series(series: Any) -> Any:
    """A Python series value as load_movie reads it: an int index or a name.

    An int is an index, and so is any other integral value (a NumPy integer,
    say), read as a plain int; a bool is not an index. A str is a name, also
    when it is digits, unless it starts with ``index:`` or ``name:``. Any
    other value is returned for the caller's type check.
    """
    if isinstance(series, SeriesName):
        return series
    if isinstance(series, str):
        if series.startswith((SERIES_INDEX_PREFIX, SERIES_NAME_PREFIX)):
            return parse_series_text(series)
        return SeriesName(series)
    if series is None or isinstance(series, (int, bool, np.bool_)):
        return series
    try:
        return operator.index(series)
    except TypeError:
        return series


def _explicit_name_hint(images: Sequence[Any]) -> str:
    """A sentence on reaching a listed name that series text would misread."""
    from ._microscope import MAX_LISTED_IMAGES, escaped

    for image in images[:MAX_LISTED_IMAGES]:
        name = getattr(image, "name", None)
        if name and (
            (name.isascii() and name.isdigit())
            or name.startswith((SERIES_INDEX_PREFIX, SERIES_NAME_PREFIX))
        ):
            return (
                "\nTo choose by a name made of digits, or one that starts with index: "
                f"or name:, put name: before it, as in name:{escaped(name, 80)}"
            )
    return ""


def _image_answer(
    head: str, images: Sequence[Any], kind: str
) -> MovieAnswer:
    """An answer that lists the images: at most 40 rows, then one line for the rest."""
    from ._microscope import image_rows

    lines, listed = image_rows(images)
    return MovieAnswer(
        head + "\n" + "\n".join(lines) + _explicit_name_hint(images),
        kind=kind, images=listed, n_images=len(images),
    )


def _series_value(series: int | str) -> str:
    from ._microscope import quoted_name

    return str(int(series)) if isinstance(series, int) else quoted_name(series)


_FIJI_SERIES_TITLE = re.compile(r"Series ([0-9]+)|#([0-9]+)|\(series ([0-9]+)\)", re.IGNORECASE)


def _fiji_series_index(filename: str, title: str, count: int) -> Optional[int]:
    match = _FIJI_SERIES_TITLE.fullmatch(title.removeprefix(filename + " "))
    if match is not None:
        digits = next(group for group in match.groups() if group is not None).lstrip("0")
        if digits and len(digits) <= len(str(count)):
            number = int(digits)
            if number <= count:
                return number - 1
    return None


def series_selection_line(record: Optional[Mapping[str, Any]]) -> str:
    """Name the opened image using both numbering conventions, when relevant."""
    if record and record.get("count", 1) > 1:
        index = record["index"]
        return f"Opened mtrack index {index} (Fiji series {index + 1})."
    return ""


def _choose_image(name: str, images: Sequence[Any], series: Optional[int | str]) -> Any:
    """The image ``series`` names, or an answer that lists the choices.

    A file with several images is never opened by picking one: without
    ``series`` the call fails and lists them. An int counts from 0, as
    ``channel`` does; a str is the name the file gives the image, or the
    ``index:N`` or ``name:TEXT`` form. Every refusal is a :class:`MovieAnswer`.
    """
    from ._microscope import file_label

    label = file_label(name)
    count = len(images)
    choose = "Choose one and give its index, counted from 0, or its name as series:"
    if series is None:
        if count == 1:
            return images[0]
        return _raise(_image_answer(
            f"{label} holds {count} images, and mtrack opens one at a time. {choose}",
            images, "choose_series",
        ))
    one_image = MovieAnswer(
        f"{label} holds one image, so series {_series_value(series)} does not apply. "
        "Leave series out, or give 0.",
        kind="no_such_series", n_images=1,
    )
    series = _normalise_series(series)
    if isinstance(series, _UnrecordedFirstImage) and count > 1:
        warnings.warn(
            f"{label} holds {count} images and the result records none; a result "
            "that records no image measured the first one, so mtrack reopens image 0.",
            UserWarning,
            stacklevel=2,
        )
    if isinstance(series, int):
        if 0 <= series < count:
            return images[series]
        if count == 1:
            raise one_image
        return _raise(_image_answer(
            f"No image {int(series)} in {label}: it holds {count} images, counted "
            f"from 0. {choose}",
            images, "no_such_series",
        ))
    matches = [
        image for image in images
        if image.name == series or series in getattr(image, "aliases", ())
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return _raise(_image_answer(
            f"{len(matches)} images in {label} are named {_series_value(series)}, so "
            "the name does not choose one. Give its index from this list as series:",
            images, "no_such_series",
        ))
    if isinstance(series, str) and (index := _fiji_series_index(name, series, count)) is not None:
        return images[index]
    if count == 1:
        raise one_image
    return _raise(_image_answer(
        f"No image named {_series_value(series)} in {label}: it holds {count} images, "
        f"counted from 0. {choose}",
        images, "no_such_series",
    ))


def _raise(answer: MovieAnswer) -> Any:
    raise answer


def recorded_series(load: Any) -> Optional[int]:
    """The image index a result's ``params.load`` records, or None.

    Every route that reopens a result's movie passes it back as ``series``,
    so a multi-image microscope file reopens the image that was measured.
    """
    record = load.get("series") if isinstance(load, dict) else None
    index = record.get("index") if isinstance(record, dict) else None
    if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
        return index
    return None


class _UnrecordedFirstImage(int):
    """Image 0, for a result whose ``params.load`` records no image.

    A result without a series field measured a one-image file or the first
    image of a file that holds several, so it reopens image 0; on a file of
    several images the load says so in a warning. Only
    :func:`replay_series` makes one: a fresh load without ``series`` still
    lists the images.
    """


def replay_series(load: Any) -> int:
    """The image to reopen a result's movie at: the one its ``params.load`` records.

    A record with no series field gives image 0, marked so that a file of
    several images opens it with a warning instead of asking which image.
    Every route that replays a result passes this as ``series``.
    """
    found = recorded_series(load)
    return _UnrecordedFirstImage(0) if found is None else found


def refuse_other_replayed_image(movie: Any, source: Any, load: Any) -> None:
    """Raise a :class:`MovieAnswer` when a replay opened an image the result did not measure.

    A result that records no image is replayed on the image a load without
    series opens; on a TIFF whose first image is a reduced-resolution
    preview that is the full image, which such a result may not have
    measured. Every route that replays such a result calls this after the
    load: when the opened frame size differs from the recorded one and the
    file holds more than one image, the result came from another image,
    which the record cannot name.
    """
    meta = getattr(movie, "meta", None)
    refuse_other_replayed_size(
        np.shape(getattr(movie, "frames", movie))[-2:], source, load,
        getattr(meta, "path", None), getattr(meta, "_series", None),
    )


def refuse_other_replayed_size(
    opened_yx: Sequence[int], source: Any, load: Any, path: Any, record: Any = None
) -> None:
    """:func:`refuse_other_replayed_image` for a route that knows only the opened frame size."""
    if recorded_series(load) is not None:
        return

    def recorded(name: str) -> Any:
        return source.get(name) if isinstance(source, dict) else getattr(source, name, None)

    expected = (recorded("height_px"), recorded("width_px"))
    if not all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in expected):
        return
    if len(opened_yx) != 2 or tuple(int(value) for value in opened_yx) == expected:
        return
    if not path or not _holds_several_images(Path(path), record):
        return
    from ._microscope import file_label

    raise MovieAnswer(
        f"{file_label(Path(path).name)} opens at {int(opened_yx[0])} x {int(opened_yx[1])} pixels, "
        f"and the result measured {expected[0]} x {expected[1]}. The result came from another "
        "image of this file and does not record which, so mtrack cannot reopen it: track the "
        "movie again.",
        kind="no_such_series",
    )


def _holds_several_images(path: Path, record: Any) -> bool:
    """True when the file holds more than one image, previews and thumbnails included."""
    if isinstance(record, dict) and isinstance(record.get("count"), int) and record["count"] > 1:
        return True
    if path.suffix.lower() not in {".tif", ".tiff", ".stk", ".lsm"}:
        return False
    try:
        import tifffile

        with tifffile.TiffFile(str(path)) as tif:
            return len(tif.series) > 1
    except Exception:  # noqa: BLE001 - a file that does not open holds no second image here
        return False


def image_index(load: Any) -> int:
    """The image of its file a record's ``params.load`` measured, counted from 0.

    A record with no series field (a one-image file, and every result written
    before files of several images were read) measured image 0.
    """
    found = recorded_series(load)
    return 0 if found is None else found


def movie_image_index(movie: Any) -> int:
    """The image of its file a loaded :class:`~mtrack.types.Movie` holds, counted from 0."""
    record = getattr(getattr(movie, "meta", None), "_series", None)
    index = record.get("index") if isinstance(record, dict) else None
    if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
        return index
    return 0


def _same_positions(raw_axes: str, axes: str, letters: str) -> bool:
    return all(
        (letter in raw_axes) == (letter in axes)
        and (letter not in axes or raw_axes.index(letter) == axes.index(letter))
        for letter in letters
    )


#: Microscope stamp sources that may supersede a declared interval, as the
#: readers name them in ``interval_field``: stamps read frame by frame, for
#: the selected frames, in a unit the format defines. Left out: a .czi
#: file's TimeStamps attachment, which is shared by every scene and carries
#: no unit, and a .lif TimeStampList, whose plane order is assumed from the
#: image's dimensions rather than read.
_SUPERSEDING_STAMP_FIELDS = (
    "CZ_LSMINFO TimeStamps",
    "frame_metadata channels[].time.relativeTimeMs",
    "subblock AcquisitionTime",
    "AbsPositionValue for T",
)


def _stamps_may_supersede(interval_field: Optional[str]) -> bool:
    """Whether a reader's stamps come from a source in ``_SUPERSEDING_STAMP_FIELDS``."""
    return any(source in (interval_field or "") for source in _SUPERSEDING_STAMP_FIELDS)


def _microscope_calibration(
    calib: Any,
    raw_axes: str,
    axes: str,
    shape: tuple[int, ...],
    channel: int,
    z: str | int,
    selectors: Sequence[Any],
) -> tuple[dict[str, Any], dict[str, Optional[str]]]:
    """Judge a microscope file's calibration fields by the OME-TIFF rules.

    The pixel sizes go through :func:`_metadata_pixel_size` and the time
    stamps through :func:`_verify_frame_clock`, the functions the OME-TIFF
    path calls, so unequal X and Y, a nominal interval and per-plane time
    stamps follow one set of rules, except that stamps which pass the clock
    tests, come from a source in ``_SUPERSEDING_STAMP_FIELDS`` and run slower
    than a nominal interval that disagrees with them supersede it: the file
    records when each frame was taken, and its nominal interval is the
    setting the acquisition asked for. One stamp per time point is judged as a
    single-plane clock, so a projection never claims a volume scan time the
    file did not record. An axes override that moves Y or X drops the file's
    pixel size, and one that moves T, Z or C drops its time base, because the
    file's fields describe its own axes. Returns what was found and the file
    fields that supplied it.
    """
    found: dict[str, Any] = {}
    withheld = calib.interval_withheld
    if withheld:
        # A reader that withholds the interval withholds the declared one too:
        # a nominal interval stands alone only beside no per-frame stamps.
        calib.nominal_interval_s = None
        calib.stamps_per = calib.stamps = None
    if not _same_positions(raw_axes, axes, "YX"):
        calib.pixel_x = calib.pixel_y = None
    if not _same_positions(raw_axes, axes, "TZC"):
        if calib.nominal_interval_s is not None or calib.stamps_per is not None:
            withheld = (
                f"the axes override {axes} moves the time, z or channel axis of "
                f"{raw_axes}, so the file's time stamps no longer index the frames"
            )
        calib.nominal_interval_s = None
        calib.stamps_per = calib.stamps = None

    if calib.pixel_x is not None:
        _metadata_pixel_size(
            _length_to_um(calib.pixel_x, calib.length_unit),
            None if calib.pixel_y is None else _length_to_um(calib.pixel_y, calib.length_unit),
            calib.pixel_field or "X/Y pixel size",
            found,
        )

    def size(letter: str) -> int:
        return int(shape[axes.index(letter)]) if letter in axes else 1

    stamps_by_t: Optional[dict[int, dict[int, float]]] = None
    parse_failed = False
    other_stamps: dict[tuple[int, int], dict[int, float]] = {}
    other_bad: set[tuple[int, int]] = set()
    z_indices: range | set[int] = {0}
    projecting = False
    size_z = 1
    if calib.stamps_per == "timepoint":
        stamps_by_t = {}
        for the_t, seconds in enumerate(calib.stamps):
            if math.isfinite(float(seconds)):
                stamps_by_t[the_t] = {0: float(seconds)}
            else:
                parse_failed = True
    elif calib.stamps_per == "plane":
        size_z = size("Z")
        selected = selectors[axes.index("Z")] if "Z" in axes else None
        projecting = "Z" in axes and not isinstance(selected, int) and z in ("max", "mean")
        z_indices = range(size_z) if projecting else {int(selected) if isinstance(selected, int) else 0}
        wanted_c = channel if "C" in axes else 0
        stamps_by_t = {}
        for (the_c, the_z, the_t), seconds in calib.stamps.items():
            if the_c != wanted_c or the_z not in z_indices:
                key = (int(the_c), int(the_z))
                if math.isfinite(float(seconds)):
                    other_stamps.setdefault(key, {})[int(the_t)] = float(seconds)
                else:
                    other_bad.add(key)
                continue
            if not math.isfinite(float(seconds)):
                parse_failed = True
                continue
            stamps_by_t.setdefault(int(the_t), {})[int(the_z)] = float(seconds)
    stamps_elsewhere = not stamps_by_t and not parse_failed and bool(other_stamps or other_bad)
    found.update(_verify_frame_clock(
        stamps_by_t,
        nominal_dt=calib.nominal_interval_s,
        size_t=size("T"),
        z_indices=z_indices,
        projecting=projecting,
        size_z=size_z,
        timestamp_parse_failed=parse_failed,
        stamps_override_nominal=_stamps_may_supersede(calib.interval_field),
        stamps_elsewhere=stamps_elsewhere,
        neighbour_clocks=_neighbour_clocks(
            other_stamps, other_bad, channel=wanted_c, z_indices=z_indices,
            projecting=projecting,
        ) if stamps_elsewhere else (),
    ))
    if withheld and found.get("frame_interval_s") is None:
        found["frame_interval_withheld"] = (
            f"{withheld}, and the time axis is flagged no_calibration. Pass "
            "frame_interval_s explicitly."
        )
    fields = {
        "pixel_size": calib.pixel_field if found.get("pixel_size_um") is not None else None,
        "frame_interval": (
            calib.interval_field if found.get("frame_interval_s") is not None else None
        ),
    }
    return found, fields


def _missing_module(exc: ImportError) -> str:
    """The package a reader failed to import, from the error or the one it wraps."""
    for error in (exc, exc.__cause__, exc.__context__):
        name = getattr(error, "name", None)
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][\w.]*", name):
            return name.split(".")[0]
    match = re.search(r"\brequires ([A-Za-z_]\w*)", str(exc))
    return match.group(1) if match else ""



def _answer_line(text: Any, limit: int = 2000) -> str:
    """A reader's or a library's text for an answer: one line, control characters escaped, cut.

    An answer's framing starts at the last stderr line that begins "error: ",
    so text from outside mtrack must not start a line of its own.
    """
    from ._microscope import _escape_char

    collapsed = "".join(
        char if char in '"\\' else _escape_char(char) for char in " ".join(str(text).split())
    )
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


@contextmanager
def _microscope_answers(path: Path, fmt: Any) -> Iterator[None]:
    """Make every refusal from a microscope file's reader a :class:`MovieAnswer`.

    A ValueError raised while the file is opened, listed or read comes from
    the file, not from the call's arguments, which are checked before. A
    reader that needs a package of its own names it. A file name with control
    characters is shown escaped.
    """
    from ._microscope import FORMATS, escaped, file_label

    def shown(text: str) -> str:
        label = file_label(path.name)
        return text if label == path.name else text.replace(path.name, label)

    try:
        yield
    except MovieAnswer as answer:
        if file_label(path.name) == path.name:
            raise
        raise MovieAnswer(
            shown(str(answer)), answer.kind, answer.images, answer.n_images
        ) from None
    except ImportError as exc:
        missing = escaped(_missing_module(exc), 60)
        package = fmt.package or "tifffile"
        if missing:
            text = (
                f"{path.name} is a {fmt.name} file. The {package} package reads it "
                f"with the {missing} package, which is not installed in this Python. "
                f"Install it: pip install {missing}"
            )
        else:
            reason = escaped(" ".join(str(exc).split()), 200)
            install = fmt.install_command() if fmt.package else "python -m pip install tifffile"
            text = (
                f"{path.name} is a {fmt.name} file, and the {package} package could "
                f"not load what it needs to read it: {reason}. Install the reader "
                f"again: {install}"
            )
        raise MovieAnswer(shown(text), kind="reader") from None
    except DecodeBudgetExceeded:
        raise
    except ValueError as exc:
        raise MovieAnswer(shown(_answer_line(exc)), kind="unreadable") from None


def _microscope_image_layout(path: Path, series: Any = None) -> tuple[str, tuple[int, ...]]:
    """The axes and shape of the image ``series`` chooses in a microscope file, without pixels.

    The file's refusals are answers, as for a load: a file of several images
    without ``series`` lists them.
    """
    from . import _microscope

    suffix = path.suffix.lower()
    fmt = _microscope.FORMATS[suffix]
    with _microscope_answers(path, fmt):
        opened = _microscope.open_file(path, suffix)
    with opened:
        with _microscope_answers(path, fmt):
            image = _choose_image(path.name, opened.images, _normalise_series(series))
            if image.refusal:
                raise MovieAnswer(
                    _answer_line(image.refusal), kind="layout", n_images=len(opened.images)
                )
            return image.axes.upper(), tuple(int(value) for value in image.shape)


def _load_microscope(
    path: Path,
    suffix: str,
    channel: int,
    z: str | int,
    axes_override: Optional[str] = None,
    frame_range: Optional[Sequence[int] | slice | range] = None,
    series: Optional[int | str] = None,
    *,
    keep_stack: bool = False,
) -> tuple[np.ndarray, dict, str, dict[str, Any]]:
    """Load one image of a microscope file the way :func:`_load_tiff` loads a TIFF.

    :mod:`mtrack._microscope` lists the file's images and reads planes; the
    series choice, axis checks, plane selection, decode budget, reduction to
    ``(T, Y, X)`` and calibration are the TIFF path's own functions. The shape
    is known before any pixel is read, so an oversized load is refused first.
    """
    from . import _microscope

    fmt = _microscope.FORMATS[suffix]
    with _microscope_answers(path, fmt):
        opened = _microscope.open_file(path, suffix)
    with opened:
        # The file's own refusals are answers; the call's arguments (an axes
        # override, channel, z, frame range) and the decode budget are judged
        # outside, as for a TIFF.
        with _microscope_answers(path, fmt):
            image = _choose_image(path.name, opened.images, series)
            if image.refusal:
                raise MovieAnswer(
                    _answer_line(image.refusal), kind="layout", n_images=len(opened.images)
                )
            raw_axes = image.axes.upper()
            series_shape = tuple(int(value) for value in image.shape)
            if "Y" not in raw_axes or "X" not in raw_axes:
                raise MovieAnswer(
                    f"{path.name}, image {image.index}: has axes "
                    f"{_microscope.escaped(raw_axes, 16)} and no "
                    f"{'Y' if 'Y' not in raw_axes else 'X'} axis. It is a line scan, "
                    "not a movie of frames, so mtrack cannot track it.",
                    kind="layout",
                )
            if axes_override is None:
                try:
                    axes, axis_interpretation_source = _interpret_axes(
                        path.name, raw_axes, series_shape, image.dtype, None, None
                    )
                except DecodeBudgetExceeded:
                    raise
                except ValueError as exc:
                    # The file's own axes: a layout mtrack does not measure.
                    raise MovieAnswer(_answer_line(exc), kind="layout") from None
        if axes_override is not None:
            axes, axis_interpretation_source = _interpret_axes(
                path.name, raw_axes, series_shape, image.dtype, axes_override, None
            )
        selectors, remaining, z_after, t_indices, frame_range_used = _plane_selection(
            axes, series_shape, channel, z, frame_range
        )
        if keep_stack:
            selectors, remaining = [None] * len(axes), axes
        channel_after = 0 if "C" in axes else channel
        projecting = not keep_stack and "Z" in remaining and z_after in ("max", "mean")
        kept = _selected_shape(series_shape, selectors)
        decoded = math.prod(kept) * int(np.dtype(image.dtype).itemsize)
        working, working_copy = _working_bytes(remaining, kept, projecting)
        _refuse_over_decode_budget(path.name, decoded, working, working_copy=working_copy)
        with _microscope_answers(path, fmt):
            try:
                array = image.read(selectors)
            except (ValueError, ImportError):
                raise
            except Exception as exc:  # noqa: BLE001 - a reader's own failure names the file
                reason = _microscope.escaped(
                    " ".join(str(exc).split()) or type(exc).__name__, 200
                )
                raise MovieAnswer(
                    f"{path.name}, image {image.index}: the {opened.format.name} reader "
                    f"could not decode the selected planes: {reason}. The file may be "
                    "damaged or incomplete."
                ) from None
            declared = np.dtype(image.dtype)
            if tuple(array.shape) != tuple(kept) or (
                array.dtype.kind, array.dtype.itemsize
            ) != (declared.kind, declared.itemsize):
                raise MovieAnswer(
                    f"{path.name}, image {image.index}: the reader returned planes of "
                    f"shape {tuple(array.shape)} and type {array.dtype} where the file "
                    f"declares {tuple(kept)} and {declared}. The file is "
                    "damaged or its header is wrong."
                )
            stated = image.calibration()
        if keep_stack:
            meta = {"z_spacing_um": _axial_spacing_um(stated.pixel_z, stated.z_unit or stated.length_unit)}
            return _as_tzcyx(array, axes, path.name), meta, str(np.dtype(image.dtype)), {}
        meta, fields = _microscope_calibration(
            stated, raw_axes, axes, series_shape, channel, z, selectors,
        )
        reader = {
            "format": opened.format.name,
            "package": opened.format.package or "tifffile",
            "version": opened.package_version,
        }
        chosen = {"index": int(image.index), "name": image.name, "count": len(opened.images)}
    reduced = _reduce_to_tyx(array, remaining, channel_after, z_after, path.name)
    if _is_memory_mapped(reduced):
        reduced = np.array(reduced, dtype=np.float32, order="C")
    source_n_frames = (
        series_shape[axes.index("T")] if "T" in axes else int(reduced.shape[0])
    )
    return reduced, meta, str(np.dtype(image.dtype)), {
        "raw_axes": raw_axes,
        "effective_axes": axes,
        "axis_interpretation_source": axis_interpretation_source,
        "source_n_frames": int(source_n_frames),
        "source_frame_indices": t_indices,
        "source_z_index": _source_z_index(axes, series_shape, z),
        **_stack_counts(axes, series_shape),
        "frame_range": frame_range_used,
        "frame_range_applied": t_indices is not None,
        "frame_interval_verification": meta.get("frame_interval_verification"),
        "series": chosen,
        "reader": reader,
        "metadata_fields": fields,
    }


def _load_fiji_stack(path: Path, source: SourceMeta, load: dict) -> tuple[np.ndarray, Optional[float]]:
    """Reopen all channels and slices of the image this result measured."""
    suffix = path.suffix.lower()
    if suffix == ".npy":
        return _as_tzcyx(_open_npy(path), source.effective_axes or source.axes_override or "", path.name), None
    z = source.z_reduction if source.z_reduction is not None else "max"
    options = dict(channel=source.channel, z=z,
                   axes_override=source.axes_override, series=replay_series(load), keep_stack=True)
    if suffix in _MICROSCOPE_SUFFIXES:
        stack, meta, _, _ = _load_microscope(path, suffix, **options)
    else:
        stack, meta, _, _ = _load_tiff(path, **options)
    return stack, meta.get("z_spacing_um")


def _ffmpeg() -> Optional[tuple[str, frozenset[str]]]:
    """imageio-ffmpeg's FFmpeg executable and the options it lists, if installed."""
    try:
        import imageio_ffmpeg

        exe = str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None
    return exe, _ffmpeg_options(exe)


@functools.lru_cache(maxsize=4)
def _ffmpeg_options(exe: str) -> frozenset[str]:
    """The command-line options an FFmpeg build lists in ``-h long``.

    Read once per executable, because the options mtrack needs arrived in
    different releases: ``-fps_mode`` in FFmpeg 5.1 (older builds spell
    passthrough ``-vsync 0``) and ``-find_stream_info`` in 4.4.
    """
    try:
        listing = subprocess.run(
            [exe, "-hide_banner", "-h", "long"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(re.findall(r"^\s*-([a-z_]+)", listing, re.MULTILINE))


def _ffmpeg_passthrough(options: frozenset[str]) -> list[str]:
    """Output options that pass each decoded frame on once.

    Piped to imageio, FFmpeg otherwise resamples the video to a constant
    frame rate: a variable-rate video of 59 frames decoded to 116, the later
    ones repeats, so a frame range returned repeats under the wrong source
    frame numbers.
    """
    if "fps_mode" in options:
        return ["-fps_mode", "passthrough"]
    if "vsync" in options:
        return ["-vsync", "0"]
    return []


def _ffmpeg_to_null(exe: str, arguments: list[str]) -> tuple[Optional[int], str]:
    """Run FFmpeg into its null muxer; the last frame count it reports, and its log.

    Only a line that starts with ``frame=`` is a count: the header before it
    can quote the file's own metadata.
    """
    try:
        completed = subprocess.run(
            [exe, "-hide_banner", "-nostdin", *arguments, "-f", "null", "-"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, ""
    log = completed.stderr.decode("utf-8", "replace")
    if completed.returncode != 0:
        return None, log
    count = None
    for line in log.splitlines():
        match = re.match(r"frame=\s*(\d+)", line)
        if match:
            count = int(match.group(1))
    return count, log


def _ffmpeg_output_size(log: str) -> Optional[tuple[int, int]]:
    """Width and height of the video stream FFmpeg wrote, from its log."""
    in_output = False
    for line in log.splitlines():
        text = line.strip()
        if text.startswith("Output #"):
            in_output = True
        elif in_output and text.startswith("Stream #") and " Video: " in text:
            match = re.search(r"[ ,](\d+)x(\d+)[ ,\[]", text.split(" Video: ", 1)[1] + " ")
            if match is None:
                return None
            width, height = int(match.group(1)), int(match.group(2))
            return (width, height) if width > 0 and height > 0 else None
    return None


def _positive_count(value: Any) -> Optional[int]:
    """A whole frame count above zero and within JSON's safe integers, or None."""
    if isinstance(value, (bool, np.bool_)):
        return None
    if isinstance(value, (int, np.integer)):
        integer = int(value)
    elif isinstance(value, (float, np.floating)) and math.isfinite(float(value)):
        integer = int(value)
        if float(value) != integer:
            return None
    else:
        return None
    return integer if 0 < integer <= MAX_SAFE_INTEGER else None


def _video_header(
    path: Path, iio: Any
) -> tuple[Optional[int], Optional[tuple[tuple[int, ...], np.dtype]]]:
    """Frames the container holds and the decoded frame shape, without decoding.

    FFmpeg copies the video stream's packets into its null muxer with
    stream-info probing off, so no decoder starts: a 16,000 x 16,000 PNG
    video peaked at 15 MB, against 782 MB with probing on, which decodes the
    first frame. The packet count bounds the frames a decode yields from
    above, since an edit list can hide packets (one file holds 100 and
    presents 67). imageio decodes to 8-bit RGB, three bytes a pixel. Without
    imageio-ffmpeg, PyAV's container metadata stands in; reading it decodes
    nothing either.
    """
    ffmpeg = _ffmpeg()
    if ffmpeg is not None:
        exe, options = ffmpeg
        no_probe = ["-nofind_stream_info"] if "find_stream_info" in options else []
        count, log = _ffmpeg_to_null(
            exe, [*no_probe, "-i", str(path), "-map", "0:V:0", "-c", "copy"]
        )
        size = _ffmpeg_output_size(log)
        if size is not None:
            return _positive_count(count), ((size[1], size[0], 3), np.dtype(np.uint8))
    try:
        props = iio.improps(path, plugin="pyav")
        shape = tuple(int(value) for value in props.shape)
        count = _positive_count(props.n_images)
        frame = shape[1:] if props.is_batch else shape
        if len(frame) in (2, 3) and all(value > 0 for value in frame):
            return count, (frame, np.dtype(props.dtype))
        return count, None
    except Exception:
        return None, None


def _most_frames_selected(held: int, selection: Optional[slice]) -> int:
    """Most frames a frame range selects from a video holding at most ``held``.

    A decode can yield fewer frames than the container holds. A range selects
    at least as many frames from a longer video, except a range that starts
    from the end and stops at a fixed frame: frames -10 to 5 select 5 of 12
    frames and none of 100. Those frames lie within the first ``stop`` frames
    and the last ``-start``.
    """
    if selection is None:
        return held
    start, stop = selection.start, selection.stop
    if start is not None and start < 0 and stop is not None and stop >= 0:
        return len(range(min(stop, -start, held))[:: selection.step or 1])
    return len(range(held)[selection])


def _video_frame_count(path: Path, iio: Any) -> int:
    """The exact number of frames a decode of this video yields.

    FFmpeg decodes the video into its null muxer with the passthrough option
    the decode itself uses, so it counts what imageio will receive, edit
    lists and variable frame rates included, and keeps no pixels. This is a
    decode: :func:`_load_video` calls it only after the decode budget has
    passed :func:`_video_header`'s bound. A bounded frame selection cannot
    keep Python slice semantics (negative indices) or record truthful source
    provenance without this number, so failure is explicit.
    """
    ffmpeg = _ffmpeg()
    if ffmpeg is not None:
        exe, options = ffmpeg
        count, _log = _ffmpeg_to_null(
            exe, ["-i", str(path), "-map", "0:V:0", *_ffmpeg_passthrough(options)]
        )
        if _positive_count(count) is not None:
            return int(count)
    try:
        count = _positive_count(iio.improps(path, plugin="pyav").n_images)
    except ImportError:
        if ffmpeg is None:
            raise _video_backend_answer(path) from None
        count = None
    except Exception:
        count = None
    if count is not None:
        return count
    raise RuntimeError(
        f"Could not determine the exact frame count of {path.name}. A bounded "
        "frame_range needs that count to preserve negative-index and "
        "out-of-range slice semantics without decoding the complete movie. "
        "Convert the source to a page-per-timepoint TYX TIFF, or load the "
        "complete video without frame_range."
    )


_VIDEO_INSTALL = "python -m pip install -e 'python[video]'"


def _video_backend_answer(path: Path) -> MovieAnswer:
    from ._microscope import file_label

    return MovieAnswer(
        f"Reading {file_label(path.name)} needs a video backend. "
        f"From the checkout, run {_VIDEO_INSTALL}.",
        kind="reader",
    )


def _unreadable_video_answer(path: Path) -> MovieAnswer:
    """The answer for a file FFmpeg reads no video stream from."""
    try:
        if path.stat().st_size == 0:
            return _empty_file_answer(path)
    except OSError:
        pass
    from ._microscope import file_label

    return MovieAnswer(
        f"{file_label(path.name)} is not a readable video: FFmpeg reads no video stream from "
        "it. Check that the path names the file you meant, or convert the movie "
        "to TIFF (Fiji: File > Save As > Tiff).",
        kind="unreadable",
    )


class _VideoRefusal(ValueError):
    """A refusal raised while decoding, which no other backend would change."""


def _video_bytes(n_frames: int, frame_shape: Sequence[int], itemsize: int) -> tuple[int, int]:
    """Decoded bytes and float32 working bytes for ``n_frames`` video frames."""
    per_frame = math.prod(int(value) for value in frame_shape)
    plane = int(frame_shape[0]) * int(frame_shape[1])
    return n_frames * per_frame * int(itemsize), n_frames * plane * 4


def _load_video(
    path: Path,
    frame_range: Optional[Sequence[int] | slice | range] = None,
) -> tuple[np.ndarray, dict, str, dict[str, Any]]:
    """Read a compressed video file into ``(T, Y, X)``.

    Videos are 8-bit and lossily compressed, so intensities are not photometric
    and SNR estimates from them are indicative at best. Loading one emits a
    warning saying exactly that. A bounded ``frame_range`` is resolved against
    an independently counted source length, then decoding stops at its final
    selected source frame; selected pixels alone are retained.

    A video is a few kilobytes that can declare gigabytes of frames, so the
    decode budget is checked before any frame is decoded, by mtrack or by
    FFmpeg: against the frames the container holds times the frame size,
    both read from its headers (:func:`_video_header`). Only then does FFmpeg
    count the frames a decode yields (:func:`_video_frame_count`), and the
    budget is checked again on that count and on the first decoded frame. The
    frames are decoded into one preallocated array, each source frame once
    (:func:`_ffmpeg_passthrough`). Only when no backend reports a frame count
    are frames gathered one by one, and then the budget is checked after
    every frame.
    """
    try:
        import imageio.v3 as iio
    except ImportError as exc:  # pragma: no cover - imageio is a hard dependency
        raise _video_backend_answer(path) from exc

    selection, frame_range_used = _normalise_frame_range(frame_range)
    held, declared = _video_header(path, iio)
    if held is not None and declared is not None:
        decoded, working = _video_bytes(
            _most_frames_selected(held, selection), declared[0], declared[1].itemsize
        )
        _refuse_over_decode_budget(path.name, decoded, working)

    source_n_frames: Optional[int] = None
    source_frame_indices: Optional[list[int]] = None
    if selection is not None:
        try:
            source_n_frames = _video_frame_count(path, iio)
        except RuntimeError as exc:
            if declared is None and _ffmpeg() is not None:
                raise _unreadable_video_answer(path) from exc
            raise
        source_frame_indices, _ = _frame_indices(source_n_frames, frame_range)
    else:
        try:
            source_n_frames = _video_frame_count(path, iio)
        except RuntimeError:
            source_n_frames = None
    n_selected = (
        len(source_frame_indices) if source_frame_indices is not None
        else source_n_frames
    )
    # Positive steps are enforced by ``_normalise_frame_range``, so the final
    # selected index is also the last source frame decoding needs.
    last_index = (
        source_frame_indices[-1] if source_frame_indices is not None
        else (source_n_frames - 1 if source_n_frames is not None else None)
    )
    if declared is not None and n_selected is not None:
        decoded, working = _video_bytes(n_selected, declared[0], declared[1].itemsize)
        _refuse_over_decode_budget(path.name, decoded, working)
    ffmpeg = _ffmpeg()
    ffmpeg_output = (
        ["-map", "0:V:0", *_ffmpeg_passthrough(ffmpeg[1])] if ffmpeg is not None else []
    )

    def decode(plugin: str) -> np.ndarray:
        iterator = (
            iio.imiter(path, plugin=plugin, output_params=list(ffmpeg_output))
            if plugin == "FFMPEG"
            else iio.imiter(path, plugin=plugin)
        )
        if last_index is None:
            # No frame count: gather frames, checking the list, the stacked
            # copy and the float32 copy against the budget after each one.
            gathered: list[np.ndarray] = []
            total = 0
            for index, frame in enumerate(iterator):
                frame = np.asarray(frame)
                total += int(frame.nbytes)
                plane = int(frame.shape[0]) * int(frame.shape[1]) if frame.ndim >= 2 else 0
                try:
                    _refuse_over_decode_budget(
                        path.name, 2 * total, (index + 1) * plane * 4,
                        advice=(
                            "No video backend reported this video's frame "
                            f"count, so mtrack stopped after {index + 1} frames, "
                            "when the frames decoded so far passed the budget. "
                            "Convert the movie to TIFF (Fiji: File > Save As > "
                            f"Tiff) and load a frame range of that, or raise "
                            f"{DECODE_BUDGET_ENV} on a machine with more memory."
                        ),
                    )
                except ValueError as exc:
                    raise _VideoRefusal(str(exc)) from None
                gathered.append(frame)
            if not gathered:
                raise _VideoRefusal(f"{path.name} contains no frames")
            return np.stack(gathered)

        wanted = set(source_frame_indices) if source_frame_indices is not None else None
        assert n_selected is not None
        out: Optional[np.ndarray] = None
        kept = 0
        # ``zip(range(...), iterator)`` asks the iterator for frames 0 through
        # last_index exactly.  Unlike an enumerate-then-break loop, it never
        # pulls last_index + 1 merely to discover that it is done.
        for index, frame in zip(range(last_index + 1), iterator):
            if wanted is not None and index not in wanted:
                continue
            frame = np.asarray(frame)
            if out is None:
                if frame.ndim not in (2, 3):
                    raise _VideoRefusal(
                        f"{path.name}: unexpected video frame shape {frame.shape}"
                    )
                decoded, working = _video_bytes(n_selected, frame.shape, frame.itemsize)
                try:
                    _refuse_over_decode_budget(path.name, decoded, working)
                except ValueError as exc:
                    raise _VideoRefusal(str(exc)) from None
                out = np.empty((n_selected, *frame.shape), dtype=frame.dtype)
            elif frame.shape != out.shape[1:] or frame.dtype != out.dtype:
                raise _VideoRefusal(
                    f"{path.name}: source frame {index} is {frame.shape} "
                    f"{frame.dtype}, but earlier frames are {out.shape[1:]} "
                    f"{out.dtype}; a movie needs one frame size"
                )
            out[kept] = frame
            kept += 1
        if kept != n_selected:
            if source_frame_indices is None and kept == 0:
                raise _VideoRefusal(f"{path.name} contains no frames")
            raise _VideoRefusal(
                f"{path.name} ended before requested source frame "
                f"{last_index}; its independently reported frame count "
                f"was {source_n_frames}"
            )
        if source_frame_indices is None and next(iterator, None) is not None:
            raise _VideoRefusal(
                f"{path.name} decoded to more frames than the {source_n_frames} "
                "counted before decoding, so mtrack cannot size the load. "
                "Convert the movie to TIFF (Fiji: File > Save As > Tiff) and "
                "load that."
            )
        assert out is not None
        return out

    # Try imageio-ffmpeg first because it runs FFmpeg as a separate process. PyAV is a
    # fallback when available. Propagate movie refusals immediately because switching
    # backends cannot resolve them.
    try:
        array = decode("FFMPEG")
    except _VideoRefusal as exc:
        raise ValueError(str(exc)) from None
    except Exception as ffmpeg_failure:
        try:
            array = decode("pyav")
        except _VideoRefusal as exc:
            raise ValueError(str(exc)) from None
        except Exception as exc:
            if ffmpeg is None and isinstance(exc, ImportError):
                raise _video_backend_answer(path) from exc
            # imageio-ffmpeg raises this OSError when FFmpeg reads no video
            # stream: with FFmpeg installed, the file is the problem, not a codec.
            if (
                isinstance(ffmpeg_failure, OSError)
                and "Could not load meta information" in str(ffmpeg_failure)
                and ffmpeg is not None
            ):
                raise _unreadable_video_answer(path) from exc
            raise RuntimeError(
                f"No video backend could open {path.name}. From the checkout, run:\n"
                f"    {_VIDEO_INSTALL}\n"
                "Alternatively convert the movie to TIFF first (Fiji: "
                "File > Save As > Tiff), which also preserves 16-bit intensities "
                f"that video compression destroys.\nUnderlying error: {exc}"
            ) from exc

    warnings.warn(
        f"{path.name} is 8-bit lossily-compressed video: intensities are not "
        "photometric and SNR values should be treated as qualitative. Prefer the "
        "original TIFF/ND2 when quantifying.",
        UserWarning,
        stacklevel=3,
    )
    dtype = str(array.dtype)
    if array.ndim == 4:  # (T, Y, X, S)
        array = _video_to_grey(array, path.name)
    elif array.ndim != 3:
        raise ValueError(f"{path.name}: unexpected video shape {array.shape}")
    return array, {}, dtype, {
        "raw_axes": None,
        "effective_axes": "TYX",
        "axis_interpretation_source": "inferred",
        "source_n_frames": (
            int(source_n_frames) if source_n_frames is not None else int(array.shape[0])
        ),
        "source_frame_indices": source_frame_indices,
        "frame_range": frame_range_used,
        "frame_range_applied": source_frame_indices is not None,
    }


def load_movie(
    path: str | os.PathLike[str] | np.ndarray,
    channel: int = 0,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    frame_range: Optional[Sequence[int] | slice | range] = None,
    z: str | int = "max",
    axes: Optional[str] = None,
    compute_hash: bool = True,
    series: Optional[int | str] = None,
) -> Movie:
    """Load a time-lapse movie into a :class:`~mtrack.types.Movie`.

    Parameters
    ----------
    path
        Path to a ``.tif``/``.tiff`` (plain, ImageJ hyperstack, or OME-TIFF —
        ``.ome.tif``/``.ome.tiff`` dispatch on their trailing ``.tif``/``.tiff``
        and are read by the same path), a ``.stk`` MetaMorph stack, a ``.npy``
        array, a microscope file (``.lsm``, ``.nd2``, ``.czi``, ``.lif``,
        ``.oib``, ``.oif``), or a
        ``.mp4``/``.avi``/``.mov``/``.mkv``/``.m4v``/``.wmv`` video.
        A 2-D numpy array is accepted directly as ``YX``. Arrays with three or
        more dimensions, and ``.npy`` files containing them, have no embedded
        axis labels and therefore require an explicit ``axes`` declaration.
    channel
        Which channel to analyse, 0-based. Channels are selected, never merged.
    pixel_size_um
        Micrometres per pixel. When given it **overrides** any value found in
        the file — the user is assumed to know their objective better than the
        acquisition software does.
    frame_interval_s
        Seconds between successive frames. Overrides file metadata as above.
    frame_range
        ``(start, stop)``, ``(start, stop, step)``, a ``slice``, or a ``range``
        limiting which frames are loaded. The indices refer to time points, not
        to raw IFDs. A TIFF with one page per plane, or stored uncompressed in
        one block (a Fiji stack over 4 GiB, a MetaMorph ``.stk``), reads only
        the selected frames, and only the chosen channel and Z plane; video
        decoding stops at the final requested source frame; a compressed
        single-block TIFF and an ``.npy`` apply the same slice after reading.
    z
        How to collapse a Z axis, if present: ``"max"`` (default; a maximum
        intensity projection keeps a comet visible as it drifts through focus),
        ``"mean"``, ``"middle"``, or an integer slice index.
    axes
        Override the axis interpretation entirely, e.g. ``"TYX"`` or ``"ZYX"``.
        One character per array dimension. Use this when a file mislabels its
        own dimensions — the common case being ImageJ, which writes a time
        series as ``slices=N`` whenever T was never set, so a movie arrives
        claiming to be a Z-stack. An uncalibrated true Z-stack has the identical
        header, so mtrack refuses that ambiguity and requires ``TYX`` or ``ZYX``
        rather than manufacturing motion or projecting away time.
        This argument is required for numpy arrays and ``.npy`` files with
        three or more dimensions: shape alone cannot distinguish time from Z,
        channel, position, or another leading axis.
    compute_hash
        Compute the SHA-256 of the source file for provenance. Streamed, but on
        a multi-gigabyte movie it still costs a full read; set ``False`` in
        interactive loops.
    series
        Which image to load from a file that holds several (a ``.lif``
        project, a multi-scene ``.czi``, a multipoint ``.nd2``, an OME-TIFF of
        several stage positions): an int index counted from 0, as
        ``channel`` is, or a str name, also when it is digits. A str is a
        name except in two text forms, which are read as the command line
        reads them: ``"index:N"`` is the index N and ``"name:TEXT"`` the name
        TEXT (so ``"name:index:1"`` names an image called ``index:1``).
        Fiji and Bio-Formats titles such as ``"Series 2"`` or ``"file.czi #2"``
        select index 1 when no exact file metadata name matches.
        Without it, such a file raises :class:`MovieAnswer` (a ``ValueError``)
        that lists up to 40 images with mtrack index, Fiji number, name, axes
        and shape. A file
        with one image, and every ``.npy`` and
        video, accepts only ``None`` or ``0``.

    Returns
    -------
    Movie
        ``frames`` is float32 ``(T, Y, X)``. Conversion to float32 happens once,
        here, so nothing downstream has to reason about integer overflow.

    Notes
    -----
    A microscope file is read by an optional BSD-licensed package of the
    ``microscope`` extra (``.lsm`` needs none: tifffile reads it).
    Its pixel size and frame interval come from the file's own metadata and
    are judged by the OME-TIFF rules, per-plane time stamps included;
    ``params.load.metadata_fields`` names the fields read. Without the
    package, the error names the file's format and the command that installs
    the reader. Any
    other suffix raises :class:`ValueError`, and that message is built from
    the suffix sets above so it cannot go stale.

    A video suffix dispatches to a reader that needs a codec imageio does not
    ship, so a video container is a format mtrack *routes* rather than one it can
    necessarily open; :func:`_load_video` names the package to install, and says
    why converting to TIFF is usually the better answer.

    A load is refused with :class:`ValueError` when the decoded pixels plus the
    float32 copy exceed the decode budget: ``MTRACK_MAX_DECODE_BYTES`` when it
    is set, otherwise this machine's physical memory. A TIFF and a video are
    checked before they are decoded, an ``.npy`` before the float32 copy. A
    2048 x 2048, 16-bit, 500-frame movie needs 12,582,912,000 bytes, which fits
    a 16 GB machine; a longer one loads in frame ranges.
    """
    meta_found: dict[str, Any] = {}
    load_info: dict[str, Any] = {}
    frame_range_used: Optional[list[int]] = None
    # TIFF and video readers check the budget before they decode. An .npy is
    # mapped, so it is checked at the float32 copy below; a video is checked
    # there again, with the frames it actually decoded.
    check_float32_copy = False
    z_reduction = _normalise_z_reduction(z)
    if (
        axes is not None
        and (
            not isinstance(axes, str)
            or not axes
            or len(axes) > MAX_AXES_OVERRIDE_LENGTH
            or not axes.isascii()
            or not axes.isalpha()
            or axes.upper().count("Y") != 1
            or axes.upper().count("X") != 1
            or any(
                axes.upper().count(axis) > 1
                for axis in set(axes.upper())
                if axis != "Q"
            )
        )
    ):
        raise ValueError(
            "axes override must contain 1 to "
            f"{MAX_AXES_OVERRIDE_LENGTH} ASCII axis letters with exactly one "
            "Y and one X; only Q may repeat"
        )
    axes_override = axes.upper() if axes is not None else None
    series = _normalise_series(series)
    if series is not None and (
        isinstance(series, (bool, np.bool_))
        or not isinstance(series, (int, np.integer, str))
        or (isinstance(series, (int, np.integer)) and int(series) < 0)
        or (isinstance(series, str) and not series.strip())
    ):
        raise ValueError(
            "series must be an image index counted from 0 or an image name; "
            f"got {_safe_value_repr(series)}"
        )
    if isinstance(series, np.integer):
        series = int(series)

    if isinstance(path, np.ndarray):
        if axes_override is not None and len(axes_override) != path.ndim:
            raise ValueError(
                f"axes={axes!r} has {len(axes_override)} entries but the array "
                f"is {path.ndim}-dimensional with shape {path.shape}"
            )
        if axes_override is None and path.ndim >= 3:
            raise ValueError(
                f"a {path.ndim}-D numpy array with shape {path.shape} has no "
                "axis labels. Pass axes='TYX' for a time series, axes='ZYX' "
                "for a volume, or the exact higher-dimensional axes."
            )
        if axes_override is None and path.ndim != 2:
            raise ValueError(
                f"numpy arrays must be at least 2-D; got shape {path.shape}"
            )
        if series not in (None, 0):
            raise MovieAnswer(
                f"a numpy array holds one image, so series {_series_value(series)} "
                "does not apply. Leave series out, or give 0.",
                kind="no_such_series", n_images=1,
            )
        input_axes = axes_override or "YX"
        load_info["source_z_index"] = _source_z_index(input_axes, path.shape, z_reduction)
        load_info.update(_stack_counts(input_axes, path.shape))
        array = _reduce_to_tyx(
            path,
            input_axes,
            channel,
            z_reduction,
        )
        dtype = str(path.dtype)
        source = SourceMeta(
            filename=None,
            path=None,
            sha256=None,
            dtype=dtype,
            channel=channel,
            z_reduction=z_reduction,
            axes_override=axes_override,
            raw_axes=None,
            effective_axes=input_axes,
            axis_interpretation_source=(
                "user" if axes_override is not None else "inferred"
            ),
        )
    else:
        p = Path(path).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"No such movie: {p}")
        suffix = p.suffix.lower()

        # An unsupported suffix keeps its own refusal: no image count is
        # known for a file mtrack does not read.
        if (
            suffix in _READABLE_SUFFIXES
            and suffix not in _MICROSCOPE_SUFFIXES
            and suffix not in _TIFF_SUFFIXES
            and series not in (None, 0)
        ):
            raise _one_image_answer(p.name, series)

        if suffix in _MICROSCOPE_SUFFIXES:
            array, meta_found, dtype, load_info = _load_microscope(
                p,
                suffix,
                channel,
                z_reduction,
                axes_override=axes_override,
                frame_range=frame_range,
                series=series,
            )
        elif suffix in _TIFF_SUFFIXES:
            array, meta_found, dtype, load_info = _load_tiff(
                p,
                channel,
                z_reduction,
                axes_override=axes_override,
                frame_range=frame_range,
                series=series,
            )
        elif suffix == ".npy":
            check_float32_copy = True
            array, meta_found, dtype, load_info = _load_npy(
                p,
                channel,
                z_reduction,
                axes_override=axes_override,
            )
        elif suffix in _VIDEO_SUFFIXES:
            if axes_override is not None:
                raise ValueError(
                    "axes override is not supported for compressed video"
                )
            check_float32_copy = True
            array, meta_found, dtype, load_info = _load_video(
                p,
                frame_range=frame_range,
            )
        else:
            raise ValueError(
                f"Unsupported movie format {suffix!r}. mtrack reads "
                f"{'/'.join(sorted(_TIFF_SUFFIXES))}, .npy, "
                f"{'/'.join(sorted(_VIDEO_SUFFIXES))} and the microscope files "
                f"{'/'.join(sorted(_MICROSCOPE_SUFFIXES))}."
            )
        source = SourceMeta(
            filename=p.name,
            path=str(p.resolve()),
            sha256=movie_sha256(p) if compute_hash else None,
            dtype=dtype,
            channel=channel,
            z_reduction=z_reduction,
            axes_override=axes_override,
            raw_axes=load_info.get("raw_axes"),
            effective_axes=load_info.get("effective_axes"),
            axis_interpretation_source=load_info.get(
                "axis_interpretation_source"
            ),
        )

    source_n_frames = int(load_info.get("source_n_frames", array.shape[0]))
    source_frame_indices = load_info.get("source_frame_indices")
    if source_frame_indices is None:
        source_frame_indices = list(range(source_n_frames))
    if load_info.get("frame_range_applied"):
        frame_range_used = load_info.get("frame_range")
    else:
        array, frame_range_used = _apply_frame_range(array, frame_range)
        if frame_range_used is not None:
            source_frame_indices, _ = _frame_indices(source_n_frames, frame_range)
    if check_float32_copy:
        copies = array.dtype != np.float32 or not array.flags.c_contiguous
        _refuse_over_decode_budget(
            source.filename or "movie",
            0 if _is_memory_mapped(array) else int(array.nbytes),
            int(array.size) * 4 if copies else 0,
        )
    frames = np.ascontiguousarray(array, dtype=np.float32)
    if frame_interval_s is None and "frame_interval_irregular" in meta_found:
        detail = meta_found["frame_interval_irregular"]
        warnings.warn(
            f"{source.filename or 'movie'}: the file's frame timing was not used: "
            f"{_irregular_clock_reason(detail)}. mtrack uses one frame interval "
            "per movie, so temporal calibration is withheld. If the acquisition "
            "was regular, pass frame_interval_s to override the file.",
            UserWarning,
            stacklevel=2,
        )
    superseded = meta_found.get("frame_interval_verification") or {}
    if frame_interval_s is None and superseded.get("status") == "delta_t_supersedes_nominal":
        warnings.warn(
            f"{source.filename or 'movie'}: the file declares "
            f"{superseded['nominal_s']:.6g} s per frame, and its time stamps give "
            f"{superseded['delta_t_mean_s']:.6g} s; mtrack times the movie by the "
            "stamps. Pass frame_interval_s to use another interval.",
            UserWarning,
            stacklevel=2,
        )
    if (
        frame_interval_s is None
        and meta_found.get("frame_interval_s") is None
        and meta_found.get("frame_interval_withheld")
    ):
        warnings.warn(
            f"{source.filename or 'movie'}: "
            f"{meta_found['frame_interval_withheld']}",
            UserWarning,
            stacklevel=2,
        )
    calib = _resolve_calibration(pixel_size_um, frame_interval_s, meta_found)

    # Keeping every n-th frame multiplies the interval between the frames that
    # remain. Without this the interval still describes the file, while the
    # frames describe a slower sampling, and every speed comes out n times too
    # fast: displacement per retained frame grows with the stride while the
    # divisor does not. Nothing downstream can detect that, because by then the
    # skipped frames are gone.
    if frame_range_used is not None:
        step = frame_range_used[2]
        if step is not None and int(step) > 1:
            calib.frame_interval_s = calib.frame_interval_s * float(int(step))

    # Non-square pixels: resample the coarser axis onto the finer spacing so
    # the one pixel size in Calibration is right along Y and X alike.
    pixel_resample = deepcopy(meta_found.get("pixel_resample"))
    if pixel_resample is not None and (
        meta_found.get("pixel_size_um") != pixel_resample.get("to_um")
    ):
        pixel_resample = None  # another reader's square calibration won
    if pixel_resample is not None:
        frames = _resample_to_square_pixels(
            frames, pixel_resample, source.filename or "movie"
        )
        if pixel_size_um is not None and not math.isclose(
            float(pixel_size_um), pixel_resample["to_um"],
            rel_tol=PIXEL_ASPECT_TOLERANCE,
        ):
            warnings.warn(
                f"{source.filename or 'movie'}: the movie was resampled to square "
                f"{pixel_resample['to_um']:g} µm pixels, and pixel_size_um="
                f"{float(pixel_size_um):g} now labels those pixels. Pass "
                f"{pixel_resample['to_um']:g} unless the file's sizes are wrong.",
                UserWarning,
                stacklevel=2,
            )

    movie = Movie(frames=frames, calib=calib, meta=source)
    movie.meta.__dict__["_source_n_frames"] = source_n_frames
    movie.meta.__dict__["_source_frame_indices"] = [
        int(value) for value in source_frame_indices
    ]
    frame_times = meta_found.get("source_frame_times_s")
    if frame_times is not None and len(frame_times) == source_n_frames:
        movie.meta.__dict__["_source_frame_times_s"] = frame_times
    movie.meta.__dict__["_image_stage"] = "loaded"
    if "imagej_origin_xy" in meta_found:
        movie.meta.__dict__["_imagej_origin_xy"] = meta_found["imagej_origin_xy"]
    # Calibration provenance beyond the two numbers: X/Y sources, a resample,
    # and a projection's volume scan time. cli.track copies them to params.load.
    axes_record = meta_found.get("pixel_size_axes")
    if axes_record is not None and (
        axes_record.get("y_source") != "metadata" or pixel_resample is not None
    ):
        # Only when the axes differ in size or source: a square file whose
        # metadata gives both axes keeps its result bytes unchanged.
        movie.meta.__dict__["_pixel_size_axes"] = deepcopy(axes_record)
    if pixel_resample is not None:
        movie.meta.__dict__["_pixel_resample"] = pixel_resample
    if meta_found.get("volume_scan_s") is not None:
        movie.meta.__dict__["_volume_scan_s"] = float(meta_found["volume_scan_s"])
    if load_info.get("source_z_index") is not None:
        movie.meta.__dict__["_source_z_index"] = int(load_info["source_z_index"])
    for key in ("source_n_z_planes", "source_n_channels"):
        if load_info.get(key) is not None:
            movie.meta.__dict__["_" + key] = int(load_info[key])
    if load_info.get("frame_interval_verification") is not None:
        # Execution provenance belongs in params.load rather than SourceMeta's
        # strict source-file identity. The tracking pipeline copies this private
        # receipt into its durable result parameters.
        movie.meta.__dict__["_frame_interval_verification"] = deepcopy(
            load_info["frame_interval_verification"]
        )
    if source.sha256 is not None and source.path is not None:
        load_info["source_files"] = movie_source_files(source.path)
    for key in ("series", "reader", "metadata_fields", "source_files"):
        # A microscope file's image, reader and calibration fields, and the
        # files an .oif's digest covers; a TIFF, .npy or video has none, so
        # its result is unchanged.
        if load_info.get(key) is not None:
            movie.meta.__dict__["_" + key] = deepcopy(load_info[key])
    if frame_range_used is not None:
        # Stored so the params record can reproduce the exact slice.
        movie.meta.__dict__.setdefault("_frame_range", frame_range_used)
    return movie


# --------------------------------------------------------------------------
# result serialisation
# --------------------------------------------------------------------------


def _canonical_integer_sort(
    frame: pd.DataFrame,
    fields: Sequence[str],
    *,
    label: str,
) -> pd.DataFrame:
    """Stable numeric ordering independent of pandas extension metadata."""
    ordered = frame.copy()
    temporary: list[str] = []
    for position, field in enumerate(fields):
        key = f"__mtrack_sort_{position}"
        while key in ordered:
            key += "_"
        ordered[key] = np.asarray(
            [
                _result_integer(value, f"{label}[{index}].{field}")
                for index, value in ordered[field].items()
            ],
            dtype=np.int64,
        )
        temporary.append(key)
    return ordered.sort_values(temporary, kind="stable").drop(columns=temporary)


def _tracks_payload(result: Result) -> list[dict[str, Any]]:
    """Assemble the ``tracks`` array, joining points, per-track stats and
    segments into the nested shape the contract specifies."""
    if result.points.empty:
        return []

    spatial_known, temporal_known = _csv_calibration_axes(result)
    points = _canonical_integer_sort(
        result.points, ("track_id", "frame"), label="points"
    )
    stats = result.track_stats
    stats_by_id: dict[int, dict[str, Any]] = {}
    if not stats.empty:
        for row in stats.to_dict(orient="records"):
            stats_by_id[int(row["track_id"])] = row

    segs_by_id: dict[int, list[dict[str, Any]]] = {}
    # Segment kinds are themselves the output of a speed-based state
    # classification.  Masking only their physical cells would still expose
    # transitions inferred with a fallback axis, so incomplete calibration
    # withholds the segment table wholesale.
    if (
        spatial_known
        and temporal_known
        and result.segments is not None
        and not result.segments.empty
    ):
        segs = _canonical_integer_sort(
            result.segments,
            ("track_id", "segment_index"),
            label="segments",
        )
        for row in segs.to_dict(orient="records"):
            segs_by_id.setdefault(int(row["track_id"]), []).append(row)

    out: list[dict[str, Any]] = []
    for track_id, group in points.groupby("track_id", sort=False, observed=True):
        tid = int(track_id)
        gaps = group["gap"].to_numpy().astype(bool) if "gap" in group else np.zeros(len(group), bool)
        measurement_columns = [
            c for c in COMET_MEASUREMENT_COLUMNS if c in group.columns
        ]
        pts: list[dict[str, Any]] = []
        det_ids = (
            group["det_id"].to_numpy(dtype=float, na_value=-1.0)
            if hasattr(group["det_id"], "to_numpy")
            else group["det_id"].to_numpy()
        )
        for row_index, (f, y, x, d, g) in enumerate(
            zip(
                group["frame"].to_numpy(),
                group["y_px"].to_numpy(),
                group["x_px"].to_numpy(),
                det_ids,
                gaps,
            )
        ):
            point = {
                "frame": int(f),
                "y_px": _round(y, ROUND_PX),
                "x_px": _round(x, ROUND_PX),
                "det_id": int(d) if np.isfinite(d) else -1,
                "gap": bool(g),
            }
            for column in measurement_columns:
                point[column] = _round(
                    group[column].iloc[row_index], _measurement_digits(column)
                )
            pts.append(point)
        st = stats_by_id.get(tid, {})
        entry: dict[str, Any] = {
            "id": tid,
            "start_frame": int(st.get("start_frame", group["frame"].min())),
            "end_frame": int(st.get("end_frame", group["frame"].max())),
            "n_points": int(st.get("n_points", int((~gaps).sum()))),
            "n_gaps": int(st.get("n_gaps", int(gaps.sum()))),
            "points": pts,
        }
        for key in (
            "duration_s", "displacement_um", "path_length_um", "straightness",
            "mean_speed_um_min", "speed_sd_um_min", "direction_rad", "msd_alpha",
        ):
            value = st.get(key)
            if key == "duration_s" and not temporal_known:
                value = None
            elif key in {"displacement_um", "path_length_um"} and not spatial_known:
                value = None
            elif key in {"mean_speed_um_min", "speed_sd_um_min"} and not (
                spatial_known and temporal_known
            ):
                value = None
            entry[key] = _round(value, ROUND_DERIVED)
        # The curation verdict, when there is one. Written only if the column
        # exists, so an uncurated result is byte-for-byte what it always was.
        #
        # Without this, `apply_curation(drop_rejected=False)` produced a file
        # that had lost every rejection: the verdict lived only in the in-memory
        # track_stats, and keeping rejected tracks is the default precisely so
        # the rejection stays visible. A reviewer reopening that file saw the
        # tracks back with no sign they had been thrown out.
        status = st.get("status")
        if isinstance(status, str) and status:
            entry["status"] = status
        if tid in segs_by_id:
            entry["segments"] = [
                {
                    "kind": str(s.get("kind", "")),
                    "start_frame": int(s["start_frame"]),
                    "end_frame": int(s["end_frame"]),
                    "speed_um_min": _round(
                        s.get("speed_um_min")
                        if spatial_known and temporal_known
                        else None,
                        ROUND_DERIVED,
                    ),
                    "length_um": _round(
                        s.get("length_um") if spatial_known else None,
                        ROUND_DERIVED,
                    ),
                    "duration_s": _round(
                        s.get("duration_s") if temporal_known else None,
                        ROUND_DERIVED,
                    ),
                    "r2": _round(s.get("r2"), ROUND_DERIVED),
                    **(
                        {
                            "backward": bool(s.get("backward"))
                            if pd.notna(s.get("backward"))
                            else False
                        }
                        if "backward" in s
                        else {}
                    ),
                    # Whether this segment enters the growth rate.
                    **(
                        {
                            "counts_for_growth_rate": bool(
                                s.get("counts_for_growth_rate")
                            )
                            if pd.notna(s.get("counts_for_growth_rate"))
                            else False
                        }
                        if "counts_for_growth_rate" in s
                        else {}
                    ),
                }
                for s in segs_by_id[tid]
            ]
        out.append(entry)
    return out


def _detections_payload(detections: pd.DataFrame) -> list[dict[str, Any]]:
    if detections.empty:
        return []
    cols = {c: detections[c].to_numpy() for c in detections.columns}
    n = len(detections)

    def col(name: str, default: float = np.nan) -> np.ndarray:
        return cols[name] if name in cols else np.full(n, default)

    payload = [
        {
            "frame": int(f),
            "id": int(i),
            "y_px": _round(y, ROUND_PX),
            "x_px": _round(x, ROUND_PX),
            "intensity": _round(inten, ROUND_PX),
            "snr": _round(snr, ROUND_PX),
            "sigma_px": _round(sig, ROUND_PX),
            "angle_rad": _round(ang, ROUND_DERIVED),
            "elongation": _round(elo, ROUND_DERIVED),
        }
        for f, i, y, x, inten, snr, sig, ang, elo in zip(
            col("frame"), col("det_id"), col("y_px"), col("x_px"),
            col("intensity"), col("snr"), col("sigma_px"),
            col("angle_rad"), col("elongation"),
        )
    ]
    for name in COMET_MEASUREMENT_COLUMNS:
        if name not in cols:
            continue
        for row, value in zip(payload, col(name)):
            row[name] = _round(value, _measurement_digits(name))
    # Detection tables are sets keyed by det_id, not ordered observations. A
    # frame-only pandas sort leaves equal-frame rows at the mercy of the sort
    # implementation and dtype stack; that changed the committed demo bytes on
    # Linux while preserving every value. Canonicalise at the serializer seam
    # so archives, viewer bundles and result identities see one order regardless
    # of how a caller constructed the DataFrame.
    payload.sort(key=lambda row: (row["frame"], row["id"]))
    return payload


def _physical_quantity_axes(path: tuple[str, ...]) -> tuple[bool, bool]:
    """Infer the calibration axes consumed by a summary/QC value.

    Contract field names carry their units (``_um``, ``_s`` and ``_min``).
    Checking the complete path also covers scalar leaves inside blocks such as
    ``growth_rate_um_min.median``.  A handful of dimensionless-looking
    diagnostics are derived from physical quantities and are named explicitly.
    """
    joined = ".".join(path).lower()
    needs_spatial = bool(
        re.search(r"(?:^|[._]|\d)um(?:[._]|$)", joined)
    )
    needs_temporal = bool(
        re.search(r"(?:^|[._])(?:s|min)(?:[._]|$)", joined)
    )

    leaf = path[-1].lower() if path else ""
    if leaf in {
        "expected_step_px_at_20um_min",
        "linking_gate_vs_expected_step",
    }:
        needs_spatial = True
        needs_temporal = True
    if len(path) >= 2 and tuple(part.lower() for part in path[-2:]) == (
        "dynamicity",
        "value",
    ):
        needs_spatial = True
        needs_temporal = True
    if (
        len(path) >= 2
        and tuple(part.lower() for part in path[-2:])
        in {
            ("catastrophe", "near_observable_ceiling"),
            ("catastrophe", "exceeds_observable_ceiling"),
        }
    ):
        needs_temporal = True
    return needs_spatial, needs_temporal


def _mask_uncalibrated_quantities(
    value: Any,
    *,
    spatial_known: bool,
    temporal_known: bool,
    path: tuple[str, ...] = (),
) -> Any:
    """Return a deep, axis-aware projection of summary or QC data.

    A block whose key names a physical unit is nulled as a block.  That keeps,
    for example, the statistics inside ``growth_rate_um_min`` together instead
    of retaining a sample count beside a withheld rate.  Pixel/frame and
    dimensionless evidence remains untouched.
    """
    needs_spatial, needs_temporal = _physical_quantity_axes(path)
    if (needs_spatial and not spatial_known) or (
        needs_temporal and not temporal_known
    ):
        return None
    if isinstance(value, dict):
        return {
            key: _mask_uncalibrated_quantities(
                nested,
                spatial_known=spatial_known,
                temporal_known=temporal_known,
                path=path + (str(key),),
            )
            for key, nested in value.items()
        }
    if isinstance(value, list):
        return [
            _mask_uncalibrated_quantities(
                nested,
                spatial_known=spatial_known,
                temporal_known=temporal_known,
                path=path,
            )
            for nested in value
        ]
    return deepcopy(value)


def _calibration_only_verdict(
    spatial_known: bool,
    temporal_known: bool,
) -> str:
    """Neutral replacement for an unverifiable legacy human-readable verdict."""
    if not spatial_known and not temporal_known:
        return (
            "Calibration is incomplete: pixel size and frame interval were not "
            "established. Physical distances, durations, rates, and per-unit "
            "frequencies are withheld."
        )
    if not spatial_known:
        return (
            "Calibration is incomplete: pixel size was not established. "
            "Micrometre distances, physical speeds, and all dynamic-instability "
            "outputs are withheld; independent calibrated durations remain "
            "available."
        )
    return (
        "Calibration is incomplete: frame interval was not established. "
        "Durations, physical speeds, and all dynamic-instability outputs are "
        "withheld; independent calibrated distances remain available."
    )


_DYNAMICS_SUMMARY_FIELDS = {
    "growth_rate_um_min",
    "shrink_rate_um_min",
    "catastrophe_freq_per_min",
    "catastrophe_freq_per_um",
    "rescue_freq_per_min",
    "transition_counts",
    "percent_time",
    "dynamicity_um_min",
}

_INCOMPLETE_CALIBRATION_INVALID_FLAG_CODES = {
    "segments_from_comets",
    "labelled_tip_mode_asserted",
    "dynamics_below_phase_resolution",
    "catastrophe_near_sampling_ceiling",
    "border_censoring_informative",
    "catastrophe_bracket_inverted",
}


def _dynamics_withheld_reason(
    spatial_known: bool,
    temporal_known: bool,
) -> str:
    missing = []
    if not spatial_known:
        missing.append("pixel size")
    if not temporal_known:
        missing.append("frame interval")
    return (
        "Dynamic-instability outputs were withheld because "
        f"{' and '.join(missing)} {'was' if len(missing) == 1 else 'were'} not "
        "established. State segmentation requires both spatial and temporal "
        "calibration."
    )


def _physical_prose_axes(message: str) -> tuple[bool, bool]:
    """Identify explicit physical-unit prose that cannot be field-masked."""
    lowered = message.lower()
    needs_spatial = bool(
        re.search(
            r"(?:µm|μm|\bum\b|\bmicromet(?:er|re)s?\b)",
            lowered,
        )
    )
    needs_temporal = bool(
        re.search(
            r"(?:/min\b|\bper\s+min(?:ute)?s?\b|\bmin(?:ute)?s?\b|"
            r"\bseconds?\b|\bs/frame\b)",
            lowered,
        )
    )
    return needs_spatial, needs_temporal


def _sanitised_flag_message(
    code: str,
    message: str,
    *,
    spatial_known: bool,
    temporal_known: bool,
) -> str:
    """Withhold flag prose that quotes an unavailable physical value.

    A flag message opens with one plain sentence that says what to do
    (``mtrack.qc._lead``). That sentence quotes no physical value, so it is
    kept and only the detail after it is withheld; ``no_calibration``, the
    commonest flag on a first run, would otherwise read as nothing but
    "detail withheld". ``implausible_speed`` is itself a claim about a
    physical speed, so nothing of it is kept.
    """
    needs_spatial, needs_temporal = _physical_prose_axes(message)
    if code == "implausible_speed":
        needs_spatial = True
        needs_temporal = True
    if (needs_spatial and not spatial_known) or (
        needs_temporal and not temporal_known
    ):
        withheld = (
            "Original QC detail withheld because it referenced a physical "
            "quantity whose required calibration was not established. Supply "
            "the missing calibration and re-run QC before interpreting this "
            "flag."
        )
        head, separator, _ = message.partition(". ")
        opening = f"{head}." if separator else ""
        if opening and code != "implausible_speed":
            opening_spatial, opening_temporal = _physical_prose_axes(opening)
            if not opening_spatial and not opening_temporal:
                return f"{opening} {withheld}"
        return withheld
    return message


def _sanitised_summary_and_qc(
    result: Result,
    qc: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project human-facing physical claims through proven calibration axes.

    This runs for every writer as well as for legacy reads.  It is intentionally
    independent of how a ``Result`` was constructed: fallback calibration
    numbers may remain in source provenance, but cannot reappear as publishable
    summary or QC quantities.
    """
    spatial_known, temporal_known = _csv_calibration_axes(result)
    summary_source = result.summary if isinstance(result.summary, dict) else {}
    summary = _mask_uncalibrated_quantities(
        summary_source,
        spatial_known=spatial_known,
        temporal_known=temporal_known,
        path=("summary",),
    )
    if not (spatial_known and temporal_known):
        had_dynamics = (
            "dynamics" in summary_source
            or any(key in summary_source for key in _DYNAMICS_SUMMARY_FIELDS)
        )
        for key in _DYNAMICS_SUMMARY_FIELDS:
            if key in summary:
                summary[key] = None
        if had_dynamics:
            summary["dynamics"] = {
                "status": "skipped",
                "reason": _dynamics_withheld_reason(
                    spatial_known, temporal_known
                ),
            }
    clean_qc = _mask_uncalibrated_quantities(
        qc,
        spatial_known=spatial_known,
        temporal_known=temporal_known,
        path=("qc",),
    )

    report = clean_qc.get("path_speed_report")
    if not (spatial_known and temporal_known) and isinstance(report, dict):
        # No track is eligible for a physical speed after calibration is
        # withdrawn. Project the derived population as well as its numbers,
        # without touching the original assessment or raw input tables.
        scoped_ids = set(result.points["track_id"]) if "track_id" in result.points else set()
        if report.get("population_scope") == "non_rejected" and "status" in result.track_stats:
            rejected = result.track_stats.loc[result.track_stats["status"] == "rejected", "track_id"]
            scoped_ids.difference_update(rejected)
        for field in ("n_tracks_considered", "n_tracks_eligible", "n_tracks_excluded"):
            if field in report:
                report[field] = 0
        if "n_tracks_unavailable" in report:
            report["n_tracks_unavailable"] = len(scoped_ids)

    # Provenance/trust fields are claims too.  When present, reconcile them with
    # the structural Calibration rather than preserving a stale legacy value.
    if "calibration_source" in clean_qc:
        clean_qc["calibration_source"] = result.calib.source
    if "pixel_size_calibration" in clean_qc:
        if result.calib.pixel_size_source is not None:
            clean_qc["pixel_size_calibration"] = result.calib.pixel_size_source
        elif not spatial_known:
            clean_qc["pixel_size_calibration"] = "unknown"
    if "frame_interval_calibration" in clean_qc:
        if result.calib.frame_interval_source is not None:
            clean_qc["frame_interval_calibration"] = (
                result.calib.frame_interval_source
            )
        elif not temporal_known:
            clean_qc["frame_interval_calibration"] = "unknown"
    if "physical_rate_calibrated" in clean_qc:
        clean_qc["physical_rate_calibrated"] = bool(
            spatial_known and temporal_known
        )

    # Free text has no machine-readable unit path.  An old verdict can quote
    # fallback-derived values even after its numeric neighbours are nulled, so
    # replace it wholesale whenever either calibration axis is unavailable.
    if (
        (not spatial_known or not temporal_known)
        and isinstance(clean_qc.get("verdict"), str)
    ):
        # The trust lines stay in front of the replacement. A withheld or
        # not-measured line never carries a value, so it cannot smuggle a
        # fallback-derived number past the rule above; a usable line can, and
        # is dropped with the rest of the old verdict.
        trust = clean_qc.get("trust")
        trust_lines = [
            trust[quantity]["line"]
            for quantity in ("growth_rate", "event_rates")
            if isinstance(trust, dict)
            and isinstance(trust.get(quantity), dict)
            and trust[quantity].get("status") in ("withheld", "not_measured")
            and isinstance(trust[quantity].get("line"), str)
        ]
        clean_qc["verdict"] = " ".join(
            trust_lines
            + [_calibration_only_verdict(spatial_known, temporal_known)]
        )
    flag_entries = clean_qc.get("flags")
    if isinstance(flag_entries, list):
        retained_flags = []
        for entry in flag_entries:
            if not isinstance(entry, dict):
                retained_flags.append(entry)
                continue
            if (
                not (spatial_known and temporal_known)
                and entry.get("code")
                in _INCOMPLETE_CALIBRATION_INVALID_FLAG_CODES
            ):
                continue
            message = entry.get("message")
            if isinstance(message, str):
                entry["message"] = _sanitised_flag_message(
                    str(entry.get("code", "")),
                    message,
                    spatial_known=spatial_known,
                    temporal_known=temporal_known,
                )
            retained_flags.append(entry)
        clean_qc["flags"] = retained_flags
    return summary, clean_qc


def result_to_dict(result: Result, include_detections: bool = True) -> dict[str, Any]:
    """Build the ``mtrack.result.v1`` document as a plain dict.

    Separated from :func:`write_result` so the connector and the viewer encoder
    can embed the same document without a filesystem round-trip.
    """
    _validate_in_memory_result_tables(result)
    flags = list(result.flags)
    qc = dict(result.qc)
    if flags:
        qc["flags"] = [f.to_dict() if isinstance(f, Flag) else dict(f) for f in flags]
    else:
        qc.setdefault("flags", [])
    summary, qc = _sanitised_summary_and_qc(result, qc)
    summary.setdefault(
        "n_detections",
        len(result.detections) if result.detections_present else None,
    )
    summary.setdefault("n_tracks", int(result.n_tracks))
    summary.setdefault("n_tracks_analysed", int(result.n_tracks))
    summary.setdefault("min_track_length_frames", None)

    result_params = _jsonify(result.params)
    # Digest the same JSON-safe parameter representation that is written.
    # Imported/legacy frames may contain ``pd.NA`` or numpy scalars, and a
    # result read back from disk already carries an older execution receipt;
    # neither is scientific input to the new parameter-profile digest.
    result_params["execution"] = execution_receipt(result_params)
    doc: dict[str, Any] = {
        "schema": SCHEMA_RESULT,
        "mtrack_version": MTRACK_VERSION,
        "generated_at": (
            result.generated_at
            or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ),
        "source": _jsonify(result.source.to_dict(result.calib)),
        "params": result_params,
        # A result whose table was never written stays never-written. Emitting
        # `[]` for it would upgrade "we did not look" into the much stronger
        # "we looked and found nothing".
        "detections": (
            _detections_payload(result.detections)
            if include_detections and result.detections_present
            else None
        ),
        "tracks": _tracks_payload(result),
        "summary": _jsonify(summary),
        "qc": _jsonify(qc),
    }
    _validate_result_structure(doc)
    computed_id = _document_result_identity(doc)
    doc["result_id"] = computed_id
    result.result_id = computed_id
    return doc


def _document_result_identity(doc: dict[str, Any]) -> str:
    """Return the deterministic identity for a result document.

    The timestamp and identity field do not describe scientific content.
    Detections are also excluded because callers may omit that optional table
    without changing the tracks, parameters, summaries, or QC that were
    produced by the run. ``params.viewer`` is transport metadata added while a
    result is packaged for display; it does not describe the analysis and must
    not turn an otherwise unchanged result into a different scientific run.
    ``params.execution`` is an audit receipt for the implementation and
    environment, not an analysis choice. It is deliberately excluded too: a
    result read under a newer mtrack build must retain the same scientific
    identity so its existing curation log can still bind to it.
    """
    payload: dict[str, Any] = {}
    for key, value in doc.items():
        if key in {"generated_at", "result_id", "detections"}:
            continue
        if key == "params" and isinstance(value, dict):
            value = {
                param_key: param_value
                for param_key, param_value in value.items()
                if param_key not in {"viewer", "execution"}
            }
        payload[key] = value
    canonical = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def result_identity(result: Result) -> str:
    """Compute the identity from the result's current scientific content."""
    return str(result_to_dict(result, include_detections=False)["result_id"])


def write_result(
    result: Result,
    path: str | os.PathLike[str],
    include_detections: bool = True,
    indent: int = 1,
) -> Path:
    """Serialise a :class:`~mtrack.types.Result` as ``mtrack.result.v1`` JSON.

    Parameters
    ----------
    include_detections
        Write the per-detection table. A 300-frame movie with 30 detections per
        frame adds roughly 1 MB of JSON; the viewer renders tracks without it,
        so set ``False`` for large movies. When omitted the key is present and
        ``null``, which is how a consumer distinguishes "not written" from
        "nothing detected" (an empty list). A result whose own table was never
        written -- ``detections_present`` is ``False`` -- is written as ``null``
        whatever this flag says, so a round trip cannot invent a detector run
        that did not happen.
    indent
        JSON indent. One space keeps the file readable and line-diffable
        without tripling its size.

    Notes
    -----
    Floats are rounded (4 dp for pixel coordinates, 6 for derived physical
    quantities) and non-finite values are written as ``null``, so the document
    is valid strict JSON and byte-identical across reruns apart from
    ``generated_at``. The complete document is written to a private temporary
    file beside the destination and atomically replaces the destination only
    after the write succeeds.
    """
    doc = result_to_dict(result, include_detections=include_detections)
    text = json.dumps(doc, indent=indent, allow_nan=False, sort_keys=False) + "\n"
    payload = text.encode("utf-8")
    written = _atomic_write_bytes(path, payload)
    result.file_result_id = doc["result_id"]
    _warn_if_readers_would_refuse(doc, len(payload), written.name)
    return written


def _warn_if_readers_would_refuse(doc: Any, n_bytes: int, name: str) -> None:
    """Warn when a written document is over the default JSON reader limits.

    mtrack's own readers (``read_result``, the curation tools, the gallery,
    regions and the connector) refuse a document over those limits unless the
    environment that starts mtrack raises them, so the warning names the
    variables, the values that admit this file, and where to set them. The
    connector reads both variables and passes them to the Python it starts,
    but refuses to start with a byte limit above 512 MiB; a larger file is
    told so.
    """
    default_bytes = int(_MAX_JSON_BYTES)
    default_values = int(_MAX_JSON_NODES)
    # A JSON value costs at least 1.5 bytes ("[0]" is two values), so a short
    # document cannot hold too many values and is not walked.
    n_values = (
        _count_json_values(doc) if n_bytes * 2 > default_values * 3 else None
    )
    over: list[str] = []
    if n_bytes > default_bytes:
        over.append(
            f"{n_bytes:,} bytes, over the {default_bytes:,}-byte default "
            f"(set {JSON_BYTES_ENV}={n_bytes})"
        )
    if n_values is not None and n_values > default_values:
        over.append(
            f"{n_values:,} JSON values, over the {default_values:,}-value default "
            f"(set {JSON_VALUES_ENV}={n_values})"
        )
    if not over:
        return
    which = "those variables are" if len(over) > 1 else "that variable is"
    warnings.warn(
        f"{name} holds " + " and ".join(over) + ". mtrack's readers refuse it "
        f"unless {which} set {_where_limits_are_set()}."
        + _connector_byte_ceiling(n_bytes)
        + " Writing the result without its detections table (--no-detections, "
        "or include_detections=False in Python) roughly halves it.",
        UserWarning,
        stacklevel=3,
    )


def _result_integer(value: Any, field: str, *, default: Optional[int] = None) -> int:
    """Parse one contract integer without Python's truncating ``int(float)``.

    The JavaScript/connector reader already rejects fractional and non-finite
    integer fields. Python must make the same decision: accepting ``1.9`` as
    frame 1 changes time, identity and every downstream rate while making a
    malformed document look valid after a round trip.
    """
    if value is None and default is not None:
        return int(default)
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"result {field} must be a finite whole number; got {value!r}")
    if isinstance(value, (int, np.integer)):
        integer = int(value)
    elif isinstance(value, (float, np.floating)):
        numeric = float(value)
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise ValueError(
                f"result {field} must be a finite whole number; got {value!r}"
            )
        integer = int(numeric)
    else:
        raise ValueError(
            f"result {field} must be a finite whole number; got {value!r}"
        )
    # The connector uses Number.isSafeInteger. Enforce the same interoperable
    # range before pandas or JavaScript can round a larger JSON integer to a
    # different identifier.
    if abs(integer) > 2**53 - 1:
        raise ValueError(
            f"result {field} must be a safe finite whole number; got {value!r}"
        )
    return integer


def _result_finite_number(
    value: Any,
    field: str,
    *,
    nullable: bool = False,
) -> Optional[float]:
    """Validate one JSON number without accepting booleans or huge integers."""
    if value is None and nullable:
        return None
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"result {field} must be a finite number; got {value!r}")
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"result {field} must be a finite number; got {value!r}"
        ) from exc
    if not math.isfinite(numeric):
        raise ValueError(f"result {field} must be a finite number; got {value!r}")
    return numeric


def _require_result_keys(
    record: Any,
    required: Sequence[str],
    field: str,
) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise ValueError(f"result {field} must be an object")
    missing = [key for key in required if key not in record]
    if missing:
        raise ValueError(
            f"result {field} is missing required field {missing[0]!r}"
        )
    return record


def _validate_comet_measurements(
    record: dict[str, Any],
    field: str,
    *,
    y_px: float,
    x_px: float,
    height_px: int,
    width_px: int,
) -> None:
    tips: dict[str, Optional[float]] = {"tip_y_px": None, "tip_x_px": None}
    for key, upper in (("tip_y_px", height_px), ("tip_x_px", width_px)):
        if key not in record:
            continue
        tip = _result_finite_number(record[key], f"{field}.{key}", nullable=True)
        tips[key] = tip
        if tip is not None:
            margin = min(64, upper)
            if tip < -margin or tip >= upper + margin:
                raise ValueError(
                    f"result {field}.{key} must be within {margin} px of the "
                    "source image"
                )
    tip_y = tips["tip_y_px"]
    tip_x = tips["tip_x_px"]
    if ("tip_y_px" in record) != ("tip_x_px" in record) or (
        (tip_y is None) != (tip_x is None)
    ):
        raise ValueError(
            f"result {field}.tip_y_px and tip_x_px must be supplied as one "
            "coordinate pair"
        )
    if tip_y is not None or tip_x is not None:
        assert tip_y is not None and tip_x is not None
        dy = tip_y - y_px
        dx = tip_x - x_px
        if math.hypot(dy, dx) > 64:
            raise ValueError(
                f"result {field} places its tip more than 64 px from its centroid"
            )
    widths: dict[str, Optional[float]] = {}
    for key in (
        "comet_length_px",
        "comet_halfmax_extent_px",
        "comet_front_halfwidth_px",
        "comet_rear_halfwidth_px",
    ):
        if key not in record:
            continue
        value = _result_finite_number(
            record[key], f"{field}.{key}", nullable=True
        )
        widths[key] = value
        if value is not None and value < 0:
            raise ValueError(f"result {field}.{key} must be nonnegative")
    legacy = widths.get("comet_length_px")
    canonical = widths.get("comet_halfmax_extent_px")
    if (
        "comet_length_px" in record
        and "comet_halfmax_extent_px" in record
        and (legacy is None) != (canonical is None)
    ):
        raise ValueError(
            f"result {field}.comet_length_px and comet_halfmax_extent_px "
            "must have the same value"
        )
    if (
        legacy is not None
        and canonical is not None
        and not math.isclose(legacy, canonical, rel_tol=0.0, abs_tol=1e-9)
    ):
        raise ValueError(
            f"result {field}.comet_length_px must equal "
            "comet_halfmax_extent_px"
        )
    asymmetry = record.get("tip_direction_asymmetry")
    if "tip_direction_asymmetry" in record:
        asymmetry = _result_finite_number(
            asymmetry,
            f"{field}.tip_direction_asymmetry",
            nullable=True,
        )
        if asymmetry is not None and not 0 <= asymmetry <= 1:
            raise ValueError(
                f"result {field}.tip_direction_asymmetry must be in [0, 1]"
            )


def _validate_execution_receipt(
    receipt: Any,
    *,
    mtrack_version: str,
) -> None:
    """Validate an optional v1 execution receipt without rejecting legacy docs."""
    if receipt is None:
        return
    fields = {
        "semantic_version",
        "source_revision",
        "source_dirty",
        "source_tree_sha256",
        "python_version",
        "platform",
        "implementation",
        "dependencies",
        "parameter_profile_sha256",
    }
    if not isinstance(receipt, dict) or set(receipt) != fields:
        raise ValueError(
            "result params.execution must contain exactly "
            + ", ".join(sorted(fields))
        )
    if receipt["semantic_version"] != mtrack_version:
        raise ValueError(
            "result params.execution.semantic_version must match mtrack_version"
        )
    for key in ("source_tree_sha256", "parameter_profile_sha256"):
        if not isinstance(receipt[key], str) or re.fullmatch(
            r"[0-9a-f]{64}", receipt[key]
        ) is None:
            raise ValueError(f"result params.execution.{key} must be SHA-256 hex")
    revision = receipt["source_revision"]
    if revision is not None and (
        not isinstance(revision, str)
        or re.fullmatch(r"[0-9a-f]{40}", revision) is None
    ):
        raise ValueError(
            "result params.execution.source_revision must be a Git hash or null"
        )
    if receipt["source_dirty"] is not None and not isinstance(
        receipt["source_dirty"], bool
    ):
        raise ValueError(
            "result params.execution.source_dirty must be boolean or null"
        )
    for key in ("python_version", "platform", "implementation"):
        if not isinstance(receipt[key], str) or not receipt[key]:
            raise ValueError(
                f"result params.execution.{key} must be a non-empty string"
            )
    dependencies = receipt["dependencies"]
    if not isinstance(dependencies, dict) or not dependencies:
        raise ValueError(
            "result params.execution.dependencies must be a non-empty object"
        )
    for name, version in dependencies.items():
        if not isinstance(name, str) or not name:
            raise ValueError(
                "result params.execution dependency names must be non-empty strings"
            )
        if version is not None and (not isinstance(version, str) or not version):
            raise ValueError(
                "result params.execution dependency versions must be strings or null"
            )


def _validate_path_speed_report(doc: dict[str, Any]) -> None:
    """Check the optional reporting view against its retained raw population."""
    qc = doc["qc"]
    if "path_speed_report" not in qc:
        return
    report = qc["path_speed_report"]
    count_fields = (
        "n_tracks_considered", "n_tracks_eligible", "n_tracks_excluded",
        "n_tracks_unavailable",
    )
    fields = {
        *count_fields, "raw_median_um_min", "reportable_median_um_min",
        "population_scope", "exclusion_reason",
    }
    prefix = "qc.path_speed_report"
    if not isinstance(report, dict) or set(report) != fields:
        raise ValueError(f"result {prefix} has invalid fields")
    if report["population_scope"] not in {"all_tracks", "non_rejected"}:
        raise ValueError(f"result {prefix}.population_scope is unknown")
    curation = doc.get("params", {}).get("curation")
    if (
        isinstance(curation, dict) and curation.get("qc_scope") == "non_rejected"
        and report["population_scope"] != "non_rejected"
    ):
        raise ValueError(f"result {prefix}.population_scope contradicts params.curation.qc_scope")
    if report["exclusion_reason"] != "path_speed_unreliable":
        raise ValueError(f"result {prefix}.exclusion_reason is unknown")
    for field in count_fields:
        if _result_integer(report[field], f"{prefix}.{field}") < 0:
            raise ValueError(f"result {prefix}.{field} must be nonnegative")
    tracks = {
        track["id"]: track for track in doc["tracks"]
        if report["population_scope"] == "all_tracks"
        or track.get("status") != "rejected"
    }
    ids = qc.get("path_speed_unreliable_track_ids")
    if not isinstance(ids, list):
        raise ValueError(f"result {prefix} requires path_speed_unreliable_track_ids")
    excluded_ids = [
        _result_integer(value, "qc.path_speed_unreliable_track_ids") for value in ids
    ]
    excluded_set = set(excluded_ids)
    if len(excluded_set) != len(excluded_ids) or not excluded_set <= set(tracks):
        raise ValueError(f"result {prefix} exclusion IDs must be unique scoped track IDs")
    source = doc["source"]
    physical = all(
        source.get(field) in {"metadata", "user"}
        or (source.get(field) is None and source["calibration_source"] in {"metadata", "user"})
        for field in ("pixel_size_calibration_source", "frame_interval_calibration_source")
    )
    speeds = {}
    for tid, track in tracks.items():
        speed = _result_finite_number(
            track["mean_speed_um_min"], f"track {tid}.mean_speed_um_min", nullable=True
        )
        if physical and speed is not None:
            speeds[tid] = speed
    eligible = {tid: speed for tid, speed in speeds.items() if tid not in excluded_set}
    expected_counts = {
        "n_tracks_considered": len(speeds),
        "n_tracks_eligible": len(eligible),
        "n_tracks_excluded": len(speeds) - len(eligible),
        "n_tracks_unavailable": len(tracks) - len(speeds),
    }
    for field, expected in expected_counts.items():
        if report[field] != expected:
            raise ValueError(f"result {prefix}.{field} contradicts the scoped raw tracks")

    def median(values: Any) -> Optional[float]:
        ordered = sorted(values)
        n = len(ordered)
        if not n:
            return None
        return ordered[n // 2] if n % 2 else ordered[n // 2 - 1] / 2 + ordered[n // 2] / 2

    for field, expected in (
        ("raw_median_um_min", median(speeds.values())),
        ("reportable_median_um_min", median(eligible.values())),
    ):
        actual = _result_finite_number(report[field], f"{prefix}.{field}", nullable=True)
        if (actual is None) != (expected is None) or (
            actual is not None and expected is not None
            and not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1.000001e-6)
        ):
            raise ValueError(f"result {prefix}.{field} contradicts the scoped raw tracks")
    for field in ("median_path_speed_um_min", "median_speed_um_min"):
        value = doc.get("summary", {}).get(field)
        if value is not None:
            actual = _result_finite_number(value, f"summary.{field}")
            expected = report["raw_median_um_min"]
            if expected is None or not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1.000001e-6):
                raise ValueError(f"result {prefix}.raw_median_um_min contradicts summary.{field}")
    if "median_speed_um_min" not in qc:
        raise ValueError(f"result {prefix} requires qc.median_speed_um_min")
    alias = _result_finite_number(qc["median_speed_um_min"], "qc.median_speed_um_min", nullable=True)
    if alias != report["reportable_median_um_min"]:
        raise ValueError(f"result {prefix} contradicts qc.median_speed_um_min")


def _validate_result_structure(doc: dict[str, Any]) -> None:
    """Enforce the cross-language structural contract before deserialising."""
    _require_result_keys(
        doc,
        (
            "schema",
            "mtrack_version",
            "generated_at",
            "source",
            "params",
            "detections",
            "tracks",
            "summary",
            "qc",
        ),
        "document",
    )
    for key in ("mtrack_version", "generated_at"):
        if not isinstance(doc[key], str) or not doc[key]:
            raise ValueError(f"result {key} must be a non-empty string")
    _validate_utc_timestamp(doc["generated_at"], "result generated_at")
    source = _require_result_keys(
        doc["source"],
        (
            "filename",
            "path",
            "sha256",
            "n_frames",
            "height_px",
            "width_px",
            "dtype",
            "channel",
            "pixel_size_um",
            "frame_interval_s",
            "calibration_source",
        ),
        "source",
    )
    n_frames = _result_integer(source["n_frames"], "source.n_frames")
    height_px = _result_integer(source["height_px"], "source.height_px")
    width_px = _result_integer(source["width_px"], "source.width_px")
    channel = _result_integer(source["channel"], "source.channel")
    for name, value in (
        ("n_frames", n_frames),
        ("height_px", height_px),
        ("width_px", width_px),
    ):
        if value < 1:
            raise ValueError(f"result source.{name} must be greater than zero")
    if channel < 0:
        raise ValueError("result source.channel must be nonnegative")
    for key in ("filename", "path"):
        if source[key] is not None and (
            not isinstance(source[key], str) or not source[key]
        ):
            raise ValueError(f"result source.{key} must be a string or null")
    sha256 = source["sha256"]
    if sha256 is not None and (
        not isinstance(sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", sha256) is None
    ):
        raise ValueError(
            "result source.sha256 must be null or 64 lowercase hexadecimal characters"
        )
    if not isinstance(source["dtype"], str) or not source["dtype"]:
        raise ValueError("result source.dtype must be a non-empty string")
    for key in ("pixel_size_um", "frame_interval_s"):
        try:
            numeric = _result_finite_number(source[key], f"source.{key}")
        except ValueError as exc:
            raise ValueError(f"Invalid calibration in result source: {exc}") from exc
        if numeric is None or numeric <= 0:
            raise ValueError(
                f"Invalid calibration in result source: {key} must be greater than zero"
            )
    calibration_source = source["calibration_source"]
    if calibration_source not in {"metadata", "user", "assumed"}:
        raise ValueError(
            "Invalid calibration in result source: calibration_source is unknown"
        )
    axis_sources = []
    for key in (
        "pixel_size_calibration_source",
        "frame_interval_calibration_source",
    ):
        value = source.get(key)
        if value is not None and value not in {"metadata", "user", "assumed"}:
            raise ValueError(
                f"Invalid calibration in result source: {key} is unknown"
            )
        axis_sources.append(value)
    if all(value is not None for value in axis_sources):
        expected = (
            "assumed"
            if "assumed" in axis_sources
            else ("user" if "user" in axis_sources else "metadata")
        )
        if calibration_source != expected:
            raise ValueError(
                "Invalid calibration in result source: calibration_source "
                "contradicts per-axis provenance"
            )

    if not isinstance(doc["params"], dict):
        raise ValueError("result params must be an object")
    _validate_execution_receipt(
        doc["params"].get("execution"),
        mtrack_version=doc["mtrack_version"],
    )
    if not isinstance(doc["summary"], dict):
        raise ValueError("result summary must be an object")
    if not isinstance(doc["qc"], dict):
        raise ValueError("result qc must be an object")

    detections = doc["detections"]
    if detections is not None and not isinstance(detections, list):
        raise ValueError("result detections must be a list or null")
    detection_ids: Optional[set[int]] = None
    if detections is not None:
        detection_ids = set()
        for index, raw in enumerate(detections):
            field = f"detections[{index}]"
            detection = _require_result_keys(
                raw,
                (
                    "frame",
                    "id",
                    "y_px",
                    "x_px",
                    "intensity",
                    "snr",
                    "sigma_px",
                    "angle_rad",
                    "elongation",
                ),
                field,
            )
            frame = _result_integer(detection["frame"], f"{field}.frame")
            det_id = _result_integer(detection["id"], f"{field}.id")
            if frame < 0 or frame >= n_frames:
                raise ValueError(f"result {field}.frame is outside the source")
            if det_id < 0:
                raise ValueError(f"result {field}.id must be nonnegative")
            if det_id in detection_ids:
                raise ValueError("result detections contains duplicate ids")
            detection_ids.add(det_id)
            y_px = _result_finite_number(detection["y_px"], f"{field}.y_px")
            x_px = _result_finite_number(detection["x_px"], f"{field}.x_px")
            assert y_px is not None and x_px is not None
            if not 0 <= y_px < height_px or not 0 <= x_px < width_px:
                raise ValueError(f"result {field} centroid is outside the source image")
            for key in ("intensity", "snr", "sigma_px", "angle_rad", "elongation"):
                _result_finite_number(
                    detection[key], f"{field}.{key}", nullable=True
                )
            _validate_comet_measurements(
                detection,
                field,
                y_px=y_px,
                x_px=x_px,
                height_px=height_px,
                width_px=width_px,
            )

    tracks = doc["tracks"]
    if not isinstance(tracks, list):
        raise ValueError("result tracks must be a list")
    track_ids: set[int] = set()
    referenced_detection_ids: set[int] = set()
    stat_fields = (
        "duration_s",
        "displacement_um",
        "path_length_um",
        "straightness",
        "mean_speed_um_min",
        "speed_sd_um_min",
        "direction_rad",
        "msd_alpha",
    )
    for track_index, raw in enumerate(tracks):
        field = f"tracks[{track_index}]"
        track = _require_result_keys(
            raw,
            (
                "id",
                "start_frame",
                "end_frame",
                "n_points",
                "n_gaps",
                "points",
                *stat_fields,
            ),
            field,
        )
        tid = _result_integer(track["id"], f"{field}.id")
        if tid < 0:
            raise ValueError(f"result {field}.id must be nonnegative")
        if tid in track_ids:
            raise ValueError("result tracks contains duplicate ids")
        track_ids.add(tid)
        start = _result_integer(track["start_frame"], f"track {tid}.start_frame")
        end = _result_integer(track["end_frame"], f"track {tid}.end_frame")
        n_points = _result_integer(track["n_points"], f"track {tid}.n_points")
        n_gaps = _result_integer(track["n_gaps"], f"track {tid}.n_gaps")
        if min(start, end, n_points, n_gaps) < 0:
            raise ValueError(f"result track {tid} counts and bounds must be nonnegative")
        if end < start or end >= n_frames:
            raise ValueError(f"result track {tid} bounds are outside the source")
        points = track["points"]
        if not isinstance(points, list) or not points:
            raise ValueError(f"result track {tid}.points must contain at least one point")
        frames: list[int] = []
        gap_count = 0
        for point_index, raw_point in enumerate(points):
            point_field = f"track {tid} points[{point_index}]"
            point = _require_result_keys(
                raw_point,
                ("frame", "y_px", "x_px", "det_id", "gap"),
                point_field,
            )
            frame = _result_integer(point["frame"], f"{point_field}.frame")
            det_id = _result_integer(point["det_id"], f"{point_field}.det_id")
            gap = point["gap"]
            if not isinstance(gap, (bool, np.bool_)):
                raise ValueError(f"result {point_field}.gap must be a boolean")
            if frame < 0 or frame >= n_frames:
                raise ValueError(f"result {point_field}.frame is outside the source")
            if gap and det_id != -1:
                raise ValueError(
                    f"result {point_field} gap points must use det_id -1"
                )
            if det_id < -1:
                raise ValueError(f"result {point_field}.det_id must be nonnegative")
            if (
                detection_ids is not None
                and not gap
                and det_id >= 0
                and det_id not in detection_ids
            ):
                raise ValueError(
                    f"result {point_field} references absent detection id {det_id}"
                )
            if not gap and det_id >= 0:
                if det_id in referenced_detection_ids:
                    raise ValueError(
                        f"result detection id {det_id} is referenced by more than "
                        "one track point"
                    )
                referenced_detection_ids.add(det_id)
            y_px = _result_finite_number(point["y_px"], f"{point_field}.y_px")
            x_px = _result_finite_number(point["x_px"], f"{point_field}.x_px")
            assert y_px is not None and x_px is not None
            if not 0 <= y_px < height_px or not 0 <= x_px < width_px:
                raise ValueError(f"result {point_field} centroid is outside the source image")
            _validate_comet_measurements(
                point,
                point_field,
                y_px=y_px,
                x_px=x_px,
                height_px=height_px,
                width_px=width_px,
            )
            if gap:
                for measurement in COMET_MEASUREMENT_COLUMNS:
                    if measurement in point and point[measurement] is not None:
                        raise ValueError(
                            f"result {point_field}.{measurement} must be null on "
                            "an interpolated gap point"
                        )
            frames.append(frame)
            gap_count += int(bool(gap))
        if any(current <= previous for previous, current in zip(frames, frames[1:])):
            raise ValueError(f"result track {tid}.points must be ordered by increasing frame")
        if start != frames[0] or end != frames[-1]:
            raise ValueError(
                f"result track {tid}.start_frame/end_frame must equal point bounds"
            )
        if n_gaps != gap_count or n_points != len(points) - gap_count:
            raise ValueError(
                f"result track {tid}.n_points/n_gaps do not count its points"
            )
        for key in stat_fields:
            _result_finite_number(track[key], f"track {tid}.{key}", nullable=True)

        segments = track.get("segments", [])
        if not isinstance(segments, list):
            raise ValueError(f"result track {tid}.segments must be a list")
        for segment_index, raw_segment in enumerate(segments):
            segment_field = f"track {tid} segments[{segment_index}]"
            segment = _require_result_keys(
                raw_segment,
                (
                    "kind",
                    "start_frame",
                    "end_frame",
                    "duration_s",
                    "length_um",
                    "speed_um_min",
                    "r2",
                ),
                segment_field,
            )
            if segment["kind"] not in {"growth", "pause", "shrink"}:
                raise ValueError(f"result {segment_field}.kind is unknown")
            seg_start = _result_integer(
                segment["start_frame"], f"{segment_field}.start_frame"
            )
            seg_end = _result_integer(
                segment["end_frame"], f"{segment_field}.end_frame"
            )
            if seg_start < start or seg_end > end or seg_end < seg_start:
                raise ValueError(f"result {segment_field} is outside its track bounds")
            for key in ("duration_s", "length_um", "speed_um_min", "r2"):
                _result_finite_number(
                    segment[key], f"{segment_field}.{key}", nullable=True
                )
            if "backward" in segment and not isinstance(
                segment["backward"], (bool, np.bool_)
            ):
                raise ValueError(f"result {segment_field}.backward must be a boolean")

    summary = doc["summary"]
    _require_result_keys(
        summary,
        (
            "n_detections",
            "n_tracks",
            "n_tracks_analysed",
            "min_track_length_frames",
        ),
        "summary",
    )
    n_detections = (
        None
        if summary["n_detections"] is None
        else _result_integer(summary["n_detections"], "summary.n_detections")
    )
    n_tracks = _result_integer(summary["n_tracks"], "summary.n_tracks")
    n_analysed = _result_integer(
        summary["n_tracks_analysed"], "summary.n_tracks_analysed"
    )
    min_track_length = (
        None
        if summary["min_track_length_frames"] is None
        else _result_integer(
            summary["min_track_length_frames"],
            "summary.min_track_length_frames",
        )
    )
    if n_analysed < 0 or n_analysed > n_tracks:
        raise ValueError(
            "result summary.n_tracks_analysed must be between zero and n_tracks"
        )
    if n_analysed > len(tracks):
        raise ValueError(
            "result summary.n_tracks_analysed cannot exceed the stored tracks length"
        )
    if min_track_length is not None and min_track_length < 1:
        raise ValueError("result summary.min_track_length_frames must be positive")
    if detections is not None:
        if n_detections != len(detections):
            raise ValueError(
                "result summary.n_detections must equal detections length"
            )
    elif n_detections is not None and n_detections < 0:
        raise ValueError("result summary.n_detections must be nonnegative or null")

    qc = doc["qc"]
    for key in ("fraction_tracks_lt_5_frames", "fraction_gap_points"):
        if key not in qc:
            continue
        fraction = _result_finite_number(
            qc[key], f"qc.{key}", nullable=True
        )
        if fraction is not None and not 0.0 <= fraction <= 1.0:
            raise ValueError(f"result qc.{key} must be between zero and one")
    _validate_path_speed_report(doc)
    flags = qc.get("flags")
    if not isinstance(flags, list):
        raise ValueError("result qc.flags must be a list")
    for index, raw_flag in enumerate(flags):
        flag = _require_result_keys(
            raw_flag, ("level", "code", "message"), f"qc.flags[{index}]"
        )
        if flag["level"] not in {"info", "warn", "error"}:
            raise ValueError(f"result qc.flags[{index}].level is unknown")
        for key in ("code", "message"):
            if not isinstance(flag[key], str) or not flag[key]:
                raise ValueError(
                    f"result qc.flags[{index}].{key} must be a non-empty string"
                )


def _validate_in_memory_result_tables(result: Result) -> None:
    """Reject malformed tables before lossy casts or null conversion."""
    integer_fields = (
        ("detections", result.detections, ("frame", "det_id")),
        ("points", result.points, ("track_id", "frame", "det_id")),
        (
            "track_stats",
            result.track_stats,
            ("track_id", "start_frame", "end_frame", "n_points", "n_gaps"),
        ),
        (
            "segments",
            result.segments,
            ("track_id", "segment_index", "start_frame", "end_frame"),
        ),
    )
    for table_name, frame, fields in integer_fields:
        if frame is None or frame.empty:
            continue
        for field in fields:
            if field not in frame:
                continue
            for row_index, value in frame[field].items():
                integer = _result_integer(
                    value, f"{table_name}[{row_index}].{field}"
                )
                if field == "track_id" and integer < 0:
                    raise ValueError(
                        f"result {table_name}[{row_index}].{field} has a negative id"
                    )
                if field == "det_id" and integer < -1:
                    raise ValueError(
                        f"result {table_name}[{row_index}].{field} has a negative id"
                    )
                if field == "det_id" and table_name == "detections" and integer < 0:
                    raise ValueError(
                        f"result {table_name}[{row_index}].{field} has a negative id"
                    )
    for table_name, frame in (("detections", result.detections), ("points", result.points)):
        if frame is None or frame.empty:
            continue
        for field in ("y_px", "x_px"):
            for row_index, value in frame[field].items():
                _result_finite_number(value, f"{table_name}[{row_index}].{field}")
    if result.points is not None and not result.points.empty:
        for row_index, value in result.points["gap"].items():
            if not isinstance(value, (bool, np.bool_)):
                raise ValueError(f"result points[{row_index}].gap must be a boolean")

    point_track_ids: set[int] = set()
    used_detection_ids: set[int] = set()
    if result.points is not None and not result.points.empty:
        point_track_ids = {
            _result_integer(value, f"points[{row_index}].track_id")
            for row_index, value in result.points["track_id"].items()
        }
        for row_index, row in result.points.iterrows():
            gap = bool(row["gap"])
            det_id = _result_integer(row["det_id"], f"points[{row_index}].det_id")
            if gap and det_id != -1:
                raise ValueError(
                    f"result points[{row_index}] gap points must use det_id -1"
                )
            if not gap and det_id >= 0:
                if det_id in used_detection_ids:
                    raise ValueError(
                        f"result detection id {det_id} is referenced by more than "
                        "one track point"
                    )
                used_detection_ids.add(det_id)
            if gap:
                for measurement in COMET_MEASUREMENT_COLUMNS:
                    if measurement in result.points and not pd.isna(row[measurement]):
                        raise ValueError(
                            f"result points[{row_index}].{measurement} must be "
                            "missing on an interpolated gap point"
                        )

    if result.track_stats is not None and not result.track_stats.empty:
        stat_ids = [
            _result_integer(value, f"track_stats[{row_index}].track_id")
            for row_index, value in result.track_stats["track_id"].items()
        ]
        if len(stat_ids) != len(set(stat_ids)):
            raise ValueError("result track_stats contains duplicate track ids")
        orphaned = set(stat_ids) - point_track_ids
        if orphaned:
            raise ValueError(
                "result track_stats references tracks absent from points: "
                + ", ".join(str(value) for value in sorted(orphaned))
            )

    if result.segments is not None and not result.segments.empty:
        segment_keys: list[tuple[int, int]] = []
        for row_index, row in result.segments.iterrows():
            segment_keys.append(
                (
                    _result_integer(row["track_id"], f"segments[{row_index}].track_id"),
                    _result_integer(
                        row["segment_index"], f"segments[{row_index}].segment_index"
                    ),
                )
            )
        if len(segment_keys) != len(set(segment_keys)):
            raise ValueError("result segments contains duplicate track/segment ids")
        orphaned = {track_id for track_id, _ in segment_keys} - point_track_ids
        if orphaned:
            raise ValueError(
                "result segments references tracks absent from points: "
                + ", ".join(str(value) for value in sorted(orphaned))
            )


def _validate_result_integer_fields(doc: dict[str, Any]) -> None:
    """Reject malformed contract integers before identity canonicalisation.

    Non-finite values otherwise reach ``json.dumps(..., allow_nan=False)`` in
    the identity code first and raise a generic JSON error. Preflighting gives
    fractional and non-finite values the same field-specific rejection whether
    or not a document carries a declared result identity.
    """
    source = doc.get("source") or {}
    for field in ("n_frames", "height_px", "width_px", "channel"):
        _result_integer(source.get(field), f"source.{field}", default=0)
    detections = doc.get("detections")
    if isinstance(detections, list):
        for index, detection in enumerate(detections):
            _result_integer(detection.get("frame"), f"detections[{index}].frame")
            _result_integer(detection.get("id"), f"detections[{index}].id")
    for track_index, track in enumerate(doc.get("tracks") or []):
        tid = _result_integer(track.get("id"), f"tracks[{track_index}].id")
        for field in ("start_frame", "end_frame", "n_points", "n_gaps"):
            _result_integer(
                track.get(field), f"track {tid}.{field}", default=0
            )
        for point_index, point in enumerate(track.get("points") or []):
            _result_integer(
                point.get("frame"), f"track {tid} points[{point_index}].frame"
            )
            _result_integer(
                point.get("det_id"),
                f"track {tid} points[{point_index}].det_id",
                default=-1,
            )
        for segment_index, segment in enumerate(track.get("segments") or []):
            for field in ("start_frame", "end_frame"):
                _result_integer(
                    segment.get(field),
                    f"track {tid} segments[{segment_index}].{field}",
                )


def _has_unpaired_surrogate(value: str) -> bool:
    """Return whether *value* contains invalid standalone UTF-16 surrogates."""
    index = 0
    while index < len(value):
        code = ord(value[index])
        if 0xD800 <= code <= 0xDBFF:
            if index + 1 >= len(value) or not (
                0xDC00 <= ord(value[index + 1]) <= 0xDFFF
            ):
                return True
            index += 2
            continue
        if 0xDC00 <= code <= 0xDFFF:
            return True
        index += 1
    return False


def _positive_count_from_env(name: str) -> Optional[int]:
    """The whole number in environment variable ``name``; None when unset or empty."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if not (text.isascii() and text.isdigit()) or int(text) <= 0:
        raise ValueError(
            f"{name} must be a positive whole number, such as 50000000; it is "
            f"set to {text[:40]!r}. Correct it or unset it."
        )
    return int(text)


def _where_limits_are_set() -> str:
    """Where the JSON limit variables take effect, for a refusal or warning."""
    return (
        "in the environment that starts mtrack (for the connector, in its "
        "registration's env)"
    )


def _connector_byte_ceiling(n_bytes: int) -> str:
    """The sentence a byte advice needs when the connector cannot follow it."""
    if n_bytes <= _CONNECTOR_MAX_INPUT_BYTES:
        return ""
    return (
        f" The connector refuses to start with {JSON_BYTES_ENV} above "
        f"{_CONNECTOR_MAX_INPUT_BYTES:,} bytes (512 MiB), so only mtrack run "
        "outside the connector can read this file."
    )

def _json_byte_limit() -> int:
    """Largest JSON document a Python reader accepts, in bytes."""
    configured = _positive_bytes_from_env(JSON_BYTES_ENV)
    return configured if configured is not None else int(_MAX_JSON_BYTES)


def _json_value_limit() -> int:
    """Most JSON values (objects, arrays, strings, numbers...) one document may hold."""
    configured = _positive_count_from_env(JSON_VALUES_ENV)
    return configured if configured is not None else int(_MAX_JSON_NODES)


def _too_many_json_values(label: str, limit: int) -> ValueError:
    return ValueError(
        f"{label} JSON contains more than {limit:,} values, the limit for one "
        f"document. If this is an mtrack file, raise {JSON_VALUES_ENV} (for "
        f"example to {2 * limit}) {_where_limits_are_set()}. A result "
        "written without its detections table (--no-detections, or "
        "include_detections=False in Python) holds about half as many values."
    )


def _count_json_values(value: Any, stop_after: Optional[int] = None) -> int:
    """Count the JSON values in a parsed tree, the way the readers count them."""
    nodes = 0
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        nodes += 1
        if stop_after is not None and nodes > stop_after:
            return nodes
        if isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
    return nodes


def _validate_json_resource_budget(value: Any, label: str) -> None:
    """Bound a parsed JSON tree before schema-specific code walks it.

    The traversal is iterative so the guard itself cannot overflow Python's
    recursion limit.  It intentionally counts JSON values rather than Python
    container slots, matching the connector's process-boundary budget.
    """
    def descendants(values: Any, depth: int) -> Any:
        for nested in values:
            yield nested, depth

    limit = _json_value_limit()
    nodes = 0
    stack = [iter(((value, 0),))]
    while stack:
        try:
            current, depth = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        nodes += 1
        if nodes > limit:
            raise _too_many_json_values(label, limit)
        if depth > _MAX_JSON_DEPTH:
            raise ValueError(
                f"{label} JSON exceeds {_MAX_JSON_DEPTH} levels of nesting"
            )
        if isinstance(current, str):
            if _has_unpaired_surrogate(current):
                raise ValueError(f"{label} JSON contains an unpaired Unicode surrogate")
        elif isinstance(current, list):
            stack.append(descendants(current, depth + 1))
        elif isinstance(current, dict):
            for key in current:
                if _has_unpaired_surrogate(key):
                    raise ValueError(
                        f"{label} JSON contains an object key with an unpaired "
                        "Unicode surrogate"
                    )
            stack.append(descendants(current.values(), depth + 1))


#: Bytes :func:`_json_structure` examines at a time. Its working arrays hold
#: an int64 or two for each byte, so a document of any size costs a few
#: megabytes beyond its own bytes.
_JSON_SCAN_CHUNK = 1 << 18
_JSON_WHITESPACE = np.zeros(256, dtype=bool)
_JSON_WHITESPACE[[9, 10, 13, 32]] = True


def _json_structure_bytes(
    payload: bytes, limit: int, max_depth: int
) -> tuple[Optional[str], int, int]:
    """The byte-at-a-time JSON scan, kept for input that is not JSON.

    Returns the first limit crossed (``"values"`` or ``"depth"``) or None,
    the values counted to that point, and the deepest nesting seen. Colons
    name object values; array values are the first token after ``[`` and
    after each array comma. Brackets inside strings are skipped, including
    escaped quotes. A close with nothing open is ignored.
    """
    nodes = 1
    contexts: list[list[Any]] = []
    in_string = False
    escaped = False
    whitespace = b" \t\r\n"
    deepest = 0
    for byte in payload:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte in whitespace:
            continue

        if contexts and contexts[-1][0] == ord("[") and contexts[-1][1]:
            if byte not in (ord("]"), ord(",")):
                nodes += 1
                contexts[-1][1] = False
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("["), ord("{")):
            contexts.append([byte, byte == ord("[")])
            deepest = max(deepest, len(contexts))
            if len(contexts) > max_depth:
                return "depth", nodes, deepest
        elif byte in (ord("]"), ord("}")):
            if contexts:
                contexts.pop()
        elif byte == ord(":"):
            nodes += 1
        elif byte == ord(",") and contexts and contexts[-1][0] == ord("["):
            contexts[-1][1] = True
        if nodes > limit:
            return "values", nodes, deepest
    return None, nodes, deepest


def _json_structure(
    payload: bytes, limit: int, max_depth: int, chunk: int = _JSON_SCAN_CHUNK
) -> tuple[Optional[str], int, int]:
    """:func:`_json_structure_bytes`'s answer, computed a chunk at a time.

    The byte loop took 13.5 s over a 105 MB result. This pass finds the same
    tokens with numpy: the bytes outside strings, the depth after each
    bracket (never below zero), the container each comma sits in, and the
    first token after ``[`` or an array comma. It reports the limit the byte
    loop would cross first, at the token where it would cross it.

    Quotes are classified by the parity of the backslashes before them, which
    is the rule inside a string. Outside a string a backslash is not JSON,
    and there that rule can misread the next quote; the first place the two
    readings differ always has a backslash outside a string, so a chunk that
    has one hands the whole document to the byte loop.
    """
    data = np.frombuffer(payload, dtype=np.uint8)
    nodes = 1
    depth = 0
    deepest = 0
    in_string = False
    backslashes = 0
    pending = False
    arrays: list[bool] = []
    for start in range(0, len(data), chunk):
        part = data[start:start + chunk]
        index = np.arange(len(part))
        is_backslash = part == 92
        last_other = np.maximum.accumulate(np.where(is_backslash, -1, index))
        before = np.concatenate(([-1], last_other[:-1]))
        run = np.where(before == -1, index + backslashes, index - 1 - before)
        toggle = (part == 34) & (run % 2 == 0)
        toggles = np.cumsum(toggle) + int(in_string)
        inside = (toggles - toggle) % 2 == 1
        if np.any(is_backslash & ~inside):
            return _json_structure_bytes(payload, limit, max_depth)
        kind = part[np.flatnonzero(~inside & ~_JSON_WHITESPACE[part])]
        is_open = (kind == 91) | (kind == 123)
        is_close = (kind == 93) | (kind == 125)
        walk = depth + np.cumsum(is_open.astype(np.int64) - is_close.astype(np.int64))
        level = walk - np.minimum(0, np.minimum.accumulate(walk))
        # Each comma's container is the last open at its level, in this
        # chunk or carried in from an earlier one.
        is_comma = kind == 44
        events = np.flatnonzero(is_open | (is_comma & (level > 0)))
        order = events[np.lexsort((events, level[events]))]
        event_level = level[order]
        event_open = is_open[order]
        last_open = np.maximum.accumulate(
            np.where(event_open, np.arange(len(order)), -1)
        )
        found = last_open >= np.searchsorted(event_level, event_level, side="left")
        in_array = np.zeros(len(order), dtype=bool)
        in_array[found] = kind[order[last_open[found]]] == 91
        carried = np.array(arrays + [False], dtype=bool)
        missing = ~found
        in_array[missing] = (event_level[missing] <= len(arrays)) & carried[
            np.minimum(event_level[missing], len(arrays)) - 1
        ]
        array_comma = np.zeros(len(kind), dtype=bool)
        array_comma[order[~event_open]] = in_array[~event_open]
        opens_value = (kind == 91) | array_comma
        follows = np.concatenate(([pending], opens_value[:-1]))
        starts = follows & (kind != 93) & ~is_comma
        count = nodes + np.cumsum(starts.astype(np.int64) + (kind == 58))
        over_values = np.flatnonzero(count > limit)
        over_depth = np.flatnonzero(is_open & (level > max_depth))
        if len(over_values) or len(over_depth):
            first_values = int(over_values[0]) if len(over_values) else len(kind)
            first_depth = int(over_depth[0]) if len(over_depth) else len(kind)
            at = min(first_values, first_depth)
            seen = max(deepest, int(level[: at + 1].max(initial=0)))
            crossed = "depth" if first_depth <= first_values else "values"
            return crossed, int(count[at]), seen
        if len(kind):
            nodes = int(count[-1])
            deepest = max(deepest, int(level.max()))
            depth = int(level[-1])
            pending = bool(opens_value[-1])
            open_order = order[event_open]
            open_levels = event_level[event_open]
            arrays = arrays[:depth] + [False] * max(0, depth - len(arrays))
            for target in range(1, depth + 1):
                here = open_order[open_levels == target]
                if len(here):
                    arrays[target - 1] = bool(kind[here[-1]] == 91)
        if len(part):
            in_string = bool(toggles[-1] % 2 == 1)
            backslashes = (
                backslashes + len(part) if last_other[-1] == -1
                else len(part) - 1 - int(last_other[-1])
            )
    return None, nodes, deepest


def _preflight_json_structure(payload: bytes, label: str) -> None:
    """Bound JSON values and nesting before ``json.loads`` builds the tree."""
    limit = _json_value_limit()
    crossed, _nodes, _deepest = _json_structure(payload, limit, _MAX_JSON_DEPTH)
    if crossed == "depth":
        raise ValueError(f"{label} JSON exceeds {_MAX_JSON_DEPTH} levels of nesting")
    if crossed == "values":
        raise _too_many_json_values(label, limit)


_MTRACK_SCHEMA_NAME = re.compile(r"mtrack\.[a-z0-9_.-]{1,80}")
_ABSENT = object()


def describe_schema_value(value: Any = _ABSENT) -> str:
    """How a refusal may describe a document's ``schema`` field.

    An mtrack schema name is quoted, because it tells the reader which export
    they have, including one this build does not read. Any other value is
    described by kind, because it is the file's own content and a refusal may
    reach an assistant. The connector's ``describeSchemaValue`` follows the
    same rule.
    """
    if value is _ABSENT:
        return "missing"
    if isinstance(value, str):
        if _MTRACK_SCHEMA_NAME.fullmatch(value):
            return f"'{value}'"
        return "a string that is not an mtrack schema name"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, (list, tuple)):
        return "a list"
    if isinstance(value, dict):
        return "an object"
    return f"a {type(value).__name__}"


def describe_document_schema(document: Any) -> str:
    """:func:`describe_schema_value` for ``document['schema']``, missing included."""
    if isinstance(document, dict) and "schema" in document:
        return describe_schema_value(document["schema"])
    return describe_schema_value()


@functools.lru_cache(maxsize=1)
def _nameable_json_keys() -> frozenset[str]:
    """Field names a repeated-key refusal may print, read once per process.

    ``_data/document_keys.json`` lists the names mtrack's own documents use
    (``scripts/document_keys.py`` gathers them); the connector reads the same
    file. Any other key is the file's own content and is never printed. A
    missing or damaged list names nothing rather than everything.
    """
    try:
        listed = json.loads(
            (Path(__file__).resolve().parent / "_data" / "document_keys.json").read_bytes()
        )["keys"]
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()
    return frozenset(key for key in listed if isinstance(key, str))


def _load_json_file(
    path: str | os.PathLike[str],
    *,
    label: str,
    reject_nonfinite: bool = True,
) -> Any:
    """Read strict JSON through a byte, node, and nesting-depth boundary."""
    source = Path(path).expanduser()
    byte_limit = _json_byte_limit()
    with open(source, "rb") as handle:
        payload = handle.read(byte_limit + 1)
    if len(payload) > byte_limit:
        try:
            n_bytes = source.stat().st_size
            size = f"{n_bytes:,}-byte file"
        except OSError:
            n_bytes, size = len(payload), "file"
        raise ValueError(
            f"{label} JSON exceeds the {byte_limit:,}-byte input limit: "
            f"{source.name} is a {size}. If it is an mtrack file, raise "
            f"{JSON_BYTES_ENV} to at least its size {_where_limits_are_set()}."
            + _connector_byte_ceiling(n_bytes)
        )
    _preflight_json_structure(payload, label)

    def reject_constant(token: str) -> Any:
        raise ValueError(f"{label} JSON contains non-finite number {token}")

    def reject_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # json.loads keeps the last of two equal keys, so a file could show a
        # reader one value and give mtrack another.
        document = dict(pairs)
        if len(document) != len(pairs):
            seen: set[str] = set()
            for key, _value in pairs:
                if key in seen:
                    named = (
                        f"the key {key!r}" if key in _nameable_json_keys() else "a key"
                    )
                    raise ValueError(
                        f"{label} JSON in {source.name} repeats {named} in one "
                        "object, so the two values could disagree and only the "
                        "last would be read. Keep one of them."
                    )
                seen.add(key)
        return document

    try:
        document = (
            json.loads(
                payload,
                parse_constant=reject_constant,
                object_pairs_hook=reject_repeated_keys,
            )
            if reject_nonfinite
            else json.loads(payload, object_pairs_hook=reject_repeated_keys)
        )
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise ValueError(f"invalid {label} JSON: {exc}") from exc
    _validate_json_resource_budget(document, label)
    return document


def read_result(
    path: str | os.PathLike[str], *, expected_file_id: str | None = None,
) -> Result:
    """Read an ``mtrack.result.v1`` document back into a :class:`Result`.

    Unknown major schema versions are rejected loudly rather than parsed on a
    guess, per ``docs/CONTRACT.md``.
    ``expected_file_id`` binds a mark's inspection to the saved result, before
    normalising it for analysis.
    """
    # Preserve field-specific validation for NaN/Infinity in contract fields;
    # the structure/identity validators below still reject every occurrence.
    doc = _load_json_file(path, label="mtrack result", reject_nonfinite=False)

    if not isinstance(doc, dict):
        raise ValueError("Not an mtrack result document: top level must be an object")
    schema = doc.get("schema", "")
    if not isinstance(schema, str) or not schema.startswith("mtrack.result."):
        raise ValueError(
            "Not an mtrack result document: its schema is "
            f"{describe_document_schema(doc)}"
        )
    if schema != SCHEMA_RESULT:
        raise ValueError(
            f"Unsupported result schema {describe_schema_value(schema)}: this "
            f"build of mtrack ({MTRACK_VERSION}) reads mtrack.result.v1 only."
        )

    _validate_result_structure(doc)
    declared_result_id = doc.get("result_id")
    computed_result_id = _document_result_identity(doc)
    if expected_file_id is not None and expected_file_id != computed_result_id:
        raise ValueError("The tracking result changed. Please paste the mark again.")
    if declared_result_id is not None:
        if not isinstance(declared_result_id, str):
            raise ValueError("result_id must be a string when present")
        if declared_result_id != computed_result_id:
            raise ValueError(
                "result_id does not match the result's scientific content. "
                "The file may have been modified after it was written."
            )

    src = doc.get("source") or {}
    try:
        calib = Calibration(
            pixel_size_um=src.get("pixel_size_um", 0.1),
            frame_interval_s=src.get("frame_interval_s", 1.0),
            source=src.get("calibration_source", "assumed"),
            pixel_size_source=src.get("pixel_size_calibration_source"),
            frame_interval_source=src.get("frame_interval_calibration_source"),
        )
    except ValueError as exc:
        raise ValueError(f"Invalid calibration in result source: {exc}") from exc
    raw_z_reduction = src.get("z_reduction")
    z_reduction = (
        None
        if raw_z_reduction is None
        else _normalise_z_reduction(raw_z_reduction)
    )
    raw_axes_override = src.get("axes_override")
    if raw_axes_override is not None and not isinstance(
        raw_axes_override, str
    ):
        raise ValueError("result source axes_override must be a string or null")
    raw_axes = src.get("raw_axes")
    if raw_axes is not None and not isinstance(raw_axes, str):
        raise ValueError("result source raw_axes must be a string or null")
    effective_axes = src.get("effective_axes")
    if effective_axes is not None and not isinstance(effective_axes, str):
        raise ValueError("result source effective_axes must be a string or null")
    axis_interpretation_source = src.get("axis_interpretation_source")
    if (
        axis_interpretation_source is not None
        and not isinstance(axis_interpretation_source, str)
    ):
        raise ValueError(
            "result source axis_interpretation_source must be a string or null"
        )
    source = SourceMeta(
        filename=src.get("filename"),
        path=src.get("path"),
        sha256=src.get("sha256"),
        n_frames=_result_integer(src.get("n_frames"), "source.n_frames", default=0),
        height_px=_result_integer(src.get("height_px"), "source.height_px", default=0),
        width_px=_result_integer(src.get("width_px"), "source.width_px", default=0),
        dtype=src.get("dtype", "float32"),
        channel=_result_integer(src.get("channel"), "source.channel", default=0),
        z_reduction=z_reduction,
        axes_override=raw_axes_override,
        raw_axes=raw_axes,
        effective_axes=effective_axes,
        axis_interpretation_source=axis_interpretation_source,
    )

    # `null` and `[]` are different claims — see the `include_detections` note
    # on write_result — and a truthiness test here read them as the same one.
    # Both still become an empty table, because Result's tables are never None,
    # but which of the two it was is preserved on the result itself.
    dets = doc.get("detections")
    if dets is not None and not isinstance(dets, list):
        raise ValueError("result detections must be a list or null")
    detections_present = dets is not None
    if dets:
        det_df = pd.DataFrame(dets).rename(columns={"id": "det_id"})
        for c in DETECTION_COLUMNS:
            if c not in det_df:
                det_df[c] = np.nan
        measurement_columns = [
            c for c in COMET_MEASUREMENT_COLUMNS if c in det_df.columns
        ]
        det_df = det_df[list(DETECTION_COLUMNS) + measurement_columns]
        det_df["frame"] = [
            _result_integer(value, f"detections[{i}].frame")
            for i, value in enumerate(det_df["frame"])
        ]
        det_df["det_id"] = [
            _result_integer(value, f"detections[{i}].id")
            for i, value in enumerate(det_df["det_id"])
        ]
        for c in measurement_columns:
            det_df[c] = pd.to_numeric(det_df[c], errors="coerce")
    else:
        det_df = empty_frame(DETECTION_COLUMNS)

    point_rows: list[dict[str, Any]] = []
    stat_rows: list[dict[str, Any]] = []
    seg_rows: list[dict[str, Any]] = []
    for tr in doc.get("tracks") or []:
        tid = _result_integer(tr["id"], "tracks[].id")
        for point_index, pt in enumerate(tr.get("points", [])):
            row = {
                "track_id": tid,
                "frame": _result_integer(
                    pt["frame"], f"track {tid} points[{point_index}].frame"
                ),
                "y_px": float(pt["y_px"]),
                "x_px": float(pt["x_px"]),
                "det_id": _result_integer(
                    pt.get("det_id", -1)
                    if pt.get("det_id") is not None
                    else -1,
                    f"track {tid} points[{point_index}].det_id",
                ),
                "gap": bool(pt.get("gap", False)),
            }
            for c in COMET_MEASUREMENT_COLUMNS:
                if c in pt:
                    row[c] = np.nan if pt[c] is None else float(pt[c])
            point_rows.append(row)
        stat_row = {
                "track_id": tid,
                "start_frame": _result_integer(
                    tr.get("start_frame"), f"track {tid}.start_frame", default=0
                ),
                "end_frame": _result_integer(
                    tr.get("end_frame"), f"track {tid}.end_frame", default=0
                ),
                "n_points": _result_integer(
                    tr.get("n_points"), f"track {tid}.n_points", default=0
                ),
                "n_gaps": _result_integer(
                    tr.get("n_gaps"), f"track {tid}.n_gaps", default=0
                ),
                **{
                    k: (np.nan if tr.get(k) is None else float(tr.get(k)))
                    for k in (
                        "duration_s", "displacement_um", "path_length_um",
                        "straightness", "mean_speed_um_min", "speed_sd_um_min",
                        "direction_rad", "msd_alpha",
                    )
                },
            }
        status = tr.get("status")
        if status is not None:
            from .types import TRACK_STATUSES

            if status not in TRACK_STATUSES:
                raise ValueError(
                    f"track {tid} has unknown status {status!r}; expected one of "
                    f"{', '.join(TRACK_STATUSES)}"
                )
            stat_row["status"] = status
        stat_rows.append(stat_row)
        for i, sg in enumerate(tr.get("segments") or []):
            segment_row = {
                "track_id": tid,
                "segment_index": i,
                "kind": sg.get("kind", ""),
                "start_frame": _result_integer(
                    sg["start_frame"], f"track {tid} segments[{i}].start_frame"
                ),
                "end_frame": _result_integer(
                    sg["end_frame"], f"track {tid} segments[{i}].end_frame"
                ),
                "duration_s": (
                    np.nan
                    if sg.get("duration_s") is None
                    else float(sg["duration_s"])
                ),
                "length_um": (
                    np.nan if sg.get("length_um") is None else float(sg["length_um"])
                ),
                "speed_um_min": (
                    np.nan
                    if sg.get("speed_um_min") is None
                    else float(sg["speed_um_min"])
                ),
                "r2": np.nan if sg.get("r2") is None else float(sg["r2"]),
            }
            if "backward" in sg:
                segment_row["backward"] = bool(sg["backward"])
            # The growth-rate flag survives a save and reload.
            if "counts_for_growth_rate" in sg:
                segment_row["counts_for_growth_rate"] = bool(sg["counts_for_growth_rate"])
            seg_rows.append(segment_row)

    if point_rows:
        point_measurements = [
            c for c in COMET_MEASUREMENT_COLUMNS
            if any(c in row for row in point_rows)
        ]
        points = pd.DataFrame(
            point_rows, columns=list(POINT_COLUMNS) + point_measurements
        )
        for c in point_measurements:
            points[c] = pd.to_numeric(points[c], errors="coerce")
    else:
        points = empty_frame(POINT_COLUMNS)
    if stat_rows:
        stat_columns = list(TRACK_STAT_COLUMNS)
        if any("status" in row for row in stat_rows):
            stat_columns.append("status")
        stats = pd.DataFrame(stat_rows, columns=stat_columns)
        # A track whose document entry carried no `status` key is left without
        # one. Filling it with "unreviewed" looks harmless -- that IS the
        # default a missing verdict means -- but the writer omits the key again
        # only for a non-string, so the filled cells came back as explicit
        # strings, the document gained `"status": "unreviewed"` entries nobody
        # reviewed, and `result_id` moved. `_base_state` in curation.py already
        # gates on `status in TRACK_STATUSES`, so an absent verdict still reads
        # as unreviewed wherever that actually matters.
    else:
        stats = empty_frame(TRACK_STAT_COLUMNS)
    if seg_rows:
        segment_diagnostics = [
            c for c in SEGMENT_DIAGNOSTIC_COLUMNS
            if any(c in row for row in seg_rows)
        ]
        segments = pd.DataFrame(
            seg_rows, columns=list(SEGMENT_COLUMNS) + segment_diagnostics
        )
        if "backward" in segments:
            segments["backward"] = segments["backward"].fillna(False).astype(bool)
        if "counts_for_growth_rate" in segments:
            segments["counts_for_growth_rate"] = (
                segments["counts_for_growth_rate"].fillna(False).astype(bool)
            )
    else:
        segments = empty_frame(SEGMENT_COLUMNS)

    # `DataFrame.attrs` is where the dynamics module records how its numbers
    # were produced -- comet_mode, the coordinate convention, the thresholds --
    # and attrs survives no tabular, JSON or CSV round trip. `params.dynamics`
    # carries the same dict verbatim, so re-attach it here rather than leaving
    # every reader downstream of a file to default `comet_mode` to False and
    # turn quantities that are genuinely unobservable for EB comets into
    # measurements of zero. A document without the key arrives with no
    # metadata, which is what the fail-closed path in `dynamics` expects.
    recorded_dynamics = (doc.get("params") or {}).get("dynamics")
    if isinstance(recorded_dynamics, dict) and recorded_dynamics:
        # Deep-copied so that mutating one of the two does not silently edit
        # the other; `params` is handed to the caller as well.
        segments.attrs["mtrack_dynamics"] = deepcopy(recorded_dynamics)

    qc = dict(doc.get("qc") or {})
    flags = [
        Flag(level=f.get("level", "info"), code=f.get("code", ""), message=f.get("message", ""))
        for f in qc.pop("flags", []) or []
    ]

    result = Result(
        result_id=computed_result_id,
        generated_at=doc.get("generated_at"),
        source=source,
        calib=calib,
        params=doc.get("params") or {},
        detections=det_df,
        detections_present=detections_present,
        points=points,
        track_stats=stats,
        segments=segments,
        summary=doc.get("summary") or {},
        qc=qc,
        flags=flags,
    )
    # A legacy or third-party v1 writer may have populated physical-unit track
    # cells from the positive fallback calibration numbers. Preserve the
    # dimensionless geometry, but do not let those cells re-enter Python merely
    # because the JSON happened to contain a number.
    spatial_known, temporal_known = _csv_calibration_axes(result)
    if not result.track_stats.empty:
        result.track_stats = result.track_stats.copy()
        if not temporal_known and "duration_s" in result.track_stats:
            result.track_stats["duration_s"] = np.nan
        if not spatial_known:
            for column in ("displacement_um", "path_length_um"):
                if column in result.track_stats:
                    result.track_stats[column] = np.nan
        if not (spatial_known and temporal_known):
            for column in ("mean_speed_um_min", "speed_sd_um_min"):
                if column in result.track_stats:
                    result.track_stats[column] = np.nan
    if (
        not (spatial_known and temporal_known)
        and result.segments is not None
        and not result.segments.empty
    ):
        # State labels were obtained from speed-based segmentation, so they are
        # not independent evidence when either calibration axis was a fallback.
        result.segments = empty_frame(SEGMENT_COLUMNS)
    elif result.segments is not None and not result.segments.empty:
        result.segments = result.segments.copy()
        if not temporal_known and "duration_s" in result.segments:
            result.segments["duration_s"] = np.nan
        if not spatial_known and "length_um" in result.segments:
            result.segments["length_um"] = np.nan
        if not (spatial_known and temporal_known) and "speed_um_min" in result.segments:
            result.segments["speed_um_min"] = np.nan
    result.summary, result.qc = _sanitised_summary_and_qc(result, result.qc)
    result.flags = [
        Flag(
            level=flag.level,
            code=flag.code,
            message=_sanitised_flag_message(
                flag.code,
                flag.message,
                spatial_known=spatial_known,
                temporal_known=temporal_known,
            ),
        )
        for flag in result.flags
        if (
            spatial_known and temporal_known
            or flag.code not in _INCOMPLETE_CALIBRATION_INVALID_FLAG_CODES
        )
    ]

    # Normalisation can change the in-memory identity. Keep the verified
    # document identity for tools that bind to this file.
    result.file_result_id = computed_result_id
    result.result_id = result_identity(result)
    return result


# --------------------------------------------------------------------------
# tabular exports
# --------------------------------------------------------------------------

RATE_CSV_STATUS_COLUMNS = ["track_review_status", "growth_rate_status"]
TRACKS_CSV_COLUMNS = [*TRACK_STAT_COLUMNS, "path_speed_qc_status", *RATE_CSV_STATUS_COLUMNS]
#: Two statistics take a different name in the tracks CSV header, so the file
#: says they are path speeds and not growth rates. The result document,
#: ``track_stats`` and ``document_keys.json`` keep the names on the left.
TRACKS_CSV_RENAMED = {
    "mean_speed_um_min": "mean_path_speed_um_min",
    "speed_sd_um_min": "path_speed_sd_um_min",
}
#: The ``*_tracks.csv`` header, in file order.
TRACKS_CSV_HEADER = [TRACKS_CSV_RENAMED.get(name, name) for name in TRACKS_CSV_COLUMNS]
#: Accepted tracks CSV aliases. A reader accepts either spelling.
TRACKS_CSV_PREVIOUS_NAMES = {new: old for old, new in TRACKS_CSV_RENAMED.items()}
POINTS_CSV_COLUMNS = [
    "track_id", "frame", "t_s", "y_px", "x_px", "y_um", "x_um", "gap",
    "intensity", "snr",
]
SEGMENTS_CSV_COLUMNS = [
    "track_id", "segment_index", "kind", "start_frame", "end_frame",
    "duration_s", "length_um", "speed_um_min", "r2", "backward",
    *RATE_CSV_STATUS_COLUMNS,
]
#: True when the segment enters the growth rate; blank in a result
#: saved before the flag existed.
SEGMENTS_CSV_COLUMNS += ["counts_for_growth_rate"]
#: Appended to the segments file :func:`write_csv` writes, after every column
#: above, so readers that index by position keep working. The viewer's and the
#: connector's saves of a curated segments table do not carry them.
SEGMENTS_CSV_POSITION_COLUMNS = ["mid_y_um", "mid_x_um", "distance_from_body_um"]

#: Comment lines every mtrack CSV starts with; the table header follows them.
CSV_CALIBRATION_LINES = 3

#: Every column of every CSV mtrack writes: (column, unit, one line of meaning).
#: ``PREFIX_columns.txt`` beside each CSV set is generated from this table, and
#: a test checks it against the headers the writers produce, so the two cannot
#: drift. Pixel coordinates: 0-based, the centre of the top-left pixel is
#: (y 0, x 0), y is the row and grows downward, x the column.
_FRAME_ANALYSED = (
    "0-based frame, counted from the first analysed frame "
    "(the result maps it to the movie's frame)"
)
_FRAME_SOURCE = "0-based frame of the movie file, also when part was analysed"
COLUMN_GUIDE: dict[str, list[tuple[str, str, str]]] = {
    "tracks": [
        ("track_id", "", "track number; the same number in the points and segments files"),
        ("start_frame", "frame", "first frame of the track; " + _FRAME_ANALYSED),
        ("end_frame", "frame", "last frame of the track, included"),
        ("n_points", "count", "measured points (detections); gap-filled points are not counted"),
        ("n_gaps", "count", "points filled in across missed frames (gap True in the points file)"),
        ("duration_s", "s", "(end_frame - start_frame) x frame interval"),
        ("displacement_um", "µm", "straight-line distance from the first to the last point"),
        ("path_length_um", "µm", "sum of the step lengths; at least displacement_um"),
        ("straightness", "0 to 1", "displacement / path length; 1 is a straight path, near 0.5 the track often jumps between comets"),
        ("mean_path_speed_um_min", "µm/min", "path length / duration: speed along the path, not the growth rate"),
        ("path_speed_sd_um_min", "µm/min", "sample SD of the step speeds between measured points"),
        ("direction_rad", "rad", "angle of the net displacement, atan2(dy, dx): 0 points right, +pi/2 down the image, +-pi left; range (-pi, pi]"),
        ("msd_alpha", "", "slope of log MSD against log lag, lags 1 to max(3, n_points // 4) frames: 2 directed, 1 diffusive, below 1 confined; blank under 5 points"),
        ("path_speed_qc_status", "", "eligible, excluded, unavailable, not_assessed or rejected: whether the path speed passed QC"),
        ("track_review_status", "", "unreviewed, verified or rejected by a person; leave rejected rows out"),
        ("growth_rate_status", "", "the movie's growth-rate status, the same on every row; quote rates only when usable or usable_with_caveats"),
    ],
    "points": [
        ("track_id", "", "track number, as in the tracks file"),
        ("frame", "frame", _FRAME_ANALYSED),
        ("t_s", "s", "frame x frame interval"),
        ("y_px", "px", "row of the comet, sub-pixel; 0 is the centre of the top pixel row, y grows downward"),
        ("x_px", "px", "column of the comet, sub-pixel; 0 is the centre of the left pixel column"),
        ("y_um", "µm", "y_px x pixel size"),
        ("x_um", "µm", "x_px x pixel size"),
        ("gap", "True/False", "True when the point was filled in across a missed frame (not observed)"),
        ("intensity", "camera counts", "spot peak minus the median of the background ring around it; blank on gap points and at the edge"),
        ("snr", "", "that intensity over the background noise (1.4826 x the median absolute deviation in the ring); blank where intensity is"),
        ("score", "", "the other detector's own score for the spot, as its table gave it; higher is more confident; blank on gap points"),
    ],
    "segments": [
        ("track_id", "", "track number, as in the tracks file"),
        ("segment_index", "", "0-based order of the phase within its track"),
        ("kind", "", "growth: moved forward; pause: moved under 0.5 µm or slower than 0.5 µm/min (defaults), or speed within twice its fit error of zero, so a short phase can be fast and still read pause; shrink: moved back (labelled tips only); backward: a comet moving back, often two comets joined, not shrinkage"),
        ("start_frame", "frame", "first frame of the phase; " + _FRAME_ANALYSED),
        ("end_frame", "frame", "last frame of the phase, included; neighbouring phases share their boundary frame"),
        ("duration_s", "s", "(end_frame - start_frame) x frame interval"),
        ("length_um", "µm", "fitted speed x elapsed frames: the signed distance moved along the track over the phase"),
        ("speed_um_min", "µm/min", "slope of a straight-line fit of distance along the track against time; positive is growth"),
        ("r2", "0 to 1", "R squared of that line fit"),
        ("backward", "True/False", "True on a comet interval with negative fitted motion (kind backward); it is not observed shrinkage"),
        ("track_review_status", "", "the parent track's unreviewed, verified or rejected"),
        ("growth_rate_status", "", "the movie's growth-rate status, as in the tracks file"),
        ("counts_for_growth_rate", "True/False", "True for the rows the movie's growth rate counts; that rate is the median speed_um_min of these rows"),
        ("mid_y_um", "µm", "row of the phase's middle, halfway between its first and last positions; same origin as y_um in the points file"),
        ("mid_x_um", "µm", "column of that middle; same origin as x_um in the points file"),
        ("distance_from_body_um", "µm", "distance of that middle from the cell body's centre, along paths inside the cell outline, as mtrack regions measures it; blank when no cell body was found, when the middle lies more than 1 µm outside the cell, when the movie was drift-corrected, and in tables written after curation"),
    ],
    "tracks-csv": [
        ("track_id", "", "track number"),
        ("frame", "frame", _FRAME_SOURCE),
        ("y_px", "px", "row, sub-pixel; 0 is the centre of the top pixel row"),
        ("x_px", "px", "column, sub-pixel; 0 is the centre of the left pixel column"),
        ("intensity", "camera counts", "spot peak minus the local background median"),
        ("snr", "", "intensity over the local background noise"),
        ("sigma_px", "px", "width (Gaussian sigma) of the spot"),
    ],
    "napari": [
        ("track_id", "", "track number"),
        ("t", "frame", _FRAME_SOURCE),
        ("y", "px", "row, sub-pixel; 0 is the centre of the top pixel row"),
        ("x", "px", "column, sub-pixel; 0 is the centre of the left pixel column"),
    ],
    "trackmate-csv": [
        ("LABEL", "", "spot name: ID followed by a number"),
        ("ID", "", "spot number"),
        ("TRACK_ID", "", "track number"),
        ("QUALITY", "", "the spot's snr (TrackMate ranks spots by it)"),
        ("POSITION_X", "µm", "column x pixel size; 0 is the centre of the left pixel column"),
        ("POSITION_Y", "µm", "row x pixel size; 0 is the centre of the top pixel row"),
        ("POSITION_Z", "µm", "always 0"),
        ("POSITION_T", "s", "FRAME x frame interval"),
        ("FRAME", "frame", _FRAME_SOURCE),
        ("RADIUS", "µm", "spot sigma x sqrt(2) x pixel size"),
        ("MEAN_INTENSITY_CH1", "camera counts", "spot peak minus the local background median"),
    ],
    "ctc-labels": [
        ("label", "", "label value in the mask images"),
        ("begin", "frame", "first frame of the label; " + _FRAME_SOURCE),
        ("end", "frame", "last frame of the label, included"),
        ("parent", "", "the label this one continues after a missed frame; 0 for none"),
        ("track_id", "", "mtrack's track number"),
    ],
    "compare_frames": [
        ("frame", "frame", _FRAME_SOURCE),
        ("a_spots", "count", "spots of side A in this frame"),
        ("b_spots", "count", "spots of side B in this frame"),
        ("matched", "count", "spots matched one to one between A and B within the match radius"),
        ("only_a", "count", "A spots with no B spot within the match radius"),
        ("only_b", "count", "B spots with no A spot within the match radius"),
        ("median_distance_px", "px", "median distance between matched spots in this frame; blank when none matched"),
    ],
    "compare_tracks": [
        ("side", "", "A or B"),
        ("name", "", "the detector or tracker of that side"),
        ("track_id", "", "track number in that side's result"),
        ("n_points", "count", "measured points of the track (gap-filled points left out)"),
        ("partner_track_id", "", "the other side's track on the same comet; blank when none"),
        ("n_matched", "count", "points of this track matched to points of its best candidate on the other side"),
        ("fraction_matched", "0 to 1", "n_matched / n_points; at least 0.5 makes the candidate the partner"),
        ("median_distance_px", "px", "median distance between the matched points"),
        ("status", "", "followed (partner within 1 px), shifted (partner more than 1 px away) or not_followed"),
    ],
    "planes": [
        ("plane", "", "z plane, counted from 0; the row merged is all planes in one image"),
        ("rank", "", "order to read: tracked planes, best first (1 is the answer's plane), "
                     "then planes only surveyed, in survey order"),
        ("survey_rank", "", "order of the quick survey on a few frames (1 = most moving comets); "
                            "it chose the planes to track"),
        ("survey_comets_per_frame", "count", "moving comets per frame in the survey; fixed spots are left out"),
        ("survey_still_per_frame", "count", "fixed spots per frame in the survey"),
        ("comets_per_frame", "count", "moving comets per frame: the full run's for a tracked plane, "
                                      "the survey's for any other"),
        ("signal", "", "median signal-to-noise of the survey's moving comets"),
        ("tracked", "", "True when the plane was tracked in full"),
        ("best", "", "True for the plane the answer names"),
        ("status", "", "growth-rate status of a tracked plane: usable, usable_with_caveats, withheld or not_measured"),
        ("growth_rate_um_min", "µm/min", "median growth rate of a tracked plane; blank when withheld"),
        ("n_segments", "count", "growth segments behind the rate"),
        ("n_tracks", "count", "tracks found in the plane's run"),
    ],
}


def columns_guide_text(
    files: dict[str, str], *, title: str, header: Optional[dict[str, Sequence[str]]] = None,
    calibration: bool = True,
) -> str:
    """The text of a ``_columns.txt`` file: each file, each column, unit, meaning.

    ``files`` maps a file name to its key in :data:`COLUMN_GUIDE`. ``header``
    (file name -> the columns actually written) limits an entry to the columns
    that file holds, in file order. ``calibration=False`` leaves out the two
    lines about calibration comments and pixel coordinates, for a table that
    has neither.
    """
    lines = [title]
    if calibration:
        lines += [
            "Read a CSV with pandas.read_csv(path, comment='#'): lines starting with # hold the calibration.",
            "Pixels: 0-based; (y 0, x 0) is the centre of the top-left pixel; y is the row and grows downward.",
        ]
    lines.append("")
    for name, key in files.items():
        guide = {col: (unit, meaning) for col, unit, meaning in COLUMN_GUIDE[key]}
        cols = list(header[name]) if header and name in header else [c for c, _u, _m in COLUMN_GUIDE[key]]
        lines.append(name)
        width = max((len(c) for c in cols), default=0)
        for col in cols:
            unit, meaning = guide.get(col, ("", "not described"))
            lines.append(f"  {col:<{width}}  {('[' + unit + '] ') if unit else ''}{meaning}")
        lines.append("")
    return "\n".join(lines)


def columns_guide_path(path: str | os.PathLike[str]) -> Path:
    """``X.csv`` -> ``X_columns.txt``; a folder ``D`` -> ``D_columns.txt`` beside it."""
    p = Path(path).expanduser()
    stem = p.name[:-4] if p.name.lower().endswith(".csv") else p.name
    return p.with_name(stem + "_columns.txt")


def csv_calibration_preamble(
    pixel_size_um: Optional[float],
    pixel_size_source: Optional[str],
    frame_interval_s: Optional[float],
    frame_interval_source: Optional[str],
    *,
    pixel_note: Optional[str] = None,
    frame_note: Optional[str] = None,
) -> str:
    """The calibration behind a CSV's µm and µm/min columns, as
    ``CSV_CALIBRATION_LINES`` comment lines that say how to skip them.

    A value whose source is not ``metadata`` or ``user`` is written as
    ``unknown``: its physical columns are blank, and quoting the fallback
    would make a guess look measured. ``frame_note`` (see
    :func:`csv_frame_note`) says which file frame each frame number is.
    """

    def line(name: str, value: Optional[float], source: Optional[str], unit: str) -> str:
        known = source in ("metadata", "user") and value is not None
        text = f"{float(value):.6g} {unit}" if known else "unknown"
        return f"# {name}: {text} ({source or 'assumed'})"

    pixel = line("pixel_size_um", pixel_size_um, pixel_size_source, "µm")
    if pixel_note:
        pixel = pixel[:-1] + f"; {pixel_note})"
    interval = line("frame_interval_s", frame_interval_s, frame_interval_source, "s")
    if frame_note:
        interval = interval[:-1] + f"; {frame_note})"
    return (
        f"# mtrack calibration: skip these {CSV_CALIBRATION_LINES} lines to read "
        f"the table (pandas: skiprows={CSV_CALIBRATION_LINES}; "
        f"R: skip={CSV_CALIBRATION_LINES})\n"
        + pixel + "\n"
        + interval
        + "\n"
    )


#: How a CSV's comment line maps its frame numbers onto the movie file's,
#: when the run analysed a window or every Nth frame. The tracks reader
#: (``interop.read_tracks``) parses it back.
CSV_FRAME_NOTE_RE = re.compile(r"file frame = (\d+) \+ (\d+) x frame")


def csv_frame_note(load: Optional[dict[str, Any]]) -> Optional[str]:
    """``file frame = START + STEP x frame`` for a run that skipped file frames.

    None when frame numbers are already file frames (the whole movie), or when
    the analysed frames are not evenly spaced and no such line can say it.
    """
    indices = [int(i) for i in ((load or {}).get("source_frame_indices") or [])]
    if not indices:
        return None
    start = indices[0]
    step = indices[1] - indices[0] if len(indices) > 1 else 1
    if step < 1 or any(b - a != step for a, b in zip(indices, indices[1:])):
        return None
    if start == 0 and step == 1:
        return None
    return f"file frame = {start} + {step} x frame"


def _result_csv_preamble(result: Result) -> str:
    spatial_known, temporal_known = _csv_calibration_axes(result)
    calib = result.calib
    resample = ((result.params or {}).get("load") or {}).get("pixel_resample")
    note = (
        f"resampled from {resample['from_x_um']:g} µm X x "
        f"{resample['from_y_um']:g} µm Y by {resample['method']}"
        if resample else None
    )
    return csv_calibration_preamble(
        calib.pixel_size_um if spatial_known else None,
        (calib.pixel_size_source or calib.source) if spatial_known else "assumed",
        calib.frame_interval_s if temporal_known else None,
        (calib.frame_interval_source or calib.source) if temporal_known else "assumed",
        pixel_note=note,
        frame_note=csv_frame_note((result.params or {}).get("load")),
    )


def _csv_calibration_axes(result: Result) -> tuple[bool, bool]:
    """Return trustworthy spatial/temporal availability for lossy CSV export.

    A non-assumed aggregate source means both axes are known. For an aggregate
    assumed source, only the per-axis QC provenance can safely recover a known
    axis; without it both axes are treated as unavailable.
    """
    if result.calib.source != "assumed":
        return True, True
    known = {"metadata", "user"}
    if (
        result.calib.pixel_size_source is not None
        or result.calib.frame_interval_source is not None
    ):
        return (
            result.calib.pixel_size_source in known,
            result.calib.frame_interval_source in known,
        )
    qc = result.qc if isinstance(result.qc, dict) else {}
    known = {"metadata", "user", "provided"}
    return (
        qc.get("pixel_size_calibration") in known,
        qc.get("frame_interval_calibration") in known,
    )


def _segment_positions(
    result: Result, segs: pd.DataFrame, body_distance_px: Optional[np.ndarray],
) -> pd.DataFrame:
    """Each phase's middle in µm and its distance from the cell body.

    The middle is halfway between the track's positions at start_frame and
    end_frame. Its distance samples ``body_distance_px`` at the nearest pixel,
    as ``mtrack regions`` samples its zones; a middle up to 1 µm outside the
    cell outline takes the nearest cell pixel's distance, as the biology table
    does. Unreachable or farther out: blank, never zero.
    """
    px = float(result.calib.pixel_size_um)
    lookup = {
        (int(t), int(f)): (float(y), float(x))
        for t, f, y, x in result.points[["track_id", "frame", "y_px", "x_px"]].itertuples(index=False)
    }
    nan2 = (np.nan, np.nan)
    tracks = segs["track_id"].to_numpy(dtype=np.int64)
    first = [lookup.get((t, int(f)), nan2) for t, f in zip(tracks, segs["start_frame"])]
    last = [lookup.get((t, int(f)), nan2) for t, f in zip(tracks, segs["end_frame"])]
    mid = (np.asarray(first, dtype=float).reshape(-1, 2) + np.asarray(last, dtype=float).reshape(-1, 2)) / 2
    distance = np.full(len(segs), np.nan)
    if body_distance_px is not None and len(segs):
        geo = np.asarray(body_distance_px, dtype=float)
        h, w = geo.shape
        from scipy import ndimage as ndi  # noqa: PLC0415

        outside_px, (iy, ix) = ndi.distance_transform_edt(~np.isfinite(geo), return_indices=True)
        ok = np.isfinite(mid).all(axis=1)
        yi = np.clip(np.floor(mid[ok, 0] + 0.5).astype(int), 0, h - 1)
        xi = np.clip(np.floor(mid[ok, 1] + 0.5).astype(int), 0, w - 1)
        close = outside_px[yi, xi] <= max(1.0, 1.0 / px)
        d = geo[iy[yi, xi], ix[yi, xi]] * px
        distance[ok] = np.where(close & np.isfinite(d), d, np.nan)
    return pd.DataFrame(
        {"mid_y_um": mid[:, 0] * px, "mid_x_um": mid[:, 1] * px, "distance_from_body_um": distance},
        index=segs.index,
    )


def _points_with_physical(result: Result) -> pd.DataFrame:
    """Points table with calibrated time/µm cells and photometry joined in."""
    if result.points.empty:
        # A scored run keeps its score column when no track survives.
        return pd.DataFrame(
            columns=POINTS_CSV_COLUMNS
            + (["score"] if "score" in result.points.columns else [])
        )
    calib = result.calib
    spatial_known, temporal_known = _csv_calibration_axes(result)
    pts = _canonical_integer_sort(
        result.points, ("track_id", "frame"), label="points"
    )
    pts["t_s"] = (
        pts["frame"].to_numpy(dtype=float) * calib.frame_interval_s
        if temporal_known
        else np.nan
    )
    if spatial_known:
        pts["y_um"] = pts["y_px"].to_numpy(dtype=float) * calib.pixel_size_um
        pts["x_um"] = pts["x_px"].to_numpy(dtype=float) * calib.pixel_size_um
    else:
        pts["y_um"] = np.nan
        pts["x_um"] = np.nan

    if not result.detections.empty and "det_id" in result.detections:
        keep = [c for c in ("det_id", "intensity", "snr") if c in result.detections]
        det = result.detections[keep].drop_duplicates("det_id")
        pts = pts.merge(det, on="det_id", how="left")
    for c in ("intensity", "snr"):
        if c not in pts:
            pts[c] = np.nan
    # Gap-filled points have det_id == -1 and therefore no photometry; make that
    # explicit rather than letting a stray join produce a misleading number.
    is_gap = pts["gap"].to_numpy().astype(bool)
    pts.loc[is_gap, ["intensity", "snr"]] = np.nan
    # A supplied detector's score is written only when the result carries one,
    # so a run of mtrack's own detector keeps the same header.
    if "score" in pts:
        pts.loc[is_gap, "score"] = np.nan
        return pts[POINTS_CSV_COLUMNS + ["score"]]
    return pts[POINTS_CSV_COLUMNS]


def write_csv(
    result: Result,
    prefix: str | os.PathLike[str],
    *,
    body_distance_px: Optional[np.ndarray] = None,
) -> list[Path]:
    """Write the flat CSVs defined in ``docs/CONTRACT.md`` §3.

    Emits ``{prefix}_tracks.csv`` and ``{prefix}_points.csv`` always, and
    ``{prefix}_segments.csv`` only when dynamic-instability segmentation has
    run with both calibration axes established. Column names and order are
    fixed because Prism/R scripts downstream index by position as often as by
    name.

    This is a deliberately lossy export. When a required calibration axis is
    unavailable, its physical cells are blank (never zero and never converted
    through fallback units). A segment classification itself depends on
    calibrated speed thresholds, so an incomplete-calibration result omits the
    segments CSV rather than exporting rows whose ``kind`` is invalid. The
    authoritative per-axis provenance remains in the adjacent result JSON/QC,
    which should travel with these CSVs.

    Also writes ``{prefix}_columns.txt``: each column of these files with its
    unit and meaning, from :data:`COLUMN_GUIDE`.

    ``body_distance_px`` is the map :func:`mtrack.events.cell_body_zones`
    returns as ``distance_px``: each pixel's distance from the cell body along
    paths inside the cell, infinite outside it. Without it the segments file's
    distance_from_body_um cells are blank.

    Returns the list of CSV paths written.
    """
    prefix = Path(prefix).expanduser()
    from .types import TRACK_STATUSES, _validate_point_table  # noqa: PLC0415
    from .trust import trust_for_result  # noqa: PLC0415

    _validate_point_table(
        result.points,
        label="result.points",
        validate_detection_references=True,
    )
    planned: list[tuple[Path, bytes]] = []
    spatial_known, temporal_known = _csv_calibration_axes(result)

    tracks = result.track_stats.copy()
    review_status = {}
    for row in tracks.to_dict("records"):
        status = row.get("status")
        if status is None or (not isinstance(status, str) and pd.isna(status)):
            status = "unreviewed"
        if status not in TRACK_STATUSES:
            raise ValueError(f"track_stats.status must be one of {TRACK_STATUSES}")
        review_status[_result_integer(row["track_id"], "track_stats.track_id")] = status
    growth_status = trust_for_result(result)["growth_rate"]["status"]
    if isinstance(result.qc, dict) and "path_speed_report" in result.qc:
        # Validate eligibility before exporting a label beside a retained raw
        # value. This small projection avoids copying the full point payload.
        by_id = {
            _result_integer(row["track_id"], "track_stats.track_id"): row
            for row in tracks.to_dict("records")
        }
        if len(by_id) != len(tracks):
            raise ValueError("track_stats has duplicate track IDs")
        _, projected_qc = _sanitised_summary_and_qc(result, result.qc)
        _validate_path_speed_report({
            "source": result.source.to_dict(result.calib),
            "params": result.params,
            "summary": {},
            "qc": _jsonify(projected_qc),
            "tracks": [
                {
                    "id": int(tid),
                    "mean_speed_um_min": _jsonify(by_id.get(tid, {}).get("mean_speed_um_min")),
                    "status": str(by_id[tid]["status"]) if isinstance(by_id.get(tid, {}).get("status"), str) else None,
                }
                for tid in sorted(set(result.points["track_id"]))
            ],
        })
    if tracks.empty:
        tracks = pd.DataFrame(columns=TRACKS_CSV_HEADER)
    else:
        report = result.qc.get("path_speed_report") if isinstance(result.qc, dict) else None
        excluded = set(result.qc.get("path_speed_unreliable_track_ids", [])) if report else set()
        def path_speed_status(row: pd.Series) -> str:
            if isinstance(row.get("status"), str) and row["status"] == "rejected":
                return "rejected"
            if not isinstance(report, dict):
                return "not_assessed"
            speed = row.get("mean_speed_um_min")
            if not (spatial_known and temporal_known) or not isinstance(speed, (int, float, np.number)) or not math.isfinite(float(speed)):
                return "unavailable"
            return "excluded" if row["track_id"] in excluded else "eligible"
        tracks["path_speed_qc_status"] = tracks.apply(path_speed_status, axis=1)
        tracks["track_review_status"] = tracks["track_id"].map(review_status)
        tracks["growth_rate_status"] = growth_status
        for c in TRACKS_CSV_COLUMNS:
            if c not in tracks:
                tracks[c] = np.nan
        tracks = _canonical_integer_sort(
            tracks[TRACKS_CSV_COLUMNS], ("track_id",), label="track_stats"
        )
        if not temporal_known:
            tracks["duration_s"] = np.nan
        if not spatial_known:
            tracks[["displacement_um", "path_length_um"]] = np.nan
        if not (spatial_known and temporal_known):
            tracks[["mean_speed_um_min", "speed_sd_um_min"]] = np.nan
        tracks = tracks.rename(columns=TRACKS_CSV_RENAMED)
    p = prefix.with_name(prefix.name + "_tracks.csv")
    planned.append(
        (p, tracks.to_csv(index=False, float_format="%.6g").encode("utf-8"))
    )

    p = prefix.with_name(prefix.name + "_points.csv")
    points_table = _points_with_physical(result)
    points_csv = points_table
    if "score" in points_csv and len(points_csv):
        # %.6g could join two scores a threshold separates: write each as given.
        points_csv = points_csv.assign(score=[
            repr(float(v)) if np.isfinite(v) else ""
            for v in points_csv["score"].to_numpy(dtype=float)
        ])
    planned.append(
        (p, points_csv.to_csv(index=False, float_format="%.6g").encode("utf-8"))
    )

    if (
        spatial_known
        and temporal_known
        and result.segments is not None
        and not result.segments.empty
    ):
        segs = result.segments.copy()
        segs["track_review_status"] = segs["track_id"].map(review_status).fillna("unreviewed")
        segs["growth_rate_status"] = growth_status
        for c in SEGMENTS_CSV_COLUMNS:
            if c not in segs:
                segs[c] = False if c == "backward" else np.nan
        segs = _canonical_integer_sort(
            segs[SEGMENTS_CSV_COLUMNS],
            ("track_id", "segment_index"),
            label="segments",
        )
        # The result stores a comet interval with negative fitted motion as
        # kind pause with backward True; a reader of the table sees one word.
        segs.loc[segs["backward"].eq(True), "kind"] = "backward"
        if not temporal_known:
            segs["duration_s"] = np.nan
        if not spatial_known:
            segs["length_um"] = np.nan
        if not (spatial_known and temporal_known):
            segs["speed_um_min"] = np.nan
        segs = segs.join(_segment_positions(result, segs, body_distance_px))
        p = prefix.with_name(prefix.name + "_segments.csv")
        planned.append(
            (p, segs.to_csv(index=False, float_format="%.6g").encode("utf-8"))
        )
    # Every table carries the calibration behind its µm and µm/min columns.
    preamble = _result_csv_preamble(result).encode("utf-8")
    planned = [(path, preamble + payload) for path, payload in planned]
    # PREFIX_columns.txt: each column, its unit and meaning, from COLUMN_GUIDE.
    kinds = {"_tracks.csv": "tracks", "_points.csv": "points", "_segments.csv": "segments"}
    files = {
        path.name: kind
        for path, _payload in planned
        for suffix, kind in kinds.items()
        if path.name == prefix.name + suffix
    }
    guide = columns_guide_text(
        files,
        title=f"Columns of the {prefix.name}_*.csv files mtrack wrote",
        header={prefix.name + "_points.csv": list(points_table.columns)},
    )
    planned.append((prefix.with_name(prefix.name + "_columns.txt"), guide.encode("utf-8")))
    # The optional segments leaf is part of the generation even when it is not
    # emitted.  Reserving it removes an older segments table on success and
    # restores it on failure, rather than pairing stale segments with new
    # tracks/points.  All payloads above were rendered before any leaf moves.
    reserved = [
        prefix.with_name(prefix.name + suffix)
        for suffix in ("_tracks.csv", "_points.csv", "_segments.csv", "_columns.txt")
    ]
    with _output_transaction(reserved):
        for destination, payload in planned:
            _atomic_write_bytes(destination, payload)
    # The CSVs only: callers unpack (tracks, points[, segments]). The column
    # guide is always written beside them as PREFIX_columns.txt.
    return [destination for destination, _payload in planned if destination.suffix == ".csv"]


# --------------------------------------------------------------------------
# interop
# --------------------------------------------------------------------------


def to_napari(result: Result) -> np.ndarray:
    """Tracks as a napari Tracks layer array of ``[track_id, t, y, x]``.

    Usage::

        viewer.add_tracks(mtrack.io.to_napari(res), name="comets")

    Coordinates stay in **source pixels** and ``t`` is the 0-based **source
    frame** (also after a frame window), which is what napari expects when the
    image layer is the raw movie. Gap-filled points are left out: they are
    interpolations, and napari draws the line across a missing frame itself.
    A movie resampled to square pixels on load has its resampled axis mapped
    back to the file's pixels. Rows are sorted by track then time, as napari
    requires.
    """
    if result.points.empty:
        return np.zeros((0, 4), dtype=np.float64)
    from .types import _validate_point_table  # noqa: PLC0415

    _validate_point_table(
        result.points,
        label="result.points",
        validate_detection_references=True,
    )
    from .interop import _source_frames  # noqa: PLC0415

    pts = _canonical_integer_sort(
        result.points, ("track_id", "frame"), label="result.points"
    )
    resample = ((result.params or {}).get("load") or {}).get("pixel_resample")
    to_source = {"Y": 1.0, "X": 1.0}
    if resample:
        # Resampled pixel j sits at file pixel j / factor along that axis.
        to_source[resample["axis"]] = 1.0 / float(resample["factor"])
    if "gap" in pts:
        pts = pts[~pts["gap"].to_numpy(dtype=bool)]
    return np.column_stack(
        [
            pts["track_id"].to_numpy(dtype=np.float64),
            _source_frames(result, pts["frame"].to_numpy()).astype(np.float64),
            pts["y_px"].to_numpy(dtype=np.float64) * to_source["Y"],
            pts["x_px"].to_numpy(dtype=np.float64) * to_source["X"],
        ]
    )


def to_ctc(result: Result, path: str | os.PathLike[str]) -> Path:
    """Write a track-lifetimes table in the layout of CTC's ``res_track.txt``.

    This is the lifetimes table alone, not a CTC result: CTC positions live in
    per-frame label masks, which this function does not write, so no CTC tool
    can read its output on its own. For a complete CTC folder (masks,
    ``res_track.txt`` and a label map) use :func:`mtrack.interop.write_ctc` or
    ``mtrack export RESULT --to ctc``.

    Format is one whitespace-separated row per track: ``L B E P`` — label,
    begin frame, end frame, parent label, with B and E 0-based source frames
    (also after a frame window). ``P`` is always 0 (no parent). Labels are
    1-based ranks of ``track_id``.
    """
    out = Path(path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if not result.points.empty:
        from .types import _validate_point_table  # noqa: PLC0415

        _validate_point_table(
            result.points,
            label="result.points",
            validate_detection_references=True,
        )
        from .interop import _source_frames  # noqa: PLC0415

        grouped = result.points.groupby("track_id")["frame"]
        for label, (track_id, frames) in enumerate(sorted(grouped), start=1):
            source = _source_frames(result, frames.to_numpy())
            lines.append(f"{label} {int(source.min())} {int(source.max())} 0")
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    return _atomic_write_bytes(out, payload)


TRACKMATE_CSV_COLUMNS = [
    "LABEL", "ID", "TRACK_ID", "QUALITY", "POSITION_X", "POSITION_Y",
    "POSITION_Z", "POSITION_T", "FRAME", "RADIUS", "MEAN_INTENSITY_CH1",
]


def to_trackmate_csv(result: Result, path: str | os.PathLike[str]) -> Path:
    """Write a TrackMate-compatible spot CSV.

    Positions are in **micrometres** and ``POSITION_T`` in **seconds**, matching
    what TrackMate exports and what its importer expects. ``QUALITY`` carries the
    detection SNR (TrackMate uses quality only for ranking), ``RADIUS`` is
    ``sigma_px * sqrt(2) * pixel_size_um`` — the half-width at 1/e of a Gaussian
    of that sigma, which is TrackMate's own blob-radius convention.
    """
    spatial_known, temporal_known = _csv_calibration_axes(result)
    if not (spatial_known and temporal_known):
        missing = []
        if not spatial_known:
            missing.append("pixel size")
        if not temporal_known:
            missing.append("frame interval")
        raise ValueError(
            "TrackMate CSV export requires calibrated pixel size and frame "
            f"interval; {' and '.join(missing)} calibration is unavailable. "
            "TrackMate has no field that can preserve unknown physical units, "
            "so exporting fallback coordinates would mislabel them."
        )

    out = Path(path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    calib = result.calib

    if result.points.empty:
        payload = pd.DataFrame(columns=TRACKMATE_CSV_COLUMNS).to_csv(
            index=False
        )
        return _atomic_write_bytes(out, payload.encode("utf-8"))

    from .types import _validate_point_table  # noqa: PLC0415

    _validate_point_table(
        result.points,
        label="result.points",
        validate_detection_references=True,
    )
    pts = result.points
    if "gap" in pts:
        # A TrackMate spot is an observation. Gap-closing coordinates are a
        # visual interpolation with no detection behind them, and exporting one
        # as a spot would turn invented data into measured data. A manually
        # placed point is different: det_id=-1 with gap=False is an observation
        # and remains in the export.
        pts = pts[~pts["gap"].to_numpy(dtype=bool)]
    pts = _canonical_integer_sort(
        pts, ("track_id", "frame"), label="result.points"
    ).reset_index(drop=True)
    join_cols = [c for c in ("det_id", "intensity", "snr", "sigma_px") if c in result.detections]
    if len(join_cols) > 1:
        pts = pts.merge(result.detections[join_cols].drop_duplicates("det_id"), on="det_id", how="left")
    for c in ("intensity", "snr", "sigma_px"):
        if c not in pts:
            pts[c] = np.nan

    sigma = pts["sigma_px"].to_numpy(dtype=float)
    sigma = np.where(np.isfinite(sigma), sigma, 1.5)
    # FRAME and POSITION_T address the source movie a TrackMate user opens,
    # also after a frame window, so the spots land on the frames they came from.
    from .interop import _source_frames, _source_interval_s  # noqa: PLC0415

    source_frames = _source_frames(result, pts["frame"].to_numpy())
    table = pd.DataFrame(
        {
            "LABEL": [f"ID{i}" for i in range(len(pts))],
            "ID": np.arange(len(pts), dtype=np.int64),
            "TRACK_ID": pts["track_id"].to_numpy(dtype=np.int64),
            "QUALITY": pts["snr"].to_numpy(dtype=float),
            "POSITION_X": pts["x_px"].to_numpy(dtype=float) * calib.pixel_size_um,
            "POSITION_Y": pts["y_px"].to_numpy(dtype=float) * calib.pixel_size_um,
            "POSITION_Z": np.zeros(len(pts)),
            "POSITION_T": source_frames.astype(float) * _source_interval_s(result),
            "FRAME": source_frames.astype(np.int64),
            "RADIUS": sigma * math.sqrt(2.0) * calib.pixel_size_um,
            "MEAN_INTENSITY_CH1": pts["intensity"].to_numpy(dtype=float),
        }
    )
    payload = table.to_csv(index=False, float_format="%.6g")
    return _atomic_write_bytes(out, payload.encode("utf-8"))

"""The one-call pipeline and the ``python -m mtrack`` command line.

:func:`track` runs load -> preprocess -> detect -> link and assembles a
:class:`~mtrack.types.Result` with every parameter recorded, so the run can be
reproduced from the output document alone.

Optional stages
---------------
``dynamics`` (growth/pause/shrink segmentation) and ``qc`` (flags and
histograms) live in sibling modules owned elsewhere in this repo. They are
imported through :func:`_optional` and skipped with a note in
``params["stages_skipped"]`` when unavailable, so the pipeline never
hard-depends on them. Per-track kinematics are computed here regardless, by
:func:`mtrack.link.track_statistics`, because the contract's ``tracks`` entries
require them whether or not dynamics ran.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib
import inspect
import io as _stdlib_io
import json
import os
import re
import sys
import warnings
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

# Imported as ``from .<module> import ...`` rather than ``from . import <module>``:
# the latter resolves through the package's lazy ``__getattr__``, where a
# re-exported function could shadow a same-named submodule.
from .detect import detect_spots as _detect_spots
from .detect import suggest_params as _suggest_params
from .io import _apply_frame_range, _output_transaction
from .io import load_movie as _load_movie
from .io import series_selection_line
from .io import write_csv as _write_csv
from .io import write_result as _write_result
from .link import filter_tracks as _filter_tracks
from .link import link as _link_detections
from .link import speed_to_px_per_frame as _speed_to_px_per_frame
from .link import track_statistics as _track_statistics
from . import __version__ as _MTRACK_VERSION
from .preprocess import preprocess as _preprocess_movie
from .qc import _calibration_axis_status, reportable_summary
from .qc import _analysis_region_block as _qc_analysis_region_block
from .qc import _detection_checks_block as _qc_detection_checks_block
from .qc import _detection_quality_flag as _qc_detection_quality_flag
from .qc import _roi_restricted_flag as _qc_roi_restricted_flag
# Fewer measured streaks than this give no kymograph median (the picture's rule too).
from .kymo_lines import MIN_STREAKS_FOR_RATE as KYMOGRAPH_MIN_STREAKS_FOR_RATE
# Imported for the constant alone, so the parser's default and the module that
# owns the decision cannot drift apart. `roundtrip` pulls in nothing this module
# does not already import; the tracking and scoring it needs are function-local
# imports inside it, so this is not a cycle.
from .roundtrip import DEFAULT_PRESET as _ROUNDTRIP_DEFAULT_PRESET
from .types import (
    COMET_MEASUREMENT_COLUMNS,
    DETECTION_COLUMNS,
    MAX_AXES_OVERRIDE_LENGTH,
    MAX_SAFE_INTEGER,
    AnalysisRegion,
    Calibration,
    Flag,
    Movie,
    Result,
    _safe_value_repr,
)

__all__ = ["track", "main"]

#: The detector every entry point uses when the caller names none: ``track()``,
#: ``mtrack track`` for both marker modes, and through the CLI the connector.
#: Difference of Gaussians, because on ``mtrack.synth`` (all six presets, three
#: seeds) it beat the steerable bank on detection F1 and IDF1 on every run,
#: whichever position convention the steerable output was scored under
#: (``examples/detector_comparison.csv``, ``scripts/detector_evidence.py``).
#: Choose ``"steerable"`` when the plus-end position or comet orientation is
#: the measured quantity; ``docs/VALIDATION.md`` §4.1 gives its numbers.
DEFAULT_METHOD = "dog"


class _DefaultedMethod(str):
    """``DEFAULT_METHOD`` as a default value, marked as not chosen by the caller.

    Equal to the plain string, so ``track``'s signature and the parser still
    report ``"dog"`` as the default. The mark lets ``track(detections=...)``
    refuse a ``method=`` the caller actually passed, which would otherwise be
    indistinguishable from the default and silently ignored.
    """

    __slots__ = ()


_DEFAULT_METHOD_ARG = _DefaultedMethod(DEFAULT_METHOD)

#: The detectors mtrack runs itself. An external detector may not take one of
#: these names, or ``measurement_contract.detector_method`` could not tell a
#: supplied table from mtrack's own run.
_BUILTIN_DETECTORS = frozenset({"dog", "log", "steerable"})
#: Lowercase identifier for an external detector; the connector's validator
#: accepts exactly this shape for ``measurement_contract.detector_method``.
_DETECTOR_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


def _tool_identifier(name: str) -> str:
    """A tool's own name ("TrackMate") as the stored lowercase identifier ("trackmate")."""
    text = re.sub(r"[^a-z0-9_.-]+", "-", str(name).strip().lower())
    return re.sub(r"^[^a-z]+", "", text)[:64]
#: Columns every supplied detection table must have.
EXTERNAL_DETECTION_REQUIRED_COLUMNS = ("frame", "y_px", "x_px")
#: Optional measurement columns read from a supplied table when present. Any
#: other column is ignored and named in ``params.detect.ignored_columns``.
EXTERNAL_DETECTION_OPTIONAL_COLUMNS = tuple(
    column
    for column in DETECTION_COLUMNS
    if column not in {"frame", "det_id", "y_px", "x_px"}
) + COMET_MEASUREMENT_COLUMNS
#: Largest supplied detection table, in rows. Ten thousand frames of five
#: hundred comets; anything larger is a different kind of input.
MAX_EXTERNAL_DETECTIONS = 5_000_000
#: Largest supplied detection file read from disk, set by the largest honest
#: table. A table at the row limit with all sixteen columns mtrack's own
#: detectors write (frame, det_id, seven detector and seven comet
#: measurements), every float at pandas' full round-trip precision, measured
#: 273 bytes a row: 5,000,000 rows take 1.37 GB, above the old 1 GiB ceiling.
#: 320 bytes a row (1.6 GB) leaves room for two more full-precision columns
#: from another tool. The file is hashed while pandas parses it, so its bytes
#: are never held in memory beside the table.
MAX_EXTERNAL_DETECTIONS_BYTES = MAX_EXTERNAL_DETECTIONS * 320
#: Longest header line of a supplied detection file. Sixteen recognised column
#: names take under 300 bytes; the header must fit in this many leading bytes
#: so its raw column names can be checked for repeats.
MAX_EXTERNAL_DETECTIONS_HEADER_BYTES = 64 * 1024
_DETECTIONS_READ_CHUNK_BYTES = 1 << 20
#: Densest detection field accepted: one per 2 x 2 px block in every frame. A
#: diffraction-limited comet occupies several pixels, so a denser table is a
#: probability map or a pixel list, not point detections.
MAX_DETECTIONS_PER_PIXEL = 0.25
#: Largest JSON size of the free-form detector provenance recorded in params.
MAX_DETECTOR_PROVENANCE_BYTES = 64 * 1024
EXTERNAL_FRAME_CONVENTION = (
    "frame is the 0-based frame index in the source file (for an in-memory "
    "array or Movie, its first axis); every row must lie on a frame this run "
    "analyses. Result.detections stores the analysed-frame index, which equals "
    "the source index whenever the whole movie, or a prefix of it, is analysed"
)
EXTERNAL_COORDINATE_CONVENTION = (
    "(y_px, x_px) in source pixels, 0-based, pixel centres at integer "
    "coordinates, origin at the centre of the top-left pixel; accepted range "
    "y in [0, H-0.5], x in [0, W-0.5]"
)


def _record_stage_skip(
    details: Optional[list[dict[str, Any]]],
    stage: str,
    reason: str,
    *,
    exception_type: Optional[str] = None,
) -> None:
    """Append a stable, machine-readable explanation for a skipped stage."""
    if details is None:
        return
    details.append(
        {
            "stage": stage,
            "reason": reason,
            "exception_type": exception_type,
        }
    )


def _viewer_cell_body(result: Any, source: Any, biology_doc: Any, classified: Any) -> Any:
    """The viewer's cell body, or None: no viewer asked, no outline, a failed
    outline check, a region run, or a biology error (the viewer keeps its hue wheel)."""
    if classified is None:
        return None
    summary = getattr(result, "summary", None)
    if isinstance(summary, Mapping) and summary.get("analysis_region") is not None:
        return None
    try:
        from .biology import measure as _measure, viewer_cell_body as _block  # noqa: PLC0415

        doc = biology_doc
        if doc is None:
            # Classification only: the bootstrap intervals are not shown, so one resample.
            doc = _measure(result, source, n_boot=1, _classified=classified)
        return _block(doc, classified)
    except Exception:  # noqa: BLE001 - display context is never fatal to tracking
        return None


def _optional(
    module: str,
    attr: str,
    reasons: Optional[list[str]] = None,
    details: Optional[list[dict[str, Any]]] = None,
) -> Optional[Any]:
    """Import ``mtrack.<module>.<attr>``, or return ``None`` if it is unusable.

    An optional stage must never take down the pipeline: a missing sibling module
    is normal, and a sibling that is *broken* still should not stop the tracking
    that has already succeeded from being returned. So every import failure is
    tolerated here — but never silently. The reason is appended to ``reasons``
    (which ends up in ``params["stages_skipped"]``) and raised as a warning, so
    "dynamics did not run" is always visible along with why. ``details`` carries
    the same event in a form consumers can branch on without parsing prose.
    """
    try:
        mod = importlib.import_module(f".{module}", __package__)
    except ImportError as exc:
        # A missing module itself is benign. An ImportError raised by code in an
        # existing module is different: it is a broken optional stage.
        expected_name = f"{__package__}.{module}" if __package__ else module
        if getattr(exc, "name", None) in {expected_name, module}:
            if reasons is not None:
                reasons.append(f"{module} (not installed: {exc})")
            _record_stage_skip(
                details,
                module,
                "not_installed",
                exception_type=type(exc).__name__,
            )
            return None
        message = (
            f"mtrack.{module} exists but failed to import "
            f"({type(exc).__name__}: {exc}); the {module} stage was skipped. "
            "This is a bug in that module, not in your data."
        )
        warnings.warn(message, RuntimeWarning, stacklevel=3)
        if reasons is not None:
            # Preserve the legacy human-readable list exactly; the structured
            # record below carries the corrected bug classification.
            reasons.append(f"{module} (not installed: {exc})")
        _record_stage_skip(
            details,
            module,
            "import_failed",
            exception_type=type(exc).__name__,
        )
        return None
    except Exception as exc:
        # Present but broken. Report loudly; do not pretend it is absent.
        message = (
            f"mtrack.{module} exists but failed to import "
            f"({type(exc).__name__}: {exc}); the {module} stage was skipped. "
            "This is a bug in that module, not in your data."
        )
        warnings.warn(message, RuntimeWarning, stacklevel=3)
        if reasons is not None:
            reasons.append(f"{module} (import failed: {type(exc).__name__}: {exc})")
        _record_stage_skip(
            details,
            module,
            "import_failed",
            exception_type=type(exc).__name__,
        )
        return None

    fn = getattr(mod, attr, None)
    if fn is None:
        if reasons is not None:
            reasons.append(f"{module} (no {attr}() in mtrack.{module})")
        _record_stage_skip(details, module, "missing_attribute")
    return fn


def _guarded(
    stage: str,
    run: Any,
    reasons: list[str],
    details: Optional[list[dict[str, Any]]] = None,
) -> bool:
    """Run an optional stage, surviving a failure inside it.

    Tracking is the expensive, primary result. A crash in an *optional*
    downstream stage must not throw it away, so the exception is caught, reported
    as a warning and in ``params["stages_skipped"]``, and the partial result is
    returned. Nothing is hidden: the caller always learns the stage did not run
    and why, in both prose and structured metadata. Returns True when the stage
    completed.
    """
    try:
        run()
    except Exception as exc:
        warnings.warn(
            f"the {stage} stage raised {type(exc).__name__}: {exc}. Tracking "
            "results are unaffected and are returned without it; the "
            f"{stage} fields will be missing or empty.",
            RuntimeWarning,
            stacklevel=3,
        )
        reasons.append(f"{stage} (raised {type(exc).__name__}: {exc})")
        _record_stage_skip(
            details,
            stage,
            "raised",
            exception_type=type(exc).__name__,
        )
        return False
    return True


def _positive_finite_override(value: Any, name: str) -> float:
    """Validate a calibration override with the same message ``load_movie`` uses."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"{name} must be a positive finite number; got {_safe_value_repr(value)}"
        )
    out = float(value)
    if not np.isfinite(out) or out <= 0:
        raise ValueError(
            f"{name} must be a positive finite number; got {_safe_value_repr(value)}"
        )
    return out


def _loaded_frame_stride(movie: Movie) -> int | None:
    """The source-frame spacing of an already-loaded Movie, or None if irregular."""
    indices = list(
        getattr(movie.meta, "_source_frame_indices", range(movie.n_frames))
    )
    steps = {int(b) - int(a) for a, b in zip(indices, indices[1:])}
    if not steps:
        return 1
    if len(steps) == 1:
        return steps.pop()
    return None


def _movie_with_calibration_override(
    movie: Movie,
    pixel_size_um: Optional[float],
    frame_interval_s: Optional[float],
) -> Movie:
    """Apply ``track(movie, pixel_size_um=..., frame_interval_s=...)`` to a Movie.

    A path goes through :func:`mtrack.io.load_movie`, which records a supplied
    value as ``"user"`` on its own axis and keeps the other axis's provenance.
    An already-loaded :class:`Movie` gets the same treatment here, so
    ``track(path, pixel_size_um=x)`` and ``track(load_movie(path),
    pixel_size_um=x)`` report the same calibration, provenance and rates. The
    caller's Movie is left unchanged.

    One case is refused rather than guessed. A Movie loaded with a frame-range
    step already carries the stride in its frame interval, so a new
    ``frame_interval_s`` could mean the file's interval or the retained frames'
    interval, and the two differ by the stride.
    """
    if pixel_size_um is None and frame_interval_s is None:
        return movie
    px_status, dt_status = _calibration_axis_status(movie.calib)
    # "unknown" is how a bare legacy Calibration(source="assumed") reads: its
    # numbers are fallbacks, which the per-axis vocabulary calls "assumed".
    px_source = "assumed" if px_status == "unknown" else px_status
    dt_source = "assumed" if dt_status == "unknown" else dt_status
    px = movie.calib.pixel_size_um
    dt = movie.calib.frame_interval_s
    if pixel_size_um is not None:
        px = _positive_finite_override(pixel_size_um, "pixel_size_um")
        px_source = "user"
    if frame_interval_s is not None:
        dt = _positive_finite_override(frame_interval_s, "frame_interval_s")
        stride = _loaded_frame_stride(movie)
        if stride != 1:
            spacing = (
                f"one source frame in every {stride}"
                if stride is not None
                else "source frames at irregular spacing"
            )
            raise ValueError(
                f"frame_interval_s cannot be applied to this Movie: it holds "
                f"{spacing}, so its frame interval already includes the frame "
                "selection, and an override could mean either the file's "
                "interval or the interval between the retained frames. Pass "
                "frame_interval_s to load_movie() together with frame_range, or "
                "pass the movie path to track() with both."
            )
        dt_source = "user"
    sources = {px_source, dt_source}
    aggregate = (
        "assumed"
        if "assumed" in sources
        else "user" if "user" in sources else "metadata"
    )
    calib = Calibration(
        pixel_size_um=px,
        frame_interval_s=dt,
        source=aggregate,
        pixel_size_source=px_source,
        frame_interval_source=dt_source,
    )
    return Movie(frames=movie.frames, calib=calib, meta=movie.meta)


def _frame_range_record(frame_range: Any) -> list | None:
    """Record a slice, range or tuple as the frame selection. The stride also changes
    `frame_interval_s`, so the selection distinguishes a subsample from a whole-movie
    run.
    """
    if frame_range is None:
        return None
    if isinstance(frame_range, slice):
        return [frame_range.start, frame_range.stop, frame_range.step]
    if isinstance(frame_range, range):
        return [frame_range.start, frame_range.stop, frame_range.step]
    if isinstance(frame_range, (list, tuple)):
        return list(frame_range)
    return None


# --------------------------------------------------------------------------
# detections produced by another tool
# --------------------------------------------------------------------------


def _canonical_provenance(value: Any, label: str) -> Any:
    """A JSON-compatible copy with sorted keys, or ValueError naming the field."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if not np.isfinite(number):
            raise ValueError(f"{label} must be finite; got {number!r}")
        return number
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key in sorted(value, key=str):
            if not isinstance(key, str):
                raise ValueError(f"{label} keys must be strings; got {key!r}")
            out[key] = _canonical_provenance(value[key], f"{label}.{key}")
        return out
    if isinstance(value, (list, tuple)):
        return [
            _canonical_provenance(item, f"{label}[{index}]")
            for index, item in enumerate(value)
        ]
    raise ValueError(
        f"{label} must be JSON-compatible (str, number, bool, None, list or "
        f"mapping); got {type(value).__name__}"
    )


def _detector_record(detector: Any) -> dict[str, Any]:
    """Validate ``track(detector=...)`` into the ``params.detect.detector`` record."""
    if not isinstance(detector, Mapping):
        raise ValueError(
            "detections= needs detector={'name': ...} naming the tool that produced "
            "them (a lowercase identifier such as 'spotiflow'), optionally with "
            "'version' and 'checkpoint'. The result must say where its detections "
            "came from."
        )
    name = detector.get("name")
    if not isinstance(name, str) or not _DETECTOR_NAME_RE.fullmatch(name):
        raise ValueError(
            "detector['name'] must be a lowercase identifier: a letter, then up to "
            f"63 of a-z 0-9 _ . -; got {_safe_value_repr(name)}"
        )
    if name in _BUILTIN_DETECTORS:
        raise ValueError(
            f"detector name {name!r} is one of mtrack's own detectors, so the result "
            "could not tell a supplied table from mtrack's run. Name the tool that "
            f"produced the table instead, e.g. '{name}-trackmate' or 'mtrack-{name}-replay'."
        )
    record: dict[str, Any] = {"name": name}
    for key in ("version", "checkpoint"):
        value = detector.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(
                f"detector[{key!r}] must be a non-empty string or None; got "
                f"{_safe_value_repr(value)}"
            )
        if isinstance(value, str) and len(value) > 512:
            raise ValueError(f"detector[{key!r}] is longer than 512 characters")
        record[key] = value
    extras = {
        key: value
        for key, value in detector.items()
        if key not in {"name", "version", "checkpoint"}
    }
    record.update(_canonical_provenance(extras, "detector"))
    size = len(json.dumps(record, sort_keys=True))
    if size > MAX_DETECTOR_PROVENANCE_BYTES:
        raise ValueError(
            f"detector provenance is {size} bytes of JSON; at most "
            f"{MAX_DETECTOR_PROVENANCE_BYTES} are recorded. Keep the model receipt "
            "in its own file and record its hash here."
        )
    return record


class _HashingReader(_stdlib_io.RawIOBase):
    """One pass over an open file that hashes and counts every byte read.

    It keeps a copy of the first ``head_limit`` bytes, so the header pandas
    parsed can be read again from the same bytes, and it reports end of file
    once ``byte_limit`` is passed instead of handing pandas more.
    """

    def __init__(self, handle: Any, *, byte_limit: int, head_limit: int) -> None:
        super().__init__()
        self._handle = handle
        self._byte_limit = byte_limit
        self._head_limit = head_limit
        self.digest = hashlib.sha256()
        self.n_bytes = 0
        self.head = bytearray()
        self.over_limit = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if self.over_limit:
            return 0
        n = self._handle.readinto(buffer)
        if not n:
            return 0
        chunk = memoryview(buffer)[:n]
        self.n_bytes += n
        if self.n_bytes > self._byte_limit:
            self.over_limit = True
            return 0
        self.digest.update(chunk)
        if len(self.head) < self._head_limit:
            self.head += chunk[: self._head_limit - len(self.head)]
        return n

    def drain(self) -> None:
        """Hash the rest of the file, which pandas did not need to parse."""
        buffer = bytearray(_DETECTIONS_READ_CHUNK_BYTES)
        while self.readinto(buffer):
            pass


def _column_names_text(columns: list[str]) -> str:
    """How many columns a refused table has, naming only mtrack's own names.

    A refused table's header can be data: a headerless CSV puts its first row
    there, and the connector returns this process's stderr to the assistant.
    So a found name is printed only when ``_data/document_keys.json`` lists it
    as a field name mtrack's own documents use (SECURITY.md: a refused
    detections table is described by column and row, never by a cell).
    """
    from .io import _nameable_json_keys  # noqa: PLC0415

    known = _nameable_json_keys()
    named = [column for column in columns if column in known]
    text = f"{len(columns)} column{'' if len(columns) == 1 else 's'}"
    if named:
        text += f", of which mtrack knows {named}"
    return text


def _check_detections_header(
    head: bytes, columns: list[str], *, name: str, head_limit: int
) -> Optional[str]:
    """Refuse a repeated column name in the raw header of a detections file.

    pandas renames a repeated header before anything else can see it
    (``frame,frame`` becomes ``frame,frame.1``), so the second copy would be
    ignored without a word. The header is parsed again, unrenamed, from the
    same leading bytes pandas read.
    """
    truncated = len(head) >= head_limit
    too_long = (
        f"detections file {name!r} has a header line longer than {head_limit} "
        "bytes, so its column names could not be checked for repeats. Keep "
        "the columns mtrack reads (frame, y_px, x_px and the optional "
        "measurement columns) and drop the others."
    )
    try:
        raw_frame = pd.read_csv(
            _stdlib_io.BytesIO(bytes(head)),
            header=None,
            nrows=1,
            dtype=str,
            na_filter=False,
            compression=None,
        )
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError):
        if truncated:
            raise ValueError(too_long) from None
        raise
    raw = [str(value) for value in raw_frame.iloc[0].tolist()] if len(raw_frame) else []
    seen: dict[str, int] = {}
    for index, column in enumerate(raw):
        # An empty name is never a column mtrack reads; pandas names each one
        # "Unnamed: <n>", and a spreadsheet export often ends with several.
        if column == "":
            continue
        if column in seen:
            from .io import _nameable_json_keys  # noqa: PLC0415

            which = (
                f"the column {column!r}"
                if column in _nameable_json_keys()
                else "one column name"
            )
            raise ValueError(
                f"detections file {name!r} names {which} twice in "
                f"its header (columns {seen[column] + 1} and {index + 1}). mtrack "
                "would read the first and ignore the second, so two different "
                "values could stand for one quantity. Keep one column of that "
                "name and rename or delete the other."
            )
        seen[column] = index
    expected = [column or f"Unnamed: {index}" for index, column in enumerate(raw)]
    if expected != columns:
        if truncated:
            raise ValueError(too_long)
        renamed = sum(1 for a, b in zip(expected, columns) if a != b)
        count = f"{renamed} header name{'' if renamed == 1 else 's'}" if renamed else "header names"
        raise ValueError(
            f"detections file {name!r} has {count} that pandas renamed on reading "
            f"({_column_names_text(raw)}). Give every column a distinct, "
            "non-empty name that does not begin with 'Unnamed:'."
        )
    from .imagej import results_frame_column

    return results_frame_column(raw)


def _unreadable_detections(name: str, exc: BaseException) -> ValueError:
    """A CSV parse failure, said without pandas' own text.

    pandas can quote the line it stopped on, and the connector returns this
    process's stderr to the assistant, so a file named by mistake would leave
    through the error. The fixed sentence names what to check instead.
    """
    if isinstance(exc, pd.errors.EmptyDataError):
        return ValueError(
            f"detections file {name!r} is empty or has no header line; it needs "
            "a header naming frame, y_px and x_px, then one row per detection"
        )
    encoding = (
        " (save it as UTF-8)" if isinstance(exc, UnicodeDecodeError) else ""
    )
    return ValueError(
        f"detections file {name!r} could not be read as CSV{encoding}; check "
        "quoting, encoding and the number of fields in each row"
    )


def _read_external_detections(
    detections: Any,
) -> tuple[pd.DataFrame, Optional[dict[str, Any]]]:
    """Load a supplied detection table; return it with its file record.

    A path is read once, in one pass that pandas parses while the bytes are
    hashed, so the SHA-256 recorded in ``params`` is of exactly the bytes
    parsed and the whole file is never held in memory beside the table. Only
    the file's basename is recorded, never its directory, for the reason
    ``source.path`` is not serialised.
    """
    if isinstance(detections, pd.DataFrame):
        return detections.copy(), None
    if isinstance(detections, (str, os.PathLike)):
        from .imagej import results_csv_error, results_format_error

        path = Path(os.fspath(detections)).expanduser()
        if path.suffix.lower() != ".csv":
            if path.is_file():
                with path.open("rb") as handle:
                    complaint = results_csv_error(
                        handle.read(MAX_EXTERNAL_DETECTIONS_HEADER_BYTES), path.name
                    )
                if complaint is not None:
                    raise complaint
            raise ValueError(
                f"detections file {path.name!r} must be a .csv table with columns "
                "frame, y_px, x_px (and optionally det_id and the detection "
                "measurement columns); other formats are not read"
            )
        if not path.is_file():
            raise ValueError(f"detections file not found: {path}")

        def too_large(size: str) -> ValueError:
            return ValueError(
                f"detections file {path.name!r} is {size}; at most "
                f"{MAX_EXTERNAL_DETECTIONS_BYTES} bytes are read, which holds "
                f"{MAX_EXTERNAL_DETECTIONS} rows of every column mtrack reads. "
                "Drop columns mtrack does not read, or split the movie and its "
                "table into shorter runs."
            )

        size = path.stat().st_size
        if size > MAX_EXTERNAL_DETECTIONS_BYTES:
            raise too_large(f"{size} bytes")
        grew = f"more than {MAX_EXTERNAL_DETECTIONS_BYTES} bytes (it grew while it was read)"
        # mtrack's own CSVs open with calibration comment lines; skip them.
        from .io import CSV_CALIBRATION_LINES  # noqa: PLC0415

        with path.open("rb") as peek:
            calibration_lines = (
                CSV_CALIBRATION_LINES
                if peek.read(32).startswith(b"# mtrack calibration:")
                else 0
            )
        with path.open("rb", buffering=0) as handle:
            reader = _HashingReader(
                handle,
                byte_limit=MAX_EXTERNAL_DETECTIONS_BYTES,
                head_limit=MAX_EXTERNAL_DETECTIONS_HEADER_BYTES,
            )
            stream = _stdlib_io.BufferedReader(
                reader, buffer_size=_DETECTIONS_READ_CHUNK_BYTES
            )
            try:
                # "round_trip": pandas' default float parser can differ from
                # the written decimal in the last bit, and a coordinate must
                # be the number in the file, not a near neighbour of it.
                table = pd.read_csv(
                    stream,
                    nrows=MAX_EXTERNAL_DETECTIONS + 1,
                    float_precision="round_trip",
                    compression=None,
                    skiprows=calibration_lines,
                )
            except (ValueError, OverflowError) as exc:
                # pandas' parser errors and UnicodeDecodeError are ValueErrors.
                if reader.over_limit:
                    raise too_large(grew) from None
                complaint = results_csv_error(bytes(reader.head), path.name, malformed=True)
                if complaint is not None:
                    raise complaint from None
                raise _unreadable_detections(path.name, exc) from None
            if reader.over_limit:
                raise too_large(grew)
            head = b"\n".join(bytes(reader.head).split(b"\n")[calibration_lines:])
            complaint = results_csv_error(head, path.name)
            if complaint is not None:
                raise complaint
            try:
                fiji_frame = _check_detections_header(
                    head,
                    [str(column) for column in table.columns],
                    name=path.name,
                    head_limit=MAX_EXTERNAL_DETECTIONS_HEADER_BYTES,
                )
            except (
                pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError
            ) as exc:
                raise _unreadable_detections(path.name, exc) from None
            if len(table) > MAX_EXTERNAL_DETECTIONS:
                raise ValueError(
                    f"detections file {path.name!r} has more than "
                    f"{MAX_EXTERNAL_DETECTIONS} rows; that is not a point-detection "
                    "table mtrack will link"
                )
            reader.drain()
            if reader.over_limit:
                raise too_large(grew)
        if fiji_frame is not None:
            if not isinstance(table.index, pd.RangeIndex) or any(
                table[key].astype(str).str.fullmatch(r"\s*[+-]?\d+,\d+\s*").any()
                for key in ("X", "Y")
                if not pd.api.types.is_numeric_dtype(table[key])
            ):
                raise results_format_error(path.name)
            table.attrs["imagej_results_frame_column"] = fiji_frame
        return table, {
            "filename": path.name,
            "sha256": reader.digest.hexdigest(),
            "bytes": int(reader.n_bytes),
        }
    raise ValueError(
        "detections must be a pandas DataFrame or a path to a .csv file; got "
        f"{type(detections).__name__}"
    )


def _numeric_column(
    table: pd.DataFrame, column: str, *, allow_missing: bool
) -> np.ndarray:
    """A float64 view of one column, refusing anything that is not a number.

    No message in this loader repeats a cell. The connector returns this
    process's stderr to the assistant, so a file passed by mistake would leave
    through the error; the column, the 0-based row and the rule are enough to
    find and fix the cell.
    """
    series = table[column]
    if pd.api.types.is_bool_dtype(series.dtype):
        raise ValueError(f"detections column {column!r} holds booleans, not numbers")
    if not pd.api.types.is_numeric_dtype(series.dtype):
        if allow_missing and series.isna().all():
            return np.full(len(series), np.nan, dtype=float)
        bad = next(
            (
                row
                for row, value in enumerate(series)
                if not (
                    value is None
                    or (isinstance(value, float) and np.isnan(value))
                    or (
                        isinstance(value, (int, float, np.integer, np.floating))
                        and not isinstance(value, (bool, np.bool_))
                    )
                )
            ),
            None,
        )
        if bad is not None:
            raise ValueError(
                f"detections column {column!r} must hold numbers; row {bad} has a "
                "value that is not a number (text, a unit or a decimal comma). "
                "Correct that cell or remove the row."
            )
    values = pd.to_numeric(series, errors="coerce").to_numpy(
        dtype=float, na_value=np.nan
    )
    if np.isinf(values).any():
        row = int(np.flatnonzero(np.isinf(values))[0])
        raise ValueError(f"detections column {column!r} is infinite in row {row}")
    if not allow_missing and np.isnan(values).any():
        row = int(np.flatnonzero(np.isnan(values))[0])
        raise ValueError(
            f"detections column {column!r} is missing or not a number in row {row}; "
            "every detection needs a frame and a finite position"
        )
    return values


def _whole_column(table: pd.DataFrame, column: str, *, minimum: int) -> np.ndarray:
    """Integer column (frame, det_id): finite whole numbers, refused otherwise."""
    values = _numeric_column(table, column, allow_missing=False)
    fractional = values != np.round(values)
    if fractional.any():
        row = int(np.flatnonzero(fractional)[0])
        raise ValueError(
            f"detections column {column!r} must hold whole numbers; row {row} has "
            "a fractional value. Frames are not rounded for you."
        )
    out_of_range = (values < minimum) | (np.abs(values) > MAX_SAFE_INTEGER)
    if out_of_range.any():
        row = int(np.flatnonzero(out_of_range)[0])
        raise ValueError(
            f"detections column {column!r} must be a whole number from {minimum} "
            f"to {MAX_SAFE_INTEGER}; row {row} is outside that range"
        )
    return values.astype(np.int64)


#: Largest distance, in px, of a plus-end estimate from its centroid and from
#: the image. The result writer (``io._validate_comet_measurements``) refuses
#: anything farther, so supplied detections are refused here first.
_MAX_TIP_OFFSET_PX = 64


def _check_external_comet_columns(
    out: Mapping[str, np.ndarray], *, height: int, width: int
) -> None:
    """Refuse supplied comet measurements that the result writer would refuse."""

    def first(mask: np.ndarray) -> Optional[int]:
        return int(np.flatnonzero(mask)[0]) if mask.any() else None

    tip_y = out.get("tip_y_px")
    tip_x = out.get("tip_x_px")
    if tip_y is not None and tip_x is not None:
        row = first(np.isnan(tip_y) != np.isnan(tip_x))
        if row is not None:
            have, lack = (
                ("tip_y_px", "tip_x_px") if np.isnan(tip_x[row]) else ("tip_x_px", "tip_y_px")
            )
            raise ValueError(
                f"detections row {row} has {have} but no {lack}; a plus-end "
                "estimate needs both in the same row, or neither"
            )
        for key, values, upper in (("tip_y_px", tip_y, height), ("tip_x_px", tip_x, width)):
            margin = min(_MAX_TIP_OFFSET_PX, upper)
            with np.errstate(invalid="ignore"):
                row = first((values < -margin) | (values >= upper + margin))
            if row is not None:
                raise ValueError(
                    f"detections row {row} has {key} more than {margin} px "
                    f"outside this {height} x {width} px movie"
                )
        distance = np.hypot(tip_y - out["y_px"], tip_x - out["x_px"])
        with np.errstate(invalid="ignore"):
            row = first(distance > _MAX_TIP_OFFSET_PX)
        if row is not None:
            raise ValueError(
                f"detections row {row} places its tip more than "
                f"{_MAX_TIP_OFFSET_PX} px from its centroid; check that "
                "tip_y_px/tip_x_px and y_px/x_px use the same pixels and order"
            )
    for key in (
        "comet_length_px",
        "comet_halfmax_extent_px",
        "comet_front_halfwidth_px",
        "comet_rear_halfwidth_px",
    ):
        values = out.get(key)
        if values is None:
            continue
        with np.errstate(invalid="ignore"):
            row = first(values < 0)
        if row is not None:
            raise ValueError(
                f"detections row {row} has negative {key}; a comet width must "
                "be 0 or more"
            )
    legacy = out.get("comet_length_px")
    canonical = out.get("comet_halfmax_extent_px")
    if legacy is not None and canonical is not None:
        differs = (np.isnan(legacy) != np.isnan(canonical)) | (
            np.abs(np.nan_to_num(legacy) - np.nan_to_num(canonical)) > 1e-9
        )
        row = first(differs)
        if row is not None:
            raise ValueError(
                f"detections row {row} has different comet_length_px and "
                "comet_halfmax_extent_px values; comet_length_px is the old name "
                "of comet_halfmax_extent_px, so the two must be equal. Supply "
                "one of them."
            )
    asymmetry = out.get("tip_direction_asymmetry")
    if asymmetry is not None:
        with np.errstate(invalid="ignore"):
            row = first((asymmetry < 0) | (asymmetry > 1))
        if row is not None:
            raise ValueError(
                f"detections row {row} has tip_direction_asymmetry outside "
                "0 to 1"
            )


def _bind_external_detections(
    table: pd.DataFrame,
    *,
    shape_yx: tuple[int, int],
    source_n_frames: int,
    analysed_source_frames: list[int],
    merge_spots_px: Optional[float] = None,
    frames: Optional[np.ndarray] = None,
    region: Optional[AnalysisRegion] = None,
    pixel_size_um: Optional[float] = None,
    fiji_results_units: Optional[str] = None,
    channel: int = 0,
    imagej_origin_xy: Optional[tuple] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Validate a supplied table against the loaded movie and normalise it.

    Returns the detections in the pipeline's own table shape (analysed-frame
    indices, :data:`DETECTION_COLUMNS` plus any comet measurement columns the
    table carried) and the facts ``params.detect`` records about it. Fiji Results
    is converted to source pixels and 0-based frames before validation. Other
    input coordinates are validated as supplied. With
    ``merge_spots_px``, spots closer than that in one frame are merged into
    the best of them (``frames``, the analysed movie, ranks spots that carry
    neither a score nor an intensity); with ``region`` as well, only the spots
    inside the region merge.
    """
    columns = [str(column) for column in table.columns]
    if len(set(columns)) != len(columns):
        raise ValueError("detections has duplicate column names")
    table = table.set_axis(columns, axis="columns")
    # x, y, t, Frame and the like are read as x_px, y_px and frame; the reply
    # says which column was read as what, and a misread is caught by the
    # position check (x and y swapped, a frame off by one).
    from .interop import read_columns_as  # noqa: PLC0415

    fiji_frame = table.attrs.get("imagej_results_frame_column")
    conversion = {}
    if fiji_frame is not None:
        if fiji_results_units is None:
            raise ValueError(
                "ImageJ Results does not record the units of X and Y. Pass "
                "--fiji-results-units px for uncalibrated pixels or "
                "--fiji-results-units um for micrometres. For other tables, name the columns frame, y_px, x_px."
            )
        if fiji_results_units == "um" and pixel_size_um is None:
            raise ValueError(
                "You selected µm for ImageJ Results X and Y. Pass --pixel-size-um or "
                "use a movie with a confirmed pixel size. For other tables, name the columns frame, y_px, x_px."
            )
        from .imagej import require_channel, results_look_calibrated, results_origin, results_to_source

        scale = pixel_size_um if fiji_results_units == "um" else None
        if "Ch" in table and (present := table["Ch"].notna()).any():
            for recorded in np.unique(_whole_column(table.loc[present], "Ch", minimum=0)):
                if recorded:
                    require_channel(int(recorded) - 1, channel, "ImageJ Results")
        origin = results_origin(imagej_origin_xy)
        x = _numeric_column(table, "X", allow_missing=False)
        y = _numeric_column(table, "Y", allow_missing=False)
        looks_calibrated = results_look_calibrated(x, y, shape_yx, pixel_size_um, fiji_results_units, origin)
        yx, frames = results_to_source(
            x, y,
            _whole_column(table, fiji_frame, minimum=1),
            scale or 1.0,
            origin,
        )
        table["Y"], table["X"] = yx.T
        table[fiji_frame] = frames
        renames = {"X": "x_px", "Y": "y_px", fiji_frame: "frame"}
        conversion = {"imagej_results_conversion": {
            "frame_column": fiji_frame, "pixel_size_um": scale,
            **({"looks_calibrated": True} if looks_calibrated else {}),
            **({"origin_xy": list(origin)} if any(origin) else {}),
        }}
    else:
        if fiji_results_units is not None:
            raise ValueError("--fiji-results-units needs a Fiji Results CSV with X, Y and Slice or Frame.")
        renames = read_columns_as(columns, EXTERNAL_DETECTION_REQUIRED_COLUMNS, what="The spots table")
    if renames:
        table = table.rename(columns=renames)
        columns = [renames.get(c, c) for c in columns]
    n_rows = int(len(table))
    if n_rows > MAX_EXTERNAL_DETECTIONS:
        raise ValueError(
            f"detections has more than {MAX_EXTERNAL_DETECTIONS} rows; that is not a "
            "point-detection table mtrack will link"
        )
    height, width = int(shape_yx[0]), int(shape_yx[1])
    tip_present = [c for c in ("tip_y_px", "tip_x_px") if c in columns]
    if len(tip_present) == 1:
        raise ValueError(
            f"detections has {tip_present[0]} without its partner; a plus-end "
            "estimate needs both tip_y_px and tip_x_px"
        )

    frames_source = _whole_column(table, "frame", minimum=0)
    y = _numeric_column(table, "y_px", allow_missing=False)
    x = _numeric_column(table, "x_px", allow_missing=False)

    outside_movie = frames_source >= source_n_frames
    if outside_movie.any():
        row = int(np.flatnonzero(outside_movie)[0])
        raise ValueError(
            f"detections row {row} has a frame past the end of the movie, which "
            f"has {source_n_frames} frames (0-{source_n_frames - 1}). Frames are "
            "0-based source-file indices; a 1-based table must be shifted first."
        )
    analysed_index = {int(f): i for i, f in enumerate(analysed_source_frames)}
    unselected = np.array(
        [int(f) not in analysed_index for f in frames_source], dtype=bool
    )
    if unselected.any():
        first_row = int(np.flatnonzero(unselected)[0])
        first, last = analysed_source_frames[0], analysed_source_frames[-1]
        raise ValueError(
            f"{int(unselected.sum())} detection row(s), the first of them row "
            f"{first_row}, lie on source frames this run does not analyse (it reads "
            f"{len(analysed_source_frames)} frame(s), source frames {first}-{last}). "
            "Detection frames are source-file indices, so either filter the table "
            "to the analysed frames or drop the frame selection. If the table was "
            "made on the selected frames alone and numbered from 0, it uses a "
            "different numbering: renumber it to source frames first. mtrack does "
            "not drop or renumber rows for you."
        )

    # Use zero as the lower bound because the result writer requires centroids at or beyond
    # the first pixel centre.
    def _bounds_error(axis: str, values: np.ndarray, limit: int) -> None:
        bad = (values < 0) | (values > limit - 0.5)
        if not bad.any():
            return
        row = int(np.flatnonzero(bad)[0])
        other_ok = bool(
            ((y >= 0) & (y <= width - 0.5)).all()
            and ((x >= 0) & (x <= height - 0.5)).all()
        )
        hint = (
            " Every row would fit if y_px and x_px were swapped; check the column "
            "order (mtrack uses row, column)."
            if other_ok
            else ""
        )
        raise ValueError(
            f"detections row {row} has {axis} outside this "
            f"{height} x {width} px movie (accepted {axis} range 0 to "
            f"{limit - 0.5:g}; coordinates are 0-based pixel centres).{hint} "
            "Coordinates in µm, 1-based, or from a different image size must be "
            "converted first; nothing is clamped or rescaled."
        )

    _bounds_error("y_px", y, height)
    _bounds_error("x_px", x, width)

    if "det_id" in columns:
        det_id = _whole_column(table, "det_id", minimum=0)
        repeated = pd.Series(det_id).duplicated(keep="first").to_numpy()
        if repeated.any():
            row = int(np.flatnonzero(repeated)[0])
            earlier = int(np.flatnonzero(det_id == det_id[row])[0])
            raise ValueError(
                f"detections row {row} repeats the det_id of row {earlier}; "
                "det_id must identify one detection"
            )
        det_id_source = "supplied"
    else:
        det_id = np.arange(n_rows, dtype=np.int64)
        det_id_source = "assigned_in_row_order"

    # Merging joins two spots at one position like any other close pair, so
    # the refusal applies only when nothing would merge them.
    keys = pd.DataFrame({"frame": frames_source, "y_px": y, "x_px": x})
    duplicated = keys.duplicated(keep="first").to_numpy()
    if duplicated.any() and merge_spots_px is None:
        row = int(np.flatnonzero(duplicated)[0])
        earlier = int(np.flatnonzero(
            (frames_source == frames_source[row]) & (y == y[row]) & (x == x[row])
        )[0])
        raise ValueError(
            f"detections row {row} repeats the frame, y_px and x_px of row "
            f"{earlier}; duplicate detections would be linked as two comets. "
            "Remove the duplicates first."
        )

    if n_rows:
        per_frame = np.bincount(frames_source.astype(np.int64))
        limit = max(1, int(MAX_DETECTIONS_PER_PIXEL * height * width))
        if per_frame.max() > limit:
            busiest = int(np.argmax(per_frame))
            row = int(np.flatnonzero(frames_source == busiest)[0])
            raise ValueError(
                f"detections has {int(per_frame.max())} rows on one frame (the "
                f"frame of row {row}); more than {limit} in a {height} x {width} px "
                "frame (one per 2 x 2 px) is not a point-detection table. Pass "
                "detected spots, not a pixel or probability map."
            )

    out: dict[str, Any] = {
        "frame": np.array(
            [analysed_index[int(f)] for f in frames_source], dtype=np.int64
        ),
        "det_id": det_id,
        "y_px": y,
        "x_px": x,
    }
    for column in EXTERNAL_DETECTION_OPTIONAL_COLUMNS:
        if column in columns:
            out[column] = _numeric_column(table, column, allow_missing=True)
        elif column in DETECTION_COLUMNS:
            out[column] = np.full(n_rows, np.nan, dtype=float)
    _check_external_comet_columns(out, height=height, width=width)
    ordered = list(DETECTION_COLUMNS) + [
        c for c in COMET_MEASUREMENT_COLUMNS if c in out
    ]
    bound = pd.DataFrame({column: out[column] for column in ordered})
    merge_record: Optional[dict[str, Any]] = None
    if merge_spots_px is not None:
        bound, merge_record = _merge_supplied_spots(
            bound,
            score=(
                bound["score"].to_numpy(dtype=float) if "score" in bound else None
            ),
            frames=frames,
            within_px=float(merge_spots_px),
            inside=(
                None if region is None
                else np.asarray(region.contains(y, x), dtype=bool)
            ),
        )
    used = [c for c in columns if c in set(ordered)]
    record = {
        **conversion,
        **({"columns_read_as": dict(renames)} if renames else {}),
        "n_rows_supplied": n_rows,
        "columns_used": used,
        "ignored_columns": sorted(c for c in columns if c not in set(ordered)),
        "det_id_source": det_id_source,
        "frame_index_convention": EXTERNAL_FRAME_CONVENTION,
        "coordinate_convention": EXTERNAL_COORDINATE_CONVENTION,
    }
    if merge_record is not None:
        record["merge_spots"] = merge_record
    return bound, record


def _merge_supplied_spots(
    bound: pd.DataFrame,
    *,
    score: Optional[np.ndarray],
    frames: Optional[np.ndarray],
    within_px: float,
    inside: Optional[np.ndarray] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Merge supplied spots closer than ``within_px`` in one frame.

    The spot kept is the one with the highest score; without a score column,
    the highest intensity column; without either, the brightest movie pixel
    under the spot. With ``inside``, a mask of the spots in the region, only
    those spots merge; the rest are kept as given for the region step to drop.
    Returns the kept rows and the record of the merge.
    """
    from .interop import merge_close_spots  # noqa: PLC0415

    intensity = bound["intensity"].to_numpy(dtype=float)
    if score is not None and np.isfinite(score).any():
        rank, kept_by = np.asarray(score, dtype=float), "highest score"
    elif np.isfinite(intensity).any():
        rank, kept_by = intensity, "highest intensity"
    elif frames is not None:
        stack = np.asarray(frames)
        t = bound["frame"].to_numpy(dtype=np.int64)
        iy = np.clip(np.rint(bound["y_px"].to_numpy(dtype=float)).astype(np.int64),
                     0, stack.shape[-2] - 1)
        ix = np.clip(np.rint(bound["x_px"].to_numpy(dtype=float)).astype(np.int64),
                     0, stack.shape[-1] - 1)
        rank, kept_by = stack[t, iy, ix].astype(float), "brightest pixel"
    else:
        rank, kept_by = np.zeros(len(bound)), "earlier row"
    # Only spots inside the region take part: a spot outside it that won a
    # merge would erase the comet inside, and the region step then drops both.
    pool = np.arange(len(bound)) if inside is None else np.flatnonzero(inside)
    keep = np.ones(len(bound), dtype=bool)
    keep[pool] = merge_close_spots(
        bound["frame"].to_numpy(dtype=np.int64)[pool],
        bound["y_px"].to_numpy(dtype=float)[pool],
        bound["x_px"].to_numpy(dtype=float)[pool],
        np.asarray(rank, dtype=float)[pool],
        within_px,
    )
    record = {
        "within_px": within_px,
        "n_supplied": int(len(bound)),
        "n_merged": int((~keep).sum()),
        "n_kept": int(keep.sum()),
        "kept_by": kept_by,
        "caution": f"merging can join two real comets closer than {within_px:g} px",
    }
    if inside is not None:
        record["n_outside_roi_not_merged"] = int(len(bound) - len(pool))
    return bound.loc[keep].reset_index(drop=True), record


def _external_detection_conflicts(
    *,
    method: Any,
    sigma_px: Any,
    threshold_snr: Any,
    min_separation_px: Any,
    edge_margin_px: Any,
    elongation: Any,
    n_orientations: Any,
    auto_params: Any,
    correct_drift: Any,
) -> None:
    """Refuse every argument that only mtrack's own detector would read."""
    if not isinstance(method, _DefaultedMethod):
        raise ValueError(
            f"method={method!r} selects mtrack's own detector, which does not run "
            "when detections= is supplied. Drop method=, or drop detections= to "
            "detect with mtrack."
        )
    passed = [
        name
        for name, value in (
            ("sigma_px", sigma_px),
            ("threshold_snr", threshold_snr),
            ("min_separation_px", min_separation_px),
            ("edge_margin_px", edge_margin_px),
        )
        if value is not None
    ] + [
        name
        for name, value, default in (
            ("elongation", elongation, 3.0),
            ("n_orientations", n_orientations, 12),
            ("auto_params", auto_params, True),
        )
        if value is not default and value != default
    ]
    if passed:
        raise ValueError(
            f"{', '.join(passed)} configure{'s' if len(passed) == 1 else ''} mtrack's "
            "own detector, which does not run when detections= is supplied, so "
            f"{'it' if len(passed) == 1 else 'they'} would be ignored. Drop "
            f"{'it' if len(passed) == 1 else 'them'}; threshold the external "
            "detector itself."
        )
    if correct_drift:
        raise ValueError(
            "correct_drift=True resamples every frame, but supplied detections are "
            "positions on the original frames, so tracks would mix two coordinate "
            "systems. Correct drift before detecting and pass detections from the "
            "corrected movie together with that movie, or leave correct_drift off."
        )


def _source_stride(load: Mapping[str, Any]) -> int:
    """Source frames between consecutive analysed frames (1 without a step)."""
    indices = load.get("source_frame_indices") or []
    return max(1, int(indices[1]) - int(indices[0])) if len(indices) > 1 else 1


def _assay_names() -> tuple[str, ...]:
    """The assay keys QC has a plausible-speed band for, ``unknown`` first."""
    try:
        from .qc import PLAUSIBLE_SPEED_UM_MIN  # noqa: PLC0415
    except ImportError:
        return ("unknown",)
    return ("unknown", *sorted(k for k in PLAUSIBLE_SPEED_UM_MIN if k != "unknown"))




def _net_speed_px_per_frame(points: Any) -> Optional[dict[str, Any]]:
    """Median net track speed in px/frame, for a run without calibration.

    Each analysed track contributes its start-to-end displacement over its
    frame span. It needs no pixel size and no frame interval, so it is the
    rate an uncalibrated movie can give; ``x pixel size x 60 / frame interval``
    turns it into µm/min. It is a net track speed, not the segment growth rate.
    """
    if points is None or len(points) == 0:
        return None
    ordered = points.sort_values(["track_id", "frame"])
    grouped = ordered.groupby("track_id", sort=False)
    first, last = grouped.first(), grouped.last()
    span = (last["frame"] - first["frame"]).to_numpy(dtype=float)
    dist = np.hypot(
        (last["y_px"] - first["y_px"]).to_numpy(dtype=float),
        (last["x_px"] - first["x_px"]).to_numpy(dtype=float),
    )
    keep = span > 0
    if not keep.any():
        return None
    speed = dist[keep] / span[keep]
    q1, q3 = np.percentile(speed, [25, 75])
    return {
        "median": float(np.median(speed)),
        "iqr": [float(q1), float(q3)],
        "n_tracks": int(keep.sum()),
        "basis": "net displacement over each analysed track's frame span",
    }


def _plain_stack_axis(source: Any, args: argparse.Namespace, refusal: ValueError) -> dict[str, Any]:
    """Judge time against depth for a plain 3-D TIFF the reader refused.

    Returns the inference when the planes look like a time lapse, so the run
    can go on as TYX and say so; re-raises the refusal, with what the image
    showed, when they look like a z stack or the image cannot tell.
    """
    # Read a sample of the planes only for a TIFF layout refusal.
    from .io import MovieAnswer, _AmbiguousAxes  # noqa: PLC0415

    if (
        isinstance(refusal, MovieAnswer)
        or args.axes is not None
        or not (
            isinstance(refusal, _AmbiguousAxes)
            or "unknown Q axes are never treated as time" in str(refusal)
            or "contains an ambiguous 'I' axis" in str(refusal)
            or "images are time points or z planes" in str(refusal)
        )
        or not isinstance(source, (str, os.PathLike))
        or Path(source).suffix.lower() not in {".tif", ".tiff"}
    ):
        raise refusal
    from .axis_guess import MAX_PLANES, guess_stack_axis  # noqa: PLC0415
    from .io import _normalise_series, _open_tiff, _tiff_series  # noqa: PLC0415

    with _open_tiff(Path(source)) as handle:
        # The series the load opens, which is not the file's first when that
        # is a thumbnail.
        try:
            chosen = _normalise_series(getattr(args, "series", None))
            series, _record = _tiff_series(handle, Path(source), chosen)
        except ValueError:
            raise refusal from None
        if len(series.shape) != 3:
            raise refusal
        planes = series.asarray(key=range(min(int(series.shape[0]), MAX_PLANES)))
    if planes.ndim != 3:
        raise refusal
    inference = guess_stack_axis(planes)
    if inference["axis"] == "T":
        return {**inference, "applied_axes": "TYX"}
    shown = (
        f"it looks like a z stack: {inference['basis']}. mtrack tracks time series"
        if inference["axis"] == "Z"
        else f"the image cannot tell: {inference['basis']}"
    )
    detail = f"Judged from the data, {shown}."
    if isinstance(refusal, _AmbiguousAxes):
        raise _AmbiguousAxes(f"{refusal}\n{detail}") from refusal
    raise ValueError(f"{refusal} {detail}") from refusal

def _record_marker_guess(params: dict[str, Any], movie: Any) -> None:
    """Judge comets against filaments from the image; stop on filaments.

    Runs only when the command line named no marker. The guess and its two
    statistics go into ``params["marker_inference"]``; a filament-like image
    stops the run with the label question, because comet tracking on a
    lattice gives numbers that mean nothing.
    """
    from .marker_guess import LATTICE_BOUNDS, guess_marker  # noqa: PLC0415

    inference = guess_marker(np.asarray(movie.frames))
    params["marker_inference"] = {**inference, "applied": "comet"}
    if inference["guess"] == "lattice":
        name = getattr(movie.meta, "filename", None) or "this movie"
        raise ValueError(
            f"What is labelled in {name}? It looks like tubulin along filaments, "
            f"not EB comets: bright lines that stay put (persistence "
            f"{inference['persistence']:.2f} over {inference['lag_frames']} frames, "
            f"filament bound {LATTICE_BOUNDS[0]:.2f}). For filaments build a "
            "kymograph (mtrack kymograph); for EB comets pass --marker-mode comet. "
            "Nothing was tracked."
        )


def _marker_assumption_text(inference: Mapping[str, Any]) -> str:
    """The tracking row's first part when the image chose the marker."""
    if inference.get("guess") == "comet":
        return "EB comets (judged from the image: spots move between frames)"
    # No basis: a statistic under the noise floor also fits spots that move
    # farther than their width in 3 frames, which then make long tracks.
    return "EB comets assumed (image inconclusive); confirm with --marker-mode comet"


#: A projection's volume scan time above this fraction of the frame interval
#: makes the time between volumes uncertain enough to state.
Z_SCAN_FRACTION_FLAG = 0.1


def _add_calibration_geometry_flags(result: Any) -> None:
    """Flag what the calibration record says but the two numbers cannot:
    a square-pixel resample, an assumed Y pixel size, a slow volume scan
    under a projection, and a single focal plane of a Z stack."""
    load = result.params.get("load") or {}
    added = False
    resample = load.get("pixel_resample")
    if resample:
        result.add_flag(
            "info", "pixels_resampled",
            "Non-square pixels were resampled to square; pixel coordinates refer "
            f"to the resampled movie. The file declared {resample['from_x_um']:g} µm "
            f"along X and {resample['from_y_um']:g} µm along Y, so {resample['axis']} "
            f"was interpolated linearly by {resample['factor']:.4g}x onto square "
            f"{resample['to_um']:g} µm pixels before detection. Distances are right "
            "in every direction.",
        )
        added = True
    axes = load.get("pixel_size_axes") or {}
    if (
        axes.get("y_source") == "assumed_equal_to_x"
        and result.calib.pixel_size_source == "metadata"
    ):
        result.add_flag(
            "info", "pixel_y_assumed",
            "The file gives no Y pixel size; Y is assumed equal to X. X is "
            f"{axes['x_um']:g} µm per pixel, from the file's metadata.",
        )
        added = True
    scan_s = load.get("volume_scan_s")
    interval_s = float(result.calib.frame_interval_s)
    if (
        scan_s is not None
        and result.calib.frame_interval_source in ("metadata", "user")
        and float(scan_s) > Z_SCAN_FRACTION_FLAG * interval_s
    ):
        result.add_flag(
            "warn", "z_scan_time",
            f"Volumes took {100 * float(scan_s) / interval_s:.0f}% of the interval "
            "to scan; treat step times as that uncertain. The scan took "
            f"{float(scan_s):.3g} s of {interval_s:.3g} s. A projection stamps every "
            "pixel at its volume's first plane, so a comet imaged late in one "
            "volume and early in the next moved in less time than the interval says.",
        )
        added = True
    z_reduction = result.source.z_reduction
    if (
        z_reduction not in ("max", "mean")
        and "Z" in (result.source.effective_axes or result.source.axes_override or "")
    ):
        result.add_flag(
            "warn", "z_plane_2d",
            "One focal plane of a Z stack; read speeds as in-plane, endings as "
            "possible exits. Comets that move through z leave the plane, so a "
            "track can end without a catastrophe and a speed misses the motion "
            "along z.",
        )
        added = True
    if added:
        result.qc["flags"] = [flag.to_dict() for flag in result.flags]
        _refresh_trust(result)


def track(
    path_or_movie: Any,
    channel: int = 0,
    pixel_size_um: Optional[float] = None,
    frame_interval_s: Optional[float] = None,
    frame_range: Optional[Any] = None,
    # preprocessing
    background: str = "gaussian",
    background_radius_px: float = 15.0,
    bleach: str = "none",
    correct_drift: bool = False,
    denoise: str = "none",
    denoise_sigma: float = 1.0,
    # detection
    method: str = _DEFAULT_METHOD_ARG,
    sigma_px: Optional[float] = None,
    threshold_snr: Optional[float] = None,
    min_separation_px: Optional[float] = None,
    edge_margin_px: Optional[float] = None,
    elongation: float = 3.0,
    n_orientations: int = 12,
    auto_params: bool = True,
    # linking
    link_method: str = "lap_motion",
    max_distance_px: Optional[float] = None,
    max_speed_um_min: Optional[float] = None,
    max_gap_frames: int = 2,
    # filtering
    min_track_length_frames: int = 5,
    min_displacement_px: float = 0.0,
    # optional stages
    comet_mode: bool = True,
    coordinate_source: str = "centroid",
    projection: str = "pca",
    orientation_source: Optional[str] = None,
    growth_direction_yx: Optional[tuple[float, float]] = None,
    pause_speed_um_min: float = 0.5,
    n_sigma_pause: float = 2.0,
    min_displacement_um: float = 0.5,
    min_segment_frames: int = 3,
    max_internal_gap_frames: Optional[int] = None,
    penalty_scale: float = 2.0,
    run_dynamics: bool = True,
    run_qc: bool = True,
    assay: str = "unknown",
    keep_movie: bool = False,
    compute_hash: bool = True,
    z: str | int = "max",
    axes: Optional[str] = None,
    series: Optional[int | str] = None,
    # analysis inputs
    detections: Optional[Any] = None,
    detector: Optional[Mapping[str, Any]] = None,
    fiji_results_units: Optional[str] = None,
    merge_spots_px: Optional[float] = None,
    roi: Optional[Any] = None,
    tracks: Optional[Any] = None,
    tracks_format: str = "auto",
    tracker: Optional[Mapping[str, Any]] = None,
    _marker_mode_asserted_by_cli: bool = False,
    _detection_cache: Optional[dict[str, Any]] = None,
    _infer_marker: bool = False,
    _axes_inference: Optional[Mapping[str, Any]] = None,
    _settings_search: bool = True,
    _imagej_rois: Optional[list] = None,
) -> Result:
    """Track a movie end to end and return a complete :class:`Result`.

    Parameters
    ----------
    path_or_movie
        A path to a movie, a numpy ``(T, Y, X)`` array, or an already-loaded
        :class:`~mtrack.types.Movie`.
    pixel_size_um, frame_interval_s
        Calibration overrides. When omitted, values are taken from the file
        metadata; when the file has none either, the result is flagged
        ``no_calibration`` and physical units are placeholders. A supplied value
        is recorded with ``"user"`` provenance on its axis, whether the input is
        a path or an already-loaded :class:`Movie`, so both routes give the same
        result; the axis not overridden keeps its own provenance. On a Movie
        loaded with a frame-range step, ``frame_interval_s`` raises
        ``ValueError`` instead, because it is ambiguous whether the value
        describes the file or the retained frames.
    z, axes
        Stack interpretation passed to :func:`mtrack.io.load_movie` for a path
        or numpy array. ``z`` is ``"max"``, ``"mean"``, ``"middle"``, or a
        nonnegative slice index. ``axes`` is an optional axis string such as
        ``"TZYX"``. An already-loaded :class:`Movie` keeps the interpretation
        recorded in its source metadata.
    method
        Detector: ``"dog"`` (the default, :data:`DEFAULT_METHOD`), ``"log"``
        or ``"steerable"``. The default is the same for comet and labelled-tip
        movies and for the command line. ``"steerable"`` is the choice when the
        plus-end position or comet orientation is the quantity of interest: it
        is the only detector that emits ``tip_y_px``/``tip_x_px``, so it is the
        only one ``coordinate_source="tip"`` accepts, but it detects and links
        less reliably than DoG on every synthetic preset.
    auto_params
        Measure ``sigma_px``, ``threshold_snr``, ``min_separation_px`` and
        ``edge_margin_px`` from the data with
        :func:`mtrack.detect.suggest_params`, for any of them left as ``None``.
        On by default: the alternative is a hard-coded spot size that is wrong
        for every objective but one. Explicitly-passed values always win.
    comet_mode
        Treat the tracked features as **EB comets**, which mark growing plus ends
        only. ``True`` by default, because that is what this package is for and
        because it is the scientifically conservative setting: no ``shrink``
        segment is ever emitted, and the ``segments_from_comets`` note is
        attached to say that shrinkage and rescue frequencies cannot be measured
        from comets alone. Set ``False`` only when tracking something whose
        disappearance genuinely means depolymerisation (a labelled lattice, a
        filament tip in a tubulin channel).
    keep_movie
        Attach the preprocessed :class:`Movie` to ``Result.movie`` for the viewer
        encoder. Off by default because it keeps the whole stack alive in memory.
    run_dynamics, run_qc
        Run the optional segmentation and QC stages when those modules are
        available. Skipping is recorded in ``params["stages_skipped"]``.
    assay
        Which plausible-speed band QC's ``implausible_speed`` check uses: a
        key of :data:`mtrack.qc.PLAUSIBLE_SPEED_UM_MIN`. The default
        ``"unknown"`` is 0.2-40 um/min, wide enough that only a physically
        impossible median fires; ``"in_cell_comet"`` is 8-30 um/min for
        mammalian interphase EB comets. QC records the choice in
        ``qc.assay``, ``qc.assay_label`` and ``qc.plausible_growth_um_min``.
    coordinate_source, projection, orientation_source, growth_direction_yx
        Scientific dynamics conventions passed to
        :func:`mtrack.dynamics.segment_tracks`. ``orientation_source`` accepts
        ``"net_displacement"``, ``"first_phase"``, ``"explicit_vector"`` or
        ``"unresolved"``. Comet mode defaults to ``net_displacement``: an EB
        comet is visible only while growing, so a track's start-to-end
        displacement is its growth direction, and a short mislinked first
        piece cannot reverse it. Persistent labelled-tip mode defaults to ``unresolved`` and
        withholds dynamics unless the caller supplies a biological direction or
        explicitly opts into the first-phase convention.
    detections, detector
        Link detections produced by another tool instead of running mtrack's
        detector. ``detections`` is a :class:`pandas.DataFrame` or a path to a
        ``.csv`` file with columns ``frame`` (0-based source-file frame),
        ``y_px`` and ``x_px`` (0-based pixel centres, row then column), and
        optionally ``det_id`` and any of the detection measurement columns
        (``intensity``, ``snr``, ``sigma_px``, ``angle_rad``, ``elongation``,
        ``tip_y_px``/``tip_x_px`` and the comet profile columns). Every row
        must lie on an analysed frame and inside the image; nothing is
        rescaled, swapped, rounded or dropped for you. ``detector`` names the
        tool: ``{"name": "spotiflow", "version": "0.6.0", "checkpoint":
        "general"}`` plus any other JSON-compatible provenance. Everything after
        detection — linking, filtering, statistics, dynamics, QC — is the
        standard pipeline, and the result records the detections as external
        (``params.detect.source == "external"``, the file's SHA-256 when a path
        was given) and raises ``detection_quality_unassessed``, because
        mtrack's detector checks cannot run on another tool's output. ``method``
        and the detector-only arguments (``sigma_px``, ``threshold_snr``,
        ``min_separation_px``, ``edge_margin_px``, ``elongation``,
        ``n_orientations``, ``auto_params``) and ``correct_drift=True`` are
        refused alongside ``detections``.
    merge_spots_px
        With ``detections``: merge spots closer than this many pixels in one
        frame, keeping the one with the highest ``score`` column (the highest
        ``intensity`` without one, else the brightest pixel). For a detector
        that marks one comet two or three times along its tail. Merging can
        join two real comets closer than that. Off by default;
        ``params.detect.merge_spots`` records how many it merged.
    roi
        Restrict the analysis to a region of interest: a rectangle
        ``(y0, x0, y1, x1)``, a polygon ``[(y, x), (y, x), (y, x), ...]``, or a
        list of rectangles and polygons (their union; they must not overlap),
        in source pixels. Detections outside it are dropped before linking,
        for mtrack's detector and supplied detections alike. The result records
        the geometry in ``params.roi`` and its area in
        ``summary.analysis_region``, raises ``roi_restricted``, and treats a
        comet track that ends at the region boundary as having left the region
        (censored), not as a catastrophe. ``correct_drift=True`` is refused
        alongside ``roi``, because drift correction moves detections off their
        source-pixel positions. See :class:`~mtrack.types.AnalysisRegion`.
    _settings_search
        Private. On by default: the call settles its own linking distance and
        measures the growth rate's sensitivity in the same call
        (:func:`mtrack.check.settle_track`). Off for the runs that search
        makes, and for any call given ``_detection_cache``.
    tracks, tracks_format, tracker
        Analyse tracks another tool made (TrackMate, Trackastra, btrack,
        ultrack, laptrack) instead of detecting and linking: a path to a
        TrackMate XML file, a GEFF folder or a CSV with ``track_id``, ``frame``,
        ``y_px``, ``x_px`` (see :func:`mtrack.interop.read_tracks`).
        ``tracks_format`` is ``"auto"``, ``"csv"``, ``"trackmate-xml"`` or
        ``"geff"``; ``tracker`` names the tool as ``detector`` does. The points
        are checked as supplied detections are, splits and merges are cut into
        separate tracks, gap-filled rows are dropped, and filtering, rates, QC
        and trust run unchanged. The result raises ``linking_external`` and
        ``detection_quality_unassessed``.
    _detection_cache
        Private, for :func:`mtrack.check.gate_sweep`. An empty dict is filled
        with the loaded movie, the preprocessed frames and the detections; a
        filled one is used instead of loading, preprocessing and detecting
        again. Pass it only to calls that differ in their linking arguments,
        so each call returns what a fresh call with those arguments returns.

    Returns
    -------
    Result
        With ``detections``, ``points``, ``track_stats``, ``summary``, ``qc`` and
        ``params`` populated, plus ``segments`` when dynamics ran.

    Examples
    --------
    >>> import mtrack
    >>> res = mtrack.track("eb3_tirf.tif", pixel_size_um=0.107, frame_interval_s=2.0)
    >>> mtrack.write_result(res, "eb3_tirf.result.json")
    """
    if (
        _settings_search and _detection_cache is None and run_qc and run_dynamics
        and tracks is None
    ):
        # One call reaches its own verdict: the linking search and the
        # sensitivity re-runs share this call's detections. Supplied tracks
        # were linked by another tool, so there is no linking to search.
        arguments = {
            name: value
            for name, value in locals().items()
            if name not in ("_settings_search", "_detection_cache")
        }
        from .check import settle_track  # noqa: PLC0415

        return settle_track(**arguments)
    if coordinate_source not in {"centroid", "tip", "auto"}:
        raise ValueError(
            "coordinate_source must be 'centroid', 'tip' or 'auto'; got "
            f"{coordinate_source!r}"
        )
    known_assays = _assay_names()
    if assay not in known_assays:
        raise ValueError(
            f"assay must be one of {', '.join(known_assays)}; got {assay!r}"
        )
    # ---- analysis inputs: validated before anything is loaded ------------
    external = detections is not None
    external_table: Optional[pd.DataFrame] = None
    detections_file: Optional[dict[str, Any]] = None
    detector_record: Optional[dict[str, Any]] = None
    if fiji_results_units is not None and (not external or fiji_results_units not in ("px", "um")):
        raise ValueError("fiji_results_units must be 'px' or 'um' and requires a detections CSV")
    if detector is not None and not external:
        raise ValueError(
            "detector= describes supplied detections; pass detections= as well, "
            "or drop detector= to detect with mtrack"
        )
    # ---- supplied tracks (another tool detected and linked) --------------
    supplied_tracks = tracks is not None
    tracker_record: Optional[dict[str, Any]] = None
    supplied_track_ids: Optional[np.ndarray] = None
    tracks_record: dict[str, Any] = {}
    if supplied_tracks:
        if external or detector is not None:
            raise ValueError(
                "tracks= already holds the positions; drop detections= and detector=."
            )
        if _detection_cache is not None:
            raise ValueError("tracks= cannot be swept by mtrack check; nothing was linked.")
        tracker_record = _detector_record(
            tracker if tracker is not None else {"name": None}
        )
        _external_detection_conflicts(
            method=method,
            sigma_px=sigma_px,
            threshold_snr=threshold_snr,
            min_separation_px=min_separation_px,
            edge_margin_px=edge_margin_px,
            elongation=elongation,
            n_orientations=n_orientations,
            auto_params=auto_params,
            correct_drift=correct_drift,
        )
    elif tracker is not None:
        raise ValueError("tracker= describes supplied tracks; pass tracks= as well.")
    if merge_spots_px is not None:
        if not external or supplied_tracks:
            raise ValueError(
                "merge_spots_px= merges supplied spots; pass detections= as well, "
                "or drop merge_spots_px="
            )
        if isinstance(merge_spots_px, bool) or not (
            isinstance(merge_spots_px, (int, float))
            and np.isfinite(float(merge_spots_px))
            and 0.0 < float(merge_spots_px) <= 20.0
        ):
            raise ValueError(
                "merge_spots_px must be a number of pixels above 0 and at most 20; "
                f"got {merge_spots_px!r}"
            )
    if external:
        _external_detection_conflicts(
            method=method,
            sigma_px=sigma_px,
            threshold_snr=threshold_snr,
            min_separation_px=min_separation_px,
            edge_margin_px=edge_margin_px,
            elongation=elongation,
            n_orientations=n_orientations,
            auto_params=auto_params,
            correct_drift=correct_drift,
        )
        detector_record = _detector_record(detector)
        if not _detection_cache:
            external_table, detections_file = _read_external_detections(detections)
            from .interop import refuse_track_table_as_detections  # noqa: PLC0415

            refuse_track_table_as_detections(list(external_table.columns))
    method = str(method)
    region = None if roi is None else AnalysisRegion.from_spec(roi)
    if region is not None and correct_drift:
        raise ValueError(
            "roi= is in source pixels, but correct_drift=True shifts every frame "
            "onto the first analysed frame, so the region would select detections "
            "by their shifted positions and keep points that lie outside it on "
            "the source frames. Drop roi=, or leave correct_drift off."
        )

    reuse = _detection_cache if _detection_cache else None
    if external and coordinate_source == "tip":
        columns = (
            reuse["detections"].columns if reuse is not None else external_table.columns
        )
        if not {"tip_y_px", "tip_x_px"} <= set(map(str, columns)):
            raise ValueError(
                "coordinate_source='tip' needs a plus-end estimate, and the supplied "
                "detections have no tip_y_px/tip_x_px columns. Supply them, or use "
                "coordinate_source='centroid' or 'auto'."
            )
    elif coordinate_source == "tip" and method != "steerable":
        # Checked here rather than left to dynamics, which would refuse the
        # same request only after detection and linking had run, and inside
        # the optional-stage guard that turns the refusal into a warning.
        raise ValueError(
            f"coordinate_source='tip' needs a plus-end estimate, which only "
            f"method='steerable' produces; method={method!r} reports centroids. "
            "Pass method='steerable' (--method steerable) to fit the plus end, "
            "or use coordinate_source='centroid' or 'auto'."
        )
    if projection not in {"pca", "net"}:
        raise ValueError(f"projection must be 'pca' or 'net'; got {projection!r}")
    if orientation_source is None:
        orientation_source = (
            "explicit_vector"
            if growth_direction_yx is not None
            else "net_displacement" if comet_mode else "unresolved"
        )
    if orientation_source not in {
        "net_displacement", "first_phase", "explicit_vector", "unresolved"
    }:
        raise ValueError(
            "orientation_source must be 'net_displacement', 'first_phase', "
            f"'explicit_vector' or 'unresolved'; got {orientation_source!r}"
        )
    if orientation_source == "explicit_vector" and growth_direction_yx is None:
        raise ValueError(
            "orientation_source='explicit_vector' requires growth_direction_yx=(dy, dx)"
        )
    if orientation_source == "net_displacement" and growth_direction_yx is not None:
        raise ValueError(
            "orientation_source='net_displacement' conflicts with growth_direction_yx; "
            "use orientation_source='explicit_vector'"
        )
    if orientation_source == "unresolved" and growth_direction_yx is not None:
        raise ValueError(
            "orientation_source='unresolved' conflicts with growth_direction_yx; "
            "use orientation_source='explicit_vector'"
        )
    if max_internal_gap_frames is None:
        max_internal_gap_frames = max_gap_frames

    params: dict[str, Any] = {
        "measurement_contract": {
            "marker_mode": "comet" if comet_mode else "labelled_tip",
            "detector_method": (
                detector_record["name"] if detector_record is not None
                else tracker_record["name"] if tracker_record is not None
                else method
            ),
            "coordinate_source": coordinate_source,
            "coordinate_source_used": None,
            "projection": projection,
            "orientation_source": orientation_source,
            "growth_direction_yx": (
                None if growth_direction_yx is None else list(growth_direction_yx)
            ),
            "dynamics_status": "pending" if run_dynamics else "disabled",
        }
    }
    skipped: list[str] = []
    skipped_details: list[dict[str, Any]] = []

    # ---- load -----------------------------------------------------------
    if reuse is not None:
        # The frames are shared; the calibration and metadata are copied, so
        # no run can change what the next one reads.
        movie = copy.copy(reuse["movie"])
        movie.calib = copy.deepcopy(movie.calib)
        movie.meta = copy.deepcopy(movie.meta)
        params["load"] = copy.deepcopy(reuse["load"])
    elif isinstance(path_or_movie, Movie):
        movie = _movie_with_calibration_override(
            path_or_movie, pixel_size_um, frame_interval_s
        )
        source_n_frames = int(
            getattr(movie.meta, "_source_n_frames", movie.n_frames)
        )
        source_frame_indices = list(
            getattr(
                movie.meta,
                "_source_frame_indices",
                range(movie.n_frames),
            )
        )
        frame_range_used = copy.deepcopy(getattr(movie.meta, "_frame_range", None))
        if frame_range is not None:
            frames, local_range = _apply_frame_range(movie.frames, frame_range)
            selected_source_frames, _ = _apply_frame_range(
                np.asarray(source_frame_indices, dtype=np.int64),
                frame_range,
            )
            calib_copy = copy.copy(movie.calib)
            if local_range[2] is not None:
                calib_copy.frame_interval_s *= int(local_range[2])
            if frame_range_used is not None:
                # Compose a new local slice with the Movie's existing window;
                # the saved receipt must still address the original source.
                source_step = (
                    int(source_frame_indices[1] - source_frame_indices[0])
                    if len(source_frame_indices) > 1 else 1
                ) * int(local_range[2] or 1)
                frame_range_used = [
                    int(selected_source_frames[0]),
                    int(selected_source_frames[-1]) + 1,
                    source_step,
                ]
            else:
                frame_range_used = local_range
            meta_copy = copy.copy(movie.meta)
            meta_copy.__dict__["_frame_range"] = frame_range_used
            meta_copy.__dict__["_source_n_frames"] = source_n_frames
            meta_copy.__dict__["_source_frame_indices"] = [
                int(value) for value in selected_source_frames
            ]
            movie = Movie(frames=frames, calib=calib_copy, meta=meta_copy)
            source_frame_indices = [
                int(value) for value in selected_source_frames
            ]
        params["load"] = {
            "source": "in-memory Movie",
            "channel": int(movie.meta.channel),
            "frame_range": frame_range_used,
            "source_n_frames": source_n_frames,
            "source_frame_indices": [
                int(value) for value in source_frame_indices
            ],
            "z_reduction": movie.meta.z_reduction,
            "axes_override": movie.meta.axes_override,
            "pixel_size_um": movie.calib.pixel_size_um,
            "frame_interval_s": movie.calib.frame_interval_s,
            "calibration_source": movie.calib.source,
            "frame_interval_verification": copy.deepcopy(
                getattr(movie.meta, "_frame_interval_verification", None)
            ),
        }
    else:
        movie = _load_movie(
            path_or_movie,
            channel=channel,
            pixel_size_um=pixel_size_um,
            frame_interval_s=frame_interval_s,
            frame_range=frame_range,
            z=z,
            axes=axes,
            compute_hash=compute_hash,
            series=series,
        )
        params["load"] = {
            "channel": int(channel),
            "frame_range": _frame_range_record(frame_range),
            "source_n_frames": int(
                getattr(movie.meta, "_source_n_frames", movie.n_frames)
            ),
            "source_frame_indices": [
                int(value)
                for value in getattr(
                    movie.meta,
                    "_source_frame_indices",
                    range(movie.n_frames),
                )
            ],
            "z_reduction": movie.meta.z_reduction,
            "axes_override": movie.meta.axes_override,
            "pixel_size_um": movie.calib.pixel_size_um,
            "frame_interval_s": movie.calib.frame_interval_s,
            "calibration_source": movie.calib.source,
            "frame_interval_verification": copy.deepcopy(
                getattr(movie.meta, "_frame_interval_verification", None)
            ),
        }
    if getattr(movie.meta, "_source_z_index", None) is not None:
        params["load"]["source_z_index"] = int(movie.meta._source_z_index)
    for key in ("source_n_z_planes", "source_n_channels"):
        # The file's plane and channel counts, for the reply's Z line and the viewer.
        if getattr(movie.meta, "_" + key, None) is not None:
            params["load"][key] = int(getattr(movie.meta, "_" + key))
    for key in ("pixel_size_axes", "pixel_resample", "volume_scan_s"):
        # Per-axis X/Y provenance, a square-pixel resample, and a projection's
        # volume scan time: the calibration record beyond its two numbers.
        if getattr(movie.meta, "_" + key, None) is not None:
            params["load"][key] = copy.deepcopy(getattr(movie.meta, "_" + key))
    for key in ("series", "reader", "metadata_fields", "source_files"):
        # A microscope file's chosen image, the package that read it, the
        # file fields its calibration came from, and the files an .oif's
        # source digest covers.
        if getattr(movie.meta, "_" + key, None) is not None:
            params["load"][key] = copy.deepcopy(getattr(movie.meta, "_" + key))
    if movie.n_frames < 2:
        # Linking joins detections across frames, so one frame cannot give a
        # track, and a run would print counts and advice about an empty set.
        name = getattr(movie.meta, "filename", None) or "the movie"
        selected = (
            " in the selected frame range (--frames, --max-frames)"
            if frame_range is not None
            else ""
        )
        raise ValueError(
            f"tracking needs a time series, and {name} has {movie.n_frames} "
            f"frame{'' if movie.n_frames == 1 else 's'}{selected}. If the file is "
            "a time series stored under another axis, give its axes, for example TYX. "
            "Nothing was tracked."
        )
    if _axes_inference is not None:
        params["axes_inference"] = dict(_axes_inference)
    if _infer_marker and comet_mode:
        _record_marker_guess(params, movie)
    raw_meta = movie.meta
    if _imagej_rois is not None:
        from .imagej import tracking_region

        if getattr(raw_meta, "_pixel_resample", None):
            raise ValueError("--roi-file uses the original pixel grid. "
                             "Export a square-pixel movie before drawing areas.")
        region = tracking_region(_imagej_rois, movie.shape_yx, raw_meta.channel)
    calib = movie.calib
    px_calibration, dt_calibration = _calibration_axis_status(calib)
    calibration_complete = (
        px_calibration not in {"assumed", "unknown"}
        and dt_calibration not in {"assumed", "unknown"}
    )
    if max_speed_um_min is not None and not calibration_complete:
        missing = []
        if px_calibration in {"assumed", "unknown"}:
            missing.append("pixel size")
        if dt_calibration in {"assumed", "unknown"}:
            missing.append("frame interval")
        raise ValueError(
            "max_speed_um_min requires calibrated pixel size and frame interval; "
            f"missing or untrusted: {' and '.join(missing)}. Pass pixel_size_um "
            "and frame_interval_s (--pixel-size-um and --frame-interval-s on the "
            "command line), or use max_distance_px (--max-distance-px) for a "
            "pixel-unit gate."
        )

    resample = params["load"].get("pixel_resample")
    if resample and ((external and reuse is None) or region is not None):
        # A detection table or region is in the file's pixels; the movie's
        # pixels are now square, so their coordinates no longer match.
        given = "detections table" if external and reuse is None else "roi"
        raise ValueError(
            f"This file's pixels are non-square, so mtrack resampled "
            f"{resample['axis']} by {resample['factor']:.4g}x to square "
            f"{resample['to_um']:g} µm pixels; a {given} in the file's pixels "
            f"would land in the wrong place. Multiply its {resample['axis'].lower()} "
            f"coordinates by {resample['factor']:.4g}, or resample the movie to "
            "square pixels before making it."
        )

    # Both supplied inputs are checked against the movie before any analysis
    # runs, so a table or region for a different movie fails fast.
    external_record: dict[str, Any] = {}
    if supplied_tracks:
        from .interop import read_tracks  # noqa: PLC0415

        track_table, tracks_record = read_tracks(
            tracks,
            tracks_format,
            shape_tyx=(int(params["load"]["source_n_frames"]), *movie.shape_yx),
            pixel_size_um=(
                float(calib.pixel_size_um)
                if px_calibration not in {"assumed", "unknown"} else None
            ),
            # Time stamps in the file count source frames, so they are
            # converted with the source interval, not the interval between
            # the frames a strided window keeps.
            frame_interval_s=(
                float(calib.frame_interval_s) / _source_stride(params["load"])
                if dt_calibration not in {"assumed", "unknown"} else None
            ),
            # A file with non-square pixels was resampled; the tracks are in
            # the file's pixels and are mapped onto the square ones.
            pixel_resample=params["load"].get("pixel_resample"),
        )
        supplied_track_ids = track_table["track_id"].to_numpy(dtype=np.int64)
        external_table = track_table.drop(columns=["track_id"])
        detections_file = tracks_record.get("file")
        detector_record = tracker_record
        external = True
    if external and reuse is None:
        external_table, external_record = _bind_external_detections(
            external_table,
            shape_yx=movie.shape_yx,
            source_n_frames=int(params["load"]["source_n_frames"]),
            analysed_source_frames=[
                int(value) for value in params["load"]["source_frame_indices"]
            ],
            merge_spots_px=merge_spots_px,
            frames=movie.frames,
            region=region,
            fiji_results_units=fiji_results_units,
            channel=raw_meta.channel,
            imagej_origin_xy=getattr(raw_meta, "_imagej_origin_xy", None),
            pixel_size_um=(
                float(calib.pixel_size_um)
                if px_calibration not in {"assumed", "unknown"} else None
            ),
        )
    if region is not None:
        if region.area_px2(movie.shape_yx) <= 0.0:
            height, width = movie.shape_yx
            raise ValueError(
                f"roi lies entirely outside this {height} x {width} px movie "
                f"(y -0.5 to {height - 0.5:g}, x -0.5 to {width - 0.5:g}); "
                "coordinates are (y, x) source pixels"
            )

    # ---- preprocess -----------------------------------------------------
    if reuse is not None:
        processed = reuse["processed"]
        params["preprocess"] = copy.deepcopy(reuse["preprocess"])
    else:
        processed, pre_record = _preprocess_movie(
            movie,
            background=background,
            background_radius_px=background_radius_px,
            bleach=bleach,
            correct_drift=correct_drift,
            denoise_method=denoise,
            denoise_sigma=denoise_sigma,
        )
        params["preprocess"] = pre_record

    position_check: Optional[dict[str, Any]] = None
    if external and reuse is None and external_table is not None:
        # Supplied positions must sit on the comets of this movie: an x/y swap
        # or a 1-based frame column passes every bounds check on a square
        # movie and moves no speed, so only the image can catch it.
        from .interop import check_positions_on_image  # noqa: PLC0415

        position_check = check_positions_on_image(
            processed.frames,
            external_table["frame"].to_numpy(dtype=np.int64),
            external_table["y_px"].to_numpy(dtype=float),
            external_table["x_px"].to_numpy(dtype=float),
            what="tracks" if supplied_tracks else "detections",
        )

    # ---- detect ---------------------------------------------------------
    if reuse is not None:
        detections = reuse["detections"].copy(deep=True)
        detections.attrs = copy.deepcopy(reuse["detections"].attrs)
        if reuse.get("detect_suggestion") is not None:
            params["detect_suggestion"] = copy.deepcopy(reuse["detect_suggestion"])
        params["detect"] = copy.deepcopy(reuse["detect"])
    elif external:
        # Another tool detected; mtrack only links. Preprocessing above still
        # ran, for the drift QC and the viewer frames, but these positions were
        # not measured on its output.
        detections = external_table
        params["detect"] = {
            "method": detector_record["name"],
            "source": "external",
            "detector": detector_record,
            "detections_file": detections_file,
            **external_record,
            "preprocessing_applies_to": "drift_qc_and_display_only",
            "n_detections": int(len(detections)),
        }
        if position_check is not None:
            params["detect"]["position_check"] = position_check
        if supplied_tracks:
            params["detect"]["supplied_as"] = "tracks"
    else:
        detect_kwargs: dict[str, Any] = {
            "method": method,
            "elongation": elongation,
            "n_orientations": n_orientations,
        }
        # Who set the threshold, recorded before the suggestion fills it in:
        # after this block a user-set value and a suggested value look alike,
        # and the connector's "selected threshold" caveat applies only to the
        # suggested one.
        threshold_snr_source = "user" if threshold_snr is not None else (
            "suggested" if auto_params else "detector_default"
        )
        if auto_params and any(
            v is None
            for v in (sigma_px, threshold_snr, min_separation_px, edge_margin_px)
        ):
            suggestion = _suggest_params(processed, method=method)
            params["detect_suggestion"] = suggestion
            sigma_px = suggestion["sigma_px"] if sigma_px is None else sigma_px
            threshold_snr = (
                suggestion["threshold_snr"] if threshold_snr is None else threshold_snr
            )
            min_separation_px = (
                suggestion["min_separation_px"]
                if min_separation_px is None
                else min_separation_px
            )
            edge_margin_px = (
                suggestion["edge_margin_px"] if edge_margin_px is None else edge_margin_px
            )
        detect_kwargs.update(
            {
                "sigma_px": 1.5 if sigma_px is None else float(sigma_px),
                "threshold_snr": threshold_snr,
                "min_separation_px": (
                    3.0 if min_separation_px is None else float(min_separation_px)
                ),
                "edge_margin_px": 3.0 if edge_margin_px is None else float(edge_margin_px),
            }
        )
        detections = _detect_spots(processed, **detect_kwargs)
        params["detect"] = dict(detect_kwargs)
        params["detect"]["threshold_snr_source"] = threshold_snr_source
        params["detect"]["n_detections"] = int(len(detections))
        # The detector records how it actually thresholded — including whether
        # the requested SNR could be applied at all — in `detections.attrs`,
        # mirroring what dynamics does below. `attrs` does not survive
        # write_result/read_result, so a saved result would otherwise lose the
        # one field that says the criterion was abandoned. A threshold that
        # silently became something else is exactly the provenance a reader
        # needs and cannot reconstruct.
        recorded_detect = detections.attrs.get("mtrack_detect")
        if recorded_detect:
            params["detect"]["threshold_provenance"] = dict(recorded_detect)
    if _detection_cache is not None and reuse is None:
        # Copies, taken before anything downstream can touch them.
        cached_movie = copy.copy(movie)
        cached_movie.calib = copy.deepcopy(movie.calib)
        cached_movie.meta = copy.deepcopy(movie.meta)
        cached_detections = detections.copy(deep=True)
        cached_detections.attrs = copy.deepcopy(detections.attrs)
        _detection_cache.update(
            {
                "movie": cached_movie,
                "load": copy.deepcopy(params["load"]),
                "processed": processed,
                "preprocess": copy.deepcopy(params["preprocess"]),
                "detections": cached_detections,
                "detect": copy.deepcopy(params["detect"]),
                "detect_suggestion": copy.deepcopy(params.get("detect_suggestion")),
            }
        )

    # ---- region of interest ---------------------------------------------
    if region is not None:
        n_before_roi = int(len(detections))
        if n_before_roi:
            inside = region.contains(
                detections["y_px"].to_numpy(dtype=float),
                detections["x_px"].to_numpy(dtype=float),
            )
            kept = detections.loc[inside].reset_index(drop=True)
            kept.attrs = dict(detections.attrs)
            detections = kept
            if supplied_track_ids is not None:
                supplied_track_ids = supplied_track_ids[np.asarray(inside, dtype=bool)]
        params["roi"] = {
            **region.to_record(),
            "n_detections_before_roi": n_before_roi,
            "n_detections_outside_roi": n_before_roi - int(len(detections)),
        }

    # ---- link -----------------------------------------------------------
    carried_measurements = [
        column
        for column in COMET_MEASUREMENT_COLUMNS
        if column in detections.columns
    ]
    if supplied_tracks:
        # Another tool linked: its links are kept as given, gaps are filled
        # and marked as mtrack's own linker marks them, and nothing is relinked.
        from .interop import points_from_tracks  # noqa: PLC0415

        points, link_params = points_from_tracks(
            detections, supplied_track_ids, carry=carried_measurements
        )
        link_params["tracker"] = tracker_record
        # A track last seen within the gap window of the movie's end may have
        # continued after it, so that window censors endings. The other
        # tool's gap setting is unknown: the largest gap in its file is only a
        # lower bound, so the window is the larger of that and max_gap_frames,
        # and the same tracks give the same ending count as mtrack's own run.
        link_params["max_gap_frames_in_file"] = int(link_params.get("max_gap_frames", 0))
        link_params["max_gap_frames"] = max(
            int(link_params["max_gap_frames_in_file"]), int(max_gap_frames)
        )
        link_params["tracks_file"] = tracks_record.get("file")
        link_params["tracks_read"] = {
            key: value for key, value in tracks_record.items() if key != "file"
        }
    else:
        points, link_params = _link_detections(
            detections,
            # An aggregate/partial fallback must not leak into the linker's
            # physical auto-clamp or gap-speed gate. Pixel-space auto selection is
            # still available with calib=None; explicit physical max_speed was
            # rejected above with the missing axis named.
            calib=calib if calibration_complete else None,
            max_distance_px=max_distance_px,
            max_speed_um_min=max_speed_um_min,
            max_gap_frames=max_gap_frames,
            method=link_method,
            carry_columns=carried_measurements or None,
            return_params=True,
        )
    n_tracks_all = int(points["track_id"].nunique()) if not points.empty else 0

    filtered = _filter_tracks(
        points,
        min_length_frames=min_track_length_frames,
        min_displacement_px=min_displacement_px,
    )
    link_params["min_track_length_frames"] = int(min_track_length_frames)
    link_params["min_displacement_px"] = float(min_displacement_px)
    link_params["n_tracks_before_filter"] = n_tracks_all
    params["link"] = link_params

    # ---- noise share of the marks by brightness ------------------------
    # One noise floor serves the whole frame, so bright cytoplasm holds more
    # noise-only marks than the background (docs/SCIENCE.md §5.5). Measured on
    # the loaded movie, whose brightness the camera noise follows, at the
    # linking distance the tracks were made with. mtrack's own detector only.
    if isinstance(params.get("detect"), dict) and params["detect"].get("source") != "external":
        from .detect import mark_noise_by_brightness  # noqa: PLC0415

        try:
            # Drift correction moves the marks off the loaded movie's pixels,
            # so its brightness map no longer says where they are.
            params["detect"]["noise_by_brightness"] = mark_noise_by_brightness(
                movie, detections,
                None if correct_drift else link_params.get("max_distance_px"),
            )
        except (ValueError, TypeError, MemoryError) as exc:
            params["detect"]["noise_by_brightness"] = {
                "method": "persistence_against_time_shuffled_pairs",
                "error": f"{type(exc).__name__}: {exc}"[:200],
            }

    stats = _track_statistics(filtered, calib)

    result = Result(
        source=raw_meta,
        calib=calib,
        params=params,
        detections=detections,
        points=filtered,
        track_stats=stats,
        movie=processed if keep_movie else None,
    )

    # ---- summary --------------------------------------------------------
    speeds = stats["mean_speed_um_min"].to_numpy(dtype=float) if not stats.empty else np.array([])
    durations = stats["duration_s"].to_numpy(dtype=float) if not stats.empty else np.array([])
    # Counts this module knows exactly. Re-asserted after the dynamics merge
    # below, because compute_summary() reports its own view of these and returns
    # None for the ones it cannot see (it is handed the filtered table and so
    # cannot know the pre-filter track count or the filter that produced it).
    own_summary = {
        "n_detections": int(len(detections)),
        "n_tracks": n_tracks_all,
        "n_tracks_analysed": int(result.n_tracks),
        "min_track_length_frames": int(min_track_length_frames),
    }
    result.summary = dict(own_summary)
    result.summary.update(
        {
            # Per-track physical cells are already NaN when a required axis is
            # unavailable. Keep the aggregate equally explicit.
            "median_path_speed_um_min": (
                float(np.nanmedian(speeds))
                if calibration_complete and speeds.size
                else None
            ),
            # Compatibility alias for path length divided by elapsed time. Localization
            # noise increases path length.
            "median_speed_um_min": (
                float(np.nanmedian(speeds))
                if calibration_complete and speeds.size
                else None
            ),
            "mean_track_duration_s": (
                float(np.nanmean(durations))
                if dt_calibration not in {"assumed", "unknown"} and durations.size
                else None
            ),
        }
    )

    # ---- optional stages ------------------------------------------------
    # These live in sibling modules owned elsewhere in the project. Each is
    # looked up by name and skipped if absent, so this pipeline keeps working
    # when they are missing or mid-edit.
    dynamics_skip_reason: Optional[str] = None
    dynamics_skip_flag_code: Optional[str] = None
    # The flag opens with one plain sentence (see `qc._lead`); the recorded
    # reason in params.dynamics and qc.dynamics_skipped_reason stays as is.
    dynamics_skip_opening: Optional[str] = None
    if run_dynamics and not calibration_complete:
        missing = []
        if px_calibration in {"assumed", "unknown"}:
            missing.append("pixel size")
        if dt_calibration in {"assumed", "unknown"}:
            missing.append("frame interval")
        dynamics_skip_reason = (
            "Dynamic-instability segmentation was not run because "
            f"calibration is unknown for {' and '.join(missing)}. Segment rates and "
            "state transitions require both spatial and temporal calibration."
        )
        dynamics_skip_flag_code = "dynamics_skipped_no_calibration"
        # The command-line flags are named by the printed "next:" line, not
        # here: the writer withholds an opening that reads as a unit, and
        # "--pixel-size-um" reads as one ("um").
        dynamics_skip_opening = (
            "Calibration is incomplete, so no dynamics were measured; supply the "
            "missing value and re-run."
        )
        params["dynamics"] = {
            "status": "skipped",
            "reason": dynamics_skip_reason,
            "pixel_size_calibration": px_calibration,
            "frame_interval_calibration": dt_calibration,
        }
        skipped.append(
            "dynamics (calibration incomplete: "
            + " and ".join(missing)
            + " unknown)"
        )
        _record_stage_skip(
            skipped_details,
            "dynamics",
            "calibration_incomplete",
        )
    elif run_dynamics and orientation_source == "unresolved":
        dynamics_skip_reason = (
            "Dynamic-instability segmentation was not run because labelled-tip "
            "polarity is unresolved. Supply growth_direction_yx=(dy, dx) from a "
            "reviewed seed/minus-end direction, or explicitly choose the "
            "first_phase convention; otherwise growth and shrink labels can invert."
        )
        dynamics_skip_flag_code = "orientation_unresolved"
        dynamics_skip_opening = (
            "Growth direction is unknown, so no rates were measured; supply it and "
            "re-run."
        )
        params["dynamics"] = {
            "status": "skipped",
            "reason": dynamics_skip_reason,
            "comet_mode": bool(comet_mode),
            "marker_mode_source": (
                "cli_argument" if _marker_mode_asserted_by_cli else "library_argument"
            ),
            "coordinate_source": coordinate_source,
            "projection": projection,
            "orientation_source": orientation_source,
            "growth_direction_yx": None,
        }
        skipped.append("dynamics (labelled-tip polarity unresolved)")
        _record_stage_skip(skipped_details, "dynamics", "orientation_unresolved")
    elif run_dynamics:
        segment_tracks = _optional(
            "dynamics",
            "segment_tracks",
            skipped,
            skipped_details,
        )
        compute_summary = _optional("dynamics", "compute_summary")
        dynamics_flags = _optional("dynamics", "dynamics_flags")
        if segment_tracks is not None:
            def _run_dynamics() -> None:
                result.segments = segment_tracks(
                    filtered,
                    calib,
                    comet_mode=comet_mode,
                    coordinate_source=coordinate_source,
                    projection=projection,
                    # net_displacement: the sign of the whole track's
                    # start-to-end displacement along its axis.
                    orient=(
                        "net"
                        if orientation_source == "net_displacement"
                        else "first_phase"
                    ),
                    growth_direction_yx=growth_direction_yx,
                    pause_speed_um_min=pause_speed_um_min,
                    n_sigma_pause=n_sigma_pause,
                    min_displacement_um=min_displacement_um,
                    min_segment_frames=min_segment_frames,
                    # Do not let dynamics fit across a temporal hole the linker
                    # itself was not authorised to bridge. This also records the
                    # realised criterion in params.dynamics for exact replay.
                    max_internal_gap_frames=max_internal_gap_frames,
                    penalty_scale=penalty_scale,
                )
                # segment_tracks records every setting it actually used in the
                # frame's attrs. Copying that wholesale is what makes
                # params["dynamics"] sufficient to re-run, as the contract
                # requires — a hand-written {method, comet_mode} omits the pause
                # threshold, minimum segment length, penalty scale, orientation
                # policy and noise estimate, all of which change the numbers.
                recorded = dict(result.segments.attrs.get("mtrack_dynamics", {}))
                params["dynamics"] = recorded or {
                    "method": "changepoint", "comet_mode": bool(comet_mode)
                }
                if _marker_mode_asserted_by_cli and not comet_mode:
                    params["dynamics"]["marker_mode_source"] = "cli_argument"
                params["dynamics"]["orientation_source"] = orientation_source
                if compute_summary is not None:
                    result.summary.update(
                        compute_summary(
                            filtered, stats, result.segments, calib,
                            comet_mode=comet_mode, n_frames=movie.n_frames,
                            # Without shape_yx, `_at_border` returns False for
                            # every track, so the termination breakdown reports
                            # "border": 0 whether or not any comet left through
                            # the field edge, and each of those exits is counted
                            # as a catastrophe instead. The cortex promotes
                            # catastrophe, so that censoring is informative and
                            # `freq_per_min` and `freq_per_min_incl_border` were
                            # identical on every run this package has ever done.
                            shape_yx=movie.shape_yx,
                            # The same reasoning at the region boundary: a comet
                            # leaving the analysed region is not a comet ending.
                            analysis_region=region,
                            # A comet ending is counted only once its track
                            # passed the linker's minimum, so that minimum sets
                            # the comet-mode ceiling on the ending rate.
                            min_track_length_frames=min_track_length_frames,
                            # A track last seen within the linker's gap window
                            # of the last frame could have reappeared after it
                            # and still been linked. That window is the
                            # linker's, not the segmentation's internal-gap
                            # bound, which --max-internal-gap-frames can set to
                            # a different value.
                            max_gap_frames=int(
                                link_params.get("max_gap_frames", max_gap_frames)
                            ),
                        )
                    )
                    result.summary.update(own_summary)
                if dynamics_flags is not None:
                    result.flags.extend(dynamics_flags(result.segments, result.summary))

            _guarded("dynamics", _run_dynamics, skipped, skipped_details)
    else:
        skipped.append("dynamics (disabled)")
        _record_stage_skip(skipped_details, "dynamics", "disabled")

    if region is not None:
        # Written whether or not dynamics ran, so even an uncalibrated or
        # dynamics-free run says it covers part of the field. The physical area
        # needs only the spatial axis.
        result.summary["analysis_region"] = region.summary_block(
            movie.shape_yx,
            (
                float(calib.pixel_size_um)
                if px_calibration not in {"assumed", "unknown"}
                else None
            ),
        )

    if run_qc:
        assess = _optional("qc", "assess", skipped, skipped_details)
        if assess is None:
            _fallback_qc(result, points)
        else:
            # assess() reads everything off `result` and appends the flags its
            # findings imply, returning the qc block itself.
            def _run_qc() -> None:
                # The default call stays argument-free, so a run that names no
                # assay calls QC exactly as before.
                result.qc = (
                    assess(result) if assay == "unknown" else assess(result, assay=assay)
                )

            if not _guarded("qc", _run_qc, skipped, skipped_details):
                _fallback_qc(result, points, "failed")
    else:
        skipped.append("qc (disabled)")
        _record_stage_skip(skipped_details, "qc", "disabled")
        _fallback_qc(result, points, "disabled")

    contract = params["measurement_contract"]
    dynamics_record = params.get("dynamics", {})
    contract["coordinate_source_used"] = dynamics_record.get(
        "coordinate_source_used"
    )
    contract["dynamics_status"] = (
        "measured"
        if result.segments is not None and len(result.segments) > 0
        else "completed_no_segments"
        if run_dynamics and dynamics_skip_reason is None
        else "withheld"
        if dynamics_skip_reason is not None
        else "disabled"
    )
    if dynamics_skip_reason is not None:
        result.qc["dynamics_skipped_reason"] = dynamics_skip_reason
        if not any(
            flag.code == dynamics_skip_flag_code
            for flag in result.flags
        ):
            result.add_flag(
                "warn",
                str(dynamics_skip_flag_code),
                f"{dynamics_skip_opening} {dynamics_skip_reason}",
            )
        # The flag arrived after QC wrote `qc.trust` and the verdict, so both
        # are rebuilt from the full flag list: they must name it.
        _refresh_trust(result)
    if supplied_tracks:
        tool = tracker_record["name"] if tracker_record else "another tool"
        read = link_params.get("tracks_read") or {}
        result.add_flag(
            "warn", "linking_external",
            "Another tool linked these tracks; check the track overlay before "
            f"quoting rates. Linked by {tool}. The supplied links were kept as "
            f"given, with {read.get('n_splits_cut', 0)} split(s) and "
            f"{read.get('n_merges_cut', 0)} merge(s) cut into separate tracks; "
            "mtrack cannot check the linking itself.",
        )
        result.qc["flags"] = [flag.to_dict() for flag in result.flags]
        _refresh_trust(result)
    if supplied_tracks and run_qc and isinstance(result.qc, dict):
        # The movie's own comets: how many the supplied points cover, and the
        # crowding rule at the movie's real density, which the supplied points
        # alone understate (mtrack.interop.apply_movie_density).
        from .interop import apply_movie_density  # noqa: PLC0415

        apply_movie_density(result, processed, region=region)
        result.qc["flags"] = [flag.to_dict() for flag in result.flags]
        _refresh_trust(result)
    if (
        result.source.z_reduction in ("max", "mean")
        and "Z" in (result.source.effective_axes or result.source.axes_override or "")
    ):
        result.add_flag(
            "warn", "z_projection_2d",
            "The focal planes were merged into one image; treat speeds as 2-D "
            "estimates. Speeds can understate motion through z: comets moving "
            "between planes can appear slower, and projected tracks carry no depth.",
        )
        result.qc["flags"] = [flag.to_dict() for flag in result.flags]
        _refresh_trust(result)
    _add_calibration_geometry_flags(result)
    # Keep the raw measurement summary's explicit null guarantees here as a
    # final defence for partial or legacy QC implementations.  Per-track QC
    # eligibility is carried separately in ``qc.path_speed_report``.
    if not calibration_complete:
        result.summary["median_path_speed_um_min"] = None
        result.summary["median_speed_um_min"] = None
        speed_px = _net_speed_px_per_frame(result.points)
        if speed_px is not None:
            result.summary["track_speed_px_per_frame"] = speed_px
    if dt_calibration in {"assumed", "unknown"}:
        result.summary["mean_track_duration_s"] = None
    result.params["stages_skipped"] = skipped
    result.params["stages_skipped_detail"] = skipped_details
    return result


def _refresh_trust(result: Result) -> None:
    """Rebuild ``qc.trust`` (and the verdict, when QC wrote one) from every flag.

    QC writes both when it runs. A flag the command line adds afterwards (the
    two dynamics stages it skips) must reach them too, through the same rule.
    """
    if not isinstance(result.qc, dict):
        return
    from .trust import TRUST_RULES_REVISION, assess_trust  # noqa: PLC0415

    n_frames = getattr(result.source, "n_frames", None)
    verdict = _optional("qc", "verdict") if "verdict" in result.qc else None
    if verdict is not None:
        def _rebuild() -> None:
            result.qc["verdict"] = verdict(
                result.qc,
                result.summary,
                result.flags,
                detections_known=result.qc.get("n_detections") is not None,
                calib=result.calib,
                n_frames=n_frames,
                params=result.params,
            )

        if _guarded("qc", _rebuild, [], []):
            return
    result.qc["trust"] = assess_trust(
        result.qc,
        result.summary,
        result.flags,
        calib=result.calib,
        n_frames=n_frames,
        params=result.params,
        previous=result.qc.get("trust"),
    )
    result.qc["trust_rules_revision"] = TRUST_RULES_REVISION


#: Why the full QC layer did not run, in the words `qc.note` should use. All
#: three degrade identically; they are not the same event, and a reader told
#: "unavailable" about a module that was present and *crashed* has been given
#: the one detail that would have sent them to look for a bug.
_QC_FALLBACK_REASON = {
    "unavailable": "qc module unavailable",
    "failed": "qc module failed",
    "disabled": "qc was disabled for this run",
}


def _fallback_qc(
    result: Result, unfiltered_points: Any, why: str = "unavailable"
) -> None:
    """Minimal QC so a result is never shipped without the numbers a reviewer needs.

    Populates only what this module can compute honestly — the linking distance,
    the 20 µm/min sanity anchor from ``docs/SCIENCE.md``, mean SNR, the drift
    estimate, and the two flags whose conditions are unambiguous here. The full
    flag set is ``qc.py``'s job; this exists so that running without it degrades
    rather than lies.
    """
    calib = result.calib
    px_calibration, dt_calibration = _calibration_axis_status(calib)
    spatial_known = px_calibration not in {"assumed", "unknown"}
    temporal_known = dt_calibration not in {"assumed", "unknown"}
    link_params = result.params.get("link", {})
    gate_px = float(link_params.get("max_distance_px", 0.0) or 0.0)

    snr = result.detections["snr"].to_numpy(dtype=float) if not result.detections.empty else np.array([])
    finite_snr = snr[np.isfinite(snr)]
    mean_snr = float(finite_snr.mean()) if finite_snr.size else None

    n_all = int(unfiltered_points["track_id"].nunique()) if not unfiltered_points.empty else 0
    min_len = int(result.params.get("link", {}).get("min_track_length_frames", 5))
    if n_all:
        lengths = unfiltered_points.groupby("track_id").size().to_numpy()
        frac_short = float((lengths < min_len).mean())
    else:
        lengths = np.array([])
        frac_short = 0.0

    pre = result.params.get("preprocess", {})
    drift = pre.get("drift_px_per_frame")
    drift_estimable = pre.get("drift_estimable")
    result.qc = {
        "linking_distance_px": gate_px,
        "linking_distance_um": (
            gate_px * calib.pixel_size_um if spatial_known else None
        ),
        "expected_step_px_at_20um_min": (
            _speed_to_px_per_frame(20.0, calib)
            if spatial_known and temporal_known
            else None
        ),
        "pixel_size_calibration": px_calibration,
        "frame_interval_calibration": dt_calibration,
        "fraction_tracks_lt_5_frames": frac_short,
        "drift_px_per_frame": drift,
        "drift_estimable": drift_estimable,
        "mean_snr": mean_snr,
        "partial": True,
        "note": (
            f"{_QC_FALLBACK_REASON.get(why, _QC_FALLBACK_REASON['unavailable'])}; "
            "only the fields computable by mtrack.cli are set."
        ),
    }

    if not (spatial_known and temporal_known):
        missing = []
        if not spatial_known:
            missing.append("pixel size")
        if not temporal_known:
            missing.append("frame interval")
        result.add_flag(
            "warn", "no_calibration",
            "Calibration is incomplete, so some physical numbers are blank; supply "
            "the missing value. "
            f"Calibration is unknown for {' and '.join(missing)}. Physical "
            "quantities that require the missing axis are null and must not be "
            "inferred from fallback values.",
        )
    if frac_short > 0.25:
        result.add_flag(
            "warn", "many_short_tracks",
            "Many tracks are too short; raise the detection threshold or check the "
            "linking distance. "
            f"{frac_short:.0%} of tracks are shorter than {min_len} frames; consider "
            "raising the detection threshold or lowering the linking distance.",
        )
    if mean_snr is not None and mean_snr < 3:
        result.add_flag(
            "warn", "low_snr",
            "Faint spots give unreliable positions; improve the signal rather than "
            "tuning settings. "
            f"Mean detection SNR is {mean_snr:.1f} (< 3); "
            "localisation and linking are both unreliable at this signal level.",
        )
    # Same rule as qc.py: an empty run is not an underpowered one, and neither
    # flag may advise something that cannot help. The fallback has the detection
    # table, so it can say which stage emptied even without the full QC layer.
    n_detections = 0 if result.detections is None else int(len(result.detections))
    # A track is built out of detections, so any track proves detection ran,
    # whatever the detections field says. `io.read_result` collapses
    # `detections: null` into an empty frame, so the table cannot answer this
    # after a round trip and the track counts have to.
    tracks_exist = n_all > 0 or result.n_tracks > 0 or len(result.points) > 0
    roi_record = result.params.get("roi")
    roi_before = (
        int(roi_record.get("n_detections_before_roi") or 0)
        if isinstance(roi_record, Mapping)
        else 0
    )
    external_detect = (result.params.get("detect") or {}).get("source") == "external"
    if n_detections == 0 and not tracks_exist and (roi_before > 0 or external_detect):
        result.add_flag(
            "warn", "no_detections",
            (
                "Nothing detected in the region; check it covers the comets, or "
                "analyse the whole field. "
                if roi_before > 0
                else "The detection table has no rows for these frames; check it "
                "belongs to this movie. "
            )
            + (
                f"None of the {roi_before} detections lay inside the region of "
                "interest"
                if roi_before > 0
                else "The supplied detection table has no row for the analysed frames"
            )
            + ", so this run measured nothing: every count and rate below is the "
            "absence of data, not a measurement of zero. "
            + (
                "Check the region's (y, x) vertices against this movie, or analyse "
                "the whole field."
                if roi_before > 0
                else "Check the external detector's output and that the table belongs "
                "to this movie."
            )
            + " More cells or more fields of view cannot help.",
        )
    elif n_detections == 0 and not tracks_exist:
        used = (result.params.get("detect", {}) or {}).get("threshold_snr")
        suggested = (result.params.get("detect_suggestion", {}) or {}).get(
            "threshold_snr"
        )
        remeasure = suggested is not None and float(suggested) != float(used or 0.0)
        result.add_flag(
            "warn", "no_detections",
            (
                "Nothing detected at this threshold; re-run at the one mtrack "
                "measured for this movie. "
                if remeasure
                else "Nothing detected; run `mtrack suggest` to measure a threshold "
                "that fits this movie. "
            )
            + "The detector produced 0 detections"
            + (f" at threshold_snr={float(used):g}" if used is not None else "")
            + ", so this run measured nothing: every count and rate below is the "
            "absence of data, not a measurement of zero. "
            + (
                f"This run's auto-selection measured threshold_snr={float(suggested):g} "
                "for this movie; re-run at that value, or omit threshold_snr so it "
                "is measured rather than assumed. "
                if remeasure
                else "Run `mtrack suggest` on this movie to measure a threshold, or "
                "omit threshold_snr so the pipeline measures it. "
            )
            + "More cells or more fields of view cannot help.",
        )
    if result.n_tracks < 20:
        if result.n_tracks == 0:
            detail = (
                (
                    "The detector found nothing; there are no tracks and no number to "
                    "quote. "
                    if n_detections == 0
                    else "No track survived; no number here can be quoted, compared or "
                    "pooled. "
                )
                + "No tracks passed the minimum-length filter"
                + (
                    ", because the detector produced no detections to link"
                    if n_detections == 0
                    else f", from {n_detections} detections"
                )
                + ". There is no population here to describe, so no statistic from "
                "this run can be quoted, compared or pooled."
            )
        else:
            detail = (
                "Too few tracks for reliable statistics; pool more cells or fields of "
                "view first. "
                f"Only {result.n_tracks} tracks passed the minimum-length filter; "
                "population statistics from this movie are underpowered."
            )
        result.add_flag("warn", "few_tracks", detail)
    # Only ever quote a drift figure that was actually measurable. A movie whose
    # drift could not be estimated must not be reported as having zero drift, and
    # must certainly not be advised to "correct" a number that came from noise.
    if drift_estimable is False:
        # Same code mtrack.qc uses for this condition, so the fallback and the
        # real QC layer never disagree about what to call it.
        result.add_flag(
            "warn", "drift_not_estimable",
            "Stage drift could not be measured reliably; leave drift correction off. "
            "Stage drift could not be estimated from this data: "
            f"{pre.get('drift_report', {}).get('reason', 'no coherent registration')}. "
            "Drift is therefore unknown, not zero. Estimate it from a structural "
            "channel, from fiducial markers, or from the coherent component of the "
            "tracks — do not enable correct_drift on this movie.",
        )
    elif drift and max(abs(drift[0]), abs(drift[1])) > 0.5 and not pre.get(
        "drift", {}
    ).get("applied", False):
        result.add_flag(
            "warn", "drift_uncorrected",
            (
                "The image drifts, but no track survived; fix what emptied the run "
                "first. "
                if result.n_tracks == 0
                else "The image drifts, adding false motion; re-run the whole field "
                "with drift correction on. "
                if isinstance(result.params.get("roi"), Mapping)
                else "The image drifts, adding false motion; re-run with drift "
                "correction on. "
            )
            + f"Estimated stage drift is [{drift[0]:.2f}, {drift[1]:.2f}] px/frame "
            "(> 0.5) and drift correction was off; tracks include the stage motion.",
        )
    # The two supplied-input findings use the QC layer's own wording, so a run
    # with QC disabled or failed says exactly what an assessed run says about
    # its scope and its detection stage.
    checks = _qc_detection_checks_block(result.params.get("detect"), mean_snr)
    if checks is not None:
        result.qc["detection_checks"] = checks
        result.flags.append(_qc_detection_quality_flag(checks))
    region_block = _qc_analysis_region_block(result.params, result.summary)
    if region_block is not None:
        result.qc["analysis_region"] = region_block
        result.flags.append(
            _qc_roi_restricted_flag(
                region_block,
                comet_mode=(
                    (result.params.get("measurement_contract") or {}).get("marker_mode")
                    == "comet"
                ),
                n_segments=int(len(result.segments)),
                shapes=(result.params.get("roi") or {}).get("shapes"),
            )
        )
    # The trust block comes from `mtrack.trust`, which does not need the QC
    # layer, so a run without full QC still says what each number is worth.
    _refresh_trust(result)


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------


def _tracking_options() -> argparse.ArgumentParser:
    """The options `mtrack track` and `mtrack check` share: the movie and the analysis.

    The output options (`--output`, `--csv`, `--viewer-bundle`, `--html`,
    `--no-detections`, `--verbose`) belong to `mtrack track` alone.
    """
    p = argparse.ArgumentParser(add_help=False)
    # `input` stays positional for interactive use; `--movie` is the same thing
    # spelled as a named argument, which is what the MCP connector emits so it
    # never has to reason about argument order.
    # The format list is asserted against mtrack.io's suffix sets by
    # tests/test_formats.py, because this text and the loader had drifted apart.
    p.add_argument("input", nargs="?",
                   help="movie file: .tif/.tiff/.ome.tif/.ome.tiff/.stk/.npy; "
                        "the microscope files .lsm/.nd2/.czi/.lif/.oib/.oif "
                        "(needs the readers of the microscope extra, except .lsm: "
                        "python -m pip install -e 'python[microscope]' in a checkout); "
                        "or .mp4/.avi/.mov/.mkv/.m4v/.wmv (needs a video codec: "
                        "python -m pip install -e 'python[video]' from the checkout). "
                        "Same as --movie")
    p.add_argument("--movie", help="movie file (named alias for the positional input)")
    p.add_argument("--preset", metavar="NAME",
                   help="track a synthetic mtrack.synth preset instead of a file, "
                        "e.g. 'realistic_tirf'. Needs no data; use --preset list "
                        "to see the available names")
    p.add_argument("--max-frames", type=_positive_int_argument, default=None,
                   help="analyse at most this many frames from the start "
                        "(fast answers while tuning)")
    p.add_argument("--seed", type=int, default=None,
                   help="seed for anything stochastic, so a run is reproducible")
    p.add_argument("--pixel-size-um", type=float, default=None,
                   help="micrometres per pixel (overrides file metadata)")
    p.add_argument("--frame-interval-s", type=float, default=None,
                   help="seconds between frames (overrides file metadata)")
    p.add_argument("--channel", type=int, default=0,
                   help="channel to analyse, counted from 0 (default 0)")
    p.add_argument("--series", type=_parse_series_argument, default=None,
                   metavar="N|NAME", help=SERIES_HELP)
    p.add_argument(
        "--z",
        type=_parse_z_reduction_argument,
        default="max",
        metavar="{max,mean,middle,N}",
        help="one z plane N, counted from 0; or max (default: all planes merged, "
             "brightest pixel), mean or middle",
    )
    p.add_argument(
        "--axes",
        type=_parse_axes_argument,
        default=None,
        metavar="LETTERS",
        help="override stack axes, for example TZYX; must contain exactly one Y and one X",
    )
    p.add_argument("--method", default=_DEFAULT_METHOD_ARG,
                   choices=("dog", "log", "steerable"),
                   help=f"detector (default {DEFAULT_METHOD} for both marker modes). "
                        "steerable estimates the plus-end position and comet "
                        "orientation and is required by --coordinate-source tip, "
                        "but detects and links less reliably than dog")
    p.add_argument("--detections", metavar="FILE.csv", default=None,
                   help="link detections made by another tool instead of running "
                        "mtrack's detector: a CSV with frame (0-based source "
                        "frame), y_px and x_px (0-based pixel centres, row then "
                        "column), optionally det_id and detection measurement "
                        "columns. Every row must be on an analysed frame and "
                        "inside the image. Needs --detector-name; refuses --method "
                        "and the other detector options")
    p.add_argument("--detector-name", metavar="NAME", default=None,
                   help="lowercase name of the tool behind --detections, e.g. "
                        "spotiflow (not dog, log or steerable)")
    p.add_argument("--fiji-results-units", choices=("px", "um"),
                   help="X and Y units of a Fiji Results --detections CSV. Choose px for "
                        "uncalibrated measurements or um for micrometres.")
    p.add_argument("--detector-version", metavar="VERSION", default=None,
                   help="version of the tool behind --detections")
    p.add_argument("--detector-checkpoint", metavar="CHECKPOINT", default=None,
                   help="model checkpoint, revision or weights hash behind "
                        "--detections")
    p.add_argument("--merge-spots-px", metavar="N", type=float, default=None,
                   help="merge --detections spots closer than N pixels in one "
                        "frame, keeping the highest score (else the brightest), "
                        "for a detector that marks one comet more than once. "
                        "Merging can join two real comets closer than N px. "
                        "Off by default")
    p.add_argument("--roi", metavar="Y,X;Y,X[;...]", action="append", default=[],
                   help="analyse only this region, in source-pixel y,x order: two "
                        "corners y0,x0;y1,x1 make a rectangle (y0<y1, x0<x1), three "
                        "or more vertices a polygon. Repeat for several regions; "
                        "they must not overlap. Detections outside are dropped "
                        "before linking. Write --roi=Y,X;... when the first "
                        "coordinate is negative, or the value reads as an option. "
                        "Refused together with --correct-drift")
    p.add_argument("--roi-mask", metavar="LABELS.tif:ID[,ID]", default=None,
                   help="analyse only the cells with these ids in a YX integer label "
                        "image on the movie's pixel grid (Cellpose-SAM, micro-SAM, "
                        "StarDist), e.g. cells.tif:3,7. The outlines become --roi "
                        "polygons; refused together with --roi")
    p.add_argument("--roi-file", metavar="RoiSet.zip|AREA.roi",
                   help="analyse only the areas drawn in ImageJ or Fiji; use instead of "
                        "--roi or --roi-mask")
    p.add_argument(
        "--marker-mode",
        choices=("comet", "labelled_tip"),
        default=None,
        help=(
            "tracked feature biology: comet means an EB1/EB3 growth-only "
            "plus-end marker; labelled_tip means a persistent fluorescent tip "
            "whose backward motion can support shrink segments. Omitted, "
            "`mtrack track` judges it from the image: comets when spots move "
            "between frames, and it stops to ask when the image shows "
            "filaments (mtrack.marker_guess)"
        ),
    )
    p.add_argument("--link-method", default="lap_motion",
                   choices=("lap_motion", "lap_brownian", "trackpy"),
                   help="linker (default lap_motion)")
    p.add_argument("--sigma-px", type=float, default=None,
                   help="spot sigma in pixels (default: measured from the data)")
    p.add_argument("--threshold-snr", type=float, default=None,
                   help="detection threshold in response noise sigmas "
                        "(default: measured from the data)")
    p.add_argument("--max-distance-px", type=float, default=None,
                   help="linking gate in pixels (default: measured from the data)")
    p.add_argument("--max-speed-um-min", type=float, default=None,
                   help="linking gate expressed as a maximum speed in µm/min")
    p.add_argument("--max-gap-frames", type=int, default=2,
                   help="missing frames a track may bridge (default 2)")
    p.add_argument("--background", default="gaussian",
                   choices=("gaussian", "tophat", "rolling_ball", "temporal_median", "none"),
                   help="background subtraction applied before detection "
                        "(default gaussian); mtrack suggest measures with the same "
                        "setting")
    p.add_argument("--correct-drift", action="store_true",
                   help="resample frames to remove estimated stage drift")
    p.add_argument("--min-track-length-frames", type=int, default=5,
                   help="drop tracks shorter than this (default 5)")
    p.add_argument("--assay", choices=_assay_names(), default="unknown",
                   help="plausible-speed band for implausible_speed (default "
                        "unknown: 0.2-40 µm/min; in_cell_comet: 8-30)")
    p.add_argument(
        "--coordinate-source",
        choices=("centroid", "tip", "auto"),
        default="centroid",
        help="point coordinate fitted by dynamics (default centroid). tip needs "
             "--method steerable; auto fits the steerable plus end in comet "
             "mode and the centroid otherwise",
    )
    p.add_argument(
        "--dynamics-projection",
        choices=("pca", "net"),
        default="pca",
        help="straight-track projection used by dynamics (default pca)",
    )
    p.add_argument(
        "--orientation-source",
        choices=("net_displacement", "first_phase", "explicit_vector", "unresolved"),
        default=None,
        help="growth-axis authority (default: net_displacement for comet, unresolved for labelled_tip)",
    )
    p.add_argument(
        "--growth-direction-yx",
        type=_parse_growth_direction_argument,
        default=None,
        metavar="DY,DX",
        help="reviewed minus-to-plus direction; implies explicit_vector orientation. "
             "Write --growth-direction-yx=DY,DX when DY is negative",
    )
    p.add_argument("--pause-speed-um-min", type=float, default=0.5,
                   help="minimum resolved phase speed in µm/min (default 0.5)")
    p.add_argument("--n-sigma-pause", type=float, default=2.0,
                   help="slope-significance multiplier for phase classification (default 2)")
    p.add_argument("--min-displacement-um", type=float, default=0.5,
                   help="minimum resolved phase displacement in µm (default 0.5)")
    p.add_argument("--min-segment-frames", type=int, default=3,
                   help="minimum measured observations in a phase (default 3)")
    p.add_argument("--max-internal-gap-frames", type=int, default=None,
                   help="largest missing-frame run allowed in dynamics (default: linker max gap)")
    p.add_argument("--penalty-scale", type=float, default=2.0,
                   help="changepoint penalty multiplier (default 2)")
    p.add_argument("--frames", metavar="START:STOP", default=None,
                   help="analyse only this frame range, e.g. 0:100")
    return p


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mtrack",
        description="Analyze microtubule and EB-comet microscopy movies.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"mtrack {_MTRACK_VERSION}",
        help="print the installed mtrack version and exit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    tracking = _tracking_options()
    p = sub.add_parser(
        "track", parents=[tracking], help="run the full pipeline on a movie"
    )
    p.add_argument("-o", "--output", "--out", dest="output",
                   help="write mtrack.result.v1 JSON here")
    p.add_argument("--viewer-bundle", metavar="PATH",
                   help="also write an mtrack.viewer.v1 bundle (JSON, not HTML) here")
    p.add_argument("--html", metavar="PAGE.html",
                   help="also write the self-contained review page here: one HTML "
                        "file that opens offline in a browser and carries the "
                        "movie frames, the tracks, the Detections layer and the "
                        "QC flags. The name must end in .html")
    p.add_argument("--csv", metavar="PREFIX",
                   help="also write PREFIX_tracks.csv, PREFIX_points.csv and "
                        "PREFIX_segments.csv")
    p.add_argument("--no-detections", action="store_true",
                   help="omit the per-detection table from the JSON (smaller file)")
    p.add_argument("--verbose", action="store_true",
                   help="print every QC flag in full and the QC verdict; by "
                        "default each flag prints its opening sentence")
    p.add_argument("--biology-json", metavar="PATH",
                   help="also write the biological measurements (growth speed, "
                        "lifetime, length, comet density, new comets, direction) "
                        "as mtrack.biology.v1 JSON here, and print their table first")

    p = sub.add_parser(
        "check",
        parents=[tracking],
        help="compare growth rates across linking distances and detection thresholds",
        description="Run linking-distance and detection-threshold sweeps by default. "
                    "Linking uses 0.75, 1 and 1.5 times the reference distance, adding "
                    "0.9 and 1.1 when only the reference gives a rate. Detection is "
                    "shared by linking runs. Threshold runs repeat detection at the "
                    "plausible range ends (or a fifth lower and a quarter higher), holding linking fixed; "
                    "they cost two more tracking runs. Use --only to run one sweep.",
    )
    p.add_argument("--only", choices=("linking", "threshold"), default=None,
                   help="run only the linking-distance or detection-threshold sweep; default runs both")
    p.add_argument("--factors", metavar="F,F,...", default=None,
                   help="multiples of the linking distance to track at "
                        "(default 0.75,1,1.5, plus 0.9 and 1.1 when only the 1x run "
                        "gives a rate); 1 is always included, because "
                        "it is the reference run")
    p.add_argument("--json", metavar="PATH", default=None,
                   help="also write every number as mtrack.check.v1 JSON here")
    p.add_argument("--verbose", action="store_true",
                   help="also print the medians' range, how the rate moves with "
                        "the distance, and the simulated reference movies")

    p = sub.add_parser(
        "table", help="combine tracked movies into statistics and Prism/Excel columns",
        description="Print trust-qualified growth statistics, with one row per movie. "
                    "Optionally write CSVs and group statistics over movie medians.",
    )
    p.add_argument("results", nargs="+", metavar="RESULT.json", help="saved tracking results, in order")
    _table_takes_results_between_options(p)
    p.add_argument("-o", "--output", metavar="PREFIX",
                   help="write PREFIX_stats.csv and PREFIX_growth_rates.csv; "
                        "a PREFIX ending in / writes stats.csv and growth_rates.csv inside that folder")
    p.add_argument("--label", action="append", metavar="NAME", help="movie label; repeat once per result")
    p.add_argument("--group", action="append", metavar="NAME", help="group name; repeat once per result; also writes group CSVs")
    p.add_argument("--replicate", action="append", metavar="NAME",
                   help="experiment or imaging date of each movie; repeat once per result. "
                        "Default: a date in every file name, else unknown")
    p.add_argument("--experiments", metavar="CSV",
                   help="CSV with columns movie and experiment: the independent culture or animal "
                        "of each movie, by file name or label. Replaces --replicate")
    p.add_argument("--json", metavar="PATH", help="also write mtrack.table.v1 JSON")
    p.add_argument("--plot", metavar="PATH", help="write the comparison figure (a point per movie, group "
                   "means as lines) as PNG and SVG, and its plotted values as CSV")
    # Biology by group (mtrack.batch_biology).
    p.add_argument("--movie", action="append", metavar="PATH",
                   help="the movie of each result, in the same order; adds the biology "
                        "table by group, with per-area values from each cell outline")
    p.add_argument("--biology", action="store_true",
                   help="add the biology table by group without movies (no per-area rows)")

    p = sub.add_parser(
        "suggest",
        help="measure a movie and print suggested parameters",
        description="Measure the spot size and the detection threshold the way "
                    "mtrack track does before it detects: on 10 frames spread "
                    "through the movie, after the same background subtraction. "
                    "mtrack track repeats this measurement on the frames it "
                    "analyses, so with the same --background and frames it picks "
                    "the same threshold.",
    )
    p.add_argument("input", help="movie file (the formats `mtrack track --help` lists)")
    p.add_argument("--axes", type=_parse_axes_argument, default=None, metavar="LETTERS",
                   help="override stack axes, as in mtrack track (for example TZYX)")
    p.add_argument("--z", type=_parse_z_reduction_argument, default="max",
                   metavar="{max,mean,middle,N}",
                   help="collapse Z by max, mean, middle, or slice N (default max)")
    p.add_argument("--channel", type=int, default=0, help="channel to analyse (default 0)")
    p.add_argument("--series", type=_parse_series_argument, default=None,
                   metavar="N|NAME", help=SERIES_HELP)
    p.add_argument("--frames", metavar="START:STOP", default=None,
                   help="measure only this frame range, as in mtrack track")
    p.add_argument("--max-frames", type=_positive_int_argument, default=None,
                   help="measure at most this many frames from the selected range's start")
    p.add_argument("--verbose", action="store_true",
                   help="print the measurement in full prose, as the note "
                        "params.detect_suggestion stores")
    p.add_argument("--background", default="gaussian",
                   choices=("gaussian", "tophat", "rolling_ball", "temporal_median", "none"),
                   help="background subtraction applied before measuring, as in "
                        "mtrack track (default gaussian, the same default)")

    # The zero-setup first run. `track --preset` already tracks a synthetic
    # movie, but it neither writes the movie nor knows the answer, so it can
    # show a number and not whether the number is right. This does the round
    # trip and scores it.
    p = sub.add_parser(
        "synth",
        help="generate a movie with known truth, track it, and score the answer",
        description="Simulate an EB-comet movie whose growth rates, catastrophe "
                    "times and comet positions are known exactly, track it with "
                    "the shipped pipeline, and report the difference between what "
                    "went in and what came out. Needs no data, no network and no "
                    "licence decision. Every file is written to --output-dir so "
                    "the same movie can be re-fed to any other tool.",
    )
    p.add_argument("--preset", metavar="NAME", default=_ROUNDTRIP_DEFAULT_PRESET,
                   help=f"scenario to simulate (default {_ROUNDTRIP_DEFAULT_PRESET}); "
                        "use --preset list to see the available names")
    p.add_argument("-o", "--output-dir", dest="output_dir", metavar="DIR",
                   default=None,
                   help="directory for the movie, ground truth, result, viewer "
                        "bundle and run document (default "
                        "./mtrack-synth-PRESET-seedN)")
    p.add_argument("--seed", type=int, default=None,
                   help="simulator seed (default: the preset's own). A different "
                        "seed is a different movie with a different truth, not a "
                        "repeat measurement of this one")
    p.add_argument("--snr", type=float, default=None,
                   help="target peak signal-to-noise ratio of the comets")
    p.add_argument("--n-microtubules", type=int, default=None,
                   help="how many microtubules to simulate")
    p.add_argument("--pixel-size-um", type=float, default=None,
                   help="micrometres per pixel the simulated camera records")
    p.add_argument("--frame-interval-s", type=float, default=None,
                   help="seconds between simulated frames")
    p.add_argument("--no-track", action="store_true",
                   help="write the movie and its ground truth and stop. Off by "
                        "default: the round trip is the point, and an untracked "
                        "movie checks nothing")
    p.add_argument("--no-viewer-bundle", action="store_true",
                   help="skip the mtrack.viewer.v1 bundle, which is the largest "
                        "file written because it carries the frames")
    p.add_argument("--strip-calibration", action="store_true",
                   help="also write the identical movie with its calibration "
                        "metadata removed and track it three ways — uncalibrated, "
                        "correctly calibrated, and with a deliberately wrong pixel "
                        "size — to show what each one does to the reported rate")
    p.add_argument("--overwrite", action="store_true",
                   help="replace output files that already exist")
    p.add_argument("--html", metavar="PAGE.html", default=None,
                   help="also write the review page for the tracked movie, as "
                        "mtrack track --html does; the name must end in .html")
    p.add_argument("--verbose", action="store_true",
                   help="print every QC flag in full; by default each flag "
                        "prints its opening sentence, grouped by what it affects")

    # The viewer can record corrections but cannot recompute anything, so
    # without this subcommand the only way to turn an exported curation log into
    # corrected numbers was to import mtrack and call apply_curation by hand.
    p = sub.add_parser(
        "apply-curation",
        help="replay a curation log onto a result and recompute the numbers",
        description="Replay the edits recorded in an mtrack.curation.v1 document "
                    "onto the tracking result they were made against, and write "
                    "the corrected result. Changed tracks are recomputed with "
                    "the recorded dynamics settings; unchanged fits are kept. "
                    "Missing settings leave phase quantities withheld.",
    )
    p.add_argument("result", help="mtrack.result.v1 JSON the curation was made against")
    p.add_argument("curation", help="mtrack.curation.v1 JSON exported from the viewer")
    p.add_argument("-o", "--output", "--out", dest="output",
                   help="write the curated mtrack.result.v1 here. Without it, "
                        "the summary is printed and nothing is written")
    p.add_argument("--drop-rejected", action="store_true",
                   help="remove rejected tracks instead of keeping them with "
                        "status='rejected'. Off by default: a rejected track that "
                        "stays in the file can still be seen and undone, and a "
                        "deleted one cannot")
    p.add_argument("--csv", metavar="PREFIX",
                   help="also write PREFIX_tracks.csv, PREFIX_points.csv and "
                        "PREFIX_segments.csv")
    p.add_argument("--no-detections", action="store_true",
                   help="omit the per-detection table from the JSON (smaller file)")
    p.add_argument("--permissive", action="store_true",
                   help="replay a document that the default replay refuses: "
                        "one whose track_status map disagrees with the verdicts "
                        "its operations produce, or whose source_result does not "
                        "name this result. Every verdict then comes from the "
                        "operations, and a disagreeing map raises "
                        "curation_log_inconsistent in the curated result. Use "
                        "this to inspect a broken or legacy file, not to apply one")
    p.add_argument("--verbose", action="store_true",
                   help="print every QC flag in full and the QC verdict")

    # Listed here so `mtrack --help` names it; _main hands every argument after
    # the word to mtrack.gallery's own parser, so the two commands cannot drift.
    sub.add_parser(
        "planes",
        add_help=False,
        help="survey every z plane of a stack, rank them, track the best and "
             "show them side by side; mtrack planes --help lists the options",
    )
    sub.add_parser(
        "gallery",
        add_help=False,
        help="tile several tracked movies (viewer bundles) on one review page; "
             "runs no tracking. Takes the options of python -m mtrack.gallery; "
             "mtrack gallery --help lists them",
    )

    p = sub.add_parser("look", help="inspect a spot or follow a track in the source movie")
    p.add_argument("result", help="saved tracking result JSON")
    p.add_argument("--result-id", help="expected full result identity")
    p.add_argument("--movie", required=True, help="source movie file")
    p.add_argument("--frame", type=int, help="zero-based source frame")
    p.add_argument("--x", type=float, help="source pixel column for a point")
    p.add_argument("--y", type=float, help="source pixel row for a point")
    p.add_argument("--track-id", type=int, help="track number; includes the requested frame")
    p.add_argument("-o", "--output", help="output PNG (default: RESULT.look.png)")
    p.add_argument("--json", action="store_true", help=argparse.SUPPRESS)

    p = sub.add_parser(
        "kymograph",
        help="sample reviewable intensity kymographs from a movie",
        description=(
            "Build an mtrack.kymograph.v1 record containing sampled float32 "
            "intensities and, optionally, a self-contained HTML viewer. "
            "Coordinates use source-pixel y,x order. Track and automatic ROIs "
            "remain proposals until reviewed."
        ),
    )
    p.add_argument("movie", help="movie file to sample")
    p.add_argument(
        "--mode",
        required=True,
        choices=("line", "track", "auto"),
        help=(
            "ROI source: explicit line, a tracked comet's path, or automatic "
            "lines (along the comet tracks with --result, else along bright ridges)"
        ),
    )
    p.add_argument(
        "-o",
        "--output",
        metavar="RECORD.json",
        help="write the sampled-intensity mtrack.kymograph.v1 record",
    )
    p.add_argument(
        "--html-output",
        metavar="ARTIFACT.html",
        help="write a self-contained offline HTML viewer",
    )
    p.add_argument(
        "--overwrite",
        action="store_true",
        help="replace output files that already exist",
    )
    p.add_argument(
        "--line-yx",
        metavar="Y,X;Y,X[;...]",
        action="append",
        default=[],
        help=(
            "line-mode polyline: points as y,x in pixels of the original image, "
            "origin at the top left; the first point is the left edge of the "
            "kymograph. Repeat for up to 8"
        ),
    )
    p.add_argument(
        "--line-review-status",
        choices=("accepted", "proposed"),
        default=None,
        help=(
            "initial line-mode ROI status (default: proposed). Use accepted "
            "only to record an actual reviewer decision, not an AI proposal"
        ),
    )
    p.add_argument("--roi-file", metavar="RoiSet.zip|LINE.roi",
                   help="line-mode lines drawn in ImageJ or Fiji; use instead of --line-yx")
    p.add_argument(
        "--result",
        help=(
            "mtrack.result.v1 JSON from the same movie: required in track mode; "
            "in auto mode the lines follow its comet tracks; in line mode it "
            "counts the comets along each line"
        ),
    )
    p.add_argument("--calibration-result", help="result supplying line-mode calibration values")
    p.add_argument(
        "--track-id",
        action="append",
        type=int,
        default=[],
        help=(
            "track-mode ID to sample; repeat for up to 8 IDs. Without one, "
            "mtrack picks a long, straight, moving track"
        ),
    )
    p.add_argument(
        "--follow-process",
        action="store_true",
        help=(
            "line mode: bend each line along the process between its points "
            "(the comet route with --result, the bright ridge without)"
        ),
    )
    p.add_argument(
        "--overview-output",
        metavar="LINES.png",
        help="write a picture of the movie with every line, its letter and direction",
    )
    p.add_argument(
        "--picture-output",
        metavar="KYMOGRAPH.png",
        help="write a picture of each line's kymograph with every measured streak and its speed",
    )
    p.add_argument(
        "--n-lines",
        type=int,
        default=5,
        help="auto-mode ROI proposals to request, 1 to 8 (default 5)",
    )
    p.add_argument("--width-px", type=float,
                   help="sampling-band width in source pixels (default 3)")
    p.add_argument("--step-px", type=float, default=1.0,
                   help="distance between samples in source pixels (default 1)")
    p.add_argument(
        "--interpolation",
        choices=("nearest", "linear", "cubic"),
        default="linear",
        help="source-pixel interpolation (default linear)",
    )
    p.add_argument(
        "--reduce",
        choices=("mean", "max", "sum"),
        default="mean",
        help="combine samples across the ROI width (default mean)",
    )
    p.add_argument(
        "--projection",
        choices=("max", "mean", "std", "sum"),
        default="max",
        help="movie projection used behind ROI overlays (default max)",
    )
    p.add_argument(
        "--max-frames",
        type=_positive_int_argument,
        default=None,
        help="sample at most the first N frames while retaining full source provenance",
    )
    p.add_argument("--pixel-size-um", type=float, default=None,
                   help="micrometres per pixel (overrides file metadata)")
    p.add_argument("--frame-interval-s", type=float, default=None,
                   help="seconds between frames (overrides file metadata)")
    p.add_argument(
        "--channel",
        type=int,
        default=None,
        help=(
            "channel to sample; track mode defaults to the result channel, "
            "line and auto modes default to 0"
        ),
    )
    p.add_argument("--series", type=_parse_series_argument, default=None,
                   metavar="N|NAME", help=SERIES_HELP)
    p.add_argument(
        "--z",
        type=_parse_z_reduction_argument,
        default="max",
        metavar="{max,mean,middle,N}",
        help="collapse a Z axis by max, mean, middle, or nonnegative slice N (default max)",
    )
    p.add_argument(
        "--axes",
        type=_parse_axes_argument,
        default=None,
        metavar="LETTERS",
        help="override stack axes, for example TZYX; must contain exactly one Y and one X",
    )
    p.add_argument(
        "--marker-mode",
        choices=("lattice", "labelled_tip", "comet", "unknown"),
        default=None,
        help="what the fluorescence label marks (default: the --result's marker, else unknown)",
    )
    p.add_argument(
        "--observed-end",
        choices=("plus", "minus", "unknown"),
        default="unknown",
        help="microtubule end being measured (default unknown)",
    )
    p.add_argument(
        "--growth-direction",
        choices=("start_to_end", "end_to_start", "unknown"),
        default=None,
        help="growth direction along the ROI; track mode proposes start-to-end "
             "from track motion, line starts unknown, and auto stays unknown. "
             "Review before classifying a segment",
    )
    p.add_argument("--curved", action="store_true",
                   help="track mode: follow a smoothed path instead of its principal axis")
    p.add_argument("--include-gap-points", action="store_true",
                   help="track mode: include interpolated gap points in ROI geometry")
    p.add_argument("--leave-out-crossing", action="store_true", default=None,
                   help="with --result: leave out a streak whose tracked comet moves under "
                        "95%% along the line during it; on a curved line a too-fast streak can stay")
    p.add_argument("--extend-px", type=float, default=None,
                   help="extend a track ROI past each observed endpoint")
    p.add_argument("--extend-fraction", type=float, default=0.25,
                   help="track extension as a fraction when --extend-px is absent")
    p.add_argument(
        "--ridge-method",
        choices=("sato", "frangi", "meijering"),
        default="sato",
        help="auto-mode ridge detector (default sato)",
    )
    p.add_argument("--ridge-sigmas-px", default="1,2,3",
                   help="auto-mode comma-separated positive ridge scales")
    p.add_argument("--ridge-threshold", default=None,
                   help="auto-mode threshold: otsu, li, yen, pNN, or a number")
    p.add_argument("--min-length-px", type=float, default=15.0,
                   help="auto-mode minimum skeleton length (default 15)")
    p.add_argument("--min-size-px", type=int, default=12,
                   help="auto-mode minimum ridge component size (default 12)")
    p.add_argument("--simplify-eps-px", type=float, default=1.0,
                   help="auto-mode polyline simplification tolerance (default 1)")
    p.add_argument("--noise-floor-sd", type=float, default=5.0,
                   help="auto-mode ridge significance floor (default 5)")
    p.add_argument("--auto-extend-px", type=float, default=5.0,
                   help="auto-mode extension past ridge endpoints (default 5)")
    p.add_argument("--straight", action="store_true",
                   help="auto mode: use two-point chords instead of curved ridge paths")
    p.add_argument("--min-separation-px", type=float, default=8.0,
                   help="auto-mode minimum separation between proposals (default 8)")

    p = sub.add_parser(
        "kymograph-apply-review",
        help="apply viewer review edits and recompute kymograph rates in Python",
    )
    p.add_argument("record", help="source mtrack.kymograph.v1 JSON")
    p.add_argument("review", help="viewer-exported mtrack.kymograph.review.v1 JSON")
    p.add_argument("-o", "--output", required=True,
                   help="write the reviewed mtrack.kymograph.v1 JSON here")
    p.add_argument("--csv", metavar="MEASUREMENTS.csv",
                   help="also write authoritative endpoint and rate rows, and "
                   "every automatic segment beside it as NAME.auto_segments.csv")
    p.add_argument("--html-output", metavar="ARTIFACT.html",
                   help="also write the reviewed self-contained HTML viewer")
    p.add_argument("--overwrite", action="store_true",
                   help="replace output files that already exist")

    p = sub.add_parser(
        "import-tracks", parents=[tracking],
        help="measure tracks made by another tool (TrackMate, Trackastra, GEFF, CSV)",
        description="Skip mtrack's detection and linking and analyse another tool's "
                    "tracks: rates, QC, trust, page and kymographs as for mtrack's own. "
                    "The points must sit on the comets of MOVIE; a swapped or "
                    "1-based table is refused.",
    )
    p.add_argument("tracks", metavar="TRACKS",
                   help="TrackMate XML or spot CSV, a GEFF or CTC folder, a napari "
                        "tracks CSV, or a CSV with track_id, frame, y_px, x_px "
                        "(0-based frames and pixels), such as mtrack's own exports")
    p.add_argument("--format", dest="tracks_format", default="auto",
                   choices=("auto", "csv", "trackmate-xml", "geff", "ctc"),
                   help="tracks format (default: from the file name)")
    p.add_argument("--tracker-name", required=True, metavar="NAME",
                   help="name of the tool that made the tracks, e.g. TrackMate "
                        "or trackastra; recorded in lower case in the result")
    p.add_argument("--tracker-version", metavar="VERSION", default=None,
                   help="version of that tool")
    p.add_argument("-o", "--output", "--out", dest="output",
                   help="write mtrack.result.v1 JSON here")
    p.add_argument("--viewer-bundle", metavar="PATH",
                   help="also write an mtrack.viewer.v1 bundle here")
    p.add_argument("--html", metavar="PAGE.html",
                   help="also write the self-contained review page here")
    p.add_argument("--csv", metavar="PREFIX",
                   help="also write PREFIX_tracks.csv, PREFIX_points.csv and "
                        "PREFIX_segments.csv")
    p.add_argument("--no-detections", action="store_true",
                   help="omit the per-detection table from the JSON")
    p.add_argument("--verbose", action="store_true",
                   help="print every QC flag in full")

    p = sub.add_parser(
        "export",
        help="write a result's tracks for napari, TrackMate, GEFF tools or CTC tools",
        description="Frames are 0-based source frames, also after --frames; "
                    "gap-filled points are left out.",
    )
    p.add_argument("result", help="an mtrack.result.v1 JSON file")
    p.add_argument("--to", required=True,
                   choices=("tracks-csv", "napari", "trackmate-csv", "geff", "ctc", "imagej"),
                   help="tracks-csv: track_id,frame,y_px,x_px (what import-tracks "
                        "reads); napari: track_id,t,y,x for add_tracks; "
                        "trackmate-csv: a spot table in µm and s; "
                        "geff: a GEFF folder (needs pip install geff); ctc: a folder "
                        "of masks plus res_track.txt; imagej: a Fiji folder with an "
                        "overlay TIFF, RoiSet.zip, TrackMate XML and a macro")
    p.add_argument("-o", "--output", "--out", dest="output", required=True,
                   help="file or folder to write")
    p.add_argument("--movie", help="ImageJ export: original movie if it is not beside the result")
    p.add_argument("--no-movie", action="store_true", help="ImageJ export: leave out the movie TIFF")
    p.add_argument("--marks", metavar="FILE", help="ImageJ export: add a mtrack.marks.v1 sidecar")
    p.add_argument("--kymograph", action="append", default=[], metavar="RECORD.json",
                   help="ImageJ export: add the kymograph TIFFs and lines from this record; repeatable")

    from .compare import add_parser as _add_compare_parser  # noqa: PLC0415

    _add_compare_parser(sub)
    return parser


def _resolve_input(args: argparse.Namespace) -> Any:
    """Work out what to track from ``input`` / ``--movie`` / ``--preset``.

    Exactly one source must be given. When both spellings of the file are
    supplied they must agree — silently preferring one would mean the run used a
    different movie than the command line appears to say.
    """
    positional, named, preset = args.input, args.movie, getattr(args, "preset", None)

    if preset:
        if positional or named:
            raise SystemExit(
                "--preset and a movie path are mutually exclusive; pass one or the other"
            )
        return _load_preset(preset, args)

    if positional and named and positional != named:
        raise SystemExit(
            f"the positional input ({positional!r}) and --movie ({named!r}) disagree; "
            "pass only one"
        )
    source = named or positional
    if not source:
        raise SystemExit(
            "no movie given: pass a path positionally, as --movie PATH, or use "
            "--preset NAME to run on synthetic data"
        )
    return source


def _load_preset(name: str, args: argparse.Namespace) -> Any:
    """Build a synthetic movie from an :mod:`mtrack.synth` preset.

    Gives the connector, and anyone evaluating the tool, a zero-setup way to see
    the whole pipeline run without supplying data.
    """
    synth = _optional("synth", "simulate_preset")
    if synth is None:
        raise SystemExit(
            "--preset needs mtrack.synth, which is not available in this install"
        )
    import importlib

    presets = getattr(importlib.import_module(".synth", __package__), "PRESETS", {})
    if name in ("list", "?"):
        raise SystemExit("available presets: " + ", ".join(sorted(presets)))
    if name not in presets:
        raise SystemExit(
            f"unknown preset {name!r}; available: {', '.join(sorted(presets))}"
        )
    kwargs: dict[str, Any] = {}
    if args.seed is not None:
        kwargs["seed"] = int(args.seed)
    if args.max_frames is not None:
        kwargs["n_frames"] = int(args.max_frames)
    if args.pixel_size_um is not None:
        kwargs["pixel_size_um"] = float(args.pixel_size_um)
    if args.frame_interval_s is not None:
        kwargs["frame_interval_s"] = float(args.frame_interval_s)
    movie, _ground_truth = synth(name, **kwargs)
    return movie


def _parse_frames(spec: Optional[str]) -> Optional[tuple[int, int]]:
    if not spec:
        return None
    parts = spec.split(":")
    if len(parts) != 2:
        raise SystemExit(f"--frames expects START:STOP, got {spec!r}")
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        raise SystemExit(f"--frames expects integers, got {spec!r}") from None


def _resolve_frame_window(
    args: argparse.Namespace, source: Any = None
) -> Optional[tuple[int, int]]:
    """Resolve source-relative slice bounds before capping the selected frames."""
    frame_range = _parse_frames(args.frames)
    if args.max_frames is None:
        return frame_range
    if frame_range is None:
        return (0, int(args.max_frames))
    start, stop = frame_range
    if start >= 0 and stop >= 0:
        # Nonnegative bounds commute with clamping at the source length.
        return (start, min(stop, start + int(args.max_frames)))

    # Only negative bounds need the source length before a cap can be applied.
    # Read TIFF/NPY headers without decoding unselected planes. Other formats
    # use the loader's guarded one-frame read and its verified source count.
    from .io import (  # noqa: PLC0415
        _TIFF_SUFFIXES, _normalise_frame_range, _open_tiff, _resolve_time_axis,
        _tiff_series,
    )

    selection, _record = _normalise_frame_range(frame_range)

    if source is None:
        source = getattr(args, "movie", None) or args.input
    if isinstance(source, Movie):
        n_frames = source.n_frames
    else:
        path = Path(source).expanduser()
        axes = args.axes
        if path.suffix.lower() in _TIFF_SUFFIXES:
            with _open_tiff(path) as tif:
                series, _record = _tiff_series(tif, path, getattr(args, "series", None))
                shape = series.shape
                if axes is None:
                    axes, _note = _resolve_time_axis(
                        series.axes.upper(), shape,
                        tif.imagej_metadata if tif.is_imagej else None,
                    )
        elif path.suffix.lower() == ".npy" and axes is not None:
            shape = np.load(path, allow_pickle=False, mmap_mode="r").shape
        else:
            preview = _load_movie(
                source, axes=args.axes, z=args.z, channel=args.channel,
                frame_range=(0, 1), compute_hash=False,
                series=getattr(args, "series", None),
            )
            shape, axes = (preview.meta._source_n_frames,), "T"
        if len(axes) != len(shape):
            raise ValueError(
                f"axes={axes!r} has {len(axes)} entries but the "
                f"array is {len(shape)}-dimensional with shape {shape}"
            )
        n_frames = int(shape[axes.index("T")]) if "T" in axes else 1
    start, stop, _step = selection.indices(n_frames)
    return (start, min(stop, start + int(args.max_frames)))


#: Help for ``--series``, shared by every command that opens a movie.
SERIES_HELP = (
    "image to open in a microscope file that holds several (a .lif project, "
    "a multi-scene .czi, a multipoint .nd2): an index counted from 0, or the "
    "image's name, including Fiji titles such as 'Series 2' for index 1; "
    "index:N and name:TEXT say which"
)


def _parse_series_argument(spec: str) -> int | str:
    """``--series``: index:N, name:TEXT, whole digits (an index) or a name.

    Whole digits are always an index; ``name:`` reaches an image whose name
    is digits or starts with a prefix. A malformed prefixed value is a usage
    error.
    """
    from .io import parse_series_text  # noqa: PLC0415

    try:
        return parse_series_text(str(spec))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _positive_int_argument(spec: str) -> int:
    """Parse a CLI count that cannot denote an empty or reverse selection."""
    try:
        value = int(spec)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected a positive integer, got {spec!r}"
        ) from None
    if value < 1:
        raise argparse.ArgumentTypeError(
            f"expected a positive integer, got {spec!r}"
        )
    return value


def _parse_z_reduction_argument(spec: str) -> str | int:
    """Parse the closed Z-reduction vocabulary used by both movie commands."""
    value = spec.strip()
    if value in {"max", "mean", "middle"}:
        return value
    try:
        index = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "--z must be max, mean, middle, or a nonnegative integer"
        ) from None
    if index < 0:
        raise argparse.ArgumentTypeError(
            "--z slice index must be a nonnegative integer"
        )
    return index


def _parse_axes_argument(spec: str) -> str:
    """Validate and canonicalise an explicit numpy/tifffile axis string."""
    value = spec.strip()
    canonical = value.upper()
    if (
        not value
        or len(value) > MAX_AXES_OVERRIDE_LENGTH
        or not value.isascii()
        or not value.isalpha()
        or canonical.count("Y") != 1
        or canonical.count("X") != 1
        or any(
            canonical.count(axis) > 1
            for axis in set(canonical)
            if axis != "Q"
        )
    ):
        raise argparse.ArgumentTypeError(
            "--axes must be 1 to "
            f"{MAX_AXES_OVERRIDE_LENGTH} ASCII letters with exactly one Y "
            "and one X; only Q may repeat"
        )
    return canonical


def _parse_growth_direction_argument(spec: str) -> tuple[float, float]:
    """Parse a finite, nonzero ``dy,dx`` biological polarity vector."""
    parts = [part.strip() for part in spec.split(",")]
    if len(parts) != 2 or any(not part for part in parts):
        raise argparse.ArgumentTypeError("--growth-direction-yx must be DY,DX")
    try:
        dy, dx = (float(part) for part in parts)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "--growth-direction-yx must contain two finite numbers"
        ) from None
    if not np.isfinite(dy) or not np.isfinite(dx) or np.hypot(dy, dx) <= 1e-12:
        raise argparse.ArgumentTypeError(
            "--growth-direction-yx must be finite and nonzero"
        )
    return float(dy), float(dx)


def _parse_line_yx(spec: str) -> list[list[float]]:
    """Parse a stable ``y,x;y,x`` ROI without evaluating user text."""
    vertices: list[list[float]] = []
    for index, raw_vertex in enumerate(spec.split(";"), start=1):
        parts = [part.strip() for part in raw_vertex.split(",")]
        if len(parts) != 2 or not all(parts):
            raise ValueError(
                f"--line-yx vertex {index} must be y,x; got {raw_vertex!r}"
            )
        try:
            y, x = (float(part) for part in parts)
        except ValueError:
            raise ValueError(
                f"--line-yx vertex {index} must contain numbers; "
                f"got {raw_vertex!r}"
            ) from None
        if not np.isfinite(y) or not np.isfinite(x):
            raise ValueError(
                f"--line-yx vertex {index} must be finite; got {raw_vertex!r}"
            )
        vertices.append([y, x])
    if len(vertices) < 2:
        raise ValueError("--line-yx needs at least two y,x vertices")
    return vertices


def _parse_roi_argument(spec: str) -> Any:
    """Parse one ``--roi`` value: two corners make a rectangle, more a polygon."""
    vertices: list[list[float]] = []
    for index, raw_vertex in enumerate(spec.split(";"), start=1):
        parts = [part.strip() for part in raw_vertex.split(",")]
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"--roi vertex {index} must be y,x; got {raw_vertex!r}")
        try:
            y, x = (float(part) for part in parts)
        except ValueError:
            raise ValueError(
                f"--roi vertex {index} must contain numbers; got {raw_vertex!r}"
            ) from None
        if not np.isfinite(y) or not np.isfinite(x):
            raise ValueError(f"--roi vertex {index} must be finite; got {raw_vertex!r}")
        vertices.append([y, x])
    if len(vertices) < 2:
        raise ValueError(
            "--roi needs two corners y0,x0;y1,x1 for a rectangle, or three or more "
            "y,x vertices for a polygon"
        )
    if len(vertices) == 2:
        (y0, x0), (y1, x1) = vertices
        return (y0, x0, y1, x1)
    return vertices


def _parse_positive_csv(spec: str, label: str) -> tuple[float, ...]:
    parts = [part.strip() for part in spec.split(",")]
    if not parts or any(not part for part in parts):
        raise ValueError(f"{label} must be comma-separated positive numbers")
    try:
        values = tuple(float(part) for part in parts)
    except ValueError:
        raise ValueError(
            f"{label} must be comma-separated positive numbers; got {spec!r}"
        ) from None
    if any(not np.isfinite(value) or value <= 0 for value in values):
        raise ValueError(f"{label} values must be positive and finite")
    return values


def _parse_threshold(spec: Optional[str]) -> Any:
    if spec is None:
        return None
    stripped = spec.strip()
    try:
        value = float(stripped)
    except ValueError:
        return stripped
    if not np.isfinite(value):
        raise ValueError("--ridge-threshold must be finite")
    return value


_KNOWN_AXIS_CALIBRATION = frozenset({"provided", "metadata", "user"})
_AXIS_CALIBRATION_VALUES = _KNOWN_AXIS_CALIBRATION | {"assumed", "unknown"}


def _axis_calibration_status(result: Result) -> tuple[str, str]:
    """Most precise per-axis provenance available on a completed result."""
    fallback_px, fallback_dt = _calibration_axis_status(result.calib)
    no_calibration = any(flag.code == "no_calibration" for flag in result.flags)
    px = result.qc.get(
        "pixel_size_calibration",
        "unknown" if no_calibration else fallback_px,
    )
    dt = result.qc.get(
        "frame_interval_calibration",
        "unknown" if no_calibration else fallback_dt,
    )
    return (
        str(px) if px in _AXIS_CALIBRATION_VALUES else "unknown",
        str(dt) if dt in _AXIS_CALIBRATION_VALUES else "unknown",
    )


def _result_trust(result: Result, written_qc: Mapping[str, Any]) -> dict[str, Any]:
    """``qc.trust`` as the written result holds it, from the shared rule.

    Every surface reads this block; none decides trust for itself. A result
    built without QC, or read from a file written before ``qc.trust`` existed,
    gets the block from :func:`mtrack.trust.trust_for_result`, the same rule.
    """
    from .trust import current_trust_block, trust_for_result  # noqa: PLC0415

    current = current_trust_block(written_qc)
    if current is not None:
        return current
    return trust_for_result(result)


def _growth_rate_label(result: Result) -> str:
    """Name the fitted rate for the feature the run tracked."""
    contract = result.params.get("measurement_contract")
    mode = contract.get("marker_mode") if isinstance(contract, Mapping) else None
    if mode == "comet":
        return "growth rate (fitted EB-comet segments)"
    if mode == "labelled_tip":
        return "growth rate (fitted labelled-tip growth segments)"
    return "growth rate (fitted growth segments)"


def _written_summary_and_qc(result: Result) -> tuple[dict[str, Any], dict[str, Any]]:
    """The summary and QC blocks as the result writer emits them.

    The writer withholds physical claims whose calibration axis is unknown,
    and replaces the verdict on such a run. Printing the in-memory verdict
    would show text the written file does not contain.
    """
    from .io import _sanitised_summary_and_qc  # noqa: PLC0415

    qc = dict(result.qc)
    qc["flags"] = [f.to_dict() if isinstance(f, Flag) else dict(f) for f in result.flags]
    return _sanitised_summary_and_qc(result, qc)


def _growth_rate_line(
    result: Result, growth_trust: Mapping[str, Any], summary: Mapping[str, Any]
) -> str:
    """The fitted growth rate with its spread and both counts, or its status.

    Every value is read from ``summary.growth_rate_um_min`` as written;
    nothing is recomputed. ``n`` there counts segments, so the track count
    comes from ``n_tracks_contributing`` and is printed first. Whether the
    number is printed at all is ``qc.trust.growth_rate.status``: a withheld
    rate stays in the file and is not printed here.
    """
    label = _growth_rate_label(result)
    status = growth_trust.get("status")
    if status == "withheld":
        return f"{label}: withheld"
    growth = summary.get("growth_rate_um_min")
    median = growth.get("median") if isinstance(growth, Mapping) else None
    if (
        status == "not_measured"
        or not isinstance(median, (int, float))
        or not np.isfinite(median)
    ):
        return f"{label}: not measured"
    text = f"{label}: median {median:.2f} µm/min"
    iqr = growth.get("iqr")
    if (
        isinstance(iqr, (list, tuple))
        and len(iqr) == 2
        and all(isinstance(v, (int, float)) and np.isfinite(v) for v in iqr)
    ):
        text += f", IQR {iqr[0]:.2f}-{iqr[1]:.2f}"
    n_tracks = growth.get("n_tracks_contributing")
    n_segments = growth.get("n")
    if isinstance(n_tracks, int) and not isinstance(n_tracks, bool):
        text += f", n = {n_tracks} tracks"
        if isinstance(n_segments, int) and not isinstance(n_segments, bool):
            text += f" ({n_segments} segments)"
    elif isinstance(n_segments, int) and not isinstance(n_segments, bool):
        text += f", n = {n_segments} segments"
    return text


#: How ``mtrack.trust`` writes each status inside a trust line.
_STATUS_WORDS = {
    "usable": "usable",
    "usable_with_caveats": "usable with caveats",
    "withheld": "withheld",
    "not_measured": "not measured",
}


def _split_trust_line(
    entry: Mapping[str, Any],
) -> Optional[tuple[str, str, Optional[str], str]]:
    """``(name, status words, value phrase, reason)`` of a stored trust line.

    ``mtrack.trust`` writes every line as "Name status: reason.", "Name
    usable: value." or "Name usable with caveats: value; caveat.". The reason
    is empty for a usable quantity. The value phrase is None
    for a withheld or unmeasured quantity. None when the line has another
    shape, so the caller prints it whole and loses nothing.
    """
    status = entry.get("status")
    line = entry.get("line")
    words = _STATUS_WORDS.get(str(status))
    if words is None or not isinstance(line, str):
        return None
    name, separator, rest = line.strip().partition(f" {words}: ")
    if not separator or not name or not rest:
        return None
    rest = rest[:-1] if rest.endswith(".") else rest
    if status in ("usable", "usable_with_caveats"):
        phrase, separator, reason = rest.partition("; ")
        if status == "usable" and not separator and phrase:
            return name, words, phrase, ""
        if not separator or not phrase or not reason:
            return None
        return name, words, phrase, reason
    return name, words, None, rest


def _overlay_pointer(
    message: str,
    html_path: Optional[str],
    *,
    phrase: str = "detection overlay",
) -> str:
    """Where the overlay a printed message names is, or nothing.

    The stored text (a QC flag message, or the note `mtrack suggest` measures)
    stays as written; only the printed copy gains the location, because a
    terminal reader has no page open. ``phrase`` is the name the text uses.
    """
    if phrase not in message.lower():
        return ""
    where = html_path or "the review page that mtrack track --html PAGE.html writes"
    return f" (The {phrase} is the Detections layer of {where}.)"


def _flag_groups(
    flags: Sequence[Mapping[str, Any]], trust: Mapping[str, Any]
) -> list[tuple[str, list[Mapping[str, Any]]]]:
    """Flags grouped by what they affect (``mtrack.trust.FLAG_EFFECTS``), in result order."""
    from .trust import FLAG_EFFECTS  # noqa: PLC0415

    routine = set(trust.get("routine_notes") or [])
    growth: list[Mapping[str, Any]] = []
    events: list[Mapping[str, Any]] = []
    notes: list[Mapping[str, Any]] = []
    for flag in flags:
        code = str(flag.get("code", ""))
        effects = FLAG_EFFECTS.get(code)
        if code in routine:
            notes.append(flag)
        elif effects is None:
            (growth if str(flag.get("level")) in ("warn", "error") else notes).append(flag)
        elif effects.get("growth_rate") is not None:
            growth.append(flag)
        elif effects.get("event_rates") is not None:
            events.append(flag)
        else:
            notes.append(flag)
    return [
        ("flags that affect the growth rate:", growth),
        ("flags that affect only the event rates:", events),
        ("routine notes (they change no reported number):", notes),
    ]


#: The label column of the printed result block, and the line width the
#: default output keeps to for ordinary inputs.
_LABEL_WIDTH = 14
_REPORT_WIDTH = 100
#: Joins a status to its value so a wrapped row never splits the status.
_NBSP = " "


def _row(
    label: str,
    text: str,
    *,
    indent: Optional[int] = None,
    label_text: Optional[str] = None,
) -> list[str]:
    """``label`` in the label column, then ``text`` wrapped beneath it.

    ``label_text`` replaces the padded label as the first line's prefix.
    """
    import textwrap  # noqa: PLC0415

    pad = " " * (_LABEL_WIDTH if indent is None else indent)
    head = label.ljust(_LABEL_WIDTH) if label else pad
    if label_text is not None:
        head = label_text
    wrapped = textwrap.wrap(
        text,
        width=_REPORT_WIDTH,
        initial_indent=head,
        subsequent_indent=pad,
        break_long_words=False,
        break_on_hyphens=False,
    )
    return [line.replace(_NBSP, " ") for line in wrapped] or [head.rstrip()]


def _status_tail(entry: Mapping[str, Any]) -> str:
    """`` · usable`` or `` · usable with caveats``, kept on one line."""
    words = _STATUS_WORDS.get(str(entry.get("status")), str(entry.get("status")))
    return " · " + words.replace(" ", _NBSP)


def _growth_value_text(summary: Mapping[str, Any]) -> Optional[str]:
    """``14.87 µm/min · IQR 13.12–15.64 · 24 segments in 23 tracks`` from the summary."""
    growth = summary.get("growth_rate_um_min")
    median = growth.get("median") if isinstance(growth, Mapping) else None
    if not isinstance(median, (int, float)) or isinstance(median, bool) or not np.isfinite(median):
        return None
    text = f"{median:.2f} µm/min"
    iqr = growth.get("iqr")
    if (
        isinstance(iqr, (list, tuple))
        and len(iqr) == 2
        and all(isinstance(v, (int, float)) and np.isfinite(v) for v in iqr)
    ):
        text += f" · IQR {iqr[0]:.2f}–{iqr[1]:.2f}"
    n_tracks = growth.get("n_tracks_contributing")
    n_segments = growth.get("n")
    has_tracks = isinstance(n_tracks, int) and not isinstance(n_tracks, bool)
    has_segments = isinstance(n_segments, int) and not isinstance(n_segments, bool)
    if has_tracks and has_segments:
        text += f" · {n_segments} segments in {n_tracks} tracks"
    elif has_tracks:
        text += f" · {n_tracks} tracks"
    elif has_segments:
        text += f" · {n_segments} segments"
    return text


def _growth_value_with_error(
    text: Optional[str],
    qc: Mapping[str, Any],
    summary: Mapping[str, Any],
    caveats: Sequence[Mapping[str, Any]],
) -> Optional[str]:
    """The growth value with its expected error beside the median, as the trust line states it.

    ``caveats`` are the growth rate's trust caveats: one that names an input
    the simulation does not cover leaves the row without an error, as the
    trust line has none. The range over the varied settings stays in the trust
    line (``--verbose``, the result file and the connector reply), so the row
    keeps one line.
    """
    if text is None:
        return None
    from .trust import stated_error_percent  # noqa: PLC0415

    error = stated_error_percent(qc, summary, caveats)
    if error is not None:
        median, unit, rest = text.partition(" µm/min")
        text = f"{median}{unit} ±{error:g}%{rest}"
    return text


def _event_value_text(
    result: Result, summary: Mapping[str, Any], qc: Mapping[str, Any]
) -> Optional[str]:
    """The event rates as ``7.16 stop being tracked per min of growth after a comet's fifth detection (1,062 endings) · ...``.

    The values and their three-significant-figure form are the ones
    ``mtrack.trust`` puts in the trust line, read from the written summary.
    """
    from .trust import _comet_mode, _event_value, _fmt_rate, ending_rate_unit  # noqa: PLC0415

    value = _event_value(summary)
    if value is None:
        return None
    comet = _comet_mode(qc, summary, result.params)
    parts: list[str] = []
    if comet is True:
        unit = ending_rate_unit(value)
        if unit != "per min of tracked growth" and "unexplained" in value:
            # Comets that stop being tracked, per minute of growth after the
            # detection that made each track count (the edge-excluded rate
            # has the same exposure); back-gap reappearances over all
            # tracked growth.
            parts.append(f"{_fmt_rate(value['unexplained'])} stop being tracked {unit}")
            if value.get("interior") is not None:
                parts.append(f"{_fmt_rate(value['interior'])} without edge endings")
            if "backgap" in value:
                parts.append(
                    f"{_fmt_rate(value['backgap'])} back-gap reappearances per min of tracked growth"
                )
        else:
            # A result without a risk set: both counts over all tracked growth.
            if "unexplained" in value:
                parts.append(f"{_fmt_rate(value['unexplained'])} stop being tracked")
            if "backgap" in value:
                parts.append(f"{_fmt_rate(value['backgap'])} back-gap reappearances")
            if not parts:
                return None
            parts[-1] += " /min"
            if value.get("interior") is not None:
                parts.append(f"{_fmt_rate(value['interior'])} without edge endings")
        # The sampling ceiling follows.
        ceiling = qc.get("catastrophe_sampling_ceiling_per_min")
        if isinstance(ceiling, (int, float)) and np.isfinite(ceiling):
            parts.append(f"resolvable up to {_fmt_rate(ceiling)}")
        return " · ".join(parts)
    if "point" in value:
        parts.append(f"catastrophe {_fmt_rate(value['point'])} /min of growth")
    elif "unexplained" in value:
        parts.append(f"growth terminations {_fmt_rate(value['unexplained'])} /min of growth")
    if "rescue" in value:
        parts.append(f"rescue {_fmt_rate(value['rescue'])} /min of shrinkage")
    return " · ".join(parts) or None


def _trust_reason(entry: Mapping[str, Any]) -> Optional[str]:
    """The reason a withheld or unmeasured quantity's trust line gives."""
    parts = _split_trust_line(entry)
    return parts[3] if parts is not None and parts[2] is None else None


def _track_speed_px_rows(result: Result) -> list[str]:
    """``track speed   1.93 px/frame ...`` for a run without calibration."""
    speed = result.summary.get("track_speed_px_per_frame")
    if not isinstance(speed, Mapping) or not isinstance(speed.get("median"), (int, float)):
        return []
    missing = [
        name
        for name, key in (
            ("pixel size", "pixel_size_calibration"),
            ("frame interval", "frame_interval_calibration"),
        )
        if result.qc.get(key) in {"assumed", "unknown"}
        or getattr(result.calib, key.replace("_calibration", "_source"), None) in {"assumed", "unknown"}
    ]
    text = f"{speed['median']:.2f} px/frame net"
    iqr = speed.get("iqr")
    if isinstance(iqr, (list, tuple)) and len(iqr) == 2:
        text += f" · IQR {iqr[0]:.2f}–{iqr[1]:.2f}"
    text += f" · {speed.get('n_tracks', 0)} tracks"
    if missing:
        text += f" · µm/min needs the {' and '.join(missing)}"
    return _row("track speed", text)


def _quantity_rows(
    label: str,
    entry: Mapping[str, Any],
    value: Optional[str],
    *,
    same_reason_as: Optional[str] = None,
) -> list[str]:
    """One row for a quantity: its value and status, or the status and why.

    The value is printed only when ``qc.trust`` calls the quantity usable;
    a withheld or unmeasured quantity prints its status and the reason from
    its trust line, and a reason already printed for another quantity is
    named, not repeated. A trust line of another shape gives the status alone:
    a line this function cannot read cannot be checked for the number it must
    not print.
    """
    status = str(entry.get("status", ""))
    if status in ("usable", "usable_with_caveats") and value is not None:
        return _row(label, value + _status_tail(entry))
    reason = _trust_reason(entry)
    words = _STATUS_WORDS.get(status, status.replace("_", " ") or "status unknown")
    if reason is None:
        return _row(label, words)
    if same_reason_as is not None and reason == same_reason_as:
        return _row(label, f"{words}: same reason")
    blocking = [r for r in entry.get("blocking") or [] if isinstance(r, Mapping)]
    code = f" ({blocking[0].get('code')})" if status == "withheld" and blocking else ""
    stop = "" if reason.endswith((".", "?", "!")) else "."
    return _row(label, f"{words}{code}: {reason}{stop}")


def _summarise(
    result: Result,
    *,
    html_path: Optional[str] = None,
    curated: bool = False,
    verbose: bool = False,
    check_command: Optional[Callable[[float], str]] = None,
    event_row: bool = True,
) -> str:
    """Print the movie and calibration, the growth and event rates with their trust
    status, then tracking counts, QC codes and the next step. Print each rate once and
    include the full flags that block or qualify growth. ``verbose`` adds detail
    lines, trust lines, all flag messages and the verdict.

    ``check_command`` gives the ``mtrack check`` command at the selected linking
    distance. ``html_path`` lets a flag name the detection overlay. A curated result
    reports kept and rejected tracks and the count analysed before curation.
    """
    from .trust import flag_opening  # noqa: PLC0415

    calib = result.calib
    s = reportable_summary(result)
    src = result.source
    px_status, dt_status = _axis_calibration_status(result)
    px_known = px_status in _KNOWN_AXIS_CALIBRATION
    dt_known = dt_status in _KNOWN_AXIS_CALIBRATION
    px_value = f"{calib.pixel_size_um:g} µm/px" if px_known else "pixel size unknown"
    dt_value = f"{calib.frame_interval_s:g} s/frame" if dt_known else "frame interval unknown"
    if px_status == dt_status:
        calibration_text = f"{px_value} · {dt_value} ({px_status})"
    else:
        calibration_text = f"{px_value} ({px_status}) · {dt_value} ({dt_status})"
    head = [
        src.filename or "<array>",
        f"{src.n_frames} frames",
        f"{src.height_px}x{src.width_px} px",
    ]
    if src.channel not in (None, 0):
        head.append(f"channel {src.channel}")
    resample = ((result.params or {}).get("load") or {}).get("pixel_resample")
    if resample:
        head[2] += (
            f" (square pixels: {resample['axis']} resampled "
            f"{resample['factor']:.4g}x, linear)"
        )
    lines: list[str] = [" · ".join(head + [calibration_text]), ""]
    link_record = result.params.get("link") if isinstance(result.params, Mapping) else None
    if isinstance(link_record, Mapping) and link_record.get("source") == "external":
        tracker_name = (link_record.get("tracker") or {}).get("name") or "another tool"
        tracks_file = link_record.get("tracks_file") or {}
        check = ((result.params.get("detect") or {}).get("position_check") or {})
        signal = check.get("signal_as_given")
        lines[-1:-1] = [
            f"EXTERNAL TRACKS: {tracker_name} {tracks_file.get('sha256', '')[:16]}"
            + (f" · signal at points {signal:.1f} noise units" if signal is not None else "")
        ]

    written_summary, written_qc = _written_summary_and_qc(result)
    trust = _result_trust(result, written_qc)
    growth_trust = trust.get("growth_rate") or {}
    event_trust = trust.get("event_rates") or {}
    # The flags as the result file holds them: on a run with an unknown
    # calibration axis the writer drops the dynamics flags and withholds prose
    # that quotes an unestablished unit, so the in-memory list would differ.
    written_flags = [
        flag for flag in written_qc.get("flags") or [] if isinstance(flag, Mapping)
    ]
    growth_flags, event_flags, notes = (group for _h, group in _flag_groups(written_flags, trust))

    def full_form(flag: Mapping[str, Any], *, whole: bool) -> list[str]:
        text = str(flag.get("message", ""))
        shown = text if whole else flag_opening(text)
        level = str(flag.get("level", "")).upper()
        # A note, or what curation did, reads as its sentence: no tag, no code.
        plain = level == "INFO" or flag.get("code") in ("human_curated", "assistant_edits_unreviewed")
        tag = "" if plain else f"[{level}] {flag.get('code', '')}: "
        return _row(
            "",
            f"{tag}{shown}{_overlay_pointer(shown, html_path)}",
            indent=_LABEL_WIDTH + 2,
        )

    lines.extend(
        _quantity_rows(
            "growth rate", growth_trust,
            _growth_value_with_error(
                _growth_value_text(written_summary), written_qc, written_summary,
                growth_trust.get("caveats") or [],
            ),
        )
    )
    blocking = [r for r in growth_trust.get("blocking") or [] if isinstance(r, Mapping)]
    named = (
        str(blocking[0].get("code"))
        if growth_trust.get("status") == "withheld" and blocking and _trust_reason(growth_trust)
        else None
    )
    for flag in growth_flags:
        if (
            curated
            and flag.get("code") == "dynamics_stale_after_curation"
            and flag_opening(str(flag.get("message", ""))).rstrip(".").lower()
            in str(growth_trust.get("line", "")).lower()
        ):
            continue  # The growth row already gives this curation failure once.
        if str(flag.get("code", "")) != named:
            lines.extend(full_form(flag, whole=False))
    lines.extend(_track_speed_px_rows(result))
    growth_reason = _trust_reason(growth_trust)
    # ``event_row=False``: the biology table printed above already gives this
    # number as "Comet disappearance", so the row keeps its status and drops
    # the number rather than print it under two names.
    lines.extend(
        _quantity_rows(
            "event rates",
            event_trust,
            _event_value_text(result, written_summary, written_qc) if event_row else None,
            same_reason_as=growth_reason,
        )
    )

    path_median = s.get("median_path_speed_um_min", s.get("median_speed_um_min"))
    path_report = result.qc.get("path_speed_report")
    path_speed_assessed = isinstance(path_report, dict) or (
        "median_speed_um_min" in result.qc
    )
    # The path speed is a fallback for a run with no fitted rate. When the rate
    # is withheld, the trust line already says why, and the path speed rests on
    # the same tracks.
    if growth_trust.get("status") == "not_measured" and path_median is not None:
        text = f"median {path_median:.2f} µm/min"
        if not path_speed_assessed:
            text += " (raw; QC not assessed)"
        elif isinstance(path_report, dict):
            eligible = path_report.get("n_tracks_eligible")
            considered = path_report.get("n_tracks_considered")
            excluded = path_report.get("n_tracks_excluded")
            unavailable = path_report.get("n_tracks_unavailable")
            if all(
                isinstance(value, int) and not isinstance(value, bool)
                for value in (eligible, considered, excluded, unavailable)
            ):
                text += (
                    f" ({eligible}/{considered} tracks QC-eligible; "
                    f"{excluded} excluded, {unavailable} unavailable)"
                )
        lines.extend(_row("path speed", text + " · noise-sensitive; not growth rate"))

    contract = result.params.get("measurement_contract")
    marker = contract.get("marker_mode") if isinstance(contract, Mapping) else None
    tracking = {"comet": ["EB comets"], "labelled_tip": ["labelled tips"]}.get(str(marker), [])
    marker_inference = result.params.get("marker_inference")
    if isinstance(marker_inference, Mapping) and marker == "comet":
        tracking = [_marker_assumption_text(marker_inference)]
    tracking.append(f"{s.get('n_detections', 0)} detections")
    curation_block = result.qc.get("curation")
    if curated and isinstance(curation_block, Mapping):
        tracking.append(
            f"{s.get('n_tracks_analysed', 0)} analysed tracks kept, "
            f"{curation_block.get('n_rejected', 0)} rejected of "
            f"{curation_block.get('n_tracks_before', 0)} analysed before curation"
        )
    else:
        tracking.append(
            f"{s.get('n_tracks', 0)} linked tracks, {s.get('n_tracks_analysed', 0)} analysed"
        )
    gate = result.qc.get("linking_distance_px")
    if gate:
        tracking.append(f"linking {gate:.2f} px")
    lines.extend(_row("tracking", " · ".join(tracking)))
    axes_inference = result.params.get("axes_inference")
    if isinstance(axes_inference, Mapping) and axes_inference.get("axis") == "T":
        lines.extend(_row(
            "axes",
            f"planes read as time ({axes_inference.get('basis')}); pass --axes ZYX if they are z slices",
        ))

    detect_record = result.params.get("detect") or {}
    if detect_record.get("source") == "external":
        detector_info = detect_record.get("detector") or {}
        label = " ".join(
            str(part)
            for part in (detector_info.get("name"), detector_info.get("version"))
            if part
        )
        lines.extend(
            _row(
                "detections",
                f"supplied by {label or 'an external detector'}; mtrack's detector did not run",
            )
        )
    region = result.summary.get("analysis_region")
    if isinstance(region, Mapping):
        fraction = region.get("fraction_of_field")
        area = region.get("area_px2")
        n_polygons = region.get("n_polygons")
        parts = []
        if isinstance(n_polygons, int):
            parts.append(f"{n_polygons} shape(s)")
        if isinstance(area, (int, float)):
            parts.append(f"{area:.0f} px^2")
        parts.append(
            f"{fraction * 100:.1f}% of the field"
            if isinstance(fraction, (int, float))
            else "fraction of the field unknown"
        )
        lines.extend(_row("region", " · ".join(parts)))

    def codes(group: Sequence[Mapping[str, Any]]) -> str:
        return " · ".join(str(flag.get("code", "")) for flag in group)

    if event_flags:
        lines.extend(_row("event flags", codes(event_flags)))
    if notes:
        lines.extend(_row("notes", codes(notes)))
    verdict = written_qc.get("verdict")
    has_verdict = isinstance(verdict, str) and bool(verdict.strip())
    # A full flag message can name the number its status withholds (the
    # sampling-ceiling flag quotes the event rate, implausible_speed the
    # median), so beside a withheld quantity every flag is its opening
    # sentence, as in the connector's replies. A quantity that was not
    # measured has no value to name.
    numbers_hidden = any(
        entry.get("status") not in ("usable", "usable_with_caveats", "not_measured")
        for entry in (growth_trust, event_trust)
    )
    if not verbose and (written_flags or has_verdict):
        lines.extend(_row(
            "",
            "(--verbose prints each flag's opening sentence and the QC verdict)"
            if numbers_hidden
            else "(--verbose prints every flag in full and the QC verdict)",
        ))

    failed_stages: list[str] = []
    for detail in result.params.get("stages_skipped_detail", []):
        if not isinstance(detail, Mapping):
            continue
        if detail.get("reason") not in {
            "import_failed",
            "missing_attribute",
            "raised",
        }:
            continue
        stage = str(detail.get("stage", "unknown"))
        reason = str(detail["reason"])
        exception_type = detail.get("exception_type")
        suffix = f" {exception_type}" if exception_type else ""
        failed_stages.append(f"{stage} ({reason}{suffix})")
    if failed_stages:
        lines.append(f"optional stages failed: {', '.join(failed_stages)}")
    if result.params.get("stages_skipped"):
        lines.append(f"stages skipped: {', '.join(result.params['stages_skipped'])}")

    if verbose:
        lines.append("")
        lines.append("details:")
        detail = [f"channel {src.channel}"]
        detail.append(
            (f"{calib.pixel_size_um:g} µm/px" if px_known else "pixel size unknown")
            + f" ({px_status}); "
            + (f"{calib.frame_interval_s:g} s/frame" if dt_known else "frame interval unknown")
            + f" ({dt_status})"
        )
        lines.append("  " + " · ".join(detail))
        lines.append(f"  {_growth_rate_label(result)}")
        for entry in (growth_trust, event_trust) if event_row else (growth_trust,):
            # Only a line of the shape mtrack.trust writes: see _quantity_rows.
            if isinstance(entry.get("line"), str) and _split_trust_line(entry) is not None:
                lines.append(f"  {entry['line']}")
        duration = s.get("mean_track_duration_s")
        counts = f"  tracks analysed: >= {s.get('min_track_length_frames', 0)} frames"
        if duration is not None and dt_known:
            counts += f"; mean track duration: {duration:.1f} s"
        lines.append(counts)
        if gate:
            gate_line = f"  linking distance: {gate:.2f} px"
            gate_um = result.qc.get("linking_distance_um")
            if px_known and isinstance(gate_um, (int, float)) and np.isfinite(gate_um):
                gate_line += f" ({gate_um:.3f} µm)"
            expected = result.qc.get("expected_step_px_at_20um_min")
            if (
                px_known
                and dt_known
                and isinstance(expected, (int, float))
                and np.isfinite(expected)
            ):
                gate_line += f"; a comet at 20 µm/min moves {expected:.2f} px/frame"
            lines.append(gate_line)
        for heading, group in _flag_groups(written_flags, trust):
            if not group:
                continue
            lines.append(heading)
            for flag in group:
                level = str(flag.get("level", ""))
                code = str(flag.get("code", ""))
                text = str(flag.get("message", ""))
                if numbers_hidden:
                    text = flag_opening(text)
                lines.append(
                    f"  [{level.upper()}] {code}: {text}{_overlay_pointer(text, html_path)}"
                )
        if numbers_hidden and written_flags:
            lines.append("full flag messages: qc.flags in the result file")
        if has_verdict:
            lines.append(f"verdict: {verdict.strip()}")

    lines.append("")
    from .trust import step_with_reason  # noqa: PLC0415

    step = step_with_reason(str(growth_trust["next_step"]), growth_trust.get("caveats") or [])
    command = _pasteable_check(step, check_command)
    if command is not None:
        # One unwrapped line, so it pastes as one command.
        lines.append(f"next: {command}")
    else:
        lines.extend(_row("", step, indent=6, label_text="next: "))
    if check_command is not None and command is None and not curated:
        from .trust import advised_linking_px, supplied_detector  # noqa: PLC0415

        # Spots from another tool: the next step checks the spots before any
        # distance (mtrack.trust.SUPPLIED_SPOTS_NEXT_STEP).
        distance = None if supplied_detector(result.qc) else advised_linking_px(result.qc, trust)
        if distance is not None:
            lines.extend(_row("", check_command(distance), indent=7, label_text="check: "))
    return "\n".join(lines)


def _segment_counts(record: Mapping[str, Any], summary: Mapping[str, Any]) -> str:
    """``1224 segments in 1147 of 1373 tracks``, or ``110 segments, 109 tracks``
    when the rate uses every analysed track (:func:`mtrack.trust.segment_counts_phrase`)."""
    from .trust import segment_counts_phrase  # noqa: PLC0415

    n_segments, n_tracks = record.get("n"), record.get("n_tracks_contributing")
    analysed = summary.get("n_tracks_analysed")
    if isinstance(analysed, int) and analysed > n_tracks:
        return segment_counts_phrase(n_segments, n_tracks, analysed)
    return f"{n_segments} segments, {n_tracks} tracks"


def _comet_rate_unit(summary: Mapping[str, Any]) -> str:
    """``per min of growth after a comet's fifth detection (1,062 endings)``.

    Built from the written summary's risk set each time it is printed, so a
    result saved before this wording prints it too
    (:func:`mtrack.dynamics.ending_rate_unit`).
    """
    from .trust import _event_value, ending_rate_unit  # noqa: PLC0415

    return ending_rate_unit(_event_value(summary) or {})


#: Biology rows in the short reply. The full table prints with --verbose.
_SHORT_ROWS = ("comet_disappearance", "growth_away_from_body")


def _line_caveat(caveats: Sequence[Mapping[str, Any]], reason: str) -> str:
    """The growth caveat for line 1 of the short reply.

    The trust line prints the first of the block's caveats, whose reason may
    hold two parts: the caveat, then advice ("this run covers only the region
    of interest; divide per-area values by its area"). Line 1 keeps the first
    part. ``reason`` is the trust line after its value phrase; when it does
    not contain the first caveat's reason (a stored line written another
    way), line 1 takes the last clause of ``reason``.
    """
    from .trust import _clause, _lower_first  # noqa: PLC0415

    if caveats:
        printed = _lower_first(_clause(str(caveats[0].get("reason", ""))))
        if printed and printed in reason:
            return printed.split("; ")[0]
    return reason.split(" (+")[0].split("; ")[-1]


def _short_reply(
    result: Result,
    biology_doc: Optional[Mapping[str, Any]] = None,
    args: Optional[argparse.Namespace] = None,
) -> str:
    """The default ``mtrack track`` reply: the answer first, at most 60 words.

    Line 1 is the growth rate with its expected error, status and counts (or,
    without calibration, the speed in px/frame and what is missing). Then the
    z or channel line, the comet disappearance rate, the share growing away
    from the cell body when measured, the marker and who chose it, and
    one Next line. Each number has one decimal and one name. ``--verbose``
    prints the full table, every flag and the trust lines.
    """
    from .trust import stated_error_percent  # noqa: PLC0415

    written_summary, written_qc = _written_summary_and_qc(result)
    trust = _result_trust(result, written_qc)
    growth = trust.get("growth_rate") or {}
    events = trust.get("event_rates") or {}
    growth_caveats = [r for r in growth.get("caveats") or [] if isinstance(r, Mapping)]

    def status_words(entry: Mapping[str, Any]) -> str:
        status = str(entry.get("status", ""))
        return _STATUS_WORDS.get(status, status.replace("_", " ") or "status unknown")

    lines: list[str] = []
    record = written_summary.get("growth_rate_um_min")
    median = record.get("median") if isinstance(record, Mapping) else None
    usable = growth.get("status") in ("usable", "usable_with_caveats")
    px_status, dt_status = _axis_calibration_status(result)
    missing = [
        (name, flag)
        for name, flag, status in (
            ("pixel size", "--pixel-size-um", px_status),
            ("frame interval", "--frame-interval-s", dt_status),
        )
        if status not in _KNOWN_AXIS_CALIBRATION
    ]
    speed = result.summary.get("track_speed_px_per_frame")
    # What else stops the rate besides the missing calibration: a px/frame
    # speed is a measurement only when the spots are comets that move like
    # comets, so it is printed only when calibration is all that is missing.
    calibration_codes = {"pixel_size_unknown", "frame_interval_unknown"}
    other_blocking = [
        r for r in growth.get("blocking") or []
        if isinstance(r, Mapping) and r.get("code") not in calibration_codes
    ]
    faint = next((r for r in growth_caveats if r.get("code") == "low_snr"), None)
    snr = written_qc.get("mean_snr")
    next_override: Optional[str] = None
    if usable and isinstance(median, (int, float)) and np.isfinite(median):
        # No error when a caveat names an input the simulation does not
        # cover: the trust line withholds it on those runs too.
        error = stated_error_percent(written_qc, written_summary, growth_caveats)
        first = f"Growth rate: {median:.1f} µm/min" + (f" ±{error:g}%" if error is not None else "")
        first += f", {status_words(growth)}"
        n_segments, n_tracks = record.get("n"), record.get("n_tracks_contributing")
        if isinstance(n_segments, int) and isinstance(n_tracks, int):
            first += f" ({_segment_counts(record, written_summary)})"
        parts = _split_trust_line(growth)
        if parts is not None and parts[3] and growth.get("status") == "usable_with_caveats":
            # The caveat only; the error and the range across settings stay
            # in --verbose.
            clause = _line_caveat(growth_caveats, parts[3])
            if len(clause.split()) <= 20:
                first += f"; {clause}"
        if error is None and "error" not in first:
            # Say the error is unknown, unless the caveat on the line says so.
            first += "; expected error unknown"
        lines.append(first + ".")
        track_speed_first = False
    elif missing and other_blocking:
        # Calibration is not the only problem: say what else is wrong first,
        # and print no speed (the spots may be noise or move unlike comets).
        # Faint spots alone only qualify a rate, so they add a clause here
        # but never take the speed away.
        from .trust import _clause, _lower_first  # noqa: PLC0415

        names = " and ".join(name for name, _flag in missing)
        reason = _lower_first(_clause(str(other_blocking[0].get("reason", ""))).partition("; ")[0])
        first = f"Growth rate withheld: {reason}; {names} also unknown."
        if faint is not None:
            level = f" (SNR {snr:.1f})" if isinstance(snr, (int, float)) else ""
            first += f" Spots are barely above the noise{level}."
        lines.append(first)
        track_speed_first = False
        # Calibration cannot help until the spots are comets that link.
        next_override = "check on the Detections layer of --html PAGE.html that the spots are comets."
    elif missing and isinstance(speed, Mapping) and isinstance(speed.get("median"), (int, float)):
        names = " and ".join(name for name, _flag in missing)
        flags = " and ".join(flag for _name, flag in missing)
        # The Next line's command carries the flags; without a command, line 1 names them.
        lines.append(
            f"Track speed: {speed['median']:.1f} px/frame ({speed.get('n_tracks', 0)} tracks); "
            f"{names} unknown" + (f": give {flags} for µm/min." if args is None else ".")
        )
        track_speed_first = True
    else:
        # Status and reason only: a line of another shape may name the
        # number its status withholds (as in _quantity_rows).
        reason = _trust_reason(growth)
        counts = ""
        if isinstance(record, Mapping) and isinstance(record.get("n"), int) and isinstance(record.get("n_tracks_contributing"), int):
            counts = f" ({_segment_counts(record, written_summary)})"
        lines.append(f"Growth rate {status_words(growth)}{counts}" + (f": {reason.rstrip('.')}." if reason else "."))
        track_speed_first = False

    # The growth rate's own status is on line 1 unless line 1 is the px/frame speed.
    withheld: list[str] = ["growth rate"] if track_speed_first and not usable else []
    unmeasured: list[str] = []
    rows = (biology_doc or {}).get("measurements") or {}
    if rows:
        for key in _SHORT_ROWS:
            entry = rows.get(key)
            if not isinstance(entry, Mapping):
                continue
            value = entry.get("value")
            # Direction from the cell body prints only when measured: a field
            # with no cell body has none, and the full table says why.
            if entry.get("withheld"):
                if key == "comet_disappearance":
                    withheld.append("comet disappearance rate")
                continue
            if not isinstance(value, (int, float)) or not np.isfinite(value):
                if key == "comet_disappearance":
                    unmeasured.append("comet disappearance rate")
                continue
            if key == "comet_disappearance":
                # The unit names the detection after which growth counts and
                # the endings counted, from the result's own risk set.
                text = f"Comet disappearance rate: {value:.1f} {_comet_rate_unit(written_summary)}"
            else:
                text = f"{value:.1f}% of growth segments in processes head away from the cell body"
            status = entry.get("status") or entry.get("trust")
            if key == "comet_disappearance":
                status = events.get("status") or status
            if isinstance(status, str):
                # The rate's unit ends in brackets, so its status follows a semicolon.
                text += "; " if key == "comet_disappearance" else ", "
                text += _STATUS_WORDS.get(status, status.replace('_', ' '))
                caveats = entry.get("caveats")
                if key == "comet_disappearance" and status == "usable_with_caveats":
                    parts = _split_trust_line(events)
                    clause = parts[3].split(" (+")[0].split("; ")[-1] if parts and parts[3] else ""
                    caveats = [clause] if clause else caveats
                if status == "usable_with_caveats" and isinstance(caveats, list) and caveats:
                    # One sentence of at most 20 words: a caveat that would
                    # run it longer stays in --verbose and the trust line.
                    longer = f"{text}: {caveats[0]}"
                    if sum(1 for word in longer.split() if re.search(r"[A-Za-z]", word)) <= 20:
                        text += f": {caveats[0]}"
            lines.append(f"{text}.")
    else:
        from .trust import _comet_mode, _event_value  # noqa: PLC0415

        value = _event_value(written_summary) or {}
        comet = _comet_mode(written_qc, written_summary, result.params) is True
        shown = (
            [("Comet disappearance rate", value.get("unexplained"), _comet_rate_unit(written_summary))]
            if comet else
            [("Catastrophe frequency", value.get("point", value.get("unexplained")), "per min of growth"),
             ("Rescue frequency", value.get("rescue"), "per min of shrinkage")]
        )
        name = "comet disappearance rate" if comet else "event rates"
        if events.get("status") in ("usable", "usable_with_caveats"):
            # Labelled tips: each frequency line carries the first caveat, so neither is quoted bare.
            caveats = events.get("caveats") or []
            why = ""
            if not comet and events.get("status") == "usable_with_caveats" and caveats:
                from .trust import _clause, _lower_first  # noqa: PLC0415

                why = ": " + _lower_first(_clause(str(caveats[0].get("reason", ""))))
            for label, number, unit in shown:
                if isinstance(number, (int, float)):
                    separator = "; " if comet else ", "
                    lines.append(f"{label}: {number:.1f} {unit}{separator}{status_words(events)}{why}.")
        elif events.get("status") == "withheld":
            withheld.append(name)
        elif events:
            unmeasured.append(name)
    if withheld and missing:
        # What stays is what the run printed above it: px/frame, px and frames.
        lines.append({
            ("pixel size", "frame interval"): "Pixels and frames only; µm and seconds need calibration.",
            ("pixel size",): "Distances in pixels only; µm needs calibration.",
            ("frame interval",): "Times in frames only; seconds need calibration.",
        }[tuple(name for name, _flag in missing)])
    elif withheld:
        lines.append("Withheld: " + ", ".join(withheld) + ".")
    if unmeasured:
        lines.append("Not measured: " + ", ".join(unmeasured) + ".")
    # What the tool decided about the input, once each, and the marker the
    # person named, so the reply always says what was tracked.
    contract = result.params.get("measurement_contract")
    marker_inference = result.params.get("marker_inference")
    named_marker = getattr(args, "marker_mode", None) if args is not None else None
    if isinstance(marker_inference, Mapping) and isinstance(contract, Mapping) and contract.get("marker_mode") == "comet":
        lines.append(
            "Marker: EB comets, judged from the image."
            if marker_inference.get("guess") == "comet"
            else f"Marker: {_marker_assumption_text(marker_inference)}."
        )
    elif isinstance(contract, Mapping) and named_marker in ("comet", "labelled_tip") and contract.get("marker_mode") == named_marker:
        name = "EB comets" if named_marker == "comet" else "labelled tips"
        lines.append(f"Marker: {name}, as you named it.")
    axes_inference = result.params.get("axes_inference")
    if isinstance(axes_inference, Mapping) and axes_inference.get("axis") == "T":
        lines.append(
            f"Axes: planes read as time ({axes_inference.get('basis')}); "
            "pass --axes ZYX if they are z slices."
        )
    region = result.summary.get("analysis_region")
    if isinstance(region, Mapping):
        fraction = region.get("fraction_of_field")
        lines.append(
            f"Region: {region.get('n_polygons')} shape(s)"
            + (f", {fraction * 100:.1f}% of the field." if isinstance(fraction, (int, float)) else ".")
        )
    detect_record = result.params.get("detect") or {}
    if detect_record.get("source") == "external":
        # Whose spots: this changes every number, so it follows line 1. The
        # version stays in the result file.
        info = detect_record.get("detector") or {}
        # The columns read under another name stay in the result file
        # (params.detect.columns_read_as), not in the reply.
        name = info.get('name') or 'another detector'
        withheld_here = _withheld_on_supplied_spots(lines[0]) if lines else None
        if withheld_here is not None:
            # The rate withheld on these spots: the cause, then the spots. The
            # distance tried and searched stay in the result file (qc.trust).
            lines[0], kinds = withheld_here
            lines.insert(1, f"{kinds[:1].upper()}{kinds[1:]} spots from {name} can cause this.")
        else:
            lines.insert(1, f"Spots from {name}, not mtrack's detector.")
    link_record = result.params.get("link") if isinstance(result.params, Mapping) else None
    if isinstance(link_record, Mapping) and link_record.get("source") == "external":
        name = (link_record.get("tracker") or {}).get("name") or "another tool"
        read_as = {c: n for c, n in ((link_record.get("tracks_read") or {}).get("columns_read_as") or {}).items()
                   if c.lower() != n}
        lines.append(f"Tracks supplied by {name}"
                     + (f"; read {', '.join(f'{c} as {n}' for c, n in read_as.items())}." if read_as else "."))
    failed = [
        str(detail.get("stage", "unknown"))
        for detail in result.params.get("stages_skipped_detail", [])
        if isinstance(detail, Mapping)
        and detail.get("reason") in {"import_failed", "missing_attribute", "raised"}
    ]
    if failed:
        lines.append(f"Stages that failed: {', '.join(failed)}.")
    step = next_override or growth.get("next_step")
    from .trust import SUPPLIED_SPOTS_NEXT_STEP, step_with_reason  # noqa: PLC0415

    if isinstance(step, str) and not next_override:
        step = step_with_reason(step, growth.get("caveats") or [])

    if step == SUPPLIED_SPOTS_NEXT_STEP:
        # What the test's outcome means stays in the result file (qc.trust).
        step = SUPPLIED_SPOTS_SHORT_STEP
    # Line 1 of a usable rate already holds the median, its error and its
    # counts, so its step here is the spread command; a withheld rate's step
    # says what to change.
    # With the run's own words, each next step is a command to paste, last on its line.
    every = (
        f"for each measurement's spread, run {_verbose_command_text(args)}"
        if args is not None else "--verbose prints every measurement with its spread."
    )
    command = _pasteable_check(step, (lambda d: _check_command_text(args, d)) if args is not None else None) if isinstance(step, str) else None
    if track_speed_first and args is not None:
        # Calibration is all that is missing, and --verbose alone withholds
        # every rate too: the command carries a blank for each missing value,
        # and the line says to replace them before running it.
        blanks = " and ".join(_CALIBRATION_BLANKS[flag] for _name, flag in missing)
        values = "values" if len(missing) > 1 else "value"
        lines.append(
            f"Next: For µm/min, replace {blanks} with your microscope's {values} "
            f"and run {_calibrate_command_text(args, missing)}"
        )
    elif isinstance(step, str) and step and not usable and not (
        track_speed_first and ("--pixel-size-um" in step or "--frame-interval-s" in step)
    ):
        # The flags print with --verbose, not above this line.
        step = step.replace("the flags above name", "the flags (--verbose) name").rstrip(".")
        lines.append(f"Next: {command}" if command else f"Next: {step[:1].upper()}{step[1:]}; {every}")
    else:
        lines.append(f"Next: {every[:1].upper()}{every[1:]}" if args is not None else f"Next: {every}")
    # Shorten the axes note when the reply exceeds 60 words.
    def words(text: str) -> int:
        return sum(1 for token in text.split() if any(ch.isalpha() for ch in token))

    if words("\n".join(lines)) > 60:
        lines = [
            "Axes: planes read as time; pass --axes ZYX if they are z slices." if line.startswith("Axes: ")
            else line
            for line in lines
        ]
    # What was done with the z planes and channels: second, before any number's detail.
    from .planes import stack_lines  # noqa: PLC0415

    lines[1:1] = stack_lines(result.params.get("load"))
    # Every sentence an assistant relays stays at or under 20 words; the
    # Next line is left whole, since it can carry a command to copy.
    lines = [line if line.startswith("Next: ") else _short_sentences(line) for line in lines]
    return "\n".join(lines)


#: The reply's next step after a rate withheld on another detector's spots.
SUPPLIED_SPOTS_SHORT_STEP = "track this movie with mtrack's own detector to test these spots."
#: A rate withheld on supplied spots: what line 1 keeps, and the kind of
#: spots to blame ("doubled or false" or "false or missing").
_SUPPLIED_WITHHELD = re.compile(
    r"^(?P<head>Growth rate withheld.*?)(?: at \d+(?:\.\d+)? px)?"
    r"(?:,? and no linking distance from \S+ to \S+ px gave a rate)?"
    r"; (?:supplied )?spots from .+?: (?P<kinds>doubled or false|false or missing) spots can cause this"
)


def _withheld_on_supplied_spots(line: str) -> Optional[tuple[str, str]]:
    """Line 1 without the distances, and the kind of spots, for a rate withheld on supplied spots."""
    match = _SUPPLIED_WITHHELD.match(line)
    if match is None:
        return None
    return match.group("head").rstrip(",") + ".", match.group("kinds")


#: Where a long line 1 breaks into sentences, in this order: between clauses,
#: before a second finding, after the counts in parentheses.
_SENTENCE_BREAKS = (r"; ", r", and (?=no |the |some )", r"(?<=\)): ")


def _short_sentences(line: str, limit: int = 20) -> str:
    """The same words as sentences of at most ``limit`` words, where the line has breaks.

    A line already within the limit is returned unchanged. Each clause after
    a break starts a sentence; clauses split at "; " rejoin while they fit.
    """
    def count(text: str) -> int:
        return len(text.split())

    sentences = re.split(r"(?<=\.)\s+(?=[A-Z])", line)
    if len(sentences) > 1:
        return " ".join(_short_sentences(sentence, limit) for sentence in sentences)
    if count(line) <= limit:
        return line
    body = line[:-1] if line.endswith(".") else line
    # (separator, clause) pairs; the first clause has no separator.
    pieces: list[tuple[str, str]] = [("", body)]
    for pattern in _SENTENCE_BREAKS:
        split: list[tuple[str, str]] = []
        for sep, clause in pieces:
            if count(clause) <= limit:
                split.append((sep, clause))
                continue
            parts = re.split(f"({pattern})", clause)
            split.append((sep, parts[0]))
            split.extend((parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2))
        pieces = split
    sentences: list[str] = []
    current = pieces[0][1]
    for sep, clause in pieces[1:]:
        if sep == "; " and count(current) + count(clause) <= limit:
            current += sep + clause
            continue
        sentences.append(current.rstrip(",;:") + ".")
        current = clause[:1].upper() + clause[1:]
    sentences.append(current + ".")
    return " ".join(sentences)


def _aliases(
    first: str | os.PathLike[str] | None,
    second: str | os.PathLike[str] | None,
) -> bool:
    """Return whether two paths identify the same destination.

    ``samefile`` detects existing hard links. ``realpath`` also covers
    non-existing destinations, symlinks whose target does not exist, relative
    paths, and ``..`` components.
    """
    if not first or not second:
        return False
    first_path = os.path.abspath(os.path.expanduser(os.fspath(first)))
    second_path = os.path.abspath(os.path.expanduser(os.fspath(second)))
    try:
        if os.path.samefile(first_path, second_path):
            return True
    except OSError:
        pass
    return os.path.normcase(os.path.realpath(first_path)) == os.path.normcase(
        os.path.realpath(second_path)
    )


def _columns_guide_path(prefix: str | os.PathLike[str]) -> Path:
    """``PREFIX_columns.txt``, which ``write_csv`` writes beside the CSVs."""
    path = Path(prefix).expanduser()
    return path.with_name(path.name + "_columns.txt")


def _csv_body_distance(result: Any, source: Any) -> Any:
    """The cell-body distance map ``mtrack regions`` divides the cell by, or None.

    The movie is reloaded as ``mtrack regions --movie`` reloads it, so the
    segments CSV's distance_from_body_um and the regions answer's near and far
    zones come from one map. None (blank cells) when there are no segments,
    the source is not a movie file, no cell body with processes was found, or
    the tracks are in drift-corrected coordinates (the map is built on the raw
    frames, so ``mtrack regions`` refuses such a result by the same test).
    """
    if result.segments is None or result.segments.empty or not isinstance(source, (str, os.PathLike)):
        return None
    from .events import cell_body_zones  # noqa: PLC0415
    from .regions import _movie_for_result, _refuse_drift_corrected  # noqa: PLC0415

    try:
        _refuse_drift_corrected(result)
        movie = _movie_for_result(Path(source), result)
        found = cell_body_zones(movie.frames, float(result.calib.pixel_size_um))
    except (ValueError, OSError, TypeError):
        return None
    return found.get("distance_px") if found.get("found") else None


def _csv_destinations(prefix: str | os.PathLike[str] | None) -> list[tuple[str, str]]:
    """Return every filename reserved by ``write_csv`` for a prefix."""
    if not prefix:
        return []
    path = Path(prefix).expanduser()
    return [
        (f"--csv {suffix} output", os.fspath(path.with_name(path.name + suffix)))
        for suffix in ("_tracks.csv", "_points.csv", "_segments.csv")
    ]


def _destination_alias_error(
    inputs: list[tuple[str, str | os.PathLike[str] | None]],
    destinations: list[tuple[str, str | os.PathLike[str] | None]],
) -> str | None:
    """Describe the first destructive alias in a planned command."""
    present_inputs = [(label, path) for label, path in inputs if path]
    present_destinations = [(label, path) for label, path in destinations if path]
    for destination_label, destination in present_destinations:
        for input_label, input_path in present_inputs:
            if _aliases(destination, input_path):
                return (
                    f"{destination_label} ({destination}) aliases {input_label} "
                    f"({input_path})"
                )
    for index, (first_label, first_path) in enumerate(present_destinations):
        for second_label, second_path in present_destinations[index + 1 :]:
            if _aliases(first_path, second_path):
                return (
                    f"{first_label} ({first_path}) aliases {second_label} "
                    f"({second_path})"
                )
    return None


def _reject_destination_aliases(
    inputs: list[tuple[str, str | os.PathLike[str] | None]],
    destinations: list[tuple[str, str | os.PathLike[str] | None]],
) -> bool:
    """Print a preflight error and return true when a write would alias a path."""
    conflict = _destination_alias_error(inputs, destinations)
    if conflict is None:
        return False
    print(
        f"error: {conflict}. Inputs and outputs must use separate files; "
        "nothing was written.",
        file=sys.stderr,
    )
    return True


def _apply_curation_command(args: argparse.Namespace) -> int:
    """Replay a curation log onto a result and report what it changed.

    The counts printed here are the point of the command. A user who has just
    spent an hour correcting tracks needs to see that their edits arrived, and
    "42 operations" answers that in a way a recomputed growth rate does not.
    """
    from . import curation as _curation  # noqa: PLC0415

    from .io import read_result as _read_result  # noqa: PLC0415

    destinations = [
        ("--output", args.output),
        *_csv_destinations(args.csv),
    ]
    if _reject_destination_aliases(
        [("result input", args.result), ("curation input", args.curation)],
        destinations,
    ):
        return 2

    result = _read_result(args.result)
    document = _curation.read_curation(args.curation)

    before = len(result.track_stats) if result.track_stats is not None else 0
    curated = _curation.apply_curation(
        result,
        document,
        drop_rejected=bool(args.drop_rejected),
        strict=not args.permissive,
    )
    after = len(curated.track_stats) if curated.track_stats is not None else 0

    counts = _curation.curation_summary(document)
    # Print the verdict counts the written result carries. They come from
    # replaying the operations; the log's track_status map can disagree.
    for key in ("n_verified", "n_rejected"):
        counts[key] = (curated.qc.get("curation") or {}).get(key, 0)
    print(f"applied {counts.get('n_operations', 0)} operations from {args.curation}")
    # Only the non-zero rows, so a log of three rejections prints three lines
    # rather than a column of zeros the reader has to scan past.
    labels = (
        ("n_points_added", "points added"),
        ("n_points_moved", "points moved"),
        ("n_points_deleted", "points deleted"),
        ("n_splits", "tracks split"),
        ("n_merges", "tracks merged"),
        ("n_tracks_created", "tracks created"),
        ("n_verified", "tracks verified"),
        ("n_rejected", "tracks rejected"),
        ("n_operations_undone", "operations undone in the viewer"),
    )
    for key, label in labels:
        value = counts.get(key)
        if value:
            print(f"  {label}: {value}")
    if args.drop_rejected:
        print(f"\ntracks: {before} in, {after} out ({before - after} rejected and removed)")
    else:
        print(f"\ntracks: {after}, rejected tracks kept with status='rejected'")

    print()
    print(_summarise(
        curated, curated=True, verbose=bool(args.verbose),
        check_command=_check_command_for_result(curated),
    ))

    write_reports: list[str] = []
    with _output_transaction(
        [path for _label, path in destinations if path is not None]
    ):
        if args.output:
            path = _write_result(
                curated, args.output, include_detections=not args.no_detections
            )
            write_reports.append(f"wrote {path}")
        if args.csv:
            for path in _write_csv(curated, args.csv):
                write_reports.append(f"wrote {path}")
            write_reports.append(f"wrote {_columns_guide_path(args.csv)}")
    for report in write_reports:
        print(report)
    if not args.output and not args.csv:
        print("\n(no --output or --csv given, so nothing was written)", file=sys.stderr)
    return 0


def _warn_single_frame_kymograph(
    document: Mapping[str, Any], requested_max_frames: Optional[int]
) -> None:
    """Say, at the command line, that a still image is not a kymograph.

    The record already carries ``single_frame_no_time_axis``, but a user who
    points at a still image should learn that before opening the artifact — the
    artifact's time axis runs 0 to 0 and its canvas is one row smeared
    downward, which reads as a kymograph until the axis labels are checked.
    The flag is read back out of the document rather than recomputed here so
    the two surfaces cannot drift apart. This prints rather than warning so no
    ``PYTHONWARNINGS`` filter can silence an integrity message, and it uses the
    same stream and prefix shape as :func:`main`'s ``error:`` line.
    """
    if not any(
        flag["code"] == "single_frame_no_time_axis"
        for flag in document["qc"]["flags"]
    ):
        return
    source = document["source"]
    name = source.get("filename") or source.get("path") or "<array>"
    loaded = int(source["n_frames"])
    if loaded > 1:
        # Only --max-frames 1 can sample one row out of a longer movie; without
        # the cap every loaded frame becomes a row.
        cap = "" if requested_max_frames is None else f" {requested_max_frames}"
        cause = f"--max-frames{cap} sampled 1 of the {loaded} loaded frames"
        remedy = "Raise --max-frames to at least 2."
    else:
        cause = f"{name} loaded as {loaded} frame"
        remedy = (
            "Point mtrack at the multi-frame movie, or pass --axes if this "
            "file's planes were read as Z or channels rather than as time."
        )
    print(
        f"warning: {cause}, so the kymograph has no time axis. Its vertical "
        "axis is TIME, and one row is not a time axis: no slope, duration or "
        "rate can be measured from this record, which carries the "
        f"single_frame_no_time_axis flag. {remedy}",
        file=sys.stderr,
    )


def _default_synth_directory(preset: str, seed: Optional[int]) -> str:
    """Where a bare ``mtrack synth`` writes, when the caller names no directory.

    Named after what is in it. Two runs that differ only in seed land in
    different directories, so the second cannot silently overwrite the first and
    the two can be compared side by side — which is exactly what a reader should
    do after seeing one seed's agreement.
    """
    from . import synth as _synth  # noqa: PLC0415

    resolved = _synth.preset_params(preset).seed if seed is None else int(seed)
    return f"mtrack-synth-{preset}-seed{resolved}"


#: The heading ``mtrack.roundtrip.summarise`` puts above the flags it prints
#: in full; everything after it is the flag list.
_SYNTH_FLAGS_HEADING = "QC FLAGS FROM THE TRACKED RUN (verbatim)"

_SYNTH_EVENT_BASIS = (
    "Comet disappearances use whole-track time (at least 3 detections); "
    "result.json ending rates use tracked growth after the track minimum."
)


def _synth_brief(
    document: Mapping[str, Any], receipt: Any, *, html_path: Optional[str]
) -> str:
    """``mtrack synth``'s default report: the comparison as labelled rows.

    Every number comes from the receipt, as in :func:`mtrack.roundtrip.summarise`,
    which ``--verbose`` prints whole (its paragraphs, the file roles and every
    flag in full). A flag that affects the growth rate prints its opening
    sentence; the others print their codes.
    """
    from .roundtrip import _bytes, _um  # noqa: PLC0415
    from .trust import flag_opening  # noqa: PLC0415

    movie = document["movie"]
    truth = document["truth"]["growth_rate_um_min"]
    lines: list[str] = []
    lines.append(
        f"mtrack synth · preset {document['preset']} · seed {document['seed']} · "
        f"{movie['n_frames']} frames · {movie['width_px']}x{movie['height_px']} px · "
        f"{movie['pixel_size_um']:g} µm/px · {movie['frame_interval_s']:g} s/frame"
    )
    lines.append(
        f"peak SNR {_um(movie['realised_peak_snr']['median'], 1)} median as rendered "
        f"(requested {movie['requested_snr']:g})"
    )
    supplied = {k: v for k, v in (document.get("overrides") or {}).items() if v is not None}
    if supplied:
        lines.append("overrides: " + ", ".join(f"{k}={v:g}" for k, v in supplied.items()))
    lines.append("")

    files = list(document.get("files") or [])
    folder = _display_path(Path(str(receipt)).parent)
    names = [
        f"{Path(str(record['path'])).name} ({_bytes(record['bytes'])})" for record in files
    ] + [Path(str(receipt)).name]

    def row(label: str, text: str) -> list[str]:
        return _row("", text, indent=16, label_text=label.ljust(16))

    def tail() -> list[str]:
        return ["", f"wrote {folder}{os.sep}"] + _row("", " · ".join(names), indent=6)

    if not document.get("tracked"):
        lines.append(
            f"truth         median growth rate {_um(truth['median'])} µm/min over "
            f"{truth['n']} growth episodes"
        )
        lines.append("nothing tracked: run mtrack track on movie.tif, or re-run without --no-track")
        return "\n".join(lines + tail())

    agreement = document["agreement"]
    growth = agreement["growth_rate_um_min"]
    recovered = growth["recovered"]
    counts = document["recovered"]

    def table(label: str, median: str, spread: str, sd: str, n: str) -> str:
        return f"{label:<20}{median:>6}   {spread:<14}{sd:>5}   {n}".rstrip()

    # No SEM: segments of one movie are not independent (docs/SCIENCE.md §5.4).
    lines.append(table("GROWTH RATE µm/min", "median", "mean", "SD", "n"))
    lines.append(table(
        "  truth", _um(truth["median"]), _um(truth["mean"]),
        _um(truth["sd"]), f"{truth['n']} episodes",
    ))
    withheld = agreement["withheld_because"]
    if withheld:
        lines.extend(row("  recovered", "withheld: " + " ".join(withheld)))
    else:
        lines.append(table(
            "  recovered", _um(recovered["median"]),
            _um(recovered["mean"]),
            _um(recovered["sd"]), f"{recovered['n']} segments",
        ))
        parts: list[str] = []
        truth_median = truth.get("median")
        recovered_median = recovered.get("median")
        if truth_median and recovered_median is not None:
            median_difference = recovered_median - truth_median
            parts.append(
                f"{median_difference:+.2f} ({median_difference / truth_median * 100:+.2f}%)"
            )
        difference = growth["difference_um_min"]
        if difference is not None:
            parts.append(f"means {difference:+.2f}")
        parts.append(f"KS {_um(growth['ks_statistic'], 3)}")
        lines.extend(row("  difference", " · ".join(parts)))
        lines.append("  One seed is not the method's accuracy: compare another --seed.")
    lines.append("")

    detection = agreement["detection"]
    tracking = agreement["tracking"]
    rmse = detection["localisation_rmse_px"]
    nm = _um(rmse * movie["pixel_size_um"] * 1000, 0) if rmse else "n/a"
    lines.append("AGAINST TRUTH")
    # validate.score of a result scores its track points; mtrack compare scores every detected spot.
    lines.extend(row(
        "  tracked spots",
        f"recall {_um(detection['recall'], 3)} · precision {_um(detection['precision'], 3)} · "
        f"F1 {_um(detection['f1'], 3)} · RMSE {_um(rmse)} px ({nm} nm) · "
        f"match ≤ {_um(detection['match_radius_px'], 1)} px",
    ))
    lines.extend(row(
        "  tracking",
        f"purity {_um(tracking['track_purity'], 3)} · target effectiveness "
        f"{_um(tracking['target_effectiveness'], 3)} · MOTA {_um(tracking['mota'], 3)} · "
        f"IDF1 {_um(tracking['idf1'], 3)}",
    ))
    lines.extend(row(
        "  counts",
        f"{counts['n_detections']} detections · {counts['n_tracks']} linked tracks, "
        f"{counts['n_tracks_analysed']} analysed · truth "
        f"{document['truth']['n_comet_tracks']} comet tracks, "
        f"{document['truth']['n_microtubules']} microtubules",
    ))
    lines.append("")

    catastrophe = agreement["catastrophe_per_min"]
    if catastrophe["true_spontaneous"] is not None:
        lines.append("CATASTROPHE /min of growth")
        lines.append(
            f"  true catastrophe         {_um(catastrophe['true_spontaneous']):>5}"
        )
        lines.append(
            f"  true growth endings      {_um(catastrophe['true_growth_terminations']):>5}"
            "   every ending, including at the field edge"
        )
        if catastrophe["recovered_comet_disappearances"] is None:
            lines.append(
                "  comet disappearances     "
                + ("withheld: same reason as the growth rate" if withheld else "not reported")
            )
        else:
            lines.append(
                f"  comet disappearances     "
                f"{_um(catastrophe['recovered_comet_disappearances']):>5}"
                "   /min of whole-track time (at least 3 detections)"
            )
        overstatement = catastrophe["recovered_over_true_catastrophe"]
        if overstatement:
            lines.append(
                f"  Quoting the last line as a catastrophe frequency would overstate "
                f"the first by {overstatement:.2f}x."
            )
        if catastrophe["recovered_comet_disappearances"] is not None:
            lines.extend(row("  rate bases", _SYNTH_EVENT_BASIS))
        lines.append("")

    experiment = document.get("calibration_experiment")
    if experiment:
        lines.append("CALIBRATION: the same pixels, three runs (movie_uncalibrated.tif)")
        for index, state in enumerate(experiment["states"], start=1):
            if state["withheld_because"]:
                value = "growth rate withheld: " + " ".join(state["withheld_because"])
            else:
                value = (
                    f"{state['pixel_size_um']:g} µm/px ({state['pixel_size_calibration']}) · "
                    f"{state['frame_interval_s']:g} s ({state['frame_interval_calibration']}) · "
                    f"median track speed {_um(state['median_speed_um_min'])} µm/min"
                )
            lines.extend(_row("", f"{index}. {state['state']}: {value}", indent=5,
                              label_text="  "))
        ratio = experiment["wrong_over_correct"]
        if ratio:
            same = (
                "identical QC flags: no check can see a wrong pixel size"
                if experiment["flags_identical_to_correct"]
                else "different QC flags, from linking, not calibration"
            )
            lines.extend(_row(
                "",
                f"The wrong pixel size returns {ratio:.2f}x the correct answer, with {same}.",
                indent=2,
                label_text="  ",
            ))
        lines.append("")

    flags = [flag for flag in document.get("qc_flags") or [] if isinstance(flag, Mapping)]
    if not flags:
        lines.append("FLAGS  none")
    else:
        growth_flags, event_flags, notes = (group for _h, group in _flag_groups(flags, {}))
        lines.append("FLAGS")
        explained = " ".join(withheld or [])
        for flag in growth_flags:
            code = str(flag.get("code", ""))
            if f"({code})" in explained:
                continue
            shown = flag_opening(str(flag.get("message", "")))
            lines.extend(_row(
                "",
                f"[{str(flag.get('level', '')).upper()}] {code}: "
                f"{shown}{_overlay_pointer(shown, html_path)}",
                indent=4,
                label_text="  ",
            ))
        expected = _synth_short_tracks_expected(document)
        if event_flags:
            lines.extend(row(
                "  event rates", " · ".join(str(f.get("code", "")) for f in event_flags)
            ))
        if notes:
            tags = {"many_short_tracks": " (expected here)"} if expected else {}
            lines.extend(row(
                "  notes",
                " · ".join(
                    str(f.get("code", "")) + tags.get(str(f.get("code", "")), "") for f in notes
                ),
            ))
        lines.append("  (--verbose prints every flag in full and the explanations)")
    return "\n".join(lines + tail())


def _display_path(path: Path) -> str:
    """``path`` relative to the working directory when it lies inside it."""
    try:
        relative = os.path.relpath(path)
    except ValueError:
        return os.fspath(path)
    return os.fspath(path) if relative.startswith("..") else relative


def _synth_short_tracks_expected(document: Mapping[str, Any]) -> bool:
    """Whether the receipt holds what the many_short_tracks explanation needs."""
    recovered = document.get("recovered") or {}
    return (
        any(
            isinstance(flag, Mapping) and flag.get("code") == "many_short_tracks"
            for flag in document.get("qc_flags") or []
        )
        and isinstance(recovered.get("n_tracks"), int)
        and isinstance(recovered.get("n_tracks_analysed"), int)
        and isinstance((document.get("truth") or {}).get("n_comet_tracks"), int)
        and recovered["n_tracks"] > 0
    )


def _synth_command(args: argparse.Namespace) -> int:
    """Simulate, track, score, and print the comparison."""
    from . import roundtrip as _roundtrip  # noqa: PLC0415
    from . import synth as _synth  # noqa: PLC0415

    if args.preset in ("list", "?"):
        raise SystemExit("available presets: " + ", ".join(sorted(_synth.PRESETS)))
    if args.preset not in _synth.PRESETS:
        raise SystemExit(
            f"unknown preset {args.preset!r}; available: "
            f"{', '.join(sorted(_synth.PRESETS))}"
        )
    directory = Path(
        args.output_dir or _default_synth_directory(args.preset, args.seed)
    ).expanduser().resolve()
    page = Path(args.html).expanduser() if getattr(args, "html", None) else None
    if page is not None:
        # Refused before the simulation starts, so nothing is half-written.
        if not os.fspath(page).lower().endswith(".html"):
            raise ValueError(
                f"--html names the review page to write and must end in .html; "
                f"got {args.html}. Nothing was written."
            )
        if args.no_track:
            raise ValueError(
                "--html draws the tracked movie, so it cannot be combined with "
                "--no-track. Nothing was written."
            )
        if page.exists() and not args.overwrite:
            raise FileExistsError(
                f"output exists: {page}. Re-run with --overwrite to replace it. "
                "Nothing was written."
            )

    document, path = _roundtrip._run_and_write_document(
        args.preset,
        directory,
        seed=args.seed,
        snr=args.snr,
        n_microtubules=args.n_microtubules,
        pixel_size_um=args.pixel_size_um,
        frame_interval_s=args.frame_interval_s,
        do_track=not args.no_track,
        viewer_bundle=not args.no_viewer_bundle,
        strip_calibration=args.strip_calibration,
        overwrite=bool(args.overwrite),
    )
    # The receipt and every artifact it names were published as one raised-error
    # transaction before stdout begins making success claims.
    if getattr(args, "verbose", False):
        print(_roundtrip.summarise(document))
        if (
            document.get("tracked")
            and document["agreement"]["catastrophe_per_min"]["recovered_comet_disappearances"]
            is not None
        ):
            print(_SYNTH_EVENT_BASIS)
        print()
        print(f"wrote {path}  (mtrack.synth.v1: every number above, machine-readable)")
    else:
        print(_synth_brief(
            document, path, html_path=os.fspath(page) if page is not None else None
        ))
    if page is not None:
        from .io import load_movie as _load_synth_movie  # noqa: PLC0415
        from .io import read_result as _read_synth_result  # noqa: PLC0415

        write_page = _optional("viewer", "write_html")
        if write_page is None:
            raise SystemExit(
                "--html needs mtrack.viewer, which is not available in this install"
            )
        result = _read_synth_result(directory / "result.json")
        movie = _load_synth_movie(directory / "movie.tif", compute_hash=False)
        # The page says the movie is simulated and shows the true rate.
        truth = ((document.get("agreement") or {}).get("growth_rate_um_min") or {}).get("truth") or {}
        page_path, n_bytes = write_page(result, page, movie=movie, simulation={
            "preset": document.get("preset"), "true_growth_rate_um_min": truth.get("median"),
        })
        print(f"wrote {page_path} ({n_bytes / 1e6:.1f} MB)")
    elif not args.no_track:
        print(f"next: mtrack track {_display_path(directory / 'movie.tif')} --html review.html")
    return 0


def _use_kymograph_result_calibration(
    movie: Movie, result: Result, pixel_size_um: Optional[float], frame_interval_s: Optional[float]
) -> None:
    from .io import image_index, movie_image_index

    source = result.source
    load = result.params.get("load") or {}
    same_movie = (source.sha256 == movie.meta.sha256 if source.sha256 is not None
                  else source.filename == movie.meta.filename)
    source_frames = load.get("source_n_frames")
    if (not same_movie or movie.shape_yx != (source.height_px, source.width_px)
            or (source_frames is not None and source_frames != movie.meta._source_n_frames)
            or movie_image_index(movie) != image_index(load) or movie.meta.channel != source.channel
            or (source.z_reduction is not None and movie.meta.z_reduction != source.z_reduction)
            or (source.axes_override is not None and movie.meta.axes_override != source.axes_override)):
        raise ValueError("--calibration-result must come from the same source movie and image selection")

    frame_range = load.get("frame_range")
    stride = (frame_range[2] or 1 if frame_range is not None and len(frame_range) > 2
              else _source_stride(load))
    pixel_source = movie.calib.pixel_size_source
    time_source = movie.calib.frame_interval_source
    if pixel_size_um is not None:
        pixel_source = result.calib.pixel_size_source
        if pixel_source not in ("metadata", "user") or pixel_size_um != result.calib.pixel_size_um:
            raise ValueError("--pixel-size-um must match the verified value in --calibration-result")
    if frame_interval_s is not None:
        time_source = result.calib.frame_interval_source
        if time_source not in ("metadata", "user") or frame_interval_s != result.calib.frame_interval_s / stride:
            raise ValueError("--frame-interval-s must match the verified source interval in --calibration-result")
    sources = {pixel_source, time_source}
    aggregate = ("assumed" if sources - {"metadata", "user"} else
                 "user" if "user" in sources else "metadata")
    movie.calib = Calibration(movie.calib.pixel_size_um, movie.calib.frame_interval_s,
                              aggregate, pixel_source, time_source)


def _kymograph_command(args: argparse.Namespace) -> int:
    """Build the sampled-intensity record, then write requested surfaces."""
    from .kymograph import build_document, write_document, write_html

    if not args.output and not args.html_output:
        raise ValueError(
            "kymograph needs --output, --html-output, or both"
        )
    destinations = [
        ("--output", args.output),
        ("--html-output", args.html_output),
        ("--overview-output", args.overview_output),
        ("--picture-output", args.picture_output),
    ]
    inputs = [("movie input", args.movie), ("result input", args.result),
              ("--calibration-result input", args.calibration_result),
              ("--roi-file input", args.roi_file)]
    if _reject_destination_aliases(inputs, destinations):
        return 2
    if not args.overwrite:
        existing = [
            str(Path(path).expanduser())
            for _label, path in destinations
            if path and os.path.lexists(Path(path).expanduser())
        ]
        if existing:
            raise FileExistsError(
                "output exists: "
                + ", ".join(existing)
                + ". Pass --overwrite to replace it."
            )

    if args.roi_file and (args.mode != "line" or args.line_yx):
        raise ValueError("--roi-file requires line mode and replaces --line-yx")
    if args.mode == "line":
        if not (args.line_yx or args.roi_file):
            raise ValueError("line mode requires at least one --line-yx or --roi-file")
        if args.track_id:
            raise ValueError("line mode does not accept --track-id")
    elif args.mode == "track":
        if args.line_review_status is not None:
            raise ValueError(
                "track mode does not accept --line-review-status"
            )
        if not args.result:
            raise ValueError("track mode requires --result")
        if args.line_yx:
            raise ValueError("track mode does not accept --line-yx")
    else:
        if args.line_review_status is not None:
            raise ValueError(
                "auto mode does not accept --line-review-status"
            )
        if args.line_yx or args.track_id:
            raise ValueError(
                "auto mode does not accept --line-yx or --track-id"
            )
        if args.growth_direction not in {None, "unknown"}:
            raise ValueError(
                "auto mode growth direction stays unknown until review"
            )

    if args.calibration_result and (args.mode != "line" or (
        args.pixel_size_um is None and args.frame_interval_s is None
    )):
        raise ValueError("--calibration-result needs line mode and the calibration values from that result")

    from .io import read_result, refuse_other_replayed_image, replay_series

    selected_channel = args.channel
    selected_series = args.series
    calibration_result = read_result(args.calibration_result) if args.calibration_result else None
    replayed = None
    if selected_series is None and (args.result or calibration_result is not None):
        # The image of a multi-image file the result measured, in every mode.
        replayed = (read_result(args.result) if args.result and args.result != args.calibration_result
                    else calibration_result)
        selected_series = replay_series((replayed.params or {}).get("load"))
    if args.mode == "track":
        result_for_channel = replayed if replayed is not None else read_result(args.result)
        result_channel = int(result_for_channel.source.channel)
        if selected_channel is None:
            selected_channel = result_channel
        elif int(selected_channel) != result_channel:
            raise ValueError(
                f"--channel {selected_channel} does not match the tracking "
                f"result channel {result_channel}"
            )
    elif selected_channel is None:
        selected_channel = 0

    movie = _load_movie(
        args.movie,
        channel=selected_channel,
        pixel_size_um=args.pixel_size_um,
        frame_interval_s=args.frame_interval_s,
        z=args.z,
        axes=args.axes,
        series=selected_series,
    )
    if replayed is not None:
        refuse_other_replayed_image(movie, replayed.source, (replayed.params or {}).get("load"))
    if calibration_result is not None:
        _use_kymograph_result_calibration(movie, calibration_result, args.pixel_size_um, args.frame_interval_s)
    lines = [_parse_line_yx(spec) for spec in args.line_yx]
    width_px = args.width_px
    roi_note = None
    roi_width_note = None
    if args.roi_file:
        from .imagej import line_rois, require_channel

        if getattr(movie.meta, "_pixel_resample", None):
            raise ValueError("--roi-file uses the original pixel grid. Export a square-pixel "
                             "movie before drawing lines on a non-square-pixel image.")
        rois, roi_note = line_rois(args.roi_file)
        for roi in rois:
            require_channel(roi.channel, movie.meta.channel, f"ImageJ ROI {roi.entry!r}")
        lines = [list(roi.points_yx) for roi in rois]
        if width_px is None:
            widths = {roi.stroke_width_px or 3.0 for roi in rois}
            if len(widths) != 1:
                raise ValueError("The ImageJ lines have different sampling widths. "
                                 "Save them separately or pass --width-px for one shared width.")
            width_px = widths.pop()
            if any(roi.stroke_width_px is None for roi in rois):
                roi_width_note = "Sampled 3 px wide. For one pixel, pass --width-px 1."
            else:
                roi_note += f" Using the Fiji stroke width of {width_px:g} px for sampling."
    document = build_document(
        movie,
        mode=args.mode,
        lines_yx=lines if args.mode == "line" else None,
        line_review_status=args.line_review_status or "proposed",
        result=args.result,
        track_ids=args.track_id if args.mode == "track" else None,
        n_lines=args.n_lines,
        width_px=3.0 if width_px is None else width_px,
        step_px=args.step_px,
        interpolation=args.interpolation,
        reduce=args.reduce,
        frame_cap=args.max_frames,
        projection=args.projection,
        invert=False,
        marker_mode=_kymograph_marker(args.marker_mode, args.result),
        observed_end=args.observed_end,
        growth_direction=args.growth_direction,
        curved=args.curved,
        include_gap_points=args.include_gap_points,
        leave_out_crossing=args.leave_out_crossing,
        extend_px=args.extend_px,
        extend_fraction=args.extend_fraction,
        auto_method=args.ridge_method,
        auto_sigmas_px=_parse_positive_csv(
            args.ridge_sigmas_px, "--ridge-sigmas-px"
        ),
        auto_threshold=_parse_threshold(args.ridge_threshold),
        auto_min_length_px=args.min_length_px,
        auto_min_size_px=args.min_size_px,
        auto_simplify_eps_px=args.simplify_eps_px,
        auto_noise_floor_sd=args.noise_floor_sd,
        auto_extend_px=args.auto_extend_px,
        auto_straight=args.straight,
        auto_min_separation_px=args.min_separation_px,
        follow_process=bool(args.follow_process) and args.mode == "line",
    )
    _warn_single_frame_kymograph(document, args.max_frames)
    for flag in document["qc"]["flags"]:
        if flag["code"] == "track_path_refused":
            print(flag["message"])
    write_reports: list[str] = []
    with _output_transaction(
        [path for _label, path in destinations if path is not None]
    ):
        if args.output:
            path = write_document(
                document, args.output, overwrite=bool(args.overwrite)
            )
            write_reports.append(f"wrote {path}")
        if args.html_output:
            path = write_html(
                document, args.html_output, overwrite=bool(args.overwrite)
            )
            write_reports.append(f"wrote {path}")
        if args.overview_output:
            from .kymo_lines import write_overview

            picture = write_overview(document, args.overview_output)
            write_reports.append(f"wrote {picture['path']}")
        if args.picture_output:
            from .kymo_lines import write_kymograph_picture

            picture = write_kymograph_picture(document, args.picture_output)
            write_reports.append(f"wrote {picture['path']}")
    if roi_width_note:
        print(roi_width_note)
    print(_kymograph_status(document, args.html_output, args.output))
    if selected := series_selection_line(document["source"].get("series")):
        print(selected)
    if roi_note:
        print(roi_note)
    for report in write_reports:
        print(report)
    return 0


def _fixed1(value: Any) -> str:
    """``value`` to one decimal, spelled as JavaScript's ``toFixed(1)`` spells it.

    The connector writes the same kymograph lead from the same record
    (``kymographAutoLines`` in connector/src/server.ts). Python's format rounds
    an exact binary tie to even (0.25 -> "0.2"); ``toFixed`` rounds it up
    ("0.3"). Rounding the exact value half-up here keeps the two identical.
    """
    if value is None:
        return "—"
    from decimal import ROUND_HALF_UP, Decimal

    number = float(value)
    magnitude = Decimal(abs(number)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return ("-" if number < 0 else "") + str(magnitude)


def _signed1(value: Any) -> str:
    """A difference to one decimal with its sign; no sign when it rounds to 0.0."""
    text = _fixed1(abs(float(value)))
    if text == "0.0":
        return text
    return ("+" if float(value) > 0 else "-") + text


def _rate_text(value: Any, unit: str) -> str:
    """A kymograph speed as the page prints it: per minute to one decimal, per frame to three significant figures."""
    from .kymo_lines import sig3  # noqa: PLC0415

    if value is None:
        return "—"
    return _fixed1(value) if str(unit).endswith("/min") else sig3(value)


def _signed_rate(value: Any, unit: str) -> str:
    """A speed difference with its sign, as :func:`_rate_text` spells it; no sign when it prints as zero."""
    from .kymo_lines import sig3  # noqa: PLC0415

    if str(unit).endswith("/min"):
        return _signed1(value)
    text = sig3(abs(float(value)))
    return text if text == "0" else ("+" if float(value) > 0 else "-") + text


def _kymograph_few_speeds(auto: Mapping[str, Any], n: int) -> Optional[str]:
    """The measured streaks' speeds as the lead prints them: "11.0, 12.2 and 14.5", four or more as a range.

    None when the counted segments disagree with the pooled count. The same
    words as the connector's kymographAutoLines.
    """
    counted = {
        int(row["roi_id"])
        for row in auto.get("rois") or []
        if isinstance(row, Mapping) and int(row.get("n_segments") or 0) > 0
    }
    rates = sorted(
        float(seg["rate"]["value"])
        for seg in auto.get("segments") or []
        if seg["quality"]["passes"]
        and seg.get("status") != "rejected"
        and int(seg["roi_id"]) in counted
    )
    if len(rates) != n:
        return None
    unit = (auto.get("pooled") or {}).get("unit", "")
    text = [_rate_text(rate, unit) for rate in rates]
    if len(text) > 3:
        return text[0] if text[0] == text[-1] else f"{text[0]}–{text[-1]}"
    return text[0] if len(text) == 1 else f"{', '.join(text[:-1])} and {text[-1]}"


def _kymograph_auto_lead(document: Mapping[str, Any]) -> Optional[str]:
    """The automatic streak measurement, number first; None without one.

    The first two sentences are the connector's ``kymographAutoLines`` lead,
    character for character; connector/scripts/regression-tests.mjs compares
    the two on the same records.
    """
    auto = document.get("auto_measurements")
    if not isinstance(auto, Mapping):
        return None
    pooled = auto.get("pooled") or {}
    n_kymos = len(document.get("rois") or [])
    n = int(pooled.get("n_segments") or 0)
    unit = pooled.get("unit", "")
    head = f"{n_kymos} kymograph{'' if n_kymos == 1 else 's'}, "
    if n == 0:
        reasons = [r.get("reason") for r in auto.get("rois") or [] if r.get("reason")]
        return head + "no streak found" + (f": {reasons[0]}" if reasons else "") + "."
    if n < KYMOGRAPH_MIN_STREAKS_FOR_RATE:
        # No median: the speeds, slowest first, then that they are too few.
        speeds = _kymograph_few_speeds(auto, n)
        text = (
            head
            + f"{n} streak{'' if n == 1 else 's'} measured"
            + ("" if speeds is None else f", {speeds} {unit}")
            + ". Too few for a rate."
        )
    else:
        text = (
            head
            + f"{n} streak{'' if n == 1 else 's'} measured, median {_rate_text(pooled.get('median'), unit)} "
            f"{unit} (IQR {_rate_text(pooled.get('q1'), unit)}–{_rate_text(pooled.get('q3'), unit)})."
        )
    # The pooled median covers every streak; the cross-check covers only the
    # tracked comets. Each side of the comparison is read from the same pairs.
    cross = pooled.get("cross_check") or {}
    pairs = int(cross.get("n_pairs") or 0)
    tracked = sum(
        1
        for row in auto.get("rois") or []
        if isinstance(row, Mapping) and row.get("cross_check") is not None
    )
    kymo_side = _rate_text(cross.get("median_kymograph"), unit)
    track_side = _rate_text(cross.get("median_tracker"), unit)
    difference = _signed_rate(cross.get("median_difference") or 0.0, unit)
    # Fewer than three pairs give no difference worth printing: one or two
    # comets cannot stand for the comparison (the page says the same).
    if pairs >= 3:
        text += (
            f" On the {pairs} comets measured both ways, kymograph and tracking "
            f"differ by a median of {difference} {unit} (medians {kymo_side} "
            f"against {track_side})."
        )
    elif tracked > 0:
        text += " Too few comets measured both ways to compare."
    return text + " Measured automatically by mtrack; not yet reviewed."


def _kymograph_marker(given: Optional[str], result_path: Optional[str]) -> str:
    """The marker for a kymograph: the tracking run's own when it records one.

    A kymograph drawn from a run shows that run's marker, so "unknown" or no
    marker takes the run's; a different named marker is refused.
    """
    recorded = _result_marker_mode(result_path)
    if recorded == "unknown" or given in (None, "unknown", recorded):
        return recorded if recorded != "unknown" else (given or "unknown")
    raise ValueError(
        f"The tracking result was run with marker {recorded}, not {given}. "
        "Leave --marker-mode out to use the run's marker."
    )


def _result_marker_mode(result_path: Optional[str]) -> str:
    """The marker the tracking result recorded (comet or labelled tip), else ``unknown``.

    A kymograph drawn from a result's tracks or comet traffic is of the same marker,
    so the record need not ask the person again.
    """
    if not result_path:
        return "unknown"
    try:
        doc = json.loads(Path(result_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    if isinstance(doc, Mapping) and doc.get("schema") == "mtrack.viewer.v1":
        doc = doc.get("result")
    contract = ((doc or {}).get("params") or {}).get("measurement_contract") or {}
    marker = contract.get("marker_mode") if isinstance(contract, Mapping) else None
    return marker if marker in ("comet", "labelled_tip") else "unknown"


def _kymograph_status(
    document: Mapping[str, Any],
    html_path: Optional[str],
    record_path: Optional[str] = None,
) -> str:
    """What `mtrack kymograph` sampled and measured, and the next step.

    Every count is read from the record as built; nothing is recomputed.
    """
    summary = document.get("summary") if isinstance(document.get("summary"), Mapping) else {}
    source = document.get("source") if isinstance(document.get("source"), Mapping) else {}
    rois = [roi for roi in document.get("rois") or [] if isinstance(roi, Mapping)]
    n_rois = summary.get("n_rois", len(rois))
    n_measurements = summary.get("n_measurements", 0)
    n_frames = source.get("n_frames")
    proposed = sum(
        1 for roi in rois if roi.get("review_status", "proposed") == "proposed"
    )
    lines = [
        f"kymograph: {n_rois} line{'' if n_rois == 1 else 's'} sampled over "
        f"{n_frames} frame{'' if n_frames == 1 else 's'}; {n_measurements} measurement"
        f"{'' if n_measurements == 1 else 's'} recorded"
    ]
    if proposed:
        lines.append(
            f"{proposed} line{'' if proposed == 1 else 's'} still proposed: a "
            "person accepts or rejects each one on the review page"
        )
    auto_lead = _kymograph_auto_lead(document)
    if auto_lead is not None:
        # The measurement leads; review changes its status, not its existence.
        lines[0] = lines[0].replace(
            f"measurement{'' if n_measurements == 1 else 's'} recorded",
            f"hand-marked segment{'' if n_measurements == 1 else 's'}",
        )
        if not n_measurements:
            # "0 hand-marked segments" under an automatic measurement reads as
            # a contradiction: the line keeps what was sampled.
            lines[0] = lines[0].split("; ")[0]
        lines.insert(0, auto_lead)
    flags = (document.get("qc") or {}).get("flags") or []
    if any(isinstance(f, Mapping) and f.get("code") == "planes_merged" for f in flags):
        from .kymograph import PLANES_MERGED_SENTENCE  # noqa: PLC0415

        lines.insert(1, PLANES_MERGED_SENTENCE)
    if html_path and auto_lead is not None:
        record = record_path or "RECORD.json (write it with --output)"
        lines.append(
            f"next: open {html_path} to check the marked streaks; accept, reject "
            "or redraw any, export the review, then run mtrack "
            f"kymograph-apply-review {record} REVIEW.json -o reviewed.json."
        )
    elif html_path:
        record = record_path or "RECORD.json (write it with --output)"
        lines.append(
            f"next: open {html_path} in a browser, draw a segment along each "
            "streak and export the review, then run mtrack kymograph-apply-review "
            f"{record} REVIEW.json -o reviewed.json to compute the rates."
        )
    else:
        lines.append(
            "next: add --html-output PAGE.html to review the lines and draw "
            "segments in a browser."
        )
    return "\n".join(lines)


def _auto_segments_csv_path(csv_path: str) -> str:
    """``rates.csv`` -> ``rates.auto_segments.csv`` in the same folder.

    The connector derives the same name from ``csv_path``
    (``autoSegmentsCsvPath`` in connector/src/server.ts).
    """
    folder, name = os.path.split(os.fspath(csv_path))
    stem = name[:-4] if name[-4:].lower() == ".csv" else name
    return os.path.join(folder, stem + ".auto_segments.csv")


def _kymograph_review_command(args: argparse.Namespace) -> int:
    from .kymograph import (
        apply_review,
        read_document,
        write_document,
        write_auto_segments_csv,
        write_html,
        write_measurements_csv,
    )

    auto_csv = _auto_segments_csv_path(args.csv) if args.csv else None
    destinations = [
        ("--output", args.output),
        ("--csv", args.csv),
        ("the automatic-segments CSV beside --csv", auto_csv),
        ("--html-output", args.html_output),
    ]
    if _reject_destination_aliases(
        [("record input", args.record), ("review input", args.review)],
        destinations,
    ):
        return 2
    if not args.overwrite:
        existing = [
            str(Path(path).expanduser())
            for _label, path in destinations
            if path and os.path.lexists(Path(path).expanduser())
        ]
        if existing:
            raise FileExistsError(
                "output exists: "
                + ", ".join(existing)
                + ". Pass --overwrite to replace it."
            )
    reviewed = apply_review(read_document(args.record), args.review)
    write_reports: list[str] = []
    with _output_transaction(
        [path for _label, path in destinations if path is not None]
    ):
        path = write_document(
            reviewed, args.output, overwrite=bool(args.overwrite)
        )
        write_reports.append(f"wrote {path}")
        if args.csv:
            path = write_measurements_csv(
                reviewed, args.csv, overwrite=bool(args.overwrite)
            )
            write_reports.append(f"wrote {path}")
        if auto_csv:
            path = write_auto_segments_csv(
                reviewed, auto_csv, overwrite=bool(args.overwrite)
            )
            write_reports.append(f"wrote {path}")
        if args.html_output:
            path = write_html(
                reviewed, args.html_output, overwrite=bool(args.overwrite)
            )
            write_reports.append(f"wrote {path}")
    for report in write_reports:
        print(report)
    return 0


def _track_arguments(args: argparse.Namespace, source: Any = None) -> dict[str, Any]:
    """The :func:`track` keyword arguments the shared tracking options give.

    Used by ``mtrack track`` and ``mtrack check``, so the two commands cannot
    read an option differently. Refuses inconsistent detector and region
    options with the command line's own words.
    """
    detector_options = {
        "--detector-name": args.detector_name,
        "--detector-version": args.detector_version,
        "--detector-checkpoint": args.detector_checkpoint,
        "--fiji-results-units": args.fiji_results_units,
    }
    detector: Optional[dict[str, Any]] = None
    if args.detections is None:
        if args.merge_spots_px is not None:
            detector_options["--merge-spots-px"] = args.merge_spots_px
        given = [flag for flag, value in detector_options.items() if value is not None]
        if given:
            raise ValueError(
                f"{', '.join(given)} describe{'s' if len(given) == 1 else ''} "
                "--detections; pass --detections FILE.csv as well"
            )
    else:
        if args.detector_name is None:
            raise ValueError(
                "--detections needs --detector-name naming the tool that produced "
                "it, e.g. --detector-name spotiflow; the result must say where its "
                "detections came from"
            )
        detector = {
            "name": args.detector_name,
            "version": args.detector_version,
            "checkpoint": args.detector_checkpoint,
        }
    roi = [_parse_roi_argument(spec) for spec in args.roi] or None
    fiji_rois = None
    if args.roi_file:
        if roi is not None or args.roi_mask:
            raise ValueError("--roi-file replaces --roi and --roi-mask; pass one")
        from .imagej import area_rois

        fiji_rois, args._imagej_roi_note = area_rois(args.roi_file, command="track")
    if getattr(args, "roi_mask", None):
        if roi is not None:
            raise ValueError("--roi-mask and --roi both choose the region; pass one.")
        mask_path, _, id_text = str(args.roi_mask).rpartition(":")
        if not mask_path or not id_text:
            raise ValueError(
                "--roi-mask takes LABELS.tif:ID[,ID], for example cells.tif:3,7"
            )
        try:
            ids = [int(part) for part in id_text.split(",")]
        except ValueError:
            raise ValueError(
                f"--roi-mask ids must be whole numbers; got {id_text!r}"
            ) from None
        from .interop import roi_from_labels  # noqa: PLC0415
        from .regions import load_region_labels  # noqa: PLC0415

        roi = roi_from_labels(load_region_labels(mask_path), ids)
    if (roi is not None or fiji_rois is not None) and args.correct_drift:
        raise ValueError(
            "--roi is in source pixels, but --correct-drift shifts every frame "
            "onto the first analysed frame, so the region would select detections "
            "by their shifted positions and keep points that lie outside it on "
            "the source frames. Drop --roi or --correct-drift."
        )

    frame_range = _resolve_frame_window(args, source)

    return dict(
        channel=args.channel,
        pixel_size_um=args.pixel_size_um,
        frame_interval_s=args.frame_interval_s,
        frame_range=frame_range,
        z=args.z,
        axes=args.axes,
        series=args.series,
        background=args.background,
        correct_drift=args.correct_drift,
        method=args.method,
        sigma_px=args.sigma_px,
        threshold_snr=args.threshold_snr,
        link_method=args.link_method,
        max_distance_px=args.max_distance_px,
        max_speed_um_min=args.max_speed_um_min,
        max_gap_frames=args.max_gap_frames,
        min_track_length_frames=args.min_track_length_frames,
        comet_mode=args.marker_mode != "labelled_tip",
        coordinate_source=args.coordinate_source,
        projection=args.dynamics_projection,
        orientation_source=args.orientation_source,
        growth_direction_yx=args.growth_direction_yx,
        pause_speed_um_min=args.pause_speed_um_min,
        n_sigma_pause=args.n_sigma_pause,
        min_displacement_um=args.min_displacement_um,
        min_segment_frames=args.min_segment_frames,
        max_internal_gap_frames=args.max_internal_gap_frames,
        penalty_scale=args.penalty_scale,
        detections=args.detections,
        detector=detector,
        fiji_results_units=args.fiji_results_units,
        merge_spots_px=args.merge_spots_px,
        roi=roi,
        _imagej_rois=fiji_rois,
        assay=args.assay,
        _marker_mode_asserted_by_cli=args.marker_mode == "labelled_tip",
    )


def _option_value_text(value: Any) -> str:
    """A parsed option value as the command line spells it."""
    if isinstance(value, tuple):
        return ",".join(_option_value_text(item) for item in value)
    if isinstance(value, float):
        return repr(value)
    return str(value)


#: The next step mtrack.trust words without the movie: "mtrack check on the
#: movie with --max-distance-px 5.4".
_CHECK_STEP = re.compile(r"mtrack check on the movie with --max-distance-px (\d+(?:\.\d+)?)\.?$")


def _pasteable_check(step: str, check_command: Optional[Callable[[float], str]]) -> Optional[str]:
    """The step as a command with the movie in it, or None when it is not that step."""
    match = _CHECK_STEP.fullmatch(step.strip())
    if match is None or check_command is None:
        return None
    return check_command(float(match.group(1)))


def _asks_for_an_image(movie: str) -> bool:
    """True when ``movie`` is a TIFF that a load without series stops to ask about."""
    from .io import MovieAnswer, _open_tiff, _tiff_series  # noqa: PLC0415

    path = Path(movie).expanduser()
    if path.suffix.lower() not in (".tif", ".tiff") or not path.is_file():
        return False
    try:
        with _open_tiff(path) as handle:
            _tiff_series(handle, path, None)
    except MovieAnswer as answer:
        return answer.kind == "choose_series"
    except Exception:  # noqa: BLE001 - a file that does not open asks nothing here
        return False
    return False


def _other_size_at_image_0(movie: str, source: Any, load: Mapping[str, Any]) -> Optional[str]:
    """The replay's answer when image 0 of a TIFF is not the frame size a result measured, else None."""
    from .io import MovieAnswer, _open_tiff, _tiff_series, refuse_other_replayed_size  # noqa: PLC0415

    path = Path(movie).expanduser()
    try:
        with _open_tiff(path) as handle:
            chosen, _record = _tiff_series(handle, path, 0)
            sizes = dict(zip(str(chosen.axes).upper(), chosen.shape))
    except Exception:  # noqa: BLE001 - a file that does not open is left to the check itself
        return None
    if "Y" not in sizes or "X" not in sizes:
        return None
    try:
        refuse_other_replayed_size((sizes["Y"], sizes["X"]), source, load, str(path))
    except MovieAnswer as answer:
        return str(answer)
    return None


def _check_command_for_result(result: Any) -> Callable[[float], str]:
    """``mtrack check`` for a saved result, from what it records of its movie.

    The result keeps the movie's path when the run had one, else its file
    name, and the settings that change what loads: axes, a channel and
    calibration a person typed. Other settings take their defaults. When the
    image a check would open cannot be the one the result measured, the step
    is the sentence that says to track the movie again, with no command.
    """
    import shlex  # noqa: PLC0415

    def source(name: str) -> Any:
        meta = result.source
        return meta.get(name) if isinstance(meta, Mapping) else getattr(meta, name, None)

    load = result.params.get("load") if isinstance(result.params.get("load"), Mapping) else {}
    movie = str(source("path") or source("filename") or "MOVIE.tif")
    words = ["mtrack", "check", movie]
    if load.get("axes_override"):
        words.append(f"--axes={load['axes_override']}")
    if isinstance(load.get("channel"), int) and load["channel"] != 0:
        words.append(f"--channel={load['channel']}")
    from .io import recorded_series  # noqa: PLC0415

    if recorded_series(load) is not None:
        words.append(f"--series={recorded_series(load)}")
    elif _asks_for_an_image(movie):
        # A result that records no image measured image 0, which its replay
        # opens; an image 0 of another size is not the image it measured, and
        # every replay refuses it, so the step says to track the movie again.
        refusal = _other_size_at_image_0(movie, result.source, load)
        if refusal is not None:
            return lambda _max_distance_px: refusal
        words.append("--series=0")
    for key, flag, origin in (
        ("pixel_size_um", "--pixel-size-um", "pixel_size_calibration_source"),
        ("frame_interval_s", "--frame-interval-s", "frame_interval_calibration_source"),
    ):
        if source(origin) == "user" and isinstance(load.get(key), (int, float)):
            words.append(f"{flag}={load[key]:g}")

    def command(max_distance_px: float) -> str:
        return shlex.join([*words, f"--max-distance-px={max_distance_px:g}"])

    return command


def _check_command_text(args: argparse.Namespace, max_distance_px: float) -> str:
    """The ``mtrack check`` command for this ``mtrack track`` run at a distance.

    Every shared tracking option the run set is repeated, so the check
    analyses the same movie, frames, calibration and detector; the output
    options are left out, and ``--max-distance-px`` replaces any gate the run
    named. Parsing the returned words with ``mtrack check``'s parser gives the
    run's own option values (a test holds this).
    """
    import shlex  # noqa: PLC0415

    words = ["mtrack", "check", *_tracking_words(args, skip=("max_distance_px", "max_speed_um_min"))]
    words.append(f"--max-distance-px={max_distance_px:g}")
    return shlex.join(words)


def _verbose_command_text(args: argparse.Namespace) -> str:
    """This ``mtrack track`` run again with ``--verbose`` and no output files."""
    import shlex  # noqa: PLC0415

    return shlex.join(["mtrack", "track", *_tracking_words(args), "--verbose"])


#: What the person types in place of each missing calibration value.
_CALIBRATION_BLANKS = {"--pixel-size-um": "UM_PER_PIXEL", "--frame-interval-s": "SECONDS_PER_FRAME"}


def _calibrate_command_text(args: argparse.Namespace, missing: Sequence[tuple[str, str]]) -> str:
    """This ``mtrack track`` run with ``--verbose`` and a blank for each missing calibration flag."""
    import shlex  # noqa: PLC0415

    blanks = [f"{flag}={_CALIBRATION_BLANKS[flag]}" for _name, flag in missing]
    return shlex.join(["mtrack", "track", *_tracking_words(args), *blanks, "--verbose"])


def _tracking_words(args: argparse.Namespace, skip: tuple[str, ...] = ()) -> list[str]:
    """The movie and every shared tracking option this run set, as command words."""
    from .io import series_text  # noqa: PLC0415

    words: list[str] = []
    for action in _tracking_options()._actions:
        dest = action.dest
        if dest == "help" or dest in skip:
            continue
        value = getattr(args, dest, None)
        if not action.option_strings:
            if value:
                words.append(os.fspath(value))
            continue
        flag = max(action.option_strings, key=len)
        if value is None or value is False or value == []:
            continue
        if isinstance(action, argparse._StoreTrueAction):
            words.append(flag)
            continue
        if value == action.default and not isinstance(action, argparse._AppendAction):
            continue
        for item in value if isinstance(action, argparse._AppendAction) else [value]:
            # `--flag=value`, so a value that starts with "-" stays a value. A
            # series name keeps its name: prefix, so it is not read as an index.
            text = series_text(item) if dest == "series" else _option_value_text(item)
            words.append(f"{flag}={text}")
    return words


def _table_takes_results_between_options(parser: argparse.ArgumentParser) -> None:
    """Accept ``table a.json --label A b.json --label B``.

    argparse closes a ``+`` positional after its first run of words, so a later
    result arrives as an unrecognised argument. Plain words are taken back as
    results, in order. Anything that looks like an option stays an error.
    """
    parse_known_args = parser.parse_known_args

    def parse_between_options(args: Any = None, namespace: Any = None) -> Any:
        namespace, extras = parse_known_args(args, namespace)
        if extras and not any(word.startswith("-") for word in extras):
            namespace.results = [*namespace.results, *extras]
            extras = []
        return namespace, extras

    parser.parse_known_args = parse_between_options  # type: ignore[method-assign]


def _table_command(args: argparse.Namespace) -> int:
    """Print and optionally publish a trust-qualified table of saved results."""
    from .io import _atomic_write_bytes  # noqa: PLC0415
    from .table import _plot_path, _table_paths, format_table, stats_table, write_plot, write_table  # noqa: PLC0415

    if args.json is not None and not os.fspath(args.json).lower().endswith(".json"):
        raise ValueError("--json names the file to write and must end in .json. Nothing was written.")
    paths = _table_paths(args.output, args.group is not None) if args.output else []
    plot = _plot_path(args.plot) if args.plot is not None else None
    destinations = [("CSV output", path) for path in paths] + [("--json", args.json), ("--plot", plot)]
    # The biology CSV and the figure's twin image and plotted-values CSV.
    from .batch_biology import figure_paths as _figure_paths  # noqa: PLC0415
    from .table import biology_csv_path as _biology_csv_path  # noqa: PLC0415

    biology_wanted = bool(getattr(args, "movie", None) or getattr(args, "biology", False))
    extra_outputs = ([_biology_csv_path(args.output, args.group is not None)] if args.output and biology_wanted else [])
    extra_outputs += _figure_paths(plot)[1:] if plot is not None else []
    destinations += [("figure or biology output", path) for path in extra_outputs]
    inputs = [("result input", path) for path in args.results]
    inputs += [("experiments CSV", args.experiments)] if args.experiments is not None else []
    if _reject_destination_aliases(inputs, destinations):
        return 2
    if args.experiments is not None and args.replicate is not None:
        raise ValueError("Give --experiments or --replicate, not both. Nothing was written.")
    if args.experiments is not None:
        from .table import read_experiments_csv  # noqa: PLC0415

        experiments = read_experiments_csv(args.experiments)
    else:
        experiments = args.replicate
    read: list[Any] = []  # each result read once, for the table and the biology
    document = stats_table(args.results, labels=args.label, groups=args.group,
                           replicates=experiments, read=read)
    if biology_wanted:
        from .batch_biology import biology_block  # noqa: PLC0415

        document["biology"] = biology_block(document, read, args.movie)
    rates = bool(document["growth_rate_columns"])
    skipped = paths[1:2] if paths and not rates else []  # PREFIX_growth_rates.csv is second
    paths = [path for path in paths if path not in skipped]
    if args.json is not None:
        paths.append(Path(args.json).expanduser())
    if plot is not None:
        paths.append(plot)
    paths.extend(extra_outputs)
    existed = {path: os.path.lexists(path) for path in paths}
    with _output_transaction(paths):
        if args.output:
            write_table(document, args.output, plot=plot)
        elif plot is not None:
            write_plot(document, plot)
        if args.json is not None:
            payload = json.dumps(document, indent=1, ensure_ascii=False, allow_nan=False) + "\n"
            _atomic_write_bytes(args.json, payload.encode("utf-8"))
    print(format_table(document))
    if document.get("biology") is not None:
        print("\n" + document["biology"]["table_text"])
    for change in document["label_changes"]:
        print(f"label {change['original']!r} renamed to {change['label']!r}", file=sys.stderr)
    if not rates:
        note = "no movie has a usable growth rate"
        if skipped:
            note += f"; {skipped[0]} was not written"
            if os.path.lexists(skipped[0]):
                note += " and the older file of that name is unchanged"
        print(note)
    reports = []
    for replaced in (False, True):
        names = [str(path) for path in paths if existed[path] is replaced]
        if names:
            reports.append(f"{'replaced' if replaced else 'wrote'} " + ", ".join(names))
    if reports:
        print("; ".join(reports))
    return 0


def _check_command(args: argparse.Namespace) -> int:
    """``mtrack check``: linking and threshold sweeps, printed and optionally saved."""
    from .check import _factors, format_report, gate_sweep  # noqa: PLC0415
    from .io import _atomic_write_bytes  # noqa: PLC0415

    _check_calibration_arguments(args)
    source = _resolve_input(args)
    factors = (
        _parse_positive_csv(args.factors, "--factors")
        if args.factors is not None
        else None
    )
    if factors is not None:
        _factors(factors)  # refused before any tracking starts
    if args.json is not None:
        if not os.fspath(args.json).lower().endswith(".json"):
            raise ValueError(
                f"--json names the file to write and must end in .json; got "
                f"{args.json}. Nothing was tracked."
            )
        movie_input = source if isinstance(source, (str, os.PathLike)) else None
        if _reject_destination_aliases(
            [("movie input", movie_input), ("detections input", args.detections)],
            [("--json", args.json)],
        ):
            return 2
    kwargs = _track_arguments(args, source)
    sweep = {"only": args.only, **({"factors": factors} if factors is not None else {})}
    axes_line = ""
    try:
        document = gate_sweep(source, **sweep, **kwargs)
    except ValueError as refusal:
        # A plain stack `mtrack track` reads as time is read the same way here.
        kwargs.update(axes="TYX", _axes_inference=_plain_stack_axis(source, args, refusal))
        document = gate_sweep(source, **sweep, **kwargs)
        axes_line = "\nAxes: planes read as time; pass --axes ZYX if they are z slices."
    print(format_report(document, verbose=bool(args.verbose)) + axes_line)
    if selected := series_selection_line((document.get("movie") or {}).get("series")):
        print(selected)
    if args.json is not None:
        existed = os.path.lexists(os.fspath(args.json))
        payload = json.dumps(document, indent=1, ensure_ascii=False, allow_nan=False)
        with _output_transaction([args.json]):
            path = _atomic_write_bytes(args.json, (payload + "\n").encode("utf-8"))
        print(f"{'replaced' if existed else 'wrote'} {path}")
    return 0


def _suggest_report(
    suggestion: Mapping[str, Any], movie: Any, *, background: str, verbose: bool
) -> str:
    """What ``mtrack suggest`` prints: a labelled block, then the parameters.

    The block is built from the suggestion's fields; the stored ``note`` (it
    travels in ``params.detect_suggestion``) is unchanged. A measurement that
    took an unusual branch (no peak, a floor whose noise model does not hold,
    unmeasurable noise or slope) is reported by printing its note whole,
    because the note carries the warning.
    ``verbose`` adds today's paragraph and the note in full.
    """
    sampled = suggestion.get("n_frames_sampled")
    preamble = (
        f"Measured on {sampled} of {movie.n_frames} frames after background "
        f"subtraction (--background {background}), as mtrack track does before it "
        "detects. mtrack track repeats this on the frames it analyses: "
        "--frames, --max-frames, --background or --method can move its "
        "choice, and --threshold-snr fixes it."
    )
    note = str(suggestion.get("note", ""))
    full_note = note + _overlay_pointer(note, None, phrase="overlay")
    slope = suggestion.get("detection_count_log_slope")
    bracket = suggestion.get("detection_count_log_slope_bracket_snr")
    counts = suggestion.get("detection_count_log_slope_bracket_detections_per_frame")
    usual = (
        int(suggestion.get("n_peaks_measured") or 0) > 0
        and suggestion.get("knee_found")
        and suggestion.get("noise_response_measurable")
        and slope is not None
        and bracket
        and counts
    )
    lines: list[str] = []
    if verbose:
        lines.extend([preamble, "", full_note, ""])
    elif not usual:
        # A measurement that took an unusual branch: its note carries the
        # warning, so it is printed whole, wrapped like every other line.
        import textwrap  # noqa: PLC0415

        for paragraph in (preamble, full_note):
            lines.extend(
                textwrap.wrap(paragraph, width=100, break_long_words=False, break_on_hyphens=False)
            )
            lines.append("")
    else:
        sigma = float(suggestion["sigma_px"])
        calib = movie.calib
        spatial = calib.source != "assumed" or calib.pixel_size_source in {"metadata", "user"}
        fwhm = (
            f"{sigma * 2.355 * calib.pixel_size_um:.3f} µm FWHM"
            if spatial
            else f"{sigma * 2.355:.2f} px FWHM; pixel size not calibrated"
        )
        factor = 1.5 ** float(slope)
        driven = " (threshold-driven)" if float(slope) > 1 else ""
        lines.extend(_row(
            "measured",
            f"{sampled} of {movie.n_frames} frames after --background {background}; "
            "mtrack track re-measures on its own frames (--threshold-snr fixes it)",
        ))
        lines.extend(_row(
            "spot size",
            f"sigma {sigma:.2f} px ({fwhm}) from {suggestion.get('n_peaks_measured')} peaks",
        ))
        # The source in words; the floor is not printed twice when it chose the threshold.
        source = str(suggestion.get("threshold_source") or "")
        floor = suggestion.get("threshold_floor")
        chosen_by_floor = source == "null_floor" and floor == suggestion["threshold_snr"]
        lines.extend(_row(
            "threshold",
            f"threshold_snr {suggestion['threshold_snr']:g} (from the "
            f"{'noise floor' if source == 'null_floor' else source.replace('_', ' ')}) → "
            f"~{float(suggestion['detections_per_frame_at_threshold']):.0f} detections/frame"
            + ("" if chosen_by_floor else f" · noise floor {floor:g}"),
        ))
        lines.extend(_row(
            "sensitivity",
            f"{bracket[0]:g} → {bracket[1]:g} moves the count ~{counts[0]:.0f} → "
            f"~{counts[1]:.0f}/frame (slope {float(slope):.2f}): ×1.5 threshold, "
            f"÷{factor:.1f} count{driven}",
        ))
        lines.extend(_row(
            "check",
            "the Detections layer of mtrack track --html PAGE.html; raise the "
            "threshold if it marks empty background, lower it if it misses dim comets",
        ))
        lines.append("")
    for key in ("sigma_px", "threshold_snr", "min_separation_px", "edge_margin_px"):
        lines.append(f"  {key} = {suggestion[key]}")
    by_snr = suggestion.get("detections_per_frame_by_snr") or {}
    lines.append("")
    lines.extend(_row(
        "",
        "detections/frame by threshold_snr: "
        + " · ".join(f"{k}:{_NBSP}{v}" for k, v in by_snr.items()),
        indent=4,
        label_text="  ",
    ))
    return "\n".join(lines)


def _main(argv: Optional[list[str]] = None) -> int:
    """Run one parsed CLI command.

    Expected user-input errors are converted to concise command-line messages by
    :func:`main`. Keeping the command body separate leaves the library functions
    free to raise normally when called from Python.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Biological measurements: their own module and parser (mtrack.biology).
    if arguments[:1] == ["biology"]:
        from .biology import main as _biology_main  # noqa: PLC0415

        return _biology_main(arguments[1:], prog="mtrack biology")
    # Regions: rates by part of the image, its own parser (mtrack.regions).
    if arguments[:1] == ["regions"]:
        from .regions import main as _regions_main  # noqa: PLC0415

        return _regions_main(arguments[1:])
    unknown = _unknown_command_message(arguments)
    if unknown is not None:
        print(unknown, file=sys.stderr)
        return 2
    if arguments[:1] == ["gallery"]:
        from .gallery import main as _gallery_main  # noqa: PLC0415

        return _gallery_main(arguments[1:], prog="mtrack gallery")
    if arguments[:1] == ["planes"]:
        from .planes import main as _planes_main  # noqa: PLC0415

        return _planes_main(arguments[1:], prog="mtrack planes")
    args = _build_parser().parse_args(arguments)

    if args.command == "look":
        from .look import describe, look  # noqa: PLC0415

        report = look(args.result, movie=args.movie, frame=args.frame,
                      x=args.x, y=args.y, track_id=args.track_id, output=args.output, result_id=args.result_id)
        if args.json:
            print(json.dumps({**report, "summary": describe(report, limit=3)}, allow_nan=False))
        else:
            print(f"{describe(report)}\n\nFiles\n{report['picture_path']}")
        return 0

    if args.command == "suggest":
        frame_range = _resolve_frame_window(args, args.input)
        movie = _load_movie(
            args.input, axes=args.axes, z=args.z, channel=args.channel,
            frame_range=frame_range, compute_hash=False, series=args.series,
        )
        # mtrack track measures its threshold on the frames its detector sees,
        # which are background-subtracted. Measuring the raw frames here gave a
        # different number for the same movie (22 against 20 on the Zenodo EB3
        # movie), so this uses track's own preprocessing and defaults.
        defaults = inspect.signature(track).parameters
        processed, _record = _preprocess_movie(
            movie,
            background=args.background,
            background_radius_px=defaults["background_radius_px"].default,
            bleach=defaults["bleach"].default,
            correct_drift=False,
            denoise_method=defaults["denoise"].default,
            denoise_sigma=defaults["denoise_sigma"].default,
        )
        suggestion = _suggest_params(processed, method=DEFAULT_METHOD)
        print(_suggest_report(suggestion, movie, background=args.background,
                              verbose=bool(args.verbose)))
        if selected := series_selection_line(getattr(movie.meta, "_series", None)):
            print(selected)
        return 0

    if args.command == "synth":
        return _synth_command(args)
    if args.command == "apply-curation":
        return _apply_curation_command(args)
    if args.command == "kymograph":
        return _kymograph_command(args)
    if args.command == "kymograph-apply-review":
        return _kymograph_review_command(args)
    if args.command == "check":
        return _check_command(args)
    if args.command == "table":
        return _table_command(args)
    if args.command == "export":
        from .interop import export_tracks  # noqa: PLC0415
        from .io import read_result as _read_result  # noqa: PLC0415

        if args.to != "imagej" and (args.movie or args.no_movie or args.marks or args.kymograph):
            raise ValueError("--movie, --no-movie, --marks and --kymograph require --to imagej")
        exported = _read_result(args.result)
        written = export_tracks(exported, args.to, args.output, result_path=args.result,
                                movie_path=args.movie, no_movie=args.no_movie,
                                marks=args.marks, kymographs=args.kymograph)
        print(f"wrote {args.to}: {written}")
        if args.to == "imagej":
            print(f"In Fiji, run {written / 'open_in_fiji.ijm'}.")
        elif args.to != "geff":
            from .io import columns_guide_path  # noqa: PLC0415

            print(f"wrote {columns_guide_path(written)}")
        if args.to == "napari" and exported.source.filename:
            # The result names its movie, not its folder: find it for napari.
            from .movie_find import find_movie, missing_movie_line  # noqa: PLC0415

            found = find_movie(exported.source.filename, exported.source.sha256, [args.result])
            print(f"movie: {found}" if found is not None else missing_movie_line(
                exported.source.filename, how="open it in the same viewer"))
        return 0

    if args.command == "compare":
        from .compare import run_cli as _compare  # noqa: PLC0415

        return _compare(args)

    _check_calibration_arguments(args)
    source = _resolve_input(args)
    if args.html and not os.fspath(args.html).lower().endswith(".html"):
        raise ValueError(
            f"--html names the review page to write and must end in .html; got "
            f"{args.html}. Nothing was written."
        )
    destinations = [
        ("--output", args.output),
        ("--viewer-bundle", args.viewer_bundle),
        ("--html", args.html),
        *_csv_destinations(args.csv),
        ("--biology-json", getattr(args, "biology_json", None)),
    ]
    movie_input = (
        source
        if isinstance(source, (str, os.PathLike))
        else None
    )
    if _reject_destination_aliases(
        [("movie input", movie_input), ("detections input", args.detections),
         ("--roi-file input", args.roi_file)],
        destinations,
    ):
        return 2

    track_kwargs = _track_arguments(args, source)
    if args.command == "import-tracks":
        track_kwargs.update(
            tracks=args.tracks,
            tracks_format=args.tracks_format,
            tracker={"name": _tool_identifier(args.tracker_name), "version": args.tracker_version},
        )
    try:
        result = track(
            source,
            **track_kwargs,
            # The viewer bundle and the page embed the frames, so the movie has to
            # survive the run.
            keep_movie=bool(args.viewer_bundle or args.html),
            _infer_marker=args.marker_mode is None,
        )
    except ValueError as refusal:
        axes_inference = _plain_stack_axis(source, args, refusal)
        track_kwargs["axes"] = "TYX"
        result = track(
            source,
            **track_kwargs,
            keep_movie=bool(args.viewer_bundle or args.html),
            _infer_marker=args.marker_mode is None,
            _axes_inference=axes_inference,
        )

    biology_doc = None
    # The viewer colours growth away from the cell body green and toward it red
    # from the biology table's own classification (mtrack.biology.viewer_cell_body).
    viewer_classified = {} if (args.viewer_bundle or args.html) else None
    if getattr(args, "biology_json", None):
        # Biological measurements lead the text; their own module (mtrack.biology).
        from .biology import format_table as _biology_table, measure as _biology_measure  # noqa: PLC0415

        # The cell outline comes from the raw frames (the path or the loaded
        # movie): background subtraction removes the cytoplasm that outlines it.
        biology_doc = _biology_measure(result, source, _classified=viewer_classified)
        biology_doc["table_text"] = _biology_table(biology_doc)
        if args.verbose:
            print(biology_doc["table_text"] + "\n")
    viewer_cell_body = _viewer_cell_body(result, source, biology_doc, viewer_classified)
    disappearance = ((biology_doc or {}).get("measurements") or {}).get("comet_disappearance") or {}

    converted = (result.params.get("detect") or {}).get("imagej_results_conversion")
    if converted and converted.get("looks_calibrated"):
        print("ImageJ Results looks calibrated. If X and Y are in µm, use --fiji-results-units um.")
    # The default reply answers first in at most 60 words; --verbose keeps the
    # table, every flag and the trust lines.
    print(
        _short_reply(result, biology_doc, args if args.command == "track" else None) if not args.verbose else
        _summarise(
            result,
            html_path=args.html,
            verbose=bool(args.verbose),
            # mtrack check relinks with mtrack's linker, which supplied tracks
            # never ran through, so it is not offered for them.
            check_command=(
                None if args.command == "import-tracks"
                else lambda distance: _check_command_text(args, distance)
            ),
            event_row=disappearance.get("value") is None or bool(disappearance.get("withheld")),
        )
    )
    if selected := series_selection_line((result.params.get("load") or {}).get("series")):
        print(selected)
    if getattr(args, "_imagej_roi_note", None):
        print(args._imagej_roi_note)
    if converted:
        scale = converted["pixel_size_um"]
        if scale is not None:
            xy = f"Converted X and Y from µm to pixels at {scale:g} µm/px"
        elif "origin_xy" in converted:
            xy = "Converted X and Y from Fiji pixels to source pixels"
        else:
            xy = "Kept X and Y in pixels"
        if "origin_xy" in converted:
            x, y = converted["origin_xy"]
            xy += f" using Fiji origin (x {x:g}, y {y:g})"
        print(f"Read ImageJ Results. {xy} and subtracted 1 from {converted['frame_column']}.")

    # `track` replaces existing outputs (the connector re-runs into the same
    # paths), so it says which ones it replaced instead of refusing.
    replacing = {
        os.path.abspath(os.fspath(path))
        for _label, path in destinations
        if path is not None and os.path.lexists(os.fspath(path))
    }

    def _wrote(path: Any) -> str:
        verb = "replaced" if os.path.abspath(os.fspath(path)) in replacing else "wrote"
        return f"{verb} {path}"

    write_reports: list[str] = []
    with _output_transaction(
        [path for _label, path in destinations if path is not None]
    ):
        if args.output:
            path = _write_result(
                result, args.output, include_detections=not args.no_detections
            )
            write_reports.append(_wrote(path))
        if args.csv:
            body_distance = _csv_body_distance(result, source)
            for path in _write_csv(result, args.csv, body_distance_px=body_distance):
                write_reports.append(_wrote(path))
            write_reports.append(f"wrote {_columns_guide_path(args.csv)}")
        if biology_doc is not None:
            from .biology import _json_default as _biology_json  # noqa: PLC0415
            from .io import _atomic_write_bytes  # noqa: PLC0415

            text = json.dumps(biology_doc, indent=1, ensure_ascii=False, allow_nan=False,
                              default=_biology_json)
            path = _atomic_write_bytes(args.biology_json, (text + "\n").encode("utf-8"))
            write_reports.append(_wrote(path))
        if args.viewer_bundle:
            write_bundle = _optional("viewer", "write_bundle")
            if write_bundle is None:
                raise SystemExit(
                    "--viewer-bundle needs mtrack.viewer, which is not available in "
                    "this install"
                )
            # ``--no-detections`` has to reach the bundle too. Honouring it only for
            # the result gave the surprising pair of a small result beside a bundle
            # carrying every detection, which is the file the viewer has to load.
            path, n_bytes = write_bundle(
                result,
                args.viewer_bundle,
                movie=result.movie,
                include_detections=not args.no_detections,
                cell_body=viewer_cell_body,
            )
            write_reports.append(f"{_wrote(path)} ({n_bytes / 1e6:.1f} MB)")
        if args.html:
            write_page = _optional("viewer", "write_html")
            if write_page is None:
                raise SystemExit(
                    "--html needs mtrack.viewer, which is not available in this "
                    "install"
                )
            path, n_bytes = write_page(
                result,
                args.html,
                movie=result.movie,
                include_detections=not args.no_detections,
                cell_body=viewer_cell_body,
            )
            write_reports.append(
                f"{_wrote(path)} ({n_bytes / 1e6:.1f} MB)"
            )
    for report in write_reports:
        print(report)
    if not args.output and not args.csv and not args.viewer_bundle and not args.html:
        print("\n(no --output, --csv, --viewer-bundle or --html given, so nothing "
              "was written)", file=sys.stderr)
    return 0


_COMMANDS = (
    "track",
    "import-tracks",
    "export",
    "check",
    "table",
    "suggest",
    "synth",
    "apply-curation",
    "planes",
    "gallery",
    "look",
    "kymograph",
    "kymograph-apply-review",
)


def _unknown_command_message(arguments: Sequence[str]) -> Optional[str]:
    """A "did you mean" for a mistyped subcommand, or None.

    argparse lists every choice; a near miss deserves the one it was near.
    """
    if not arguments or arguments[0].startswith("-") or arguments[0] in _COMMANDS:
        return None
    import difflib  # noqa: PLC0415

    word = arguments[0]
    close = difflib.get_close_matches(word, _COMMANDS, n=1, cutoff=0.6)
    if not close:
        return None
    return (
        f"mtrack: error: unknown command {word!r}; did you mean {close[0]!r}? "
        f"(mtrack --help lists the commands: {', '.join(_COMMANDS)})"
    )


def _check_calibration_arguments(args: argparse.Namespace) -> None:
    """Refuse a non-positive calibration in the command line's own words."""
    for flag, attribute, example, unit in (
        ("--pixel-size-um", "pixel_size_um", "0.107", "micrometres per pixel"),
        ("--frame-interval-s", "frame_interval_s", "2", "seconds per frame"),
    ):
        value = getattr(args, attribute, None)
        if value is None:
            continue
        if not np.isfinite(value) or value <= 0:
            raise ValueError(
                f"{flag} must be a positive number of {unit}, for example "
                f"{flag} {example}; got {value:g}. Nothing was tracked."
            )


def print_answer(answer: Exception) -> int:
    """Print an answer last on stderr; return the status every entry point exits with."""
    from .io import ANSWER_EXIT_STATUS  # noqa: PLC0415

    sys.stdout.flush()
    print(f"error: {str(answer).strip()}", file=sys.stderr, flush=True)
    return ANSWER_EXIT_STATUS


def main(argv: Optional[list[str]] = None) -> int:
    """Entry point for ``python -m mtrack`` and the ``mtrack`` console script."""
    from .io import MovieAnswer, _AmbiguousAxes  # noqa: PLC0415

    try:
        return _main(argv)
    except MovieAnswer as answer:
        return print_answer(answer)
    except (NotImplementedError, OSError, ValueError) as exc:
        message = exc.cli_text() if isinstance(exc, _AmbiguousAxes) else str(exc).strip()
        message = message or type(exc).__name__
        print(f"error: {message}", file=sys.stderr)
        return 2

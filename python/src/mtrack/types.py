"""Shared object model for mtrack.

Every module in this package reads and writes the structures defined here, and
nothing else. They map one-to-one onto the JSON schemas in ``docs/CONTRACT.md``
— if you change a field here, change the contract in the same commit.

Design notes
------------
Tabular data is held in :class:`pandas.DataFrame`, not in lists of dataclasses.
Detections and track points are the hot path (a 300-frame movie routinely has
10^4-10^5 rows) and every consumer — linking, statistics, CSV export, the
viewer encoder — wants columnar access. Dataclasses are used only for the
small, named, top-level containers where attribute access aids readability.

Coordinates are always ``(y, x)`` in row/column order to match numpy indexing.
Frame indices are 0-based. Physical units are carried in the column name.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
import math
import os
import re
from typing import Any, Literal, Mapping, Optional

import numpy as np
import pandas as pd

SCHEMA_RESULT = "mtrack.result.v1"
SCHEMA_VIEWER = "mtrack.viewer.v1"
SCHEMA_GROUNDTRUTH = "mtrack.groundtruth.v1"
SCHEMA_KYMOGRAPH = "mtrack.kymograph.v1"
SCHEMA_KYMOGRAPH_REVIEW = "mtrack.kymograph.review.v1"
SCHEMA_REGIONS = "mtrack.regions.v1"
#: The receipt for one simulate -> track -> score round trip. Written by
#: :mod:`mtrack.roundtrip`; it names every file the run produced and carries the
#: truth, the recovery and the difference between them.
SCHEMA_ROUNDTRIP = "mtrack.synth.v1"
MAX_AXES_OVERRIDE_LENGTH = 64
MAX_SAFE_INTEGER = 2**53 - 1

CalibrationSource = Literal["metadata", "user", "assumed"]
AxesSource = Literal["metadata", "user", "inferred"]
SegmentKind = Literal["growth", "pause", "shrink"]
FlagLevel = Literal["info", "warn", "error"]
TrackStatus = Literal["unreviewed", "verified", "rejected"]
KymographInterpolation = Literal["nearest", "linear", "cubic"]
KymographReduce = Literal["mean", "max", "sum"]
KymographROISource = Literal["manual", "track_axis", "auto_ridge"]
KymographReviewStatus = Literal["proposed", "accepted", "rejected"]
KymographDirection = Literal["start_to_end", "end_to_start", "unknown"]
KymographDirectionSource = Literal[
    "reviewer",
    "track_motion",
    "unknown",
]
KymographMarkerMode = Literal[
    "lattice",
    "labelled_tip",
    "comet",
    "unknown",
]
KymographImageStage = Literal["loaded"]

#: Stable built-in QC flag codes and their contract levels.  Unknown codes are
#: still permitted for downstream extensions, but a built-in code may never be
#: emitted at a different level: consumers use the level to compute their
#: verdict, so changing it is a semantic contract change rather than styling.
#:
#: This lives beside :class:`Flag`, rather than in :mod:`mtrack.qc`, so the
#: object-model guard applies equally to pipeline, curation, and deserialised
#: flags without introducing a ``types -> qc -> types`` import cycle.
QC_FLAG_LEVELS: dict[str, FlagLevel] = {
    "no_calibration": "warn",
    "dynamics_skipped_no_calibration": "warn",
    "orientation_unresolved": "warn",
    "many_short_tracks": "warn",
    "linking_too_permissive": "warn",
    "detection_count_threshold_dependent": "warn",
    "no_detections": "warn",
    "low_snr": "warn",
    "drift_uncorrected": "warn",
    "drift_not_estimable": "warn",
    "few_tracks": "warn",
    "implausible_speed": "warn",
    "noise_dominated_tracking": "warn",
    "many_interpolated_points": "warn",
    "segments_from_comets": "info",
    "labelled_tip_mode_asserted": "info",
    "marker_mode_unrecorded": "warn",
    "dynamics_below_phase_resolution": "warn",
    "catastrophe_near_sampling_ceiling": "warn",
    "border_censoring_informative": "info",
    "catastrophe_bracket_inverted": "warn",
    "human_curated": "info",
    "assistant_edits_unreviewed": "warn",
    "dynamics_stale_after_curation": "warn",
    "curation_log_inconsistent": "warn",
    # The analysis covers only a region of interest, not the whole field.
    "roi_restricted": "info",
    # Detections came from outside mtrack, so the checks that read mtrack's own
    # detector response could not run. ``warn`` on purpose: a run whose
    # detection stage was not assessed must not grade better than one whose
    # detection stage was assessed and passed.
    "detection_quality_unassessed": "warn",
    # cli.track raises it for a ``max`` or ``mean`` Z projection: speeds are
    # 2-D estimates that can understate motion through z.
    "z_projection_2d": "warn",
    # Padding (one value in every frame, touching the border) was treated as
    # outside the image. Information about scope; it withholds nothing.
    "padding_excluded": "info",
    # cli.track: one focal plane of a Z stack (in-plane speeds; endings may be
    # plane exits), and a projection whose volume scan exceeds 10% of the
    # interval.
    "z_plane_2d": "warn",
    "z_scan_time": "warn",
    # cli.track: non-square pixels were resampled to square on load, and a file
    # that gave X only had Y assumed equal to it.
    "pixels_resampled": "info",
    "pixel_y_assumed": "info",
    # cli.track raises it when another tool linked the tracks
    # (``track(tracks=...)``): mtrack kept the links and cannot check them.
    "linking_external": "warn",
}
QC_FLAG_CODES = frozenset(QC_FLAG_LEVELS)
CALIBRATION_SOURCES: tuple[CalibrationSource, ...] = ("metadata", "user", "assumed")
AXES_SOURCES: tuple[AxesSource, ...] = ("metadata", "user", "inferred")
TRACK_STATUSES: tuple[TrackStatus, ...] = ("unreviewed", "verified", "rejected")
KYMOGRAPH_INTERPOLATIONS: tuple[KymographInterpolation, ...] = (
    "nearest",
    "linear",
    "cubic",
)
KYMOGRAPH_REDUCERS: tuple[KymographReduce, ...] = ("mean", "max", "sum")
KYMOGRAPH_ROI_SOURCES: tuple[KymographROISource, ...] = (
    "manual",
    "track_axis",
    "auto_ridge",
)
KYMOGRAPH_REVIEW_STATUSES: tuple[KymographReviewStatus, ...] = (
    "proposed",
    "accepted",
    "rejected",
)
KYMOGRAPH_DIRECTIONS: tuple[KymographDirection, ...] = (
    "start_to_end",
    "end_to_start",
    "unknown",
)
KYMOGRAPH_DIRECTION_SOURCES: tuple[KymographDirectionSource, ...] = (
    "reviewer",
    "track_motion",
    "unknown",
)
KYMOGRAPH_MARKER_MODES: tuple[KymographMarkerMode, ...] = (
    "lattice",
    "labelled_tip",
    "comet",
    "unknown",
)
KYMOGRAPH_IMAGE_STAGES: tuple[KymographImageStage, ...] = ("loaded",)


def _safe_value_repr(value: Any) -> str:
    """Represent hostile values without letting their ``repr`` mask an error."""
    try:
        return repr(value)
    except Exception:  # noqa: BLE001 - error reporting must not invoke user failure
        return f"<{type(value).__name__} value>"


def _positive_bytes_from_env(name: str) -> Optional[int]:
    """The byte count in environment variable ``name``; None when unset or empty.

    Anything other than a positive whole number of bytes is refused, so a
    spelling such as ``32G`` or ``1e9`` is reported instead of ignored.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if not (text.isascii() and text.isdigit()) or int(text) <= 0:
        raise ValueError(
            f"{name} must be a positive whole number of bytes, such as "
            f"{32 << 30} for 32 GiB; it is set to {text[:40]!r}. Correct it or "
            "unset it."
        )
    return int(text)


def _generated_at_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_utc_timestamp(value: Any, field: str) -> str:
    """Validate a timezone-aware ISO-8601 instant on the UTC timeline.

    ``datetime.fromisoformat`` also accepts date-only strings and naive local
    datetimes. Neither is an instant, and accepting one on a wire field whose
    contract says UTC lets different consumers assign different moments to the
    same document. Writers use the canonical ``...Z`` spelling, while readers
    also accept the equivalent explicit ``+00:00`` offset.
    """
    if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00|\+0000|\+00:00)",
        value,
    ):
        raise ValueError(f"{field} must be a timezone-aware UTC ISO timestamp")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(
            f"{field} must be a timezone-aware UTC ISO timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{field} must be a timezone-aware UTC ISO timestamp")
    return value


def _safe_whole_number(value: Any, field: str) -> int:
    """Parse an interoperable integer without bool/string/fraction coercion."""
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{field} must be a safe finite integer; got {value!r}")
    if isinstance(value, (int, np.integer)):
        integer = int(value)
    elif isinstance(value, (float, np.floating)):
        numeric = float(value)
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise ValueError(f"{field} must be a safe finite integer; got {value!r}")
        integer = int(numeric)
    else:
        raise ValueError(f"{field} must be a safe finite integer; got {value!r}")
    if abs(integer) > MAX_SAFE_INTEGER:
        raise ValueError(f"{field} must be a safe finite integer; got {value!r}")
    return integer


def _safe_finite_number(value: Any, field: str) -> float:
    """Parse a JSON-compatible real number without bool/string coercion."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"{field} must be a finite number; got {_safe_value_repr(value)}"
        )
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"{field} must be a finite number; got {_safe_value_repr(value)}"
        ) from exc
    if not math.isfinite(number):
        raise ValueError(
            f"{field} must be a finite number; got {_safe_value_repr(value)}"
        )
    return number

#: Columns of the detections table: the ones every consumer may rely on.
#:
#: Extra columns are permitted on the in-memory table — nothing rejects them —
#: but they are NOT carried through to the output. ``mtrack.result.v1`` gives
#: the detection object a fixed key set (``docs/CONTRACT.md``), so the writer
#: emits these columns plus whichever of :data:`COMET_MEASUREMENT_COLUMNS` are
#: present, and the reader projects an incoming document back onto the same
#: set. An extra column therefore survives in memory and is dropped by a JSON
#: round trip, in both directions. To carry a per-detection measurement across
#: the seam, declare it in :data:`COMET_MEASUREMENT_COLUMNS`. Note that
#: ``link(carry_columns=...)`` will carry *any* column present on the
#: detections table onto ``Result.points``, declared or not; an undeclared one
#: then disappears at the point seam too, because the track payload emits the
#: same fixed key set. Carrying alone is not enough — declaring is.
DETECTION_COLUMNS = (
    "frame",       # int, 0-based
    "det_id",      # int, unique within the movie
    "y_px",        # float, sub-pixel row
    "x_px",        # float, sub-pixel column
    "intensity",   # float, background-subtracted peak or integrated signal
    "snr",         # float, peak over local background noise
    "sigma_px",    # float, spot width estimate
    "angle_rad",   # float or NaN, long-axis orientation for elongated comets
    "elongation",  # float or NaN, major/minor axis ratio
)

#: Optional, scientifically defined measurements emitted by comet-aware
#: detectors, and the confidence another detector gave each spot. Unlike
#: arbitrary implementation-detail columns, these fields are part of
#: ``mtrack.result.v1`` and survive linking and JSON round-trips.
COMET_MEASUREMENT_COLUMNS = (
    "tip_y_px",         # float or NaN, estimated plus-end row
    "tip_x_px",         # float or NaN, estimated plus-end column
    # Canonical operational name: this is an image-profile measurement, not
    # polymer length or a universal biochemical cap length.  The old v1 name
    # remains a byte-equal compatibility alias.
    "comet_halfmax_extent_px",
    "comet_front_halfwidth_px",
    "comet_rear_halfwidth_px",
    # Descriptive 0..1 half-width asymmetry, not a calibrated probability.
    "tip_direction_asymmetry",
    "comet_length_px",  # deprecated v1 alias of comet_halfmax_extent_px
    # float or NaN, a supplied detector's own score (unitless, higher is more
    # confident), kept as its table gave it; mtrack's detectors write none.
    "score",
)

#: Columns of the long-format track points table.
POINT_COLUMNS = (
    "track_id",    # int
    "frame",       # int
    "y_px",        # float
    "x_px",        # float
    "det_id",      # int, or -1 for an interpolated gap point
    "gap",         # bool, True when the point was filled by gap closing
)


def _point_table_plainly_valid(points: pd.DataFrame) -> bool:
    """True when whole-column checks prove :func:`_validate_point_table` passes.

    Native integer ids and frames in range, finite native float coordinates,
    no repeated (track, frame), a numpy bool ``gap`` and an in-range integer
    ``det_id``: every per-row check then passes. Anything else, including a
    nullable or object column, returns False and the row checks decide.
    """
    try:
        def whole(name: str, low: int) -> Optional[np.ndarray]:
            column = points[name]
            if not isinstance(column, pd.Series) or column.dtype.kind not in "iu":
                return None
            if column.isna().any():
                return None
            values = column.to_numpy()
            if values.size and (
                int(values.min()) < low or int(values.max()) > MAX_SAFE_INTEGER
            ):
                return None
            return values

        track_ids = whole("track_id", 0)
        frames = whole("frame", 0)
        if track_ids is None or frames is None:
            return False
        for name in ("y_px", "x_px"):
            column = points[name]
            if not isinstance(column, pd.Series) or column.dtype.kind != "f":
                return False
            if not np.isfinite(column.to_numpy(dtype=float)).all():
                return False
        pairs = np.stack([track_ids.astype(np.int64), frames.astype(np.int64)], axis=1)
        if len(np.unique(pairs, axis=0)) != len(pairs):
            return False
        if "gap" in points:
            gap = points["gap"]
            if not isinstance(gap, pd.Series) or gap.dtype != np.dtype(bool):
                return False
        if "det_id" in points and whole("det_id", -1) is None:
            return False
        return True
    except Exception:  # noqa: BLE001 - any doubt goes to the row checks
        return False


def _validate_point_table(
    points: Any,
    *,
    label: str = "points",
    validate_detection_references: bool = False,
) -> None:
    """Validate the point-table invariants shared by public consumers.

    Result JSON validates these at its serialization boundary, but the analysis
    and interop functions also accept an in-memory :class:`Result` or DataFrame.
    Their casts must not turn strings, booleans, fractional frames, duplicate
    observations, or non-finite coordinates into apparently valid science.

    ``det_id`` and ``gap`` remain optional for the lower-level statistics API.
    Its hand-built tables need not use movie-global detection identifiers. The
    stricter relationship between those fields is enabled by interop exporters,
    which consume a complete :class:`Result`; it preserves the legitimate manual
    point spelling ``det_id == -1, gap == False``.
    """
    if not isinstance(points, pd.DataFrame):
        raise ValueError(f"{label} must be a pandas DataFrame")
    required = ("track_id", "frame", "y_px", "x_px")
    missing = [field for field in required if field not in points]
    if missing:
        raise ValueError(f"{label} is missing required columns: {missing}")
    if points.empty:
        return
    if not validate_detection_references and _point_table_plainly_valid(points):
        # Whole-column checks proved every per-row check below passes; the
        # row loops run only when one might fail, to name the first offender.
        return

    track_ids: list[int] = []
    frames: list[int] = []
    for row_index, value in points["track_id"].items():
        track_id = _safe_whole_number(value, f"{label}[{row_index}].track_id")
        if track_id < 0:
            raise ValueError(
                f"{label}[{row_index}].track_id must be non-negative; got {value!r}"
            )
        track_ids.append(track_id)
    for row_index, value in points["frame"].items():
        frame = _safe_whole_number(value, f"{label}[{row_index}].frame")
        if frame < 0:
            raise ValueError(
                f"{label}[{row_index}].frame must be non-negative; got {value!r}"
            )
        frames.append(frame)
    for coordinate in ("y_px", "x_px"):
        for row_index, value in points[coordinate].items():
            _safe_finite_number(value, f"{label}[{row_index}].{coordinate}")

    seen: set[tuple[int, int]] = set()
    for row_index, key in zip(points.index, zip(track_ids, frames), strict=True):
        if key in seen:
            raise ValueError(
                f"{label} has duplicate frame {key[1]} in track {key[0]} "
                f"(including row {row_index})"
            )
        seen.add(key)

    gaps: list[bool] | None = None
    if "gap" in points:
        gaps = []
        for row_index, value in points["gap"].items():
            if not isinstance(value, (bool, np.bool_)):
                raise ValueError(
                    f"{label}[{row_index}].gap must be a boolean; got "
                    f"{_safe_value_repr(value)}"
                )
            gaps.append(bool(value))

    if "det_id" in points:
        seen_detection_ids: set[int] = set()
        for position, (row_index, value) in enumerate(points["det_id"].items()):
            det_id = _safe_whole_number(value, f"{label}[{row_index}].det_id")
            if det_id < -1:
                raise ValueError(
                    f"{label}[{row_index}].det_id must be -1 or non-negative; "
                    f"got {value!r}"
                )
            if (
                validate_detection_references
                and gaps is not None
                and gaps[position]
                and det_id != -1
            ):
                raise ValueError(
                    f"{label}[{row_index}] gap points must use det_id -1"
                )
            if validate_detection_references and det_id >= 0:
                if det_id in seen_detection_ids:
                    raise ValueError(
                        f"{label} uses detection id {det_id} more than once"
                    )
                seen_detection_ids.add(det_id)

#: Columns of the per-track statistics table.
TRACK_STAT_COLUMNS = (
    "track_id", "start_frame", "end_frame", "n_points", "n_gaps",
    "duration_s", "displacement_um", "path_length_um", "straightness",
    "mean_speed_um_min", "speed_sd_um_min", "direction_rad", "msd_alpha",
)

#: Columns of the dynamic-instability segment table.
SEGMENT_COLUMNS = (
    "track_id", "segment_index", "kind", "start_frame", "end_frame",
    "duration_s", "length_um", "speed_um_min", "r2",
)

#: Optional diagnostics with contract-defined meaning. ``backward`` identifies
#: a negative-slope interval in comet mode: it is not observable shrinkage and
#: must not be counted as growth exposure.
SEGMENT_DIAGNOSTIC_COLUMNS = ("backward",)
#: Whether the segment enters the movie's growth rate, written by
#: ``dynamics.compute_summary`` beside the rate.
SEGMENT_DIAGNOSTIC_COLUMNS += ("counts_for_growth_rate",)


def empty_frame(columns: tuple[str, ...]) -> pd.DataFrame:
    """An empty DataFrame with the right columns, so downstream code never has
    to special-case "nothing was found"."""
    return pd.DataFrame({name: pd.Series(dtype="float64") for name in columns})


@dataclass
class Calibration:
    """Physical scale of a movie.

    ``pixel_size_um`` and ``frame_interval_s`` are the two numbers that convert
    every pixel measurement into a publishable one. When they are unknown we
    still produce pixel/frame results, but ``source == "assumed"`` and the QC
    layer raises ``no_calibration``. The positive fallback values are
    serialization conveniences, not measurements. ``pixel_size_source`` and
    ``frame_interval_source`` preserve exact per-axis provenance so slicing or
    resampling cannot turn a transformed fallback into an apparently supplied
    value. "Per-axis" there means the *spatial* and *temporal* axes, which are
    independently derived and so are independently sourced.

    It does **not** mean X and Y. ``pixel_size_um`` is one scalar covering both
    image axes, and every consumer multiplies a Y displacement and an X
    displacement by that same number. Anisotropic pixels therefore cannot be
    represented here, and the loaders do not silently pick one axis: when a
    file declares different sampling along X and Y, ``mtrack.io`` withholds the
    metadata pixel size and warns, rather than reporting distances that are
    wrong by the pixel aspect ratio. Supporting non-square pixels means
    widening this class, not patching the readers.
    """

    pixel_size_um: float = 0.1
    frame_interval_s: float = 1.0
    source: CalibrationSource = "assumed"
    pixel_size_source: Optional[CalibrationSource] = None
    frame_interval_source: Optional[CalibrationSource] = None

    def __post_init__(self) -> None:
        """Reject calibration that cannot define physical units.

        Validation belongs here rather than in individual loaders: callers can
        construct ``Calibration`` directly, and result readers, synthetic data,
        preprocessors and import adapters all share this object. Accepting
        infinity is especially dangerous because strict JSON turns it into
        ``null`` while the provenance can still claim ``"user"``.
        """
        for name in ("pixel_size_um", "frame_interval_s"):
            raw = getattr(self, name)
            if isinstance(raw, (bool, np.bool_)) or not isinstance(
                raw, (int, float, np.integer, np.floating)
            ):
                raise ValueError(
                    f"Calibration.{name} must be a positive finite number; "
                    f"got {_safe_value_repr(raw)}"
                )
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"Calibration.{name} must be a positive finite number; "
                    f"got {_safe_value_repr(raw)}"
                ) from exc
            if not math.isfinite(value) or value <= 0:
                raise ValueError(
                    f"Calibration.{name} must be a positive finite number; "
                    f"got {_safe_value_repr(raw)}"
                )
            setattr(self, name, value)

        if self.source not in CALIBRATION_SOURCES:
            raise ValueError(
                "Calibration.source must be one of "
                f"{list(CALIBRATION_SOURCES)}; got {self.source!r}"
            )
        for name in ("pixel_size_source", "frame_interval_source"):
            axis_source = getattr(self, name)
            if axis_source is not None and axis_source not in CALIBRATION_SOURCES:
                raise ValueError(
                    f"Calibration.{name} must be one of "
                    f"{list(CALIBRATION_SOURCES)} or None; got {axis_source!r}"
                )
            if axis_source is None and self.source != "assumed":
                # Legacy constructors with a confident aggregate source knew
                # both axes; make that exact provenance structural.
                setattr(self, name, self.source)

        if self.source != "assumed" and (
            self.pixel_size_source == "assumed"
            or self.frame_interval_source == "assumed"
        ):
            raise ValueError(
                "Calibration.source must be 'assumed' when either per-axis "
                "calibration source is assumed"
            )
        if (
            self.pixel_size_source is not None
            and self.frame_interval_source is not None
        ):
            axis_sources = {
                self.pixel_size_source,
                self.frame_interval_source,
            }
            expected_source: CalibrationSource = (
                "assumed"
                if "assumed" in axis_sources
                else ("user" if "user" in axis_sources else "metadata")
            )
            if self.source != expected_source:
                raise ValueError(
                    "Calibration.source disagrees with per-axis provenance: "
                    f"expected {expected_source!r}, got {self.source!r}"
                )

    @property
    def um_per_frame_to_um_per_min(self) -> float:
        """Multiplier turning a per-frame displacement in µm into µm/min."""
        return 60.0 / self.frame_interval_s

    def px_to_um(self, value_px: float | np.ndarray) -> float | np.ndarray:
        return value_px * self.pixel_size_um

    def frames_to_s(self, n_frames: float | np.ndarray) -> float | np.ndarray:
        return n_frames * self.frame_interval_s

    def speed_px_per_frame_to_um_min(
        self, speed: float | np.ndarray
    ) -> float | np.ndarray:
        return speed * self.pixel_size_um * 60.0 / self.frame_interval_s


@dataclass
class SourceMeta:
    """Provenance of the analysed pixels."""

    filename: Optional[str] = None
    path: Optional[str] = None
    sha256: Optional[str] = None
    n_frames: int = 0
    height_px: int = 0
    width_px: int = 0
    dtype: str = "float32"
    channel: int = 0
    z_reduction: Optional[str | int] = None
    axes_override: Optional[str] = None
    raw_axes: Optional[str] = None
    effective_axes: Optional[str] = None
    axis_interpretation_source: Optional[AxesSource] = None

    def __post_init__(self) -> None:
        if self.path is not None:
            try:
                path = os.fspath(self.path)
            except TypeError as exc:
                raise ValueError("SourceMeta.path must be a filesystem path or null") from exc
            if not isinstance(path, str):
                raise ValueError("SourceMeta.path must resolve to text, not bytes")
            self.path = path
        if self.z_reduction is not None:
            if (
                isinstance(self.z_reduction, (int, np.integer))
                and not isinstance(self.z_reduction, bool)
                and int(self.z_reduction) >= 0
            ):
                self.z_reduction = int(self.z_reduction)
            elif not (
                isinstance(self.z_reduction, str)
                and self.z_reduction in {"max", "mean", "middle"}
            ):
                raise ValueError(
                    "SourceMeta.z_reduction must be max, mean, middle, "
                    "a nonnegative integer, or None"
                )
        for field_name, value in (
            ("axes_override", self.axes_override),
            ("raw_axes", self.raw_axes),
            ("effective_axes", self.effective_axes),
        ):
            if value is None:
                continue
            if (
                not isinstance(value, str)
                or not value
                or len(value) > MAX_AXES_OVERRIDE_LENGTH
                or not value.isascii()
                or not value.isalpha()
                or value != value.upper()
                or value.count("Y") != 1
                or value.count("X") != 1
                or any(
                    value.count(axis) > 1
                    for axis in set(value)
                    if axis != "Q"
                )
            ):
                raise ValueError(
                    f"SourceMeta.{field_name} must contain 1 to "
                    f"{MAX_AXES_OVERRIDE_LENGTH} uppercase ASCII axis letters "
                    "with exactly one Y and one X; only Q may repeat"
                )
        if (
            self.axis_interpretation_source is not None
            and self.axis_interpretation_source not in AXES_SOURCES
        ):
            raise ValueError(
                "SourceMeta.axis_interpretation_source must be 'metadata', "
                "'user', 'inferred', or None"
            )
        if (
            self.effective_axes is None
            and self.axis_interpretation_source is not None
        ):
            raise ValueError(
                "SourceMeta.axis_interpretation_source requires "
                "SourceMeta.effective_axes"
            )
        if self.axes_override is not None:
            if (
                self.effective_axes is not None
                and self.effective_axes != self.axes_override
            ):
                raise ValueError(
                    "SourceMeta.effective_axes must equal axes_override when "
                    "an override was used"
                )
            if self.axis_interpretation_source not in (None, "user"):
                raise ValueError(
                    "SourceMeta.axis_interpretation_source must be 'user' when "
                    "axes_override was used"
                )
            if self.channel != 0 and "C" not in self.axes_override:
                raise ValueError(
                    "SourceMeta.channel must be 0 when axes_override has no C axis"
                )
            if (
                self.z_reduction not in (None, "max")
                and "Z" not in self.axes_override
            ):
                raise ValueError(
                    "SourceMeta.z_reduction must be null or max when "
                    "axes_override has no Z axis"
                )

    def to_dict(self, calib: Calibration) -> dict[str, Any]:
        out = asdict(self)
        # ``path`` is useful while a process is running, but an absolute local
        # path is neither portable provenance nor safe shared metadata: it puts
        # usernames and directory layouts into result identity. ``filename``
        # plus the content hash identify the input without exposing its host.
        out["path"] = None
        out["pixel_size_um"] = calib.pixel_size_um
        out["frame_interval_s"] = calib.frame_interval_s
        out["calibration_source"] = calib.source
        out["pixel_size_calibration_source"] = calib.pixel_size_source
        out["frame_interval_calibration_source"] = calib.frame_interval_source
        return out


@dataclass
class Movie:
    """A loaded, single-channel time series.

    ``frames`` is ``(T, Y, X)`` float32. Loaders convert to float32 once, at the
    door, so no downstream module has to think about integer overflow or about
    whether a given file gave us uint8, uint12-in-uint16, or float.
    """

    frames: np.ndarray
    calib: Calibration = field(default_factory=Calibration)
    meta: SourceMeta = field(default_factory=SourceMeta)

    def __post_init__(self) -> None:
        if not isinstance(self.frames, np.ndarray):
            raise ValueError(
                "Movie.frames must be a numeric numpy array with shape (T, Y, X)"
            )
        if self.frames.ndim != 3:
            raise ValueError(
                f"Movie.frames must be (T, Y, X); got shape {self.frames.shape}"
            )
        if any(size < 1 for size in self.frames.shape):
            raise ValueError(
                "Movie.frames dimensions must all be greater than zero; "
                f"got shape {self.frames.shape}"
            )
        if not np.issubdtype(self.frames.dtype, np.number) or np.issubdtype(
            self.frames.dtype, np.complexfloating
        ):
            raise ValueError(
                "Movie.frames must contain real numeric pixels; "
                f"got dtype {self.frames.dtype}"
            )
        if self.frames.dtype != np.float32:
            with np.errstate(over="ignore", invalid="ignore"):
                self.frames = self.frames.astype(np.float32, copy=False)
        if not np.isfinite(self.frames).all():
            raise ValueError("Movie.frames must contain only finite pixel values")
        t, h, w = self.frames.shape
        self.meta.n_frames, self.meta.height_px, self.meta.width_px = t, h, w

    @property
    def n_frames(self) -> int:
        return int(self.frames.shape[0])

    @property
    def shape_yx(self) -> tuple[int, int]:
        return int(self.frames.shape[1]), int(self.frames.shape[2])

    def __len__(self) -> int:
        return self.n_frames


@dataclass
class Kymograph:
    """A sampled intensity kymograph with its complete source-pixel mapping.

    ``image`` has shape ``(T, L)``. Each row maps to the corresponding entry in
    ``frame_indices`` and each column maps to ``coords_yx`` in source-pixel
    ``(y, x)`` order. The class keeps sampling and review provenance beside the
    pixels so a displayed slope can always be traced back to the movie.

    ``track_id`` is retained as a compatibility spelling of
    ``source_track_id``. New code should use ``source_track_id``; construction
    through either spelling produces both values.
    """

    image: np.ndarray
    coords_yx: np.ndarray
    vertices_yx: np.ndarray
    width_px: float
    step_px: float
    calib: Calibration = field(default_factory=Calibration)
    track_id: Optional[int] = None
    frame_indices: Optional[np.ndarray] = None
    interpolation: KymographInterpolation = "linear"
    reduce: KymographReduce = "mean"
    roi_source: KymographROISource = "manual"
    review_status: KymographReviewStatus = "proposed"
    source_track_id: Optional[int] = None
    growth_direction: KymographDirection = "unknown"
    direction_source: KymographDirectionSource = "unknown"
    marker_mode: KymographMarkerMode = "unknown"
    image_stage: KymographImageStage = "loaded"

    def __post_init__(self) -> None:
        image = np.asarray(self.image)
        if image.ndim != 2:
            raise ValueError(
                f"Kymograph.image must be (T, L); got shape {image.shape}"
            )
        if image.shape[0] < 1 or image.shape[1] < 2:
            raise ValueError(
                "Kymograph.image needs at least one frame and two distance "
                f"samples; got shape {image.shape}"
            )
        if not np.isfinite(image).all():
            raise ValueError("Kymograph.image contains NaN or infinity")
        self.image = np.ascontiguousarray(image, dtype=np.float32)

        coords = np.asarray(self.coords_yx, dtype=float)
        if coords.ndim != 2 or coords.shape != (image.shape[1], 2):
            raise ValueError(
                "Kymograph.coords_yx must have shape "
                f"({image.shape[1]}, 2); got {coords.shape}"
            )
        if not np.isfinite(coords).all():
            raise ValueError("Kymograph.coords_yx contains NaN or infinity")
        self.coords_yx = np.ascontiguousarray(coords, dtype=np.float64)

        vertices = np.asarray(self.vertices_yx, dtype=float)
        if vertices.ndim != 2 or vertices.shape[1:] != (2,) or len(vertices) < 2:
            raise ValueError(
                "Kymograph.vertices_yx must be at least two (y, x) vertices; "
                f"got shape {vertices.shape}"
            )
        if not np.isfinite(vertices).all():
            raise ValueError("Kymograph.vertices_yx contains NaN or infinity")
        self.vertices_yx = np.ascontiguousarray(vertices, dtype=np.float64)

        for name in ("width_px", "step_px"):
            raw = getattr(self, name)
            try:
                value = float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"Kymograph.{name} must be a positive finite number; "
                    f"got {raw!r}"
                ) from exc
            if not math.isfinite(value) or value <= 0:
                raise ValueError(
                    f"Kymograph.{name} must be a positive finite number; "
                    f"got {raw!r}"
                )
            setattr(self, name, value)

        if self.frame_indices is None:
            frames = np.arange(image.shape[0], dtype=np.int64)
        else:
            raw_values = self.frame_indices
            raw_frames = np.asarray(self.frame_indices)
            if raw_frames.ndim != 1 or raw_frames.shape[0] != image.shape[0]:
                raise ValueError(
                    "Kymograph.frame_indices must have one entry per image row; "
                    f"got shape {raw_frames.shape} for {image.shape[0]} rows"
                )
            frames = np.asarray(
                [
                    _safe_whole_number(value, "Kymograph.frame_indices")
                    for value in (
                        raw_values
                        if isinstance(raw_values, (list, tuple))
                        else raw_frames
                    )
                ],
                dtype=np.int64,
            )
        if np.any(frames < 0):
            raise ValueError("Kymograph.frame_indices cannot contain negative frames")
        if len(frames) > 1 and np.any(np.diff(frames) <= 0):
            raise ValueError(
                "Kymograph.frame_indices must be strictly increasing so time "
                "and endpoint slopes have one meaning"
            )
        self.frame_indices = np.ascontiguousarray(frames, dtype=np.int64)

        if self.track_id is not None:
            self.track_id = _safe_whole_number(
                self.track_id, "Kymograph.track_id"
            )
        if self.source_track_id is not None:
            self.source_track_id = _safe_whole_number(
                self.source_track_id, "Kymograph.source_track_id"
            )
        if self.track_id is not None and self.track_id < 0:
            raise ValueError("Kymograph.track_id must be nonnegative")
        if self.source_track_id is not None and self.source_track_id < 0:
            raise ValueError("Kymograph.source_track_id must be nonnegative")
        if (
            self.track_id is not None
            and self.source_track_id is not None
            and self.track_id != self.source_track_id
        ):
            raise ValueError(
                "Kymograph.track_id and source_track_id must agree when both "
                "are supplied"
            )
        if self.source_track_id is None:
            self.source_track_id = self.track_id
        if self.track_id is None:
            self.track_id = self.source_track_id

        enums = (
            ("interpolation", self.interpolation, KYMOGRAPH_INTERPOLATIONS),
            ("reduce", self.reduce, KYMOGRAPH_REDUCERS),
            ("roi_source", self.roi_source, KYMOGRAPH_ROI_SOURCES),
            ("review_status", self.review_status, KYMOGRAPH_REVIEW_STATUSES),
            ("growth_direction", self.growth_direction, KYMOGRAPH_DIRECTIONS),
            (
                "direction_source",
                self.direction_source,
                KYMOGRAPH_DIRECTION_SOURCES,
            ),
            ("marker_mode", self.marker_mode, KYMOGRAPH_MARKER_MODES),
            ("image_stage", self.image_stage, KYMOGRAPH_IMAGE_STAGES),
        )
        for name, value, allowed in enums:
            if value not in allowed:
                raise ValueError(
                    f"Kymograph.{name} must be one of {list(allowed)}; "
                    f"got {value!r}"
                )
        if self.growth_direction == "unknown" and self.direction_source != "unknown":
            raise ValueError(
                "Kymograph.direction_source must be 'unknown' when "
                "growth_direction is unknown"
            )
        if self.growth_direction != "unknown" and self.direction_source == "unknown":
            raise ValueError(
                "Kymograph.direction_source must identify how a known "
                "growth_direction was established"
            )
        if (
            self.direction_source == "track_motion"
            and self.roi_source != "track_axis"
        ):
            raise ValueError(
                "Kymograph.direction_source='track_motion' requires "
                "roi_source='track_axis'"
            )

    @property
    def n_frames(self) -> int:
        return int(self.image.shape[0])

    @property
    def length_px(self) -> float:
        """Arc length represented by the sampled distance columns."""
        return float((self.image.shape[1] - 1) * self.step_px)

    @property
    def duration_frames(self) -> int:
        """Elapsed source-frame intervals, using the recorded row mapping."""
        if self.n_frames < 2:
            return 0
        return int(self.frame_indices[-1] - self.frame_indices[0])

    @property
    def spatial_calibrated(self) -> bool:
        source = self.calib.pixel_size_source
        return self.calib.source != "assumed" or source in {"metadata", "user"}

    @property
    def temporal_calibrated(self) -> bool:
        source = self.calib.frame_interval_source
        return self.calib.source != "assumed" or source in {"metadata", "user"}

    @property
    def length_um(self) -> float:
        if not self.spatial_calibrated:
            raise ValueError(
                "Kymograph.length_um requires calibrated pixel size; "
                "calibration source is assumed."
            )
        return self.length_px * self.calib.pixel_size_um

    @property
    def duration_s(self) -> float:
        if not self.temporal_calibrated:
            raise ValueError(
                "Kymograph.duration_s requires calibrated frame interval; "
                "calibration source is assumed."
            )
        return float(self.duration_frames * self.calib.frame_interval_s)

    @property
    def distance_values_px(self) -> np.ndarray:
        return np.arange(self.image.shape[1], dtype=float) * self.step_px

    @property
    def time_values_frame(self) -> np.ndarray:
        return self.frame_indices.astype(float, copy=True)

    @property
    def display_distance_unit(self) -> str:
        return "µm" if self.spatial_calibrated else "px"

    @property
    def display_distance_values(self) -> np.ndarray:
        values = self.distance_values_px
        if self.spatial_calibrated:
            values = values * self.calib.pixel_size_um
        return values

    @property
    def display_time_unit(self) -> str:
        return "s" if self.temporal_calibrated else "frame"

    @property
    def display_time_values(self) -> np.ndarray:
        values = self.time_values_frame
        if self.temporal_calibrated:
            values = values * self.calib.frame_interval_s
        return values

    def slope_to_um_min(self, slope_px_per_frame: float) -> float:
        """Convert a kymograph-column slope to µm/min."""
        if not self.spatial_calibrated or not self.temporal_calibrated:
            raise ValueError(
                "kymograph slope conversion requires calibrated pixel size and "
                "frame interval; calibration source is assumed."
            )
        if isinstance(slope_px_per_frame, (bool, np.bool_)) or not isinstance(
            slope_px_per_frame, (int, float, np.integer, np.floating)
        ):
            raise ValueError(
                "slope_px_per_frame must be a finite number; "
                f"got {_safe_value_repr(slope_px_per_frame)}"
            )
        try:
            slope = float(slope_px_per_frame)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "slope_px_per_frame must be a finite number; "
                f"got {_safe_value_repr(slope_px_per_frame)}"
            ) from exc
        if not math.isfinite(slope):
            raise ValueError(
                "slope_px_per_frame must be a finite number; "
                f"got {_safe_value_repr(slope_px_per_frame)}"
            )
        return (
            slope
            * self.step_px
            * self.calib.pixel_size_um
            * 60.0
            / self.calib.frame_interval_s
        )

    def extent(self) -> tuple[float, float, float, float]:
        """Calibrated ``imshow`` extent ``(left, right, bottom, top)`` with
        time increasing downward (``origin="upper"``).

        ``imshow`` takes the outer edges of the image, not the centres of the
        first and last cells. Column ``i`` sits at ``i * step_px`` and each row
        at its recorded frame, so the edges lie half a cell beyond them, and
        time starts at the first sampled frame, not at 0. Rows must be evenly
        spaced in frames: an uneven row list cannot be drawn as one linear axis.
        """
        self.length_um  # raises when the pixel size is assumed
        self.duration_s  # raises when the frame interval is assumed
        n_cols = int(self.image.shape[1])
        cell_um = self.step_px * self.calib.pixel_size_um
        frames = self.frame_indices.astype(float)
        steps = np.diff(frames)
        if steps.size and not np.allclose(steps, steps[0]):
            raise ValueError(
                "Kymograph.extent() needs evenly spaced frames; these rows "
                "skip frames unevenly. Use display_time_values instead."
            )
        row_frames = float(steps[0]) if steps.size else 1.0
        dt = self.calib.frame_interval_s
        return (
            -0.5 * cell_um,
            (n_cols - 0.5) * cell_um,
            (float(frames[-1]) + 0.5 * row_frames) * dt,
            (float(frames[0]) - 0.5 * row_frames) * dt,
        )


@dataclass
class Flag:
    """A QC finding. ``code`` is a stable identifier the viewer keys off — see
    the table in ``docs/CONTRACT.md``. Never invent a code without adding it
    there."""

    level: FlagLevel
    code: str
    message: str

    def __post_init__(self) -> None:
        expected = QC_FLAG_LEVELS.get(self.code)
        if expected is not None and self.level != expected:
            raise ValueError(
                f"QC flag {self.code!r} has level {self.level!r}; "
                f"the contract requires {expected!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {"level": self.level, "code": self.code, "message": self.message}


@dataclass
class Result:
    """The complete output of a tracking run.

    This object is what every public entry point returns and what
    ``mtrack.io.write_result`` serialises. Tables may be empty but are never
    ``None``, so consumers can always call ``.empty`` rather than checking for
    ``None`` first.
    """

    #: Deterministic identity of the serialized scientific content. The
    #: serializer recomputes this value rather than trusting a stored copy.
    #: Detections are excluded because their inclusion in result JSON is an
    #: optional transport choice.
    result_id: Optional[str] = None

    #: UTC creation time for display and audit history. It is not a unique run
    #: identity: two results can be created in the same second.
    generated_at: Optional[str] = field(default_factory=_generated_at_now)
    source: SourceMeta = field(default_factory=SourceMeta)
    calib: Calibration = field(default_factory=Calibration)
    params: dict[str, Any] = field(default_factory=dict)

    detections: pd.DataFrame = field(
        default_factory=lambda: empty_frame(DETECTION_COLUMNS)
    )

    #: Whether the detections table describes a detector run at all.
    #:
    #: ``mtrack.result.v1`` distinguishes ``"detections": []`` — the detector
    #: ran and found nothing, a real result for a movie with no comets — from
    #: ``"detections": null``, the optional table not being written. Both read
    #: back as an empty DataFrame, because the tables here are never ``None``,
    #: so the table alone cannot tell the two apart. This flag carries the
    #: distinction: ``False`` only when a document omitted the table, so
    #: ``detections.empty and detections_present`` is the honest "we looked and
    #: found none". Never serialised on its own — it is recovered from the
    #: ``detections`` key, and ``result_id`` excludes that key by design.
    detections_present: bool = True

    points: pd.DataFrame = field(default_factory=lambda: empty_frame(POINT_COLUMNS))
    #: Raw measured statistics. QC eligibility lives in ``qc.path_speed_report``;
    #: reassessment never erases these cells. Calibration still governs units.
    track_stats: pd.DataFrame = field(
        default_factory=lambda: empty_frame(TRACK_STAT_COLUMNS)
    )
    segments: pd.DataFrame = field(default_factory=lambda: empty_frame(SEGMENT_COLUMNS))

    #: Pre-QC measurements for the analysis population (non-rejected after
    #: curation). Use ``qc.reportable_summary`` for the qualified reporting view.
    summary: dict[str, Any] = field(default_factory=dict)
    qc: dict[str, Any] = field(default_factory=dict)
    flags: list[Flag] = field(default_factory=list)

    #: Kept in memory for the viewer encoder; never serialised to JSON.
    movie: Optional[Movie] = None

    #: Identity verified at the file boundary, before read-time normalisation.
    #: Kept separately for tools that bind to a specific saved result.
    file_result_id: Optional[str] = field(default=None, init=False, repr=False, compare=False)

    @property
    def n_tracks(self) -> int:
        if self.points.empty:
            return 0
        return int(self.points["track_id"].nunique())

    def track_points(self, track_id: int) -> pd.DataFrame:
        """Points of one track, ordered by frame."""
        sel = self.points[self.points["track_id"] == track_id]
        return sel.sort_values("frame")

    def add_flag(self, level: FlagLevel, code: str, message: str) -> None:
        self.flags.append(Flag(level=level, code=code, message=message))


@dataclass
class GroundTruth:
    """Known-correct tracks for a synthetic movie.

    ``points`` and ``segments`` use the same columns as :class:`Result` so that
    scoring code can treat truth and prediction symmetrically.
    """

    source: SourceMeta = field(default_factory=SourceMeta)
    calib: Calibration = field(default_factory=Calibration)
    seed: int = 0
    points: pd.DataFrame = field(default_factory=lambda: empty_frame(POINT_COLUMNS))
    segments: pd.DataFrame = field(default_factory=lambda: empty_frame(SEGMENT_COLUMNS))
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def n_tracks(self) -> int:
        if self.points.empty:
            return 0
        return int(self.points["track_id"].nunique())


# --------------------------------------------------------------------------
# Region of interest: analysing part of the field ("track a few")
# --------------------------------------------------------------------------

#: Limits on a region-of-interest specification. A region is drawn by a person
#: or proposed by a tool; these bounds are far above any hand-drawn outline and
#: keep validation (pairwise edge tests) and the ``params.roi`` record small.
MAX_ROI_POLYGONS = 64
MAX_ROI_VERTICES = 1024

#: Region vertices are canonicalised to this many decimal places of a pixel
#: before use. The result writer stores derived values at six decimals, so a
#: region rebuilt from ``params.roi`` is, to the bit, the region analysed.
ROI_VERTEX_DECIMALS = 6

#: A comet track whose final point lies within this many pixels of the region
#: boundary is treated as having left the region, not as having ended. It is
#: the distance ``dynamics.compute_summary`` already uses for the field edge.
DEFAULT_ROI_BOUNDARY_PX = 5.0

#: A comet track is also read as leaving the region when its final observed
#: velocity carries it outside within this many frames. One frame, measured:
#: against the ground-truth catastrophe rate inside a central half-width region
#: on ``mtrack.synth`` (comet-mode upper estimate / truth, mean over 6 seeds;
#: 8 seeds at 26 µm/min), the distance rule alone read 1.04 on
#: ``realistic_tirf``, 0.94 on ``crowded`` and 1.61 on fast comets (~8 px per
#: frame, whose last in-region point often lies beyond 5 px of the boundary);
#: one frame read 0.95, 0.94 and 0.93; three frames read 0.86, 0.89 and 0.82.
#: The whole-field estimator reads 1.10, 1.13 and 0.95 on the same movies.
DEFAULT_ROI_EXIT_EXTRAPOLATION_FRAMES = 1

#: How region coordinates are read. Stated in every ``params.roi`` record.
ROI_COORDINATE_CONVENTION = (
    "(y, x) source-pixel coordinates; pixel centres sit at integer "
    "coordinates, so an H x W field spans y in [-0.5, H-0.5] and x in "
    "[-0.5, W-0.5]"
)
ROI_INSIDE_RULE = (
    "union of closed, simple, non-overlapping polygons; a point on a "
    "boundary is inside"
)

ROIShape = Literal["rectangle", "polygon"]
ROI_SHAPES: tuple[ROIShape, ...] = ("rectangle", "polygon")

#: Distance, in pixels, inside which a point counts as on a region boundary.
_ROI_ON_BOUNDARY_PX = 1e-9
#: Offset of the interior probe used to detect overlapping polygons. Larger
#: than ``_ROI_ON_BOUNDARY_PX`` by orders of magnitude, far below a pixel.
_ROI_PROBE_PX = 1e-4

_ROI_FORMS = (
    "a rectangle (y0, x0, y1, x1), a polygon [(y, x), (y, x), (y, x), ...] "
    "with at least three vertices, or a list of rectangles and polygons"
)


def _is_roi_number(value: Any) -> bool:
    return not isinstance(value, (bool, np.bool_)) and isinstance(
        value, (int, float, np.integer, np.floating)
    )


def _roi_number(value: Any, label: str) -> float:
    if not _is_roi_number(value):
        raise ValueError(
            f"{label} must be a finite number; got {_safe_value_repr(value)}"
        )
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(
            f"{label} must be a finite number; got {_safe_value_repr(value)}"
        )
    # ``+ 0.0`` folds -0.0 into 0.0, so equal regions serialise identically.
    return round(number, ROI_VERTEX_DECIMALS) + 0.0


def _roi_listlike(value: Any) -> Any:
    return value.tolist() if isinstance(value, np.ndarray) else value


def _parse_roi_shape(
    item: Any, label: str
) -> tuple[ROIShape, tuple[tuple[float, float], ...]]:
    item = _roi_listlike(item)
    if isinstance(item, (str, bytes)) or not isinstance(item, (list, tuple)):
        raise ValueError(f"{label} must be {_ROI_FORMS}; got {_safe_value_repr(item)}")
    if len(item) == 4 and all(_is_roi_number(value) for value in item):
        y0, x0, y1, x1 = (
            _roi_number(value, f"{label}[{index}]") for index, value in enumerate(item)
        )
        if not (y0 < y1 and x0 < x1):
            raise ValueError(
                f"{label} is a rectangle (y0, x0, y1, x1), which needs y0 < y1 and "
                f"x0 < x1; got ({y0:g}, {x0:g}, {y1:g}, {x1:g}). The corners are "
                "not reordered for you."
            )
        return "rectangle", ((y0, x0), (y0, x1), (y1, x1), (y1, x0))
    vertices: list[tuple[float, float]] = []
    for index, vertex in enumerate(item):
        vertex = _roi_listlike(vertex)
        if (
            isinstance(vertex, (str, bytes))
            or not isinstance(vertex, (list, tuple))
            or len(vertex) != 2
        ):
            raise ValueError(
                f"{label} vertex {index} must be a (y, x) pair; got "
                f"{_safe_value_repr(vertex)}. Accepted forms: {_ROI_FORMS}"
            )
        vertices.append(
            (
                _roi_number(vertex[0], f"{label} vertex {index} y"),
                _roi_number(vertex[1], f"{label} vertex {index} x"),
            )
        )
    # A ring written closed (last vertex == first) is the same polygon.
    if len(vertices) >= 2 and vertices[0] == vertices[-1]:
        vertices.pop()
    return "polygon", tuple(vertices)


def _parse_roi_spec(
    spec: Any,
) -> list[tuple[ROIShape, tuple[tuple[float, float], ...]]]:
    spec = _roi_listlike(spec)
    if (
        isinstance(spec, (str, bytes))
        or not isinstance(spec, (list, tuple))
        or len(spec) == 0
    ):
        raise ValueError(f"roi must be {_ROI_FORMS}; got {_safe_value_repr(spec)}")
    if len(spec) == 4 and all(_is_roi_number(value) for value in spec):
        return [_parse_roi_shape(spec, "roi")]
    first = _roi_listlike(spec[0])
    if (
        isinstance(first, (list, tuple))
        and len(first) == 2
        and all(_is_roi_number(value) for value in first)
    ):
        # One polygon written as its vertex list.
        return [_parse_roi_shape(spec, "roi")]
    return [
        _parse_roi_shape(item, f"roi[{index}]") for index, item in enumerate(spec)
    ]


def _roi_cross(ay: Any, ax: Any, by: Any, bx: Any) -> Any:
    return ax * by - ay * bx


def _roi_signed_area(poly: np.ndarray) -> float:
    y, x = poly[:, 0], poly[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def _roi_crossing_inside(poly: np.ndarray, py: np.ndarray, px: np.ndarray) -> np.ndarray:
    """Even-odd crossing test, vectorised over points (exact for simple polygons)."""
    inside = np.zeros(py.shape, dtype=bool)
    y1, x1 = poly[:, 0], poly[:, 1]
    y2, x2 = np.roll(y1, -1), np.roll(x1, -1)
    for k in range(len(poly)):
        straddles = (y1[k] > py) != (y2[k] > py)
        if not straddles.any():
            continue
        # `straddles` implies y1 != y2, so the division is safe where it counts.
        with np.errstate(divide="ignore", invalid="ignore"):
            x_cross = x1[k] + (py - y1[k]) * (x2[k] - x1[k]) / (y2[k] - y1[k])
        inside ^= straddles & (px < x_cross)
    return inside


def _roi_edge_distance(poly: np.ndarray, py: np.ndarray, px: np.ndarray) -> np.ndarray:
    """Distance from each point to the nearest edge of one polygon."""
    best = np.full(py.shape, np.inf, dtype=float)
    nxt = np.roll(poly, -1, axis=0)
    for (ay, ax), (by, bx) in zip(poly, nxt):
        dy, dx = by - ay, bx - ax
        length2 = dy * dy + dx * dx
        t = np.clip(((py - ay) * dy + (px - ax) * dx) / length2, 0.0, 1.0)
        best = np.minimum(best, np.hypot(py - (ay + t * dy), px - (ax + t * dx)))
    return best


def _roi_cross_tolerance(*polys: np.ndarray) -> float:
    scale = max(1.0, max(float(np.abs(p).max()) for p in polys))
    return 1e-12 * scale * scale


def _roi_union_boundary(polys: list[np.ndarray]) -> list[tuple[np.ndarray, np.ndarray]]:
    """The edges of a union of non-overlapping polygons, as ``(start, end)`` pairs.

    Where two polygons touch along an edge, the shared stretch has one polygon
    on each side (they do not overlap, so not both on one side), so it lies
    inside the union and is left out. Only collinear
    overlaps of positive length are removed; edges that meet at a single point
    stay whole. Two edges are collinear when the shorter one's ends lie within
    ten vertex-rounding steps of the longer one's line, far below a pixel.
    """
    tol_px = 10.0 * 10.0 ** -ROI_VERTEX_DECIMALS

    def _off_line(p: np.ndarray, q: np.ndarray, point: np.ndarray) -> float:
        pq = q - p
        return abs(_roi_cross(pq[0], pq[1], point[0] - p[0], point[1] - p[1])) / math.hypot(
            pq[0], pq[1]
        )

    # Bounding-box prefilter. An edge c -> d can cut part of a -> b only if
    # some point of a -> b lies within sqrt(2) * tol_px of c -> d, provided
    # a -> b is at least 4 * tol_px long (shorter, its direction is not fixed
    # by its ends lying near the other line, and the cut can come from
    # further away). So for such an edge, skipping every c -> d whose box,
    # grown by 2 * tol_px, misses the box of a -> b removes only pairs that
    # leave ``keep`` unchanged, and the result is the same to the bit.
    margin = 2.0 * tol_px
    ends = [np.roll(poly, -1, axis=0) for poly in polys]
    lows = [np.minimum(poly, end) - margin for poly, end in zip(polys, ends)]
    highs = [np.maximum(poly, end) + margin for poly, end in zip(polys, ends)]

    out: list[tuple[np.ndarray, np.ndarray]] = []
    for i, poly in enumerate(polys):
        for a, b in zip(poly, ends[i]):
            ab = b - a
            length2 = float(ab @ ab)
            short = length2 < (4.0 * tol_px) ** 2
            box_lo, box_hi = np.minimum(a, b), np.maximum(a, b)
            # Parameter intervals of a -> b that still count as boundary.
            keep = [(0.0, 1.0)]
            for j, other in enumerate(polys):
                if j == i or not keep:
                    continue
                if short:
                    near = range(len(other))
                else:
                    near = np.flatnonzero(
                        np.all(lows[j] <= box_hi, axis=1) & np.all(highs[j] >= box_lo, axis=1)
                    )
                for k in near:
                    c, d = other[k], ends[j][k]
                    if length2 >= float((d - c) @ (d - c)):
                        offset = max(_off_line(a, b, c), _off_line(a, b, d))
                    else:
                        offset = max(_off_line(c, d, a), _off_line(c, d, b))
                    if offset > tol_px:
                        continue
                    tc = float((c - a) @ ab) / length2
                    td = float((d - a) @ ab) / length2
                    lo, hi = min(tc, td), max(tc, td)
                    pieces = []
                    for start, end in keep:
                        if hi <= start or lo >= end:
                            pieces.append((start, end))
                            continue
                        if lo > start:
                            pieces.append((start, lo))
                        if hi < end:
                            pieces.append((hi, end))
                    keep = pieces
            min_t = _ROI_ON_BOUNDARY_PX / math.sqrt(length2)
            out.extend(
                (a + start * ab, a + end * ab)
                for start, end in keep
                if end - start > min_t
            )
    return out


def _roi_segments_touch(
    p: np.ndarray,
    q: np.ndarray,
    starts: np.ndarray,
    ends: np.ndarray,
    tol: float,
    *,
    proper_only: bool = False,
) -> np.ndarray:
    """Whether closed segment p-q meets each segment starts[i]-ends[i]."""
    r = q - p
    s = ends - starts
    d1 = _roi_cross(r[0], r[1], starts[:, 0] - p[0], starts[:, 1] - p[1])
    d2 = _roi_cross(r[0], r[1], ends[:, 0] - p[0], ends[:, 1] - p[1])
    d3 = _roi_cross(s[:, 0], s[:, 1], p[0] - starts[:, 0], p[1] - starts[:, 1])
    d4 = _roi_cross(s[:, 0], s[:, 1], q[0] - starts[:, 0], q[1] - starts[:, 1])
    proper = (
        ((d1 > tol) & (d2 < -tol)) | ((d1 < -tol) & (d2 > tol))
    ) & (((d3 > tol) & (d4 < -tol)) | ((d3 < -tol) & (d4 > tol)))
    if proper_only:
        return proper

    def _within(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
        eps = _ROI_ON_BOUNDARY_PX
        return (
            (np.minimum(a[..., 0], b[..., 0]) - eps <= c[..., 0])
            & (c[..., 0] <= np.maximum(a[..., 0], b[..., 0]) + eps)
            & (np.minimum(a[..., 1], b[..., 1]) - eps <= c[..., 1])
            & (c[..., 1] <= np.maximum(a[..., 1], b[..., 1]) + eps)
        )

    p_b = np.broadcast_to(p, starts.shape)
    q_b = np.broadcast_to(q, starts.shape)
    touch = (
        ((np.abs(d1) <= tol) & _within(p_b, q_b, starts))
        | ((np.abs(d2) <= tol) & _within(p_b, q_b, ends))
        | ((np.abs(d3) <= tol) & _within(starts, ends, p_b))
        | ((np.abs(d4) <= tol) & _within(starts, ends, q_b))
    )
    return proper | touch


def _roi_polygon_is_simple(poly: np.ndarray) -> bool:
    n = len(poly)
    tol = _roi_cross_tolerance(poly)
    nxt = np.roll(poly, -1, axis=0)
    index = np.arange(n)
    for i in range(n):
        others = (index != i) & (index != (i + 1) % n) & (index != (i - 1) % n)
        if not others.any():
            continue
        if _roi_segments_touch(
            poly[i], nxt[i], poly[others], nxt[others], tol
        ).any():
            return False
    # Adjacent edges share a vertex; they must not fold back over each other.
    before = poly - nxt
    after = np.roll(poly, -2, axis=0) - nxt
    collinear = np.abs(_roi_cross(before[:, 0], before[:, 1], after[:, 0], after[:, 1])) <= tol
    folded = (before[:, 0] * after[:, 0] + before[:, 1] * after[:, 1]) > 0
    return not bool(np.any(collinear & folded))


def _roi_strictly_inside(poly: np.ndarray, points: np.ndarray) -> np.ndarray:
    py, px = points[:, 0], points[:, 1]
    return _roi_crossing_inside(poly, py, px) & (
        _roi_edge_distance(poly, py, px) > _ROI_ON_BOUNDARY_PX
    )


def _roi_inward_probes(poly: np.ndarray) -> np.ndarray:
    """One point just inside the polygon beside each edge's midpoint."""
    nxt = np.roll(poly, -1, axis=0)
    mid = 0.5 * (poly + nxt)
    edge = nxt - poly
    length = np.hypot(edge[:, 0], edge[:, 1])
    # With x horizontal and y vertical, a positive shoelace area means the
    # interior lies to the left of each directed edge (dx, dy): (-dy, dx).
    sign = 1.0 if _roi_signed_area(poly) > 0 else -1.0
    normal_y = sign * edge[:, 1] / length
    normal_x = -sign * edge[:, 0] / length
    return np.column_stack(
        (mid[:, 0] + _ROI_PROBE_PX * normal_y, mid[:, 1] + _ROI_PROBE_PX * normal_x)
    )


def _roi_polygons_overlap(a: np.ndarray, b: np.ndarray) -> bool:
    """Whether two simple polygons share interior area (touching is allowed)."""
    tol = _roi_cross_tolerance(a, b)
    a_next, b_next = np.roll(a, -1, axis=0), np.roll(b, -1, axis=0)
    for i in range(len(a)):
        if _roi_segments_touch(a[i], a_next[i], b, b_next, tol, proper_only=True).any():
            return True
    if _roi_strictly_inside(b, a).any() or _roi_strictly_inside(a, b).any():
        return True
    return bool(
        _roi_strictly_inside(b, _roi_inward_probes(a)).any()
        or _roi_strictly_inside(a, _roi_inward_probes(b)).any()
    )


def _roi_clipped_area(poly: np.ndarray, height: int, width: int) -> float:
    """Area of a polygon inside the continuous extent of an H x W field.

    Sutherland-Hodgman against the four field edges. The clip window is convex,
    so the clipped area is exact for any simple subject polygon, concave
    included.
    """
    points = [(float(y), float(x)) for y, x in poly]
    for axis, bound, keep_above in (
        (0, -0.5, True),
        (0, height - 0.5, False),
        (1, -0.5, True),
        (1, width - 0.5, False),
    ):
        if not points:
            break

        def _keep(point: tuple[float, float]) -> bool:
            return point[axis] >= bound if keep_above else point[axis] <= bound

        def _cut(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
            t = (bound - a[axis]) / (b[axis] - a[axis])
            return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))

        clipped: list[tuple[float, float]] = []
        previous = points[-1]
        for current in points:
            if _keep(current):
                if not _keep(previous):
                    clipped.append(_cut(previous, current))
                clipped.append(current)
            elif _keep(previous):
                clipped.append(_cut(previous, current))
            previous = current
        points = clipped
    if len(points) < 3:
        return 0.0
    return abs(_roi_signed_area(np.asarray(points, dtype=float)))


@dataclass(frozen=True)
class AnalysisRegion:
    """A region of interest: the part of the field an analysis is restricted to.

    One or more simple, non-overlapping polygons in source-pixel ``(y, x)``
    coordinates (:data:`ROI_COORDINATE_CONVENTION`). Build one with
    :meth:`from_spec` from what a user typed, or with :meth:`from_record` from
    the ``params.roi`` record of a result, which reproduces it exactly.

    ``boundary_px`` and ``exit_extrapolation_frames`` define when a track that
    ends inside the region is treated as having *left* it rather than ended:
    its last point lies within ``boundary_px`` of the boundary, or carrying its
    final observed velocity forward up to ``exit_extrapolation_frames`` frames
    takes it outside (:data:`DEFAULT_ROI_EXIT_EXTRAPOLATION_FRAMES` gives the
    evidence for one frame).
    """

    polygons: tuple[tuple[tuple[float, float], ...], ...]
    shapes: tuple[ROIShape, ...]
    boundary_px: float = DEFAULT_ROI_BOUNDARY_PX
    exit_extrapolation_frames: int = DEFAULT_ROI_EXIT_EXTRAPOLATION_FRAMES

    def __post_init__(self) -> None:
        polygons = tuple(
            tuple((float(y), float(x)) for y, x in polygon) for polygon in self.polygons
        )
        object.__setattr__(self, "polygons", polygons)
        object.__setattr__(self, "shapes", tuple(self.shapes))
        if not polygons:
            raise ValueError(f"roi must contain at least one shape: {_ROI_FORMS}")
        if len(polygons) > MAX_ROI_POLYGONS:
            raise ValueError(
                f"roi has {len(polygons)} shapes; at most {MAX_ROI_POLYGONS} are "
                "accepted. Merge neighbouring shapes, or run separate analyses."
            )
        if len(self.shapes) != len(polygons) or any(
            shape not in ROI_SHAPES for shape in self.shapes
        ):
            raise ValueError(
                f"roi shapes must name each polygon as one of {ROI_SHAPES}"
            )
        boundary_px = _roi_number(self.boundary_px, "roi boundary_px")
        if boundary_px < 0:
            raise ValueError(f"roi boundary_px must be >= 0; got {boundary_px:g}")
        object.__setattr__(self, "boundary_px", boundary_px)
        frames = self.exit_extrapolation_frames
        if (
            isinstance(frames, (bool, np.bool_))
            or not isinstance(frames, (int, np.integer))
            or int(frames) < 0
        ):
            raise ValueError(
                "roi exit_extrapolation_frames must be a non-negative integer; "
                f"got {_safe_value_repr(frames)}"
            )
        object.__setattr__(self, "exit_extrapolation_frames", int(frames))

        arrays = []
        for index, polygon in enumerate(polygons):
            label = "roi" if len(polygons) == 1 else f"roi[{index}]"
            if len(polygon) < 3:
                raise ValueError(
                    f"{label} has {len(polygon)} vertices; a polygon needs at least "
                    "three. For a rectangle pass (y0, x0, y1, x1)."
                )
            if len(polygon) > MAX_ROI_VERTICES:
                raise ValueError(
                    f"{label} has {len(polygon)} vertices; at most "
                    f"{MAX_ROI_VERTICES} are accepted. Simplify the outline."
                )
            for y, x in polygon:
                if not (math.isfinite(y) and math.isfinite(x)):
                    raise ValueError(f"{label} vertices must be finite")
            poly = np.asarray(polygon, dtype=float)
            nxt = np.roll(poly, -1, axis=0)
            if np.any(np.all(poly == nxt, axis=1)):
                raise ValueError(f"{label} repeats a vertex consecutively")
            before, after = poly - nxt, np.roll(poly, -2, axis=0) - nxt
            turns = _roi_cross(before[:, 0], before[:, 1], after[:, 0], after[:, 1])
            if np.all(np.abs(turns) <= _roi_cross_tolerance(poly)):
                raise ValueError(f"{label} encloses no area (its vertices are collinear)")
            if not _roi_polygon_is_simple(poly):
                raise ValueError(
                    f"{label} crosses or touches itself. Draw it as a simple outline, "
                    "or split it into separate polygons."
                )
            arrays.append(poly)
        for i in range(len(arrays)):
            for j in range(i + 1, len(arrays)):
                if _roi_polygons_overlap(arrays[i], arrays[j]):
                    raise ValueError(
                        f"roi[{i}] and roi[{j}] overlap. Their union would count the "
                        "shared area twice; merge them into one polygon (touching "
                        "edges are fine)."
                    )

    # ---- construction --------------------------------------------------
    @classmethod
    def from_spec(cls, spec: Any) -> "AnalysisRegion":
        """Build a region from a rectangle, a polygon, or a list of either.

        * ``(y0, x0, y1, x1)`` — an axis-aligned rectangle, ``y0 < y1`` and
          ``x0 < x1`` (corners are not reordered).
        * ``[(y, x), (y, x), (y, x), ...]`` — one simple polygon, at least three
          vertices; a repeated closing vertex is dropped.
        * a list of the above — their union; they must not overlap.

        An :class:`AnalysisRegion` is returned unchanged, and a mapping is read
        as a ``params.roi`` record.
        """
        if isinstance(spec, AnalysisRegion):
            return spec
        if isinstance(spec, Mapping):
            return cls.from_record(spec)
        parsed = _parse_roi_spec(spec)
        return cls(
            polygons=tuple(vertices for _shape, vertices in parsed),
            shapes=tuple(shape for shape, _vertices in parsed),
        )

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "AnalysisRegion":
        """Rebuild the region recorded in a result's ``params.roi``."""
        if not isinstance(record, Mapping) or "polygons_yx" not in record:
            raise ValueError(
                "an roi record must be a mapping with a 'polygons_yx' list, as "
                "written to params.roi"
            )
        raw = _roi_listlike(record["polygons_yx"])
        if not isinstance(raw, (list, tuple)) or not raw:
            raise ValueError("roi record 'polygons_yx' must be a non-empty list")
        polygons = []
        for index, polygon in enumerate(raw):
            shape, vertices = _parse_roi_shape(polygon, f"roi[{index}]")
            if shape != "polygon":
                raise ValueError(
                    f"roi record polygon {index} must be a list of (y, x) vertices"
                )
            polygons.append(vertices)
        shapes = record.get("shapes")
        if shapes is None:
            shapes = ["polygon"] * len(polygons)
        frames = record.get(
            "exit_extrapolation_frames", DEFAULT_ROI_EXIT_EXTRAPOLATION_FRAMES
        )
        return cls(
            polygons=tuple(polygons),
            shapes=tuple(shapes),
            boundary_px=record.get("boundary_px", DEFAULT_ROI_BOUNDARY_PX),
            exit_extrapolation_frames=frames,
        )

    def to_record(self) -> dict[str, Any]:
        """The ``params.roi`` geometry record; :meth:`from_record` inverts it."""
        return {
            "polygons_yx": [[[y, x] for y, x in polygon] for polygon in self.polygons],
            "shapes": list(self.shapes),
            "coordinate_convention": ROI_COORDINATE_CONVENTION,
            "inside_rule": ROI_INSIDE_RULE,
            "boundary_px": float(self.boundary_px),
            "exit_extrapolation_frames": int(self.exit_extrapolation_frames),
        }

    # ---- geometry ------------------------------------------------------
    def _arrays(self) -> list[np.ndarray]:
        return [np.asarray(polygon, dtype=float) for polygon in self.polygons]

    def contains(self, y: Any, x: Any) -> np.ndarray:
        """Boolean mask: which ``(y, x)`` points lie in the region (boundary included)."""
        py = np.atleast_1d(np.asarray(y, dtype=float))
        px = np.atleast_1d(np.asarray(x, dtype=float))
        inside = np.zeros(py.shape, dtype=bool)
        for poly in self._arrays():
            inside |= _roi_crossing_inside(poly, py, px)
            inside |= _roi_edge_distance(poly, py, px) <= _ROI_ON_BOUNDARY_PX
        return inside

    def boundary_distance(self, y: Any, x: Any) -> np.ndarray:
        """Distance in pixels from each point to the nearest edge of the union.

        An edge that two touching polygons share lies inside the union, so it
        is not region boundary.
        """
        py = np.atleast_1d(np.asarray(y, dtype=float))
        px = np.atleast_1d(np.asarray(x, dtype=float))
        best = np.full(py.shape, np.inf, dtype=float)
        # The region is frozen, so build the union's edges once. The cache is
        # not a dataclass field: equality, hashing and the record ignore it.
        edges = self.__dict__.get("_union_boundary")
        if edges is None:
            edges = tuple(_roi_union_boundary(self._arrays()))
            object.__setattr__(self, "_union_boundary", edges)
        for (ay, ax), (by, bx) in edges:
            dy, dx = by - ay, bx - ax
            t = np.clip(((py - ay) * dy + (px - ax) * dx) / (dy * dy + dx * dx), 0.0, 1.0)
            best = np.minimum(best, np.hypot(py - (ay + t * dy), px - (ax + t * dx)))
        return best

    def area_px2(self, shape_yx: Optional[tuple[int, int]] = None) -> float:
        """Region area in px², clipped to the H x W field when ``shape_yx`` is given."""
        if shape_yx is None:
            return float(sum(abs(_roi_signed_area(p)) for p in self._arrays()))
        height, width = int(shape_yx[0]), int(shape_yx[1])
        return float(
            sum(_roi_clipped_area(p, height, width) for p in self._arrays())
        )

    def left_region(
        self,
        y: float,
        x: float,
        velocity_yx: Optional[tuple[float, float]] = None,
    ) -> bool:
        """Whether a track ending at ``(y, x)`` should be read as leaving the region.

        True when the point lies within :attr:`boundary_px` of the boundary, or
        when ``(y, x) + k * velocity`` leaves the region for some
        ``k = 1 .. exit_extrapolation_frames``. ``velocity_yx`` is the track's
        final observed displacement per frame; ``None`` skips the extrapolation.
        """
        vy, vx = (np.nan, np.nan) if velocity_yx is None else velocity_yx
        return bool(self.left_region_mask(y, x, vy, vx)[0])

    def left_region_mask(
        self, y: Any, x: Any, vy: Any = None, vx: Any = None
    ) -> np.ndarray:
        """Vectorised :meth:`left_region`: one boolean per point.

        ``vy``/``vx`` are per-point velocities in px/frame; a non-finite entry
        (or ``None`` for all) applies the distance rule alone to that point.
        """
        py = np.atleast_1d(np.asarray(y, dtype=float))
        px = np.atleast_1d(np.asarray(x, dtype=float))
        out = self.boundary_distance(py, px) <= self.boundary_px
        if vy is None or vx is None or self.exit_extrapolation_frames < 1:
            return out
        qy = np.broadcast_to(np.asarray(vy, dtype=float), py.shape)
        qx = np.broadcast_to(np.asarray(vx, dtype=float), px.shape)
        moving = np.isfinite(qy) & np.isfinite(qx)
        if not moving.any():
            return out
        for step in range(1, self.exit_extrapolation_frames + 1):
            ahead_y = py[moving] + step * qy[moving]
            ahead_x = px[moving] + step * qx[moving]
            leaves = ~self.contains(ahead_y, ahead_x)
            out[np.flatnonzero(moving)[leaves]] = True
        return out

    def summary_block(
        self,
        shape_yx: tuple[int, int],
        pixel_size_um: Optional[float] = None,
    ) -> dict[str, Any]:
        """``summary.analysis_region``: how much of the field was analysed.

        ``pixel_size_um`` is the trusted spatial calibration, or ``None`` when
        the pixel size is unknown, in which case ``area_um2`` is null.
        """
        height, width = int(shape_yx[0]), int(shape_yx[1])
        area = self.area_px2((height, width))
        field_area = float(height * width)
        return {
            "kind": "roi",
            "n_polygons": len(self.polygons),
            "area_px2": area,
            "area_um2": (
                area * float(pixel_size_um) ** 2 if pixel_size_um is not None else None
            ),
            "field_area_px2": field_area,
            "fraction_of_field": area / field_area if field_area > 0 else None,
        }

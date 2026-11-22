"""Self-contained kymograph records and review arithmetic.

The sampling functions in :mod:`mtrack.filaments` return numpy objects for
analysis code. This module packages those pixels, their source-pixel mapping,
the ROI overlay, and calibration-aware axes into ``mtrack.kymograph.v1``. The
record is the process boundary used by the Claude Science viewer and by a
standalone HTML artifact.

Intensity arrays are stored as little-endian float32 bytes. Sampled-intensity
display contrast is a derived view and does not affect scientific identity.
The projection PNG is review context, so its digest and metadata are bound to
the record identity and every exported review. Endpoint measurements exported
by the viewer are recomputed here from the recorded frame map and step size;
the browser does not author physical rates.
"""

from __future__ import annotations

import base64
import copy
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from numbers import Real
import os
from pathlib import Path
import re
import struct
import unicodedata
from typing import Any, Mapping, Optional, Sequence

import numpy as np

from . import __version__
from ._provenance import execution_receipt
from .filaments import (
    DEFAULT_RIDGE_FILTER,
    auto_kymograph_lines,
    detect_filaments,
    kymograph_sample_count,
    line_kymograph,
    project_movie,
    track_kymograph,
)
from .filaments import TRACK_PATH_REFUSED_SENTENCE, TrackPathRefused
from . import kymo_lines as _kl
from .types import (
    KYMOGRAPH_DIRECTIONS,
    KYMOGRAPH_DIRECTION_SOURCES,
    KYMOGRAPH_INTERPOLATIONS,
    KYMOGRAPH_MARKER_MODES,
    KYMOGRAPH_REDUCERS,
    KYMOGRAPH_REVIEW_STATUSES,
    MAX_AXES_OVERRIDE_LENGTH,
    Calibration,
    Kymograph,
    Movie,
    Result,
    SCHEMA_KYMOGRAPH,
    SCHEMA_KYMOGRAPH_REVIEW,
    _validate_utc_timestamp,
)

MAX_ROIS = 8
MAX_FLOAT_CELLS_PER_ROI = 8_000_000
MAX_FLOAT_CELLS = 12_000_000
MAX_INSET_MOVIE_BYTES = 2 * 1024 * 1024
INSET_MOVIE_LONG_SIDE_PX = 192
MAX_SAFE_INTEGER = 2**53 - 1
_DIGEST_PREFIX = "sha256:"
_MEASUREMENT_KINDS = ("growth", "pause", "shrink", "unclassified")
_OBSERVED_ENDS = ("plus", "minus", "unknown")

__all__ = [
    "MAX_ROIS",
    "MAX_FLOAT_CELLS_PER_ROI",
    "MAX_FLOAT_CELLS",
    "build_document",
    "document_identity",
    "validate_document",
    "read_document",
    "write_document",
    "write_html",
    "write_measurements_csv",
    "write_auto_segments_csv",
    "apply_review",
    "read_review",
    "validate_review",
    "recompute_measurements",
    "auto_measure",
    "AUTO_SEGMENT_STATUSES",
]


def _letter(index: int) -> str:
    """Line names: A, B, C ... for ROI 1, 2, 3 (kymo_lines.LETTERS)."""
    return _kl.LETTERS[index - 1] if 1 <= index <= len(_kl.LETTERS) else str(index)


def _check_mark_name(name: Any) -> None:
    if (
        not isinstance(name, str)
        or not name
        or any(c.isspace() or c == "·" or unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in name)
        or len(name.encode("utf-16-le")) > 128
    ):
        raise ValueError("mark_name must be a single word of at most 64 characters")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _csv_record(fieldnames: Sequence[str], values: Mapping[str, Any]) -> str:
    """Render one deterministic RFC 4180 mapping with an LF terminator.

    ``csv.DictWriter`` rejects keys absent from ``fieldnames`` by default.  The
    local renderer is needed for byte-identical carriage-return quoting on
    Python 3.10 and 3.12, so preserve that fail-closed schema behaviour here.
    """
    expected = set(fieldnames)
    actual = set(values)
    if actual != expected:
        raise ValueError(
            "measurement CSV row fields disagree with the header: "
            f"missing={sorted(expected - actual)}, "
            f"unexpected={sorted(actual - expected)}"
        )
    encoded: list[str] = []
    for field in fieldnames:
        value = values[field]
        text = "" if value is None else str(value)
        if any(marker in text for marker in (",", '"', "\r", "\n")):
            text = '"' + text.replace('"', '""') + '"'
        encoded.append(text)
    return ",".join(encoded) + "\n"


def _iso_timestamp(value: Any, label: str) -> str:
    return _validate_utc_timestamp(value, label)


def _digest(data: bytes) -> str:
    return _DIGEST_PREFIX + hashlib.sha256(data).hexdigest()


def _prefixed_digest(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    text = str(value)
    if text.startswith(_DIGEST_PREFIX):
        text = text[len(_DIGEST_PREFIX) :]
    if len(text) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in text):
        raise ValueError(f"invalid SHA-256 digest {value!r}")
    return _DIGEST_PREFIX + text.lower()


def _finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite number; got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{label} must be a finite number; got {value!r}")
    return out


def _safe_int(value: Any, label: str, *, minimum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must be an integer; got {value!r}")
    number = float(value)
    if not math.isfinite(number) or not number.is_integer():
        raise ValueError(f"{label} must be an integer; got {value!r}")
    out = int(number)
    if abs(out) > MAX_SAFE_INTEGER:
        raise ValueError(f"{label} exceeds the JavaScript-safe integer range")
    if minimum is not None and out < minimum:
        raise ValueError(f"{label} must be >= {minimum}; got {out}")
    return out


def _axis_known(calib: Calibration, axis: str) -> bool:
    if calib.source != "assumed":
        return True
    source = (
        calib.pixel_size_source
        if axis == "spatial"
        else calib.frame_interval_source
    )
    return source in {"metadata", "user"}


def _strict_json_clone(value: Any, label: str = "document") -> Any:
    """Require plain, finite JSON and return a detached JSON value."""
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not strict JSON: {exc}") from exc

    def reject_constant(token: str) -> Any:
        raise ValueError(f"{label} contains non-finite JSON number {token}")

    return json.loads(text, parse_constant=reject_constant)


def _identity_number_normal_form(value: Any) -> Any:
    """Cross-language canonical form for the kymograph identity.

    JSON does not distinguish ``1`` from ``1.0`` consistently across Python and
    JavaScript serializers. Tagging every number with its IEEE-754 binary64 bits
    makes Python, TypeScript, and the browser hash the same parsed document.
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise ValueError(
                f"identity integer {value} exceeds the JavaScript-safe range"
            )
        number = float(value)
    elif isinstance(value, float):
        number = value
    elif isinstance(value, list):
        return [_identity_number_normal_form(item) for item in value]
    elif isinstance(value, dict):
        return {
            str(key): _identity_number_normal_form(nested)
            for key, nested in value.items()
        }
    else:
        raise ValueError(
            f"identity contains non-JSON value of type {type(value).__name__}"
        )
    if not math.isfinite(number):
        raise ValueError("identity cannot contain NaN or infinity")
    return "f64:" + struct.pack(">d", number).hex()


def _identity_payload(document: Mapping[str, Any]) -> dict[str, Any]:
    required = (
        "schema",
        "mtrack_version",
        "source",
        "observation",
        "params",
        "projection",
        "rois",
        "measurements",
    )
    payload: dict[str, Any] = {}
    for key in required:
        if key not in document:
            raise ValueError(f"kymograph document is missing {key!r}")
        payload[key] = copy.deepcopy(document[key])

    params = dict(payload["params"])
    params.pop("execution", None)
    payload["params"] = params

    scientific_rois: list[dict[str, Any]] = []
    for raw_roi in payload["rois"]:
        roi = {
            key: value
            for key, value in raw_roi.items()
            if key not in {"label", "axes"}
        }
        sampling = dict(roi.get("sampling") or {})
        sampling.pop("data_base64", None)
        sampling.pop("display", None)
        roi["sampling"] = sampling
        if "inset_movie" in roi:
            inset = dict(roi["inset_movie"])
            inset.pop("data_base64", None)
            roi["inset_movie"] = inset
        scientific_rois.append(roi)
    payload["rois"] = scientific_rois
    projection = dict(payload["projection"])
    projection.pop("data_url", None)
    projection.pop("contrast", None)
    payload["projection"] = projection
    # Optional: a record without automatic measurements keeps the identity it
    # always had.
    if "auto_measurements" in document:
        payload["auto_measurements"] = copy.deepcopy(document["auto_measurements"])
    return payload


def document_identity(document: Mapping[str, Any]) -> str:
    """Return the cross-language deterministic scientific-content identity."""
    payload = _identity_number_normal_form(_identity_payload(document))
    canonical = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return _digest(canonical)


def _display_window(array: np.ndarray) -> tuple[float, float]:
    values = np.asarray(array, dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("display source contains NaN or infinity")
    lo, hi = np.percentile(values, [1.0, 99.5])
    lo_f, hi_f = float(lo), float(hi)
    if hi_f <= lo_f:
        hi_f = lo_f + 1.0
    return lo_f, hi_f


def _projection_payload(
    image: np.ndarray,
    *,
    method: str,
    image_stage: str,
    invert: bool,
) -> dict[str, Any]:
    from PIL import Image

    frame = np.asarray(image, dtype=np.float32)
    if frame.ndim != 2:
        raise ValueError(f"projection must be 2-D; got shape {frame.shape}")
    lo, hi = _display_window(frame)
    scaled = np.clip((frame - lo) / (hi - lo), 0.0, 1.0)
    if invert:
        scaled = 1.0 - scaled
    pixels = np.rint(scaled * 255.0).astype(np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(pixels, mode="L").save(
        buffer,
        format="PNG",
        optimize=False,
        compress_level=9,
    )
    png = buffer.getvalue()
    return {
        "method": method,
        "image_stage": image_stage,
        "width_px": int(frame.shape[1]),
        "height_px": int(frame.shape[0]),
        "encoding": "png",
        "data_url": "data:image/png;base64,"
        + base64.b64encode(png).decode("ascii"),
        "sha256": _digest(png),
        "contrast": {"lo": lo, "hi": hi, "invert": bool(invert)},
    }


def _sampling_payload(kymo: Kymograph, *, invert: bool) -> dict[str, Any]:
    pixels = np.asarray(kymo.image, dtype="<f4", order="C")
    data = pixels.tobytes(order="C")
    lo, hi = _display_window(pixels)
    return {
        "frame_indices": [int(value) for value in kymo.frame_indices],
        "interpolation": kymo.interpolation,
        "reduce": kymo.reduce,
        "shape": [int(pixels.shape[0]), int(pixels.shape[1])],
        "dtype": "float32-le",
        "byte_count": len(data),
        "intensity_sha256": _digest(data),
        "data_base64": base64.b64encode(data).decode("ascii"),
        "display": {"lo": lo, "hi": hi, "invert": bool(invert)},
    }


def _inset_dimensions(height: int, width: int) -> tuple[int, int]:
    long_side = max(height, width)
    limit = min(INSET_MOVIE_LONG_SIDE_PX, long_side)
    return (
        max(1, (height * limit + long_side // 2) // long_side),
        max(1, (width * limit + long_side // 2) // long_side),
    )


def _inset_movie(
    movie: Movie, kymo: Kymograph, *, byte_budget: int, invert: bool
) -> dict[str, Any]:
    """Small grayscale frames on a fixed crop and a shared display window."""
    from PIL import Image

    low = kymo.vertices_yx.min(axis=0)
    high = kymo.vertices_yx.max(axis=0)
    margin = max(24.0, float((high - low).max() + 1) / 6, kymo.width_px)
    top, left = (max(0, math.floor(float(value) - margin)) for value in low)
    bottom, right = (
        min(size, math.ceil(float(value) + 1 + margin))
        for value, size in zip(high, movie.shape_yx)
    )
    height, width = _inset_dimensions(bottom - top, right - left)
    last = len(kymo.frame_indices) - 1
    max_frames = byte_budget // (height * width)
    # Even with eight ROIs at maximum size, each crop can hold both ends.
    stride = max(1, math.ceil(last / (max_frames - 1)))
    rows = [*range(0, last, stride), last]
    views = np.empty((len(rows), height, width), dtype=np.float32)
    for index, row in enumerate(rows):
        source = movie.frames[kymo.frame_indices[row], top:bottom, left:right]
        if source.shape != (height, width):
            source = np.asarray(Image.fromarray(source).resize((width, height), Image.Resampling.BILINEAR))
        views[index] = source
    lo, hi = _display_window(views)
    scaled = np.clip((views.astype(float) - lo) / (hi - lo), 0.0, 1.0)
    if invert:
        scaled = 1.0 - scaled
    data = np.rint(scaled * 255.0).astype(np.uint8).tobytes()
    return {
        "bounds_yx": [top, left, bottom, right],
        "width_px": width,
        "height_px": height,
        "row_stride": stride,
        "data_base64": base64.b64encode(data).decode("ascii"),
        "sha256": _digest(data),
    }


def _roi_payload(
    kymo: Kymograph,
    *,
    roi_id: int,
    label: str,
    invert: bool,
) -> dict[str, Any]:
    return {
        "id": roi_id,
        "label": label,
        "source": kymo.roi_source,
        "review_status": kymo.review_status,
        "source_track_id": kymo.source_track_id,
        "vertices_yx": [
            [float(vertex[0]), float(vertex[1])]
            for vertex in kymo.vertices_yx
        ],
        "coords_yx": [
            [float(coord[0]), float(coord[1])] for coord in kymo.coords_yx
        ],
        "width_px": float(kymo.width_px),
        "step_px": float(kymo.step_px),
        "length_px": float(kymo.length_px),
        "growth_direction": kymo.growth_direction,
        "direction_source": kymo.direction_source,
        "sampling": _sampling_payload(kymo, invert=invert),
        "axes": {
            "distance": {
                "unit": kymo.display_distance_unit,
                "physical": bool(kymo.spatial_calibrated),
                "values": [
                    float(value) for value in kymo.display_distance_values
                ],
            },
            "time": {
                "unit": kymo.display_time_unit,
                "physical": bool(kymo.temporal_calibrated),
                "values": [float(value) for value in kymo.display_time_values],
            },
        },
    }


def _movie_source_frame_provenance(movie: Movie) -> tuple[int, list[int]]:
    """Return the full-source frame count and loaded-row-to-source map."""
    raw_source_count = getattr(movie.meta, "_source_n_frames", movie.n_frames)
    source_count = _safe_int(
        raw_source_count, "movie source frame count", minimum=1
    )
    raw_indices = getattr(movie.meta, "_source_frame_indices", None)
    if raw_indices is None:
        indices = list(range(movie.n_frames))
        if source_count != movie.n_frames:
            raise ValueError(
                "movie source-frame provenance is incomplete: source frame "
                "count differs from the loaded movie but no row map is recorded"
            )
    else:
        try:
            values = list(raw_indices)
        except TypeError as exc:
            raise ValueError(
                "movie source-frame provenance must be a sequence"
            ) from exc
        indices = [
            _safe_int(value, "movie source frame index", minimum=0)
            for value in values
        ]
    if len(indices) != movie.n_frames:
        raise ValueError(
            "movie source-frame provenance must map every loaded frame"
        )
    if len(indices) > 1 and any(
        right <= left for left, right in zip(indices, indices[1:])
    ):
        raise ValueError(
            "movie source-frame provenance must be strictly increasing"
        )
    if indices[-1] >= source_count:
        raise ValueError(
            "movie source-frame provenance leaves the original source range"
        )
    return source_count, indices


def _source_payload(movie: Movie) -> dict[str, Any]:
    spatial = _axis_known(movie.calib, "spatial")
    temporal = _axis_known(movie.calib, "temporal")
    source_n_frames, source_frame_indices = _movie_source_frame_provenance(
        movie
    )
    source = {
        "filename": movie.meta.filename,
        # Shared records use filename + content digest. Runtime SourceMeta keeps
        # its path for local matching, but serialising it exposes workstation
        # usernames/directories and makes provenance host-dependent.
        "path": None,
        "sha256": _prefixed_digest(movie.meta.sha256),
        "n_frames": int(movie.n_frames),
        "source_n_frames": source_n_frames,
        "source_frame_indices": source_frame_indices,
        "height_px": int(movie.frames.shape[1]),
        "width_px": int(movie.frames.shape[2]),
        "dtype": str(movie.meta.dtype),
        "channel": int(movie.meta.channel),
        "z_reduction": movie.meta.z_reduction,
        "axes_override": movie.meta.axes_override,
        "raw_axes": movie.meta.raw_axes,
        "effective_axes": movie.meta.effective_axes,
        "axis_interpretation_source": movie.meta.axis_interpretation_source,
        "pixel_size_um": (
            float(movie.calib.pixel_size_um) if spatial else None
        ),
        "frame_interval_s": (
            float(movie.calib.frame_interval_s) if temporal else None
        ),
        "calibration_source": movie.calib.source,
        "pixel_size_calibration_source": (
            movie.calib.pixel_size_source or "assumed"
        ),
        "frame_interval_calibration_source": (
            movie.calib.frame_interval_source or "assumed"
        ),
    }
    volume_scan_s = getattr(movie.meta, "_volume_scan_s", None)
    if volume_scan_s is not None:
        # A projection's volume scan time (per-plane DeltaT): each row is
        # stamped at its volume's first plane, so row times are uncertain by
        # up to this. Absent when unknown or not a projection.
        source["volume_scan_s"] = float(volume_scan_s)
    chosen = getattr(movie.meta, "_series", None)
    if isinstance(chosen, Mapping) and int(chosen.get("count", 1)) > 1:
        # The image of a multi-image microscope file: its filename and sha256
        # are the file's, shared by every image in it.
        source["series"] = {
            "index": int(chosen["index"]),
            "name": chosen.get("name"),
            "count": int(chosen["count"]),
        }
    resample = getattr(movie.meta, "_pixel_resample", None)
    if resample is not None:
        source["pixel_resample"] = {
            key: resample[key] for key in ("source_shape_yx", "axis", "factor", "method")
        }
    return source


def _validate_pixel_resample(source: Mapping[str, Any]) -> None:
    resample = source["pixel_resample"]
    if not isinstance(resample, dict) or set(resample) != {"source_shape_yx", "axis", "factor", "method"}:
        raise ValueError("source.pixel_resample fields are invalid")
    shape = resample["source_shape_yx"]
    if not isinstance(shape, list) or len(shape) != 2:
        raise ValueError("source.pixel_resample.source_shape_yx must contain the original height and width")
    height, width = (_safe_int(size, "source.pixel_resample source size", minimum=1) for size in shape)
    axis = resample["axis"]
    factor = _finite_float(resample["factor"], "source.pixel_resample.factor")
    if axis not in ("Y", "X") or factor <= 1 or resample["method"] != f"linear interpolation along {axis}":
        raise ValueError("source.pixel_resample must describe the enlarged axis and interpolation")
    original, loaded, fixed, actual_fixed = (
        (height, source["height_px"], width, source["width_px"]) if axis == "Y"
        else (width, source["width_px"], height, source["height_px"])
    )
    span = (original - 1) * factor
    if fixed != actual_fixed or not math.isfinite(span) or math.floor(span + 1e-9) + 1 != loaded:
        raise ValueError("source.pixel_resample disagrees with the loaded image size")


def _source_values(source: Any) -> dict[str, Any]:
    if isinstance(source, Mapping):
        return dict(source)
    return {
        "path": getattr(source, "path", None),
        "sha256": getattr(source, "sha256", None),
        "n_frames": getattr(source, "n_frames", None),
        "height_px": getattr(source, "height_px", None),
        "width_px": getattr(source, "width_px", None),
        "channel": getattr(source, "channel", None),
        "z_reduction": getattr(source, "z_reduction", None),
        "axes_override": getattr(source, "axes_override", None),
        "raw_axes": getattr(source, "raw_axes", None),
        "effective_axes": getattr(source, "effective_axes", None),
        "axis_interpretation_source": getattr(
            source, "axis_interpretation_source", None
        ),
        "_source_n_frames": getattr(source, "_source_n_frames", None),
        "_source_frame_indices": getattr(
            source, "_source_frame_indices", None
        ),
    }


def _result_source_frame_provenance(
    actual: Mapping[str, Any],
    result_params: Optional[Mapping[str, Any]],
    *,
    expected_source_n_frames: int,
) -> tuple[int, list[int]]:
    """Validate the analysed view recorded by a tracking result.

    A track made from a credible subset can still define a spatial ROI for a
    fuller kymograph view. This check establishes which source rows produced
    the track without requiring that map to equal the kymograph's own map.
    """
    analysed_count = _safe_int(
        actual.get("n_frames"), "result source n_frames", minimum=1
    )
    load = (
        result_params.get("load")
        if isinstance(result_params, Mapping)
        else None
    )
    load = load if isinstance(load, Mapping) else {}
    declared_source_count = load.get(
        "source_n_frames", actual.get("_source_n_frames")
    )
    if declared_source_count is None:
        source_count = expected_source_n_frames
    else:
        source_count = _safe_int(
            declared_source_count,
            "result load source_n_frames",
            minimum=1,
        )
    if source_count != expected_source_n_frames:
        raise ValueError(
            "track result original source frame count does not match the movie"
        )

    declared_indices = load.get(
        "source_frame_indices", actual.get("_source_frame_indices")
    )
    if declared_indices is not None:
        if not isinstance(declared_indices, (list, tuple, np.ndarray)):
            raise ValueError(
                "track result source_frame_indices must be a sequence"
            )
        indices = [
            _safe_int(value, "result source frame index", minimum=0)
            for value in declared_indices
        ]
    else:
        frame_range = load.get("frame_range")
        if frame_range is None:
            if analysed_count != source_count:
                raise ValueError(
                    "track result analysed a source-frame subset but did not "
                    "record its exact source-frame map"
                )
            indices = list(range(source_count))
        else:
            if not isinstance(frame_range, (list, tuple)) or len(frame_range) not in {
                2,
                3,
            }:
                raise ValueError(
                    "track result load.frame_range must contain start, stop, "
                    "and optional step"
                )
            values: list[Optional[int]] = []
            for index, raw in enumerate(frame_range):
                values.append(
                    None
                    if raw is None
                    else _safe_int(
                        raw, f"result load.frame_range[{index}]"
                    )
                )
            if len(values) == 2:
                values.append(None)
            step = values[2]
            if step is not None and step <= 0:
                raise ValueError(
                    "track result load.frame_range step must be positive"
                )
            indices = list(
                range(source_count)[
                    slice(values[0], values[1], values[2])
                ]
            )
    if len(indices) != analysed_count:
        raise ValueError(
            "track result source-frame map length does not match its analysed "
            "frame count"
        )
    if len(indices) > 1 and any(
        right <= left for left, right in zip(indices, indices[1:])
    ):
        raise ValueError(
            "track result source-frame map must be strictly increasing"
        )
    if indices[-1] >= source_count:
        raise ValueError(
            "track result source-frame map leaves the original movie"
        )
    return source_count, indices


def _normalise_z_provenance(value: Any, label: str) -> Optional[str | int]:
    if value is None:
        return None
    if isinstance(value, (int, np.integer)) and not isinstance(value, bool):
        parsed = int(value)
        if parsed >= 0:
            return parsed
    elif isinstance(value, str) and value in {"max", "mean", "middle"}:
        return str(value)
    raise ValueError(
        f"{label} must be max, mean, middle, a nonnegative integer, or null"
    )


def _normalise_axes_provenance(value: Any, label: str) -> Optional[str]:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_AXES_OVERRIDE_LENGTH
        or not value.isascii()
        or not value.isalpha()
        or value != value.upper()
        or value.upper().count("Y") != 1
        or value.upper().count("X") != 1
        or any(
            value.count(axis) > 1
            for axis in set(value)
            if axis != "Q"
        )
    ):
        raise ValueError(
            f"{label} must contain 1 to {MAX_AXES_OVERRIDE_LENGTH} uppercase "
            "ASCII axis letters with exactly one Y and one X; only Q may repeat"
        )
    return value


def _assert_result_matches_movie(
    movie: Movie,
    result_source: Any,
    *,
    result_params: Optional[Mapping[str, Any]] = None,
    same_source_object: bool = False,
) -> None:
    expected = _source_payload(movie)
    actual = _source_values(result_source)
    movie_sha = _prefixed_digest(expected.get("sha256"))
    result_sha = _prefixed_digest(actual.get("sha256"))
    if movie_sha is not None and result_sha is not None:
        if movie_sha != result_sha:
            raise ValueError(
                "track result source SHA-256 does not match the movie"
            )
    elif not same_source_object:
        movie_path = expected.get("path")
        result_path = actual.get("path")
        if not movie_path or not result_path:
            raise ValueError(
                "cannot establish that the track result belongs to this movie: "
                "both source SHA-256 values are not available and a canonical "
                "source path is missing"
            )
        if os.path.realpath(str(movie_path)) != os.path.realpath(
            os.path.expanduser(str(result_path))
        ):
            raise ValueError("track result source path does not match the movie")

    from .io import image_index, movie_image_index

    # Two images of one file share its SHA-256; the image index tells them apart.
    result_image = image_index(
        result_params.get("load") if isinstance(result_params, Mapping) else None
    )
    if result_image != movie_image_index(movie):
        raise ValueError(
            f"the track result measured image {result_image} of the file and "
            f"the movie is image {movie_image_index(movie)}; load the movie with "
            f"series {result_image}"
        )
    for key in ("height_px", "width_px"):
        if _safe_int(actual.get(key), f"result source {key}", minimum=1) != int(
            expected[key]
        ):
            raise ValueError(
                f"track result source {key} does not match the movie"
            )
    if _safe_int(
        actual.get("channel"), "result source channel", minimum=0
    ) != int(expected["channel"]):
        raise ValueError("track result source channel does not match the movie")

    actual_z = actual.get("z_reduction")
    expected_z = _normalise_z_provenance(
        expected.get("z_reduction"), "movie z_reduction"
    )
    result_z = _normalise_z_provenance(
        actual_z, "track result z_reduction"
    )
    if result_z != expected_z:
        raise ValueError(
            "track result Z reduction does not match the movie"
        )
    actual_axes = actual.get("axes_override")
    expected_axes = _normalise_axes_provenance(
        expected.get("axes_override"), "movie axes_override"
    )
    result_axes = _normalise_axes_provenance(
        actual_axes, "track result axes_override"
    )
    if result_axes != expected_axes:
        raise ValueError(
            "track result axes override does not match the movie"
        )

    _result_source_frame_provenance(
        actual,
        result_params,
        expected_source_n_frames=int(expected["source_n_frames"]),
    )
    preprocess = (
        result_params.get("preprocess")
        if isinstance(result_params, Mapping)
        else None
    )
    if isinstance(preprocess, Mapping):
        drift = preprocess.get("drift")
        if isinstance(drift, Mapping) and drift.get("applied") is True:
            raise ValueError(
                "track result coordinates were produced from drift-corrected "
                "frames. This kymograph samples loaded source pixels, so use a "
                "result without applied drift correction."
            )


def _points_from_result(
    result: Result | Mapping[str, Any] | str | os.PathLike[str],
    movie: Movie,
) -> tuple[Any, str, Optional[str]]:
    import pandas as pd

    result_path: Optional[str] = None
    if isinstance(result, Result):
        _assert_result_matches_movie(
            movie,
            result.source,
            result_params=result.params,
            same_source_object=result.source is movie.meta,
        )
        result_id = result.result_id
        if result_id is None:
            from .io import result_identity

            result_id = result_identity(result)
        return result.points.copy(), _prefixed_digest(result_id) or "", None

    if isinstance(result, (str, os.PathLike)):
        from .io import read_result

        result_path = str(Path(result).expanduser().resolve())
        loaded = read_result(result_path)
        _assert_result_matches_movie(
            movie, loaded.source, result_params=loaded.params
        )
        result_id = loaded.result_id
        if result_id is None:
            from .io import result_identity

            result_id = result_identity(loaded)
        return (
            loaded.points.copy(),
            _prefixed_digest(result_id) or "",
            result_path,
        )

    if not isinstance(result, Mapping):
        raise ValueError(
            "track mode result must be a Result, mtrack.result.v1 mapping, or path"
        )
    doc = _strict_json_clone(result, "track result")
    if doc.get("schema") != "mtrack.result.v1":
        raise ValueError(
            "track mode result mapping must have schema 'mtrack.result.v1'"
        )
    from .io import _document_result_identity

    computed = _document_result_identity(doc)
    declared = doc.get("result_id")
    if declared is not None and declared != computed:
        raise ValueError("track result_id does not match its scientific content")
    _assert_result_matches_movie(
        movie,
        doc.get("source") or {},
        result_params=doc.get("params"),
    )
    rows: list[dict[str, Any]] = []
    for track in doc.get("tracks") or []:
        track_id = _safe_int(track.get("id"), "track id", minimum=0)
        for point in track.get("points") or []:
            rows.append(
                {
                    "track_id": track_id,
                    "frame": _safe_int(
                        point.get("frame"), "track point frame", minimum=0
                    ),
                    "y_px": _finite_float(point.get("y_px"), "track point y_px"),
                    "x_px": _finite_float(point.get("x_px"), "track point x_px"),
                    "det_id": _safe_int(
                        point.get("det_id", -1), "track point det_id"
                    ),
                    "gap": bool(point.get("gap", False)),
                }
            )
    return pd.DataFrame(rows), _prefixed_digest(declared or computed) or "", None


def _validate_frames(
    movie: Movie,
    frame_indices: Optional[Sequence[int]],
    frame_cap: Optional[int],
) -> np.ndarray:
    if frame_indices is not None and frame_cap is not None:
        raise ValueError("pass frame_indices or frame_cap, not both")
    if frame_indices is None:
        count = movie.n_frames
        if frame_cap is not None:
            count = min(
                count, _safe_int(frame_cap, "frame_cap", minimum=1)
            )
        frames = np.arange(count, dtype=np.int64)
    else:
        frames = np.asarray(
            [_safe_int(value, "frame index", minimum=0) for value in frame_indices],
            dtype=np.int64,
        )
    if frames.size < 1:
        raise ValueError("at least one frame must be sampled")
    if np.any(frames >= movie.n_frames):
        raise ValueError(
            f"frame indices must be within 0..{movie.n_frames - 1}"
        )
    if len(frames) > 1 and np.any(np.diff(frames) <= 0):
        raise ValueError("frame indices must be strictly increasing")
    return frames


def _refused_track_ids(doc: Mapping[str, Any]) -> list[int]:
    """Requested tracks that got no ROI because their points follow no one path."""
    selection = doc.get("params", {}).get("roi_selection") or {}
    if selection.get("mode") != "track" or selection.get("geometry") != "track_shape":
        return []
    drawn = {roi.get("source_track_id") for roi in doc.get("rois") or []}
    return [int(t) for t in selection.get("track_ids") or [] if t not in drawn]


def _planes_merged(movie: Movie) -> bool:
    """Whether the movie is a stack's z planes merged into one image."""
    n_z = getattr(movie.meta, "_source_n_z_planes", None)
    return bool(n_z and int(n_z) > 1 and getattr(movie.meta, "_source_z_index", None) is None)


def _has_flag(doc: Mapping[str, Any], code: str) -> bool:
    flags = (doc.get("qc") or {}).get("flags") or []
    return any(isinstance(f, Mapping) and f.get("code") == code for f in flags)


def _qc(
    *,
    calib: Calibration,
    rois: Sequence[Mapping[str, Any]],
    marker_mode: str,
    review_complete: Optional[bool] = None,
    refused_track_ids: Sequence[int] = (),
    planes_merged: bool = False,
) -> dict[str, Any]:
    spatial = _axis_known(calib, "spatial")
    temporal = _axis_known(calib, "temporal")
    flags: list[dict[str, str]] = []
    if planes_merged:
        # A projection hides motion along z: a streak's slope is the
        # in-plane part of the comet's speed.
        flags.append({"level": "warn", "code": "planes_merged",
                      "message": PLANES_MERGED_SENTENCE})
    for track_id in refused_track_ids:
        flags.append(
            {
                "level": "warn",
                "code": "track_path_refused",
                "message": TRACK_PATH_REFUSED_SENTENCE.format(track_id=track_id),
            }
        )
    # A kymograph's vertical axis *is* time, so the sampled row count is the
    # record's premise and not a detail of it. Every ROI is sampled on the same
    # frame array, so the smallest row count is the record's time-sample count.
    # ``sampling.shape`` rows are floored at 1 and a valid record carries one to
    # ``MAX_ROIS`` ROIs, so this fires only at exactly one row; the default
    # keeps a caller that has built no ROI yet from raising the flag.
    time_samples = min(
        (int(roi["sampling"]["shape"][0]) for roi in rois), default=2
    )
    if time_samples < 2:
        flags.append(
            {
                "level": "warn",
                "code": "single_frame_no_time_axis",
                "message": (
                    "Only one frame was sampled, so this record has no time "
                    "axis: the sampled image is one intensity row, not a "
                    "kymograph, and no slope, duration or rate can be measured "
                    "from it. Sample at least two frames."
                ),
            }
        )
    missing = []
    if not spatial:
        missing.append("pixel size")
    if not temporal:
        missing.append("frame interval")
    if missing:
        flags.append(
            {
                "level": "warn",
                "code": "no_calibration",
                "message": (
                    "Physical values that require "
                    + " and ".join(missing)
                    + " are not given. Pixel and frame measurements remain available."
                ),
            }
        )
    if any(roi.get("review_status") == "proposed" for roi in rois):
        flags.append(
            {
                "level": "warn",
                "code": "roi_requires_review",
                "message": (
                    "At least one ROI is a proposal. Review its path and direction "
                    "against the projection before measuring a slope."
                ),
            }
        )
    if any(roi.get("growth_direction") == "unknown" for roi in rois):
        flags.append(
            {
                "level": "warn",
                "code": "unknown_growth_direction",
                "message": (
                    "At least one ROI has unknown growth direction. Its signed "
                    "slope is along the drawn ROI only."
                ),
            }
        )
    if marker_mode == "unknown":
        flags.append(
            {
                "level": "warn",
                "code": "unknown_marker_mode",
                "message": (
                    "Marker mode is unknown. Measurements remain unclassified "
                    "until the marker is identified."
                ),
            }
        )
    if marker_mode == "comet":
        flags.append(
            {
                "level": "warn",
                "code": "comet_marks_growth_only",
                "message": (
                    "An EB comet marks growth. Its disappearance can reflect pause, "
                    "shrinkage, missed detection, focal-plane motion, bleaching, or "
                    "leaving the ROI; comet pixels do not distinguish these causes."
                ),
            }
        )
    if review_complete is None:
        review_complete = not any(
            roi.get("review_status") == "proposed" for roi in rois
        )
    qc: dict[str, Any] = {
        "physical_rate_calibrated": spatial and temporal,
        "review_complete": bool(review_complete),
        "flags": flags,
    }
    return qc


def _summary(
    rois: Sequence[Mapping[str, Any]],
    measurements: Sequence[Mapping[str, Any]],
    *,
    calib: Calibration,
) -> dict[str, Any]:
    return {
        "status": "measured" if measurements else "image_only",
        "n_rois": len(rois),
        "n_measurements": len(measurements),
    }


def _check_lines_before_sampling(
    lines: Sequence[Any],
    *,
    shape_yx: tuple[int, int],
    n_frames: int,
    step_px: float,
    max_cells: int,
) -> None:
    """Refuse a line ROI that leaves the image or is too large, before sampling.

    Only well-formed finite ``(N, 2)`` vertex arrays are checked here; anything
    else reaches :func:`line_kymograph` and gets its own error. The same checks
    run again on the sampled kymographs afterwards.
    """
    height_px, width_px = int(shape_yx[0]), int(shape_yx[1])
    total = 0
    for index, line in enumerate(lines, start=1):
        try:
            vertices = np.asarray(line, dtype=float)
        except (TypeError, ValueError):
            continue
        if vertices.ndim != 2 or vertices.shape[1] != 2 or not np.isfinite(vertices).all():
            continue
        if (
            np.any(vertices[:, 0] < 0)
            or np.any(vertices[:, 0] > height_px - 1)
            or np.any(vertices[:, 1] < 0)
            or np.any(vertices[:, 1] > width_px - 1)
        ):
            raise ValueError(
                f"ROI {index} vertices_yx leaves the source image bounds: the "
                f"movie is {height_px} x {width_px} px, so every vertex needs y "
                f"from 0 to {height_px - 1} and x from 0 to {width_px - 1}"
            )
        cells = int(n_frames) * kymograph_sample_count(vertices, step_px=step_px)
        if cells > MAX_FLOAT_CELLS_PER_ROI:
            raise ValueError(
                f"ROI {index} contains {cells:,} float cells; limit is "
                f"{MAX_FLOAT_CELLS_PER_ROI:,}. Reduce frames or ROI length."
            )
        total += cells
    if total > max_cells:
        raise ValueError(
            f"kymographs contain {total:,} float cells; limit is "
            f"{max_cells:,}. Reduce frames, ROI length, or ROI count."
        )


def _result_marker(result: Any) -> str:
    """The marker a tracking result recorded (comet or labelled tip), else ``unknown``."""
    if isinstance(result, Result):
        params: Any = result.params
    elif isinstance(result, Mapping):
        doc = result.get("result") if result.get("schema") == "mtrack.viewer.v1" else result
        params = (doc or {}).get("params")
    else:
        try:
            doc = json.loads(Path(os.fspath(result)).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return "unknown"
        if isinstance(doc, Mapping) and doc.get("schema") == "mtrack.viewer.v1":
            doc = doc.get("result")
        params = (doc or {}).get("params") if isinstance(doc, Mapping) else None
    contract = (params or {}).get("measurement_contract") if isinstance(params, Mapping) else None
    marker = contract.get("marker_mode") if isinstance(contract, Mapping) else None
    return marker if marker in ("comet", "labelled_tip") else "unknown"


def _result_record(result: Any) -> tuple[Any, Any]:
    """``source`` and ``params.load`` of a Result, a result mapping or a result file."""
    if isinstance(result, Mapping):
        source, params = result.get("source"), result.get("params")
    else:
        if not isinstance(result, Result):
            from .io import read_result

            result = read_result(str(Path(result).expanduser()))
        source, params = result.source, result.params
    return source, params.get("load") if isinstance(params, Mapping) else None


def build_document(
    movie: Movie | np.ndarray | str | os.PathLike[str],
    *,
    axes: Optional[str] = None,
    series: Optional[int | str] = None,
    mode: str,
    line_yx: Optional[Sequence[Sequence[float]]] = None,
    lines_yx: Optional[Sequence[Sequence[Sequence[float]]]] = None,
    mark_name: Optional[str] = None,
    line_review_status: str = "proposed",
    result: Optional[Result | Mapping[str, Any] | str | os.PathLike[str]] = None,
    track_ids: Optional[Sequence[int]] = None,
    n_lines: int = 5,
    width_px: float = 3.0,
    step_px: float = 1.0,
    interpolation: str = "linear",
    reduce: str = "mean",
    frame_indices: Optional[Sequence[int]] = None,
    frame_cap: Optional[int] = None,
    projection: str = "max",
    invert: bool = False,
    marker_mode: str = "unknown",
    observed_end: str = "unknown",
    growth_direction: Optional[str] = None,
    direction_source: Optional[str] = None,
    image_stage: str = "loaded",
    curved: bool = False,
    include_gap_points: bool = False,
    extend_px: Optional[float] = None,
    extend_fraction: float = 0.25,
    auto_method: str = DEFAULT_RIDGE_FILTER,
    auto_sigmas_px: Sequence[float] = (1.0, 2.0, 3.0),
    auto_threshold: Any = None,
    auto_min_length_px: float = 15.0,
    auto_min_size_px: int = 12,
    auto_simplify_eps_px: float = 1.0,
    auto_noise_floor_sd: float = 5.0,
    auto_extend_px: float = 5.0,
    auto_straight: bool = False,
    auto_min_separation_px: float = 8.0,
    max_rois: int = MAX_ROIS,
    max_total_cells: int = MAX_FLOAT_CELLS,
    generated_at: Optional[str] = None,
    auto_measure_streaks: bool = True,
    leave_out_crossing: Optional[bool] = None,
    follow_process: bool = False,
) -> dict[str, Any]:
    """Build one bounded ``mtrack.kymograph.v1`` sampled-intensity record.

    ``auto_measure_streaks`` (default on) measures every streak in every
    sampled kymograph and stores the result as ``auto_measurements`` with
    status ``auto``; see :func:`auto_measure`.

    ``line`` samples explicit ``(y, x)`` polylines. Multidimensional ndarray
    and ``.npy`` inputs require ``axes`` because their shape cannot distinguish
    time from Z, channel, position, or another leading dimension. Explicit
    lines start as proposals; set ``line_review_status="accepted"`` only to
    record an actual reviewer decision. ``track`` requires a matching tracking result
    and one or more explicit track IDs. ``auto`` returns ridge-based ROI
    proposals that require review.

    ``mark_name`` preserves the viewer's name for a single given line.

    Without ``growth_direction``, a track-mode ROI proposes ``start_to_end``
    from track motion (``direction_source="track_motion"``) only for
    ``marker_mode="comet"``, whose motion is growth. For ``lattice``,
    ``labelled_tip`` and ``unknown`` markers, and in the other modes, both
    fields start ``unknown`` until a reviewer sets the polarity.
    """
    from .io import load_movie

    if not isinstance(movie, Movie):
        replayed = None
        if series is None and result is not None and isinstance(movie, (str, os.PathLike)):
            # A file of several images reopens the image the result measured.
            from .io import replay_series

            replayed = _result_record(result)
            series = replay_series(replayed[1])
        movie = load_movie(movie, axes=axes, series=series)
        if replayed is not None:
            from .io import refuse_other_replayed_image

            refuse_other_replayed_image(movie, *replayed)
    elif axes is not None or series is not None:
        raise ValueError(
            "axes and series are only valid when build_document loads a path or "
            "array; a Movie already carries its axis interpretation and image"
        )
    actual_image_stage = getattr(movie.meta, "_image_stage", "loaded")
    if actual_image_stage != "loaded":
        raise ValueError(
            "kymograph input must contain loaded source pixels; received "
            f"image stage {actual_image_stage!r}. Reload the source movie "
            "instead of passing Result.movie or a preprocessed Movie."
        )
    if not np.isfinite(movie.frames).all():
        raise ValueError("movie contains NaN or infinity")
    source_axes = _normalise_axes_provenance(
        movie.meta.axes_override, "movie axes_override"
    )
    if source_axes != movie.meta.axes_override:
        raise ValueError(
            "movie axes_override must use uppercase axis letters"
        )
    source_z = _normalise_z_provenance(
        movie.meta.z_reduction, "movie z_reduction"
    )
    if source_z != movie.meta.z_reduction:
        raise ValueError("movie z_reduction must use its canonical value")
    if source_axes is not None:
        if movie.meta.channel != 0 and "C" not in source_axes:
            raise ValueError(
                "movie channel must be 0 when axes_override has no C axis"
            )
        if source_z not in (None, "max") and "Z" not in source_axes:
            raise ValueError(
                "movie z_reduction must be null or max when "
                "axes_override has no Z axis"
            )
    if mode not in {"line", "track", "auto"}:
        raise ValueError("mode must be 'line', 'track', or 'auto'")
    if line_review_status not in KYMOGRAPH_REVIEW_STATUSES:
        raise ValueError(
            "line_review_status must be one of "
            f"{list(KYMOGRAPH_REVIEW_STATUSES)}"
        )
    if line_review_status == "rejected":
        raise ValueError(
            "line_review_status cannot start as rejected; reject the ROI in review"
        )
    if mode != "line" and line_review_status != "proposed":
        raise ValueError(
            "line_review_status is valid only in line mode"
        )
    if interpolation not in KYMOGRAPH_INTERPOLATIONS:
        raise ValueError(
            f"interpolation must be one of {list(KYMOGRAPH_INTERPOLATIONS)}"
        )
    if reduce not in KYMOGRAPH_REDUCERS:
        raise ValueError(f"reduce must be one of {list(KYMOGRAPH_REDUCERS)}")
    if projection not in {"max", "mean", "std", "sum"}:
        raise ValueError("projection must be 'max', 'mean', 'std', or 'sum'")
    if marker_mode not in KYMOGRAPH_MARKER_MODES:
        raise ValueError(
            f"marker_mode must be one of {list(KYMOGRAPH_MARKER_MODES)}"
        )
    if marker_mode == "unknown" and result is not None:
        # A kymograph drawn from a run shows that run's marker.
        marker_mode = _result_marker(result)
    if observed_end not in _OBSERVED_ENDS:
        raise ValueError(f"observed_end must be one of {list(_OBSERVED_ENDS)}")
    if image_stage != "loaded":
        raise ValueError("image_stage must be 'loaded'")
    if mode == "auto" and growth_direction not in {None, "unknown"}:
        raise ValueError(
            "auto ROI proposals have unknown growth direction until reviewed"
        )
    if growth_direction is None:
        # An EB comet exists only while its plus end grows, so a comet track's
        # net start-to-end motion is its growth direction, and a track-mode
        # proposal may take it. A lattice speckle or a labelled tip moves with
        # growth, shrinkage, sliding and flux alike, so its net motion does
        # not show which end is the plus end; an unknown marker may be either.
        # Those proposals stay unknown until a reviewer sets the polarity.
        motion_is_growth = mode == "track" and marker_mode == "comet"
        growth_direction = "start_to_end" if motion_is_growth else "unknown"
        if direction_source is None:
            direction_source = "track_motion" if motion_is_growth else "unknown"
    if growth_direction not in KYMOGRAPH_DIRECTIONS:
        raise ValueError(
            f"growth_direction must be one of {list(KYMOGRAPH_DIRECTIONS)}"
        )
    if direction_source is None:
        direction_source = (
            "reviewer" if growth_direction != "unknown" else "unknown"
        )
    if direction_source not in KYMOGRAPH_DIRECTION_SOURCES:
        raise ValueError(
            f"direction_source must be one of {list(KYMOGRAPH_DIRECTION_SOURCES)}"
        )
    if (growth_direction == "unknown") != (direction_source == "unknown"):
        raise ValueError(
            "growth_direction and direction_source must either both be unknown "
            "or both be established"
        )
    if direction_source == "track_motion" and mode != "track":
        raise ValueError(
            "direction_source='track_motion' is valid only in track mode"
        )

    max_rois_i = min(
        MAX_ROIS, _safe_int(max_rois, "max_rois", minimum=1)
    )
    max_cells_i = min(
        MAX_FLOAT_CELLS,
        _safe_int(max_total_cells, "max_total_cells", minimum=1),
    )
    frames = _validate_frames(movie, frame_indices, frame_cap)
    kymos: list[Kymograph] = []
    labels: list[str] = []
    roi_selection: dict[str, Any]
    points: Any = None
    result_path: Optional[str] = None
    track_choice: Optional[dict[str, Any]] = None
    body: Any = False  # False: not looked up yet; None: no cell body found
    line_method = {"line": "given", "track": "track"}.get(mode, "image_ridge")

    # The connector passes this presentation value only to its kymograph CLI
    # child, keeping the public CLI surface unchanged.
    if mark_name is None:
        mark_name = os.environ.get("MTRACK_KYMOGRAPH_MARK_NAME")
    if mark_name is not None:
        _check_mark_name(mark_name)
        if mode != "line":
            raise ValueError("mark_name requires a single given line")

    if mode == "line":
        if line_yx is not None and lines_yx is not None:
            raise ValueError("line mode accepts line_yx or lines_yx, not both")
        requested_lines = (
            list(lines_yx)
            if lines_yx is not None
            else ([line_yx] if line_yx is not None else [])
        )
        if not requested_lines:
            raise ValueError("line mode requires line_yx or lines_yx")
        if mark_name is not None and len(requested_lines) != 1:
            raise ValueError("mark_name requires a single given line")
        if len(requested_lines) > max_rois_i:
            raise ValueError(
                f"line mode accepts at most {max_rois_i} ROIs"
            )
        if track_ids:
            raise ValueError("line mode does not accept track_ids")
        if result is not None:
            # Optional: the tracks count the comets along each given line.
            points, _result_id, result_path = _points_from_result(result, movie)
        if follow_process:
            # Each given line bends along the process between its points: the
            # comet route with a result, the bright ridge without.
            routed_tracks = _kl.track_table(points) if points is not None else None
            routed_projection = (
                None if routed_tracks else project_movie(movie.frames[frames], projection)
            )
            requested_lines = [
                _kl.follow_route(
                    line, movie.shape_yx, tracks=routed_tracks,
                    projection=routed_projection,
                ).tolist()
                for line in requested_lines
            ]
        # Check bounds and size from the vertices before sampling anything:
        # sampling a line that leaves the image allocated frames x path length
        # cells first (632 MB for one off-frame line on a 30-frame 128 x 128
        # movie) and was then refused for its size.
        _check_lines_before_sampling(
            requested_lines,
            shape_yx=movie.shape_yx,
            n_frames=len(frames),
            step_px=step_px,
            max_cells=max_cells_i,
        )
        for index, line in enumerate(requested_lines, start=1):
            kymos.append(
                line_kymograph(
                    movie,
                    line,
                    width_px=width_px,
                    interpolation=interpolation,
                    step_px=step_px,
                    reduce=reduce,
                    frames=frames,
                    review_status=line_review_status,
                    growth_direction=growth_direction,
                    direction_source=direction_source,
                    marker_mode=marker_mode,
                    image_stage="loaded",
                    max_cells=MAX_FLOAT_CELLS_PER_ROI,
                )
            )
            labels.append(f"Line {mark_name or _letter(index)}")
        roi_selection = {"mode": "line"}

    elif mode == "track":
        if result is None:
            raise ValueError("track mode requires result")
        if line_yx is not None or lines_yx is not None:
            raise ValueError("track mode does not accept line ROIs")
        points, result_id, result_path = _points_from_result(result, movie)
        if not track_ids:
            # No id given: take the best track worth a kymograph, and keep
            # the next ones as alternatives (kymo_lines.choose_track).
            ranked = _kl.choose_track(
                _kl.track_table(points), movie.calib.pixel_size_um,
                movie.calib.frame_interval_s,
            )
            if not ranked:
                raise ValueError(
                    "no track is long, straight and moving enough for a "
                    "kymograph (" + _kl.PICK_RULE + "); give a track id"
                )
            track_choice = {"rule": _kl.PICK_RULE, "ranked": ranked}
            track_ids = [ranked[0]["track_id"]]
        ids = [
            _safe_int(track_id, "track_id", minimum=0)
            for track_id in track_ids
        ]
        if len(ids) > max_rois_i:
            raise ValueError(
                f"track mode accepts at most {max_rois_i} track IDs"
            )
        if len(set(ids)) != len(ids):
            raise ValueError("track_ids cannot contain duplicates")
        if "gap" in points and not include_gap_points:
            points = points[~points["gap"].astype(bool)].copy()
        available = set(int(value) for value in points["track_id"].unique())
        missing = [track_id for track_id in ids if track_id not in available]
        if missing:
            raise ValueError(
                "track IDs not present after gap-point selection: "
                + ", ".join(str(value) for value in missing)
            )
        # Comets beside a zero-padded margin: stop each path before it.
        from .detect import movie_padding_mask

        padding = movie_padding_mask(movie)
        refused: list[int] = []
        if track_choice is not None:
            # A picked track whose path is refused gives way to the next one.
            ids = [row["track_id"] for row in track_choice["ranked"]][:12]
        for track_id in ids:
            if track_choice is not None and kymos:
                break
            try:
                kymo = track_kymograph(
                    movie,
                    points,
                    track_id=track_id,
                    width_px=width_px,
                    interpolation=interpolation,
                    step_px=step_px,
                    extend_px=extend_px,
                    extend_fraction=extend_fraction,
                    curved=curved,
                    frames=frames,
                    reduce=reduce,
                    review_status="proposed",
                    growth_direction=growth_direction,
                    direction_source=direction_source,
                    marker_mode=marker_mode,
                    image_stage="loaded",
                    max_cells=MAX_FLOAT_CELLS_PER_ROI,
                    follow_shape=not curved,
                    padding=padding,
                )
            except TrackPathRefused:
                refused.append(track_id)
                continue
            kymos.append(kymo)
            labels.append(f"Line {_letter(len(kymos))} (track {track_id})")
        if track_choice is not None:
            picked = int(kymos[0].source_track_id) if kymos else None
            ids = [picked] if picked is not None else ids[:1]
            refused = []
        if not kymos:
            raise ValueError(
                " ".join(
                    TRACK_PATH_REFUSED_SENTENCE.format(track_id=track_id)
                    for track_id in refused
                )
            )
        roi_selection = {
            "mode": "track",
            "source_result_id": result_id,
            # The file name only: this record travels inside shared JSON and
            # HTML, and source_result_id already binds the exact result.
            "source_result_path": (
                None if result_path is None else Path(result_path).name
            ),
            "track_ids": ids,
            "geometry": (
                "smoothed_track_path" if curved else "track_shape"
            ),
            "coordinate_fields": ["y_px", "x_px"],
            "include_gap_points": bool(include_gap_points),
            "extend_px": None if extend_px is None else float(extend_px),
            "extend_fraction": float(extend_fraction),
            "sample_all_frames": bool(
                np.array_equal(frames, np.arange(movie.n_frames))
            ),
        }

    else:
        if track_ids or line_yx is not None or lines_yx is not None:
            raise ValueError(
                "auto mode does not accept line_yx or track_ids"
            )
        requested = _safe_int(n_lines, "n_lines", minimum=1)
        if requested > max_rois_i:
            raise ValueError(
                f"auto mode accepts at most {max_rois_i} requested ROIs"
            )
        projected = project_movie(movie.frames[frames], projection)
        auto_detection = detect_filaments(
            projected,
            method=auto_method,
            sigmas=auto_sigmas_px,
            black_ridges=False,
            threshold=auto_threshold,
            min_length_px=auto_min_length_px,
            min_size_px=auto_min_size_px,
            calib=movie.calib,
            simplify_eps_px=auto_simplify_eps_px,
            noise_floor_sd=auto_noise_floor_sd,
        )
        if result is not None:
            points, _result_id, result_path = _points_from_result(result, movie)
        body = _kl.cell_body(
            movie.frames[frames], movie.calib.pixel_size_um, result_path
        )
        paths: list[np.ndarray] = []
        if points is not None and not auto_straight:
            # Lines along the routes the tracked comets take, each from the
            # cell-body end outward, ranked by the comets along them.
            line_method = "comet_traffic"
            paths = [
                line["vertices_yx"]
                for line in _kl.traffic_lines(
                    _kl.track_table(points), movie.shape_yx, body, requested
                )
            ]
        if not paths:
            line_method = "image_ridge"
            proposals = auto_kymograph_lines(
                movie.frames[frames],
                n_lines=requested,
                projection=projection,
                extend_px=auto_extend_px,
                straight=auto_straight,
                min_separation_px=auto_min_separation_px,
                detection=auto_detection,
            )
            # A ridge that crosses the cell body becomes two lines, each
            # starting at the body and running outward.
            for proposal in proposals:
                pieces = (
                    [proposal.vertices_yx]
                    if auto_straight
                    else _kl.split_at_body(proposal.vertices_yx, body, movie.shape_yx)
                )
                paths.extend(pieces)
            paths = paths[:requested]
        if not paths:
            raise ValueError(
                "automatic ridge detection found no ROI that met the requested "
                "length and significance criteria"
            )
        for index, path in enumerate(paths, start=1):
            kymo = line_kymograph(
                movie,
                path,
                width_px=width_px,
                interpolation=interpolation,
                step_px=step_px,
                reduce=reduce,
                frames=frames,
                review_status="proposed",
                growth_direction="unknown",
                direction_source="unknown",
                marker_mode=marker_mode,
                image_stage="loaded",
                max_cells=MAX_FLOAT_CELLS_PER_ROI,
            )
            kymo.roi_source = "auto_ridge"
            kymos.append(kymo)
            labels.append(
                f"Line {_letter(index)} "
                + ("(along comet tracks)" if line_method == "comet_traffic" else "(found by mtrack)")
            )
        p = auto_detection.params
        roi_selection = {
            "mode": "auto",
            "n_lines_requested": requested,
            "extend_px": float(auto_extend_px),
            "straight": bool(auto_straight),
            "min_separation_px": float(auto_min_separation_px),
            "ridge": {
                "method": p["method"],
                "sigmas_px": [float(value) for value in p["sigmas"]],
                "black_ridges": bool(p["black_ridges"]),
                "threshold_value": float(p["threshold"]),
                "threshold_spec": p["threshold_spec"],
                "noise_floor_sd": float(p["noise_floor_sd"]),
                "min_length_px": float(p["min_length_px"]),
                "min_size_px": int(p["min_size_px"]),
                "simplify_eps_px": float(p["simplify_eps_px"]),
            },
        }

    predicted_cells = sum(kymo.image.size for kymo in kymos)
    for index, kymo in enumerate(kymos, start=1):
        if kymo.image.size > MAX_FLOAT_CELLS_PER_ROI:
            raise ValueError(
                f"ROI {index} contains {kymo.image.size:,} float cells; limit is "
                f"{MAX_FLOAT_CELLS_PER_ROI:,}. Reduce frames or ROI length."
            )
    if predicted_cells > max_cells_i:
        raise ValueError(
            f"kymographs contain {predicted_cells:,} float cells; limit is "
            f"{max_cells_i:,}. Reduce frames, ROI length, or ROI count."
        )
    height_px, width_px_source = movie.shape_yx
    for index, kymo in enumerate(kymos, start=1):
        for name, coords in (
            ("vertices_yx", kymo.vertices_yx),
            ("coords_yx", kymo.coords_yx),
        ):
            if (
                np.any(coords[:, 0] < 0)
                or np.any(coords[:, 0] > height_px - 1)
                or np.any(coords[:, 1] < 0)
                or np.any(coords[:, 1] > width_px_source - 1)
            ):
                raise ValueError(
                    f"ROI {index} {name} leaves the source image bounds"
                )
    rois = [
        _roi_payload(
            kymo,
            roi_id=index,
            label=label,
            invert=invert,
        )
        for index, (kymo, label) in enumerate(zip(kymos, labels), start=1)
    ]
    if mark_name is not None:
        rois[0]["mark_name"] = mark_name
    inset_budget = MAX_INSET_MOVIE_BYTES // len(rois)
    for roi, kymo in zip(rois, kymos):
        roi["inset_movie"] = _inset_movie(movie, kymo, byte_budget=inset_budget, invert=invert)
    projection_image = project_movie(movie.frames[frames], projection)
    doc: dict[str, Any] = {
        "schema": SCHEMA_KYMOGRAPH,
        "mtrack_version": __version__,
        "generated_at": generated_at or _now(),
        "kymograph_id": "",
        "source": _source_payload(movie),
        "observation": {
            "marker_mode": marker_mode,
            "end": observed_end,
        },
        "params": {
            "roi_mode": mode,
            "projection": projection,
            "width_px": float(width_px),
            "step_px": float(step_px),
            "interpolation": interpolation,
            "reduce": reduce,
            "image_stage": "loaded",
            "channel": int(movie.meta.channel),
            "roi_selection": roi_selection,
            "execution": execution_receipt(
                {
                    "roi_mode": mode,
                    "projection": projection,
                    "width_px": float(width_px),
                    "step_px": float(step_px),
                    "interpolation": interpolation,
                    "reduce": reduce,
                    "channel": int(movie.meta.channel),
                    "roi_selection": roi_selection,
                }
            ),
        },
        "projection": _projection_payload(
            projection_image,
            method=projection,
            image_stage="loaded",
            invert=invert,
        ),
        "rois": rois,
        "measurements": [],
        "summary": _summary(rois, [], calib=movie.calib),
        "qc": _qc(
            calib=movie.calib,
            rois=rois,
            marker_mode=marker_mode,
            refused_track_ids=refused if mode == "track" else (),
            planes_merged=_planes_merged(movie),
        ),
    }
    if auto_measure_streaks:
        doc["auto_measurements"] = auto_measure(
            doc, track_points=points, crossing_rule=leave_out_crossing
        )
        if body is False:
            body = _kl.cell_body(
                movie.frames[frames], movie.calib.pixel_size_um, result_path
            )
        doc["auto_measurements"]["lines"] = _kl.placements(
            rois,
            method=line_method,
            shape=movie.shape_yx,
            px_um=(
                movie.calib.pixel_size_um
                if _axis_known(movie.calib, "spatial") else None
            ),
            body=body,
            tracks=_kl.track_table(points) if points is not None else None,
        )
        doc["auto_measurements"]["cell_body"] = body
        if track_choice is not None and rois:
            picked = rois[0].get("source_track_id")
            doc["auto_measurements"]["track_choice"] = {
                "track_id": picked,
                "rule": track_choice["rule"],
                "alternatives": [
                    {k: row[k] for k in ("track_id", "length_um", "duration_s", "n_points", "straightness")}
                    for row in track_choice["ranked"]
                    if row["track_id"] != picked
                ][:3],
            }
    doc["kymograph_id"] = document_identity(doc)
    return validate_document(doc)


def _decode_sampling(roi: Mapping[str, Any]) -> np.ndarray:
    sampling = roi["sampling"]
    try:
        data = base64.b64decode(sampling["data_base64"], validate=True)
    except Exception as exc:
        raise ValueError(
            f"ROI {roi.get('id')!r} has invalid sampling data_base64"
        ) from exc
    byte_count = _safe_int(
        sampling.get("byte_count"), "sampling.byte_count", minimum=0
    )
    if len(data) != byte_count:
        raise ValueError("sampling.byte_count does not match decoded data")
    if _digest(data) != sampling.get("intensity_sha256"):
        raise ValueError("sampling.intensity_sha256 does not match decoded data")
    shape = sampling.get("shape")
    if not isinstance(shape, list) or len(shape) != 2:
        raise ValueError("sampling.shape must be [rows, columns]")
    rows = _safe_int(shape[0], "sampling.shape rows", minimum=1)
    cols = _safe_int(shape[1], "sampling.shape columns", minimum=2)
    if byte_count != rows * cols * 4:
        raise ValueError("sampling.byte_count does not match float32 shape")
    image = np.frombuffer(data, dtype="<f4").reshape(rows, cols)
    if not np.isfinite(image).all():
        raise ValueError("sampling intensity contains NaN or infinity")
    return image


def _validate_projection(projection: Mapping[str, Any]) -> None:
    from PIL import Image

    required = {
        "method",
        "image_stage",
        "width_px",
        "height_px",
        "encoding",
        "data_url",
        "sha256",
        "contrast",
    }
    if not isinstance(projection, Mapping) or set(projection) != required:
        raise ValueError(
            "projection fields must be " + ", ".join(sorted(required))
        )
    if projection.get("encoding") != "png":
        raise ValueError("projection.encoding must be 'png'")
    data_url = projection.get("data_url")
    prefix = "data:image/png;base64,"
    if not isinstance(data_url, str) or not data_url.startswith(prefix):
        raise ValueError("projection.data_url must be a PNG data URL")
    try:
        png = base64.b64decode(data_url[len(prefix) :], validate=True)
    except Exception as exc:
        raise ValueError("projection.data_url has invalid base64") from exc
    if _digest(png) != projection.get("sha256"):
        raise ValueError("projection.sha256 does not match PNG bytes")
    try:
        with Image.open(io.BytesIO(png)) as image:
            width, height = image.size
            image.verify()
    except Exception as exc:
        raise ValueError("projection.data_url is not a valid PNG") from exc
    if width != _safe_int(
        projection.get("width_px"), "projection.width_px", minimum=1
    ) or height != _safe_int(
        projection.get("height_px"), "projection.height_px", minimum=1
    ):
        raise ValueError("projection PNG dimensions do not match the record")
    contrast = projection.get("contrast")
    if not isinstance(contrast, Mapping) or set(contrast) != {
        "lo",
        "hi",
        "invert",
    }:
        raise ValueError("projection.contrast must be an object")
    lo = _finite_float(contrast.get("lo"), "projection.contrast.lo")
    hi = _finite_float(contrast.get("hi"), "projection.contrast.hi")
    if hi <= lo:
        raise ValueError("projection contrast hi must be greater than lo")
    if not isinstance(contrast.get("invert"), bool):
        raise ValueError("projection.contrast.invert must be boolean")


def _validate_inset_movie(
    roi: Mapping[str, Any], source: Mapping[str, Any], remaining_bytes: int
) -> int:
    inset = roi["inset_movie"]
    if not isinstance(inset, dict) or set(inset) != {
        "bounds_yx", "width_px", "height_px", "row_stride", "data_base64", "sha256"
    }:
        raise ValueError("inset_movie fields are invalid")
    bounds = inset["bounds_yx"]
    if not isinstance(bounds, list) or len(bounds) != 4:
        raise ValueError("inset_movie.bounds_yx needs four pixel edges")
    top, left, bottom, right = (
        _safe_int(value, "inset_movie.bounds_yx", minimum=0) for value in bounds
    )
    if not (
        top < bottom <= source["height_px"]
        and left < right <= source["width_px"]
        and all(top <= y + 0.5 < bottom and left <= x + 0.5 < right for y, x in roi["vertices_yx"])
    ):
        raise ValueError("inset_movie.bounds_yx must contain the line inside the source image")
    height, width = _inset_dimensions(bottom - top, right - left)
    if (
        _safe_int(inset["height_px"], "inset_movie.height_px", minimum=1) != height
        or _safe_int(inset["width_px"], "inset_movie.width_px", minimum=1) != width
    ):
        raise ValueError("inset_movie dimensions disagree with its crop")
    last = int(roi["sampling"]["shape"][0]) - 1
    stride = _safe_int(inset["row_stride"], "inset_movie.row_stride", minimum=1)
    if stride > max(1, last):
        raise ValueError("inset_movie.row_stride exceeds the sampled rows")
    count = ((last + stride - 1) // stride + 1) * height * width
    if count > remaining_bytes:
        raise ValueError("inset_movie exceeds the record's decoded byte limit")
    encoded = inset["data_base64"]
    if not isinstance(encoded, str) or len(encoded) != 4 * ((count + 2) // 3):
        raise ValueError("inset_movie.data_base64 length disagrees with its dimensions and stride")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError("inset_movie.data_base64 is invalid") from exc
    if len(data) != count or base64.b64encode(data).decode("ascii") != encoded:
        raise ValueError("inset_movie.data_base64 is not the expected canonical base64")
    if _digest(data) != inset["sha256"]:
        raise ValueError("inset_movie.sha256 does not match the decoded frames")
    return count


def _validate_roi(roi: Mapping[str, Any]) -> None:
    required = (
        "id",
        "label",
        "source",
        "review_status",
        "source_track_id",
        "vertices_yx",
        "coords_yx",
        "width_px",
        "step_px",
        "length_px",
        "growth_direction",
        "direction_source",
        "sampling",
        "axes",
    )
    missing = [key for key in required if key not in roi]
    if missing or set(roi) - {"mark_name", "inset_movie"} != set(required):
        raise ValueError(
            "ROI fields must be " + ", ".join(sorted(required))
        )
    if not isinstance(roi["label"], str) or not roi["label"]:
        raise ValueError("ROI label must be a non-empty string")
    if roi["source"] not in {"manual", "track_axis", "auto_ridge"}:
        raise ValueError("ROI source is invalid")
    if "mark_name" in roi:
        _check_mark_name(roi["mark_name"])
        if roi["source"] != "manual":
            raise ValueError("ROI mark_name requires a manual line")
    if roi["review_status"] not in KYMOGRAPH_REVIEW_STATUSES:
        raise ValueError("ROI review_status is invalid")
    if roi["growth_direction"] not in KYMOGRAPH_DIRECTIONS:
        raise ValueError("ROI growth_direction is invalid")
    if roi["direction_source"] not in KYMOGRAPH_DIRECTION_SOURCES:
        raise ValueError("ROI direction_source is invalid")
    if (roi["growth_direction"] == "unknown") != (
        roi["direction_source"] == "unknown"
    ):
        raise ValueError(
            "ROI growth_direction and direction_source must both be unknown "
            "or both be established"
        )
    if (
        roi["direction_source"] == "track_motion"
        and roi["source"] != "track_axis"
    ):
        raise ValueError(
            "ROI direction_source 'track_motion' requires a track-axis ROI"
        )
    for coordinate_field, minimum in (
        ("vertices_yx", 2),
        ("coords_yx", 2),
    ):
        raw_coordinates = roi[coordinate_field]
        if (
            not isinstance(raw_coordinates, list)
            or len(raw_coordinates) < minimum
        ):
            raise ValueError(
                f"ROI {coordinate_field} must contain finite (y, x) pairs"
            )
        for index, pair in enumerate(raw_coordinates):
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(
                    f"ROI {coordinate_field}[{index}] must be a (y, x) pair"
                )
            _finite_float(
                pair[0], f"ROI {coordinate_field}[{index}][0]"
            )
            _finite_float(
                pair[1], f"ROI {coordinate_field}[{index}][1]"
            )
    vertices = np.asarray(roi["vertices_yx"], dtype=float)
    coords = np.asarray(roi["coords_yx"], dtype=float)
    if (
        vertices.ndim != 2
        or vertices.shape[1:] != (2,)
        or len(vertices) < 2
        or not np.isfinite(vertices).all()
    ):
        raise ValueError("ROI vertices_yx must be finite (y, x) pairs")
    image = _decode_sampling(roi)
    if coords.shape != (image.shape[1], 2) or not np.isfinite(coords).all():
        raise ValueError("ROI coords_yx must map every distance column")
    width = _finite_float(roi["width_px"], "ROI width_px")
    step = _finite_float(roi["step_px"], "ROI step_px")
    if width <= 0 or step <= 0:
        raise ValueError("ROI width_px and step_px must be positive")
    expected_length = (image.shape[1] - 1) * step
    if not math.isclose(
        _finite_float(roi["length_px"], "ROI length_px"),
        expected_length,
        rel_tol=1e-12,
        abs_tol=1e-12,
    ):
        raise ValueError("ROI length_px does not match shape and step_px")
    sampling = roi["sampling"]
    sampling_fields = {
        "frame_indices",
        "interpolation",
        "reduce",
        "shape",
        "dtype",
        "byte_count",
        "intensity_sha256",
        "data_base64",
        "display",
    }
    if not isinstance(sampling, Mapping) or set(sampling) != sampling_fields:
        raise ValueError(
            "sampling fields must be " + ", ".join(sorted(sampling_fields))
        )
    if sampling.get("dtype") != "float32-le":
        raise ValueError("sampling.dtype must be 'float32-le'")
    if sampling.get("interpolation") not in KYMOGRAPH_INTERPOLATIONS:
        raise ValueError("sampling.interpolation is invalid")
    if sampling.get("reduce") not in KYMOGRAPH_REDUCERS:
        raise ValueError("sampling.reduce is invalid")
    frame_indices = sampling.get("frame_indices")
    if not isinstance(frame_indices, list) or len(frame_indices) != image.shape[0]:
        raise ValueError("sampling.frame_indices must map every image row")
    frames = [
        _safe_int(value, "sampling frame index", minimum=0)
        for value in frame_indices
    ]
    if len(frames) > 1 and any(b <= a for a, b in zip(frames, frames[1:])):
        raise ValueError("sampling.frame_indices must be strictly increasing")
    display = sampling.get("display")
    if not isinstance(display, Mapping) or set(display) != {
        "lo",
        "hi",
        "invert",
    }:
        raise ValueError("sampling.display must be an object")
    lo = _finite_float(display.get("lo"), "sampling.display.lo")
    hi = _finite_float(display.get("hi"), "sampling.display.hi")
    if hi <= lo or not isinstance(display.get("invert"), bool):
        raise ValueError("sampling.display must have lo < hi and boolean invert")
    axes = roi["axes"]
    if not isinstance(axes, Mapping) or set(axes) != {"distance", "time"}:
        raise ValueError("ROI axes must be an object")
    expected_units = {"distance": {"µm", "px"}, "time": {"s", "frame"}}
    for name, units in expected_units.items():
        axis = axes.get(name)
        if (
            not isinstance(axis, Mapping)
            or set(axis) != {"unit", "physical", "values"}
            or axis.get("unit") not in units
        ):
            raise ValueError(f"ROI axes.{name} is invalid")
        if not isinstance(axis.get("physical"), bool):
            raise ValueError(f"ROI axes.{name}.physical must be boolean")
        values = axis.get("values")
        expected_count = image.shape[1] if name == "distance" else image.shape[0]
        if not isinstance(values, list) or len(values) != expected_count:
            raise ValueError(f"ROI axes.{name}.values has the wrong length")
        for value in values:
            _finite_float(value, f"ROI axes.{name} value")


def validate_document(document: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and return a detached strict-JSON kymograph document."""
    if not isinstance(document, Mapping):
        raise ValueError("kymograph document must be an object")
    doc = _strict_json_clone(document, "kymograph document")
    required = (
        "schema",
        "mtrack_version",
        "generated_at",
        "kymograph_id",
        "source",
        "observation",
        "params",
        "projection",
        "rois",
        "measurements",
        "summary",
        "qc",
    )
    if set(doc) - {"auto_measurements"} != set(required):
        raise ValueError(
            "kymograph document fields must be "
            + ", ".join(sorted(required))
            + " (plus optional auto_measurements)"
        )
    if doc["schema"] != SCHEMA_KYMOGRAPH:
        from .io import describe_schema_value

        raise ValueError(
            f"unsupported kymograph schema {describe_schema_value(doc['schema'])}; expected "
            f"{SCHEMA_KYMOGRAPH!r}"
        )
    if (
        not isinstance(doc["mtrack_version"], str)
        or not doc["mtrack_version"]
        or len(doc["mtrack_version"]) > 64
    ):
        raise ValueError("mtrack_version must be a non-empty string")
    _iso_timestamp(doc["generated_at"], "generated_at")
    if not isinstance(doc["source"], dict):
        raise ValueError("source must be an object")
    source = doc["source"]
    source_fields = {
        "filename",
        "path",
        "sha256",
        "n_frames",
        "source_n_frames",
        "source_frame_indices",
        "height_px",
        "width_px",
        "dtype",
        "channel",
        "z_reduction",
        "axes_override",
        "raw_axes",
        "effective_axes",
        "axis_interpretation_source",
        "pixel_size_um",
        "frame_interval_s",
        "calibration_source",
        "pixel_size_calibration_source",
        "frame_interval_calibration_source",
    }
    if set(source) - {"volume_scan_s", "series", "pixel_resample"} != source_fields:
        raise ValueError(
            "source fields must be " + ", ".join(sorted(source_fields))
        )
    if "volume_scan_s" in source:
        scan = source["volume_scan_s"]
        if (
            isinstance(scan, bool)
            or not isinstance(scan, (int, float))
            or not math.isfinite(float(scan))
            or float(scan) < 0
        ):
            raise ValueError(
                "source.volume_scan_s must be a nonnegative finite number"
            )
    if "series" in source:
        chosen = source["series"]
        if (
            not isinstance(chosen, dict)
            or set(chosen) != {"index", "name", "count"}
            or isinstance(chosen["index"], bool)
            or not isinstance(chosen["index"], int)
            or isinstance(chosen["count"], bool)
            or not isinstance(chosen["count"], int)
            or not 0 <= chosen["index"] < chosen["count"]
            or not (chosen["name"] is None or isinstance(chosen["name"], str))
        ):
            raise ValueError(
                "source.series must be {index, name, count} with 0 <= index < count"
            )
    for key in ("filename", "path"):
        if source[key] is not None and not isinstance(source[key], str):
            raise ValueError(f"source.{key} must be a string or null")
    if source.get("sha256") is not None:
        _prefixed_digest(source["sha256"])
    for key in ("n_frames", "source_n_frames", "height_px", "width_px"):
        _safe_int(source.get(key), f"source.{key}", minimum=1)
    if "pixel_resample" in source:
        _validate_pixel_resample(source)
    source_frame_indices = source.get("source_frame_indices")
    if (
        not isinstance(source_frame_indices, list)
        or len(source_frame_indices) != int(source["n_frames"])
    ):
        raise ValueError(
            "source.source_frame_indices must map every loaded frame"
        )
    parsed_source_frames = [
        _safe_int(value, "source.source_frame_indices value", minimum=0)
        for value in source_frame_indices
    ]
    if len(parsed_source_frames) > 1 and any(
        right <= left
        for left, right in zip(
            parsed_source_frames, parsed_source_frames[1:]
        )
    ):
        raise ValueError(
            "source.source_frame_indices must be strictly increasing"
        )
    if parsed_source_frames[-1] >= int(source["source_n_frames"]):
        raise ValueError(
            "source.source_frame_indices leaves source.source_n_frames"
        )
    if not isinstance(source.get("dtype"), str) or not source["dtype"]:
        raise ValueError("source.dtype must be a non-empty string")
    source_channel = _safe_int(
        source.get("channel"), "source.channel", minimum=0
    )
    source_z = _normalise_z_provenance(
        source.get("z_reduction"), "source.z_reduction"
    )
    if source_z != source.get("z_reduction"):
        raise ValueError("source.z_reduction must use its canonical value")
    source_axes = _normalise_axes_provenance(
        source.get("axes_override"), "source.axes_override"
    )
    if source_axes != source.get("axes_override"):
        raise ValueError("source.axes_override must use uppercase axis letters")
    if source_axes is not None:
        if source_channel != 0 and "C" not in source_axes:
            raise ValueError(
                "source.channel must be 0 when source.axes_override has no C axis"
            )
        if source_z not in (None, "max") and "Z" not in source_axes:
            raise ValueError(
                "source.z_reduction must be null or max when "
                "source.axes_override has no Z axis"
            )
    raw_axes = _normalise_axes_provenance(
        source.get("raw_axes"), "source.raw_axes"
    )
    if raw_axes != source.get("raw_axes"):
        raise ValueError("source.raw_axes must use uppercase axis letters")
    effective_axes = _normalise_axes_provenance(
        source.get("effective_axes"), "source.effective_axes"
    )
    if effective_axes != source.get("effective_axes"):
        raise ValueError("source.effective_axes must use uppercase axis letters")
    axis_source = source.get("axis_interpretation_source")
    if axis_source not in {None, "metadata", "user", "inferred"}:
        raise ValueError(
            "source.axis_interpretation_source must be metadata, user, "
            "inferred, or null"
        )
    if axis_source is not None and effective_axes is None:
        raise ValueError(
            "source.axis_interpretation_source requires source.effective_axes"
        )
    if source_axes is not None:
        if effective_axes is not None and effective_axes != source_axes:
            raise ValueError(
                "source.effective_axes must equal source.axes_override when "
                "an override was used"
            )
        if axis_source not in (None, "user"):
            raise ValueError(
                "source.axis_interpretation_source must be user when an axes "
                "override was used"
            )
    aggregate_source = source.get("calibration_source")
    pixel_source = source.get("pixel_size_calibration_source")
    time_source = source.get("frame_interval_calibration_source")
    allowed_calibration_sources = {"metadata", "user", "assumed"}
    if (
        aggregate_source not in allowed_calibration_sources
        or pixel_source not in allowed_calibration_sources
        or time_source not in allowed_calibration_sources
    ):
        raise ValueError("source calibration provenance is invalid")
    expected_aggregate = (
        "assumed"
        if "assumed" in {pixel_source, time_source}
        else (
            "user"
            if "user" in {pixel_source, time_source}
            else "metadata"
        )
    )
    if aggregate_source != expected_aggregate:
        raise ValueError(
            "source.calibration_source disagrees with per-axis provenance"
        )
    for value_key, provenance, label in (
        ("pixel_size_um", pixel_source, "pixel size"),
        ("frame_interval_s", time_source, "frame interval"),
    ):
        value = source.get(value_key)
        if provenance == "assumed":
            if value is not None:
                raise ValueError(
                    f"source {label} must be null when its provenance is assumed"
                )
        elif value is None or _finite_float(
            value, f"source.{value_key}"
        ) <= 0:
            raise ValueError(f"source {label} must be a positive measured value")
    observation = doc["observation"]
    if not isinstance(observation, dict) or set(observation) != {
        "marker_mode",
        "end",
    }:
        raise ValueError("observation must contain exactly marker_mode and end")
    if observation["marker_mode"] not in KYMOGRAPH_MARKER_MODES:
        raise ValueError("observation.marker_mode is invalid")
    if observation["end"] not in _OBSERVED_ENDS:
        raise ValueError("observation.end is invalid")
    params = doc["params"]
    required_params = {
        "roi_mode",
        "projection",
        "width_px",
        "step_px",
        "interpolation",
        "reduce",
        "image_stage",
        "channel",
        "roi_selection",
    }
    if not isinstance(params, dict) or set(params) not in {
        frozenset(required_params),
        frozenset({*required_params, "execution"}),
    }:
        raise ValueError(
            "params must contain exactly the legacy fields plus optional execution: "
            + ", ".join(sorted(required_params))
        )
    if params["roi_mode"] not in {"line", "track", "auto"}:
        raise ValueError("params.roi_mode is invalid")
    if params["image_stage"] != "loaded":
        raise ValueError("params.image_stage must be 'loaded'")
    if _safe_int(params["channel"], "params.channel", minimum=0) != source_channel:
        raise ValueError("params.channel must match source.channel")
    if params["projection"] not in {"max", "mean", "std", "sum"}:
        raise ValueError("params.projection is invalid")
    if params["interpolation"] not in KYMOGRAPH_INTERPOLATIONS:
        raise ValueError("params.interpolation is invalid")
    if params["reduce"] not in KYMOGRAPH_REDUCERS:
        raise ValueError("params.reduce is invalid")
    execution = params.get("execution")
    execution_fields = {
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
    if execution is not None and (
        not isinstance(execution, dict) or set(execution) != execution_fields
    ):
        raise ValueError(
            "params.execution must contain exactly "
            + ", ".join(sorted(execution_fields))
        )
    if execution is not None:
        if execution["semantic_version"] != doc["mtrack_version"]:
            raise ValueError(
                "params.execution.semantic_version must match mtrack_version"
            )
        for key in ("source_tree_sha256", "parameter_profile_sha256"):
            value = execution[key]
            if (
                not isinstance(value, str)
                or len(value) != 64
                or any(char not in "0123456789abcdef" for char in value)
            ):
                raise ValueError(
                    f"params.execution.{key} must be a SHA-256 hex digest"
                )
        revision = execution["source_revision"]
        if revision is not None and (
            not isinstance(revision, str)
            or len(revision) != 40
            or any(char not in "0123456789abcdef" for char in revision)
        ):
            raise ValueError(
                "params.execution.source_revision must be a 40-character Git "
                "hash or null"
            )
        dirty = execution["source_dirty"]
        if dirty is not None and not isinstance(dirty, bool):
            raise ValueError(
                "params.execution.source_dirty must be boolean or null"
            )
        for key in ("python_version", "platform", "implementation"):
            if not isinstance(execution[key], str) or not execution[key]:
                raise ValueError(
                    f"params.execution.{key} must be a non-empty string"
                )
        dependencies = execution["dependencies"]
        if not isinstance(dependencies, dict) or not dependencies:
            raise ValueError(
                "params.execution.dependencies must be a non-empty object"
            )
        for key, value in dependencies.items():
            if not isinstance(key, str) or not key:
                raise ValueError(
                    "params.execution dependency names must be non-empty strings"
                )
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(
                    "params.execution dependency versions must be strings or null"
                )
    for key in ("width_px", "step_px"):
        if _finite_float(params[key], f"params.{key}") <= 0:
            raise ValueError(f"params.{key} must be positive")
    selection = params["roi_selection"]
    if not isinstance(selection, dict) or selection.get("mode") != params["roi_mode"]:
        raise ValueError("params.roi_selection mode must match params.roi_mode")
    mode = params["roi_mode"]
    if mode == "line":
        if selection != {"mode": "line"}:
            raise ValueError("line roi_selection must contain only mode='line'")
    elif mode == "track":
        track_keys = {
            "mode",
            "source_result_id",
            "source_result_path",
            "track_ids",
            "geometry",
            "coordinate_fields",
            "include_gap_points",
            "extend_px",
            "extend_fraction",
            "sample_all_frames",
        }
        if set(selection) != track_keys:
            raise ValueError("track roi_selection fields are invalid")
        _prefixed_digest(selection["source_result_id"])
        if selection["source_result_path"] is not None and not isinstance(
            selection["source_result_path"], str
        ):
            raise ValueError("track source_result_path must be a string or null")
        track_ids = selection["track_ids"]
        if (
            not isinstance(track_ids, list)
            or not 1 <= len(track_ids) <= MAX_ROIS
        ):
            raise ValueError("track roi_selection needs 1 to 8 track_ids")
        parsed_track_ids = [
            _safe_int(value, "track roi_selection id", minimum=0)
            for value in track_ids
        ]
        if len(set(parsed_track_ids)) != len(parsed_track_ids):
            raise ValueError("track roi_selection IDs must be unique")
        if selection["geometry"] not in {
            "principal_axis",
            "smoothed_track_path",
            "track_shape",
        }:
            raise ValueError("track roi_selection geometry is invalid")
        if selection["coordinate_fields"] != ["y_px", "x_px"]:
            raise ValueError("track coordinate_fields must be y_px,x_px")
        if not isinstance(selection["include_gap_points"], bool):
            raise ValueError("track include_gap_points must be boolean")
        if not isinstance(selection["sample_all_frames"], bool):
            raise ValueError("track sample_all_frames must be boolean")
        if selection["extend_px"] is not None and _finite_float(
            selection["extend_px"], "track extend_px"
        ) < 0:
            raise ValueError("track extend_px cannot be negative")
        if _finite_float(
            selection["extend_fraction"], "track extend_fraction"
        ) < 0:
            raise ValueError("track extend_fraction cannot be negative")
    else:
        auto_keys = {
            "mode",
            "n_lines_requested",
            "extend_px",
            "straight",
            "min_separation_px",
            "ridge",
        }
        if set(selection) != auto_keys:
            raise ValueError("auto roi_selection fields are invalid")
        requested = _safe_int(
            selection["n_lines_requested"],
            "auto n_lines_requested",
            minimum=1,
        )
        if requested > MAX_ROIS:
            raise ValueError("auto n_lines_requested cannot exceed 8")
        if _finite_float(selection["extend_px"], "auto extend_px") < 0:
            raise ValueError("auto extend_px cannot be negative")
        if not isinstance(selection["straight"], bool):
            raise ValueError("auto straight must be boolean")
        if _finite_float(
            selection["min_separation_px"], "auto min_separation_px"
        ) < 0:
            raise ValueError("auto min_separation_px cannot be negative")
        ridge = selection["ridge"]
        ridge_keys = {
            "method",
            "sigmas_px",
            "black_ridges",
            "threshold_value",
            "threshold_spec",
            "noise_floor_sd",
            "min_length_px",
            "min_size_px",
            "simplify_eps_px",
        }
        if not isinstance(ridge, dict) or set(ridge) != ridge_keys:
            raise ValueError("auto ridge provenance fields are invalid")
        if ridge["method"] not in {"sato", "frangi", "meijering"}:
            raise ValueError("auto ridge method is invalid")
        if ridge["black_ridges"] is not False:
            raise ValueError("auto ridge black_ridges must be false")
        if not isinstance(ridge["sigmas_px"], list) or not ridge["sigmas_px"]:
            raise ValueError("auto ridge sigmas_px must be a non-empty list")
        for sigma in ridge["sigmas_px"]:
            if _finite_float(sigma, "auto ridge sigma") <= 0:
                raise ValueError("auto ridge sigmas must be positive")
        _finite_float(ridge["threshold_value"], "auto threshold_value")
        threshold_spec = ridge["threshold_spec"]
        if threshold_spec is not None and not isinstance(
            threshold_spec, str
        ):
            _finite_float(threshold_spec, "auto threshold_spec")
        for key in ("noise_floor_sd", "min_length_px", "simplify_eps_px"):
            if _finite_float(ridge[key], f"auto ridge {key}") < 0:
                raise ValueError(f"auto ridge {key} cannot be negative")
        _safe_int(ridge["min_size_px"], "auto ridge min_size_px", minimum=1)
    _validate_projection(doc["projection"])
    projection_doc = doc["projection"]
    if (
        projection_doc["method"] != params["projection"]
        or projection_doc["image_stage"] != "loaded"
        or int(projection_doc["width_px"]) != int(source["width_px"])
        or int(projection_doc["height_px"]) != int(source["height_px"])
    ):
        raise ValueError("projection provenance or dimensions disagree with source")
    if (
        not isinstance(doc["rois"], list)
        or not 1 <= len(doc["rois"]) <= MAX_ROIS
    ):
        raise ValueError(f"rois must be a list with 1 to {MAX_ROIS} entries")
    seen: set[int] = set()
    total_cells = 0
    remaining_inset_bytes = MAX_INSET_MOVIE_BYTES
    for roi in doc["rois"]:
        if not isinstance(roi, dict):
            raise ValueError("each ROI must be an object")
        _validate_roi(roi)
        if "inset_movie" in roi:
            remaining_inset_bytes -= _validate_inset_movie(roi, source, remaining_inset_bytes)
        height = int(source["height_px"])
        width = int(source["width_px"])
        for coordinate_field in ("vertices_yx", "coords_yx"):
            coordinates = np.asarray(roi[coordinate_field], dtype=float)
            if (
                np.any(coordinates[:, 0] < 0)
                or np.any(coordinates[:, 0] > height - 1)
                or np.any(coordinates[:, 1] < 0)
                or np.any(coordinates[:, 1] > width - 1)
            ):
                raise ValueError(
                    f"ROI {roi.get('id')!r} {coordinate_field} leaves source bounds"
                )
        roi_id = _safe_int(roi["id"], "ROI id", minimum=0)
        if roi_id in seen:
            raise ValueError("ROI ids must be unique nonnegative integers")
        seen.add(roi_id)
        if not math.isclose(
            float(roi["width_px"]),
            float(params["width_px"]),
            rel_tol=0.0,
            abs_tol=1e-12,
        ) or not math.isclose(
            float(roi["step_px"]),
            float(params["step_px"]),
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            raise ValueError("ROI sampling geometry disagrees with params")
        if (
            roi["sampling"]["interpolation"] != params["interpolation"]
            or roi["sampling"]["reduce"] != params["reduce"]
        ):
            raise ValueError("ROI sampling method disagrees with params")
        expected_source = {
            "line": "manual",
            "track": "track_axis",
            "auto": "auto_ridge",
        }[mode]
        if roi["source"] != expected_source:
            raise ValueError(f"{mode} mode ROI source must be {expected_source!r}")
        if mode == "track":
            source_track_id = _safe_int(
                roi["source_track_id"], "ROI source_track_id", minimum=0
            )
            if source_track_id not in parsed_track_ids:
                raise ValueError(
                    "track ROI source_track_id is absent from roi_selection"
                )
        elif roi["source_track_id"] is not None:
            raise ValueError(
                f"{mode} mode ROI source_track_id must be null"
            )
        sampling_frames = roi["sampling"]["frame_indices"]
        if any(frame >= int(source["n_frames"]) for frame in sampling_frames):
            raise ValueError("ROI sampling frame leaves source frame range")
        if mode == "track" and selection["sample_all_frames"] != (
            sampling_frames == list(range(int(source["n_frames"])))
        ):
            raise ValueError(
                "track sample_all_frames disagrees with sampling.frame_indices"
            )
        spatial_physical = pixel_source != "assumed"
        temporal_physical = time_source != "assumed"
        distance_axis = roi["axes"]["distance"]
        time_axis = roi["axes"]["time"]
        if distance_axis["physical"] != spatial_physical or distance_axis[
            "unit"
        ] != ("µm" if spatial_physical else "px"):
            raise ValueError("ROI distance axis disagrees with calibration")
        if time_axis["physical"] != temporal_physical or time_axis["unit"] != (
            "s" if temporal_physical else "frame"
        ):
            raise ValueError("ROI time axis disagrees with calibration")
        expected_distance = np.arange(
            int(roi["sampling"]["shape"][1]), dtype=float
        ) * float(roi["step_px"])
        if spatial_physical:
            expected_distance *= float(source["pixel_size_um"])
        expected_time = np.asarray(sampling_frames, dtype=float)
        if temporal_physical:
            expected_time *= float(source["frame_interval_s"])
        if not np.allclose(
            np.asarray(distance_axis["values"], dtype=float),
            expected_distance,
            rtol=0.0,
            atol=1e-9,
        ) or not np.allclose(
            np.asarray(time_axis["values"], dtype=float),
            expected_time,
            rtol=0.0,
            atol=1e-9,
        ):
            raise ValueError("ROI display axes disagree with sampling/calibration")
        rows, cols = roi["sampling"]["shape"]
        roi_cells = int(rows) * int(cols)
        if roi_cells > MAX_FLOAT_CELLS_PER_ROI:
            raise ValueError(
                f"ROI {roi_id} exceeds {MAX_FLOAT_CELLS_PER_ROI:,} float cells"
            )
        total_cells += roi_cells
    if total_cells > MAX_FLOAT_CELLS:
        raise ValueError(
            f"kymograph record exceeds {MAX_FLOAT_CELLS:,} float cells"
        )
    if mode == "track":
        written_track_ids = sorted(
            int(roi["source_track_id"]) for roi in doc["rois"]
        )
        # A track-shape selection may refuse a track whose points follow no
        # one path: it stays requested, gets no ROI and gets a qc flag.
        refusable = selection["geometry"] == "track_shape"
        if written_track_ids != sorted(parsed_track_ids) and not (
            refusable
            and written_track_ids
            and set(written_track_ids) < set(parsed_track_ids)
        ):
            raise ValueError(
                "track ROI source_track_id values must exactly match "
                "roi_selection.track_ids"
            )
    if not isinstance(doc["measurements"], list):
        raise ValueError("measurements must be a list")
    measurement_ids: set[str] = set()
    for measurement in doc["measurements"]:
        if not isinstance(measurement, dict):
            raise ValueError("each measurement must be an object")
        expected = _measurement_from_endpoints(doc, measurement)
        if _strict_json_clone(measurement) != expected:
            raise ValueError(
                f"measurement {measurement.get('id')!r} arithmetic is stale or invalid"
            )
        if measurement["id"] in measurement_ids:
            raise ValueError("measurement ids must be unique")
        measurement_ids.add(measurement["id"])
    summary = doc["summary"]
    expected_summary = {
        "status": "measured" if doc["measurements"] else "image_only",
        "n_rois": len(doc["rois"]),
        "n_measurements": len(doc["measurements"]),
    }
    if summary != expected_summary:
        raise ValueError("summary disagrees with ROIs or measurements")
    qc = doc["qc"]
    if not isinstance(qc, dict) or set(qc) != {
        "physical_rate_calibrated",
        "review_complete",
        "flags",
    }:
        raise ValueError(
            "qc must contain physical_rate_calibrated, review_complete, and flags"
        )
    if not isinstance(qc["physical_rate_calibrated"], bool):
        raise ValueError("qc physical_rate_calibrated must be boolean")
    expected_review_complete = not any(
        roi["review_status"] == "proposed" for roi in doc["rois"]
    )
    if (
        not isinstance(qc["review_complete"], bool)
        or qc["review_complete"] != expected_review_complete
    ):
        raise ValueError(
            "qc review_complete must report whether all ROI proposals are resolved"
        )
    if not isinstance(qc["flags"], list):
        raise ValueError("qc.flags must be a list")
    for flag in qc["flags"]:
        if (
            not isinstance(flag, dict)
            or set(flag) != {"level", "code", "message"}
            or flag["level"] not in {"info", "warn", "error"}
            or not isinstance(flag["code"], str)
            or not isinstance(flag["message"], str)
        ):
            raise ValueError("each qc flag must have level, code, and message")
    expected_qc = _qc(
        calib=Calibration(
            pixel_size_um=source.get("pixel_size_um") or 0.1,
            frame_interval_s=source.get("frame_interval_s") or 1.0,
            source=aggregate_source,
            pixel_size_source=pixel_source,
            frame_interval_source=time_source,
        ),
        rois=doc["rois"],
        marker_mode=observation["marker_mode"],
        refused_track_ids=_refused_track_ids(doc),
        planes_merged=_has_flag(doc, "planes_merged"),
    )
    for flag, expected in zip(qc["flags"], expected_qc["flags"]):
        if expected["code"] == "no_calibration" and flag["message"] == (
            expected["message"].replace(" are not given.", " are null.")
        ):
            flag["message"] = expected["message"]
    if qc != expected_qc:
        raise ValueError(
            "qc must exactly match the flags derived from time sampling, "
            "calibration, ROI review state, growth direction, and marker mode"
        )
    if "auto_measurements" in doc:
        _validate_auto_measurements(doc)
    declared = doc["kymograph_id"]
    if not isinstance(declared, str) or declared != document_identity(doc):
        raise ValueError(
            "kymograph_id does not match the document's scientific content"
        )
    return doc


def read_document(
    source: Mapping[str, Any] | str | os.PathLike[str],
) -> dict[str, Any]:
    """Read and validate an ``mtrack.kymograph.v1`` JSON file or mapping."""
    if isinstance(source, Mapping):
        return validate_document(source)

    from .io import _load_json_file

    document = _load_json_file(source, label="kymograph")
    return validate_document(document)


def _write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    overwrite: bool,
) -> Path:
    destination = Path(path).expanduser()
    if destination.exists() and not overwrite:
        raise FileExistsError(
            f"output exists: {destination}. Pass overwrite=True to replace it."
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    from .io import _atomic_write_bytes

    return _atomic_write_bytes(destination, data)


def write_document(
    document: Mapping[str, Any],
    path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
    indent: int = 1,
) -> Path:
    """Validate and atomically write a strict-JSON kymograph record."""
    doc = validate_document(document)
    text = (
        json.dumps(doc, indent=indent, ensure_ascii=False, allow_nan=False)
        + "\n"
    )
    return _write_bytes(path, text.encode("utf-8"), overwrite=overwrite)


HTML_THEMES = ("light", "dark", "auto")


def write_html(
    document: Mapping[str, Any],
    path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
    theme: str = "light",
) -> Path:
    """Write a self-contained HTML artifact that makes no network requests.

    ``theme`` sets the page's starting theme: ``"light"`` (the default),
    ``"dark"``, or ``"auto"``, which follows the reader's operating-system
    setting. The page also has its own toggle. The theme changes presentation
    only; the embedded record is identical for every value.
    """
    if theme not in HTML_THEMES:
        raise ValueError(
            f"theme must be one of {', '.join(HTML_THEMES)}; got {theme!r}"
        )
    doc = validate_document(document)
    try:
        from ._kymograph_assets import BUILD_HASH, KYMOGRAPH_CSS, KYMOGRAPH_JS
    except ImportError as exc:
        raise RuntimeError(
            "kymograph viewer assets are missing from this build"
        ) from exc
    payload = json.dumps(
        doc,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    payload = (
        payload.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    css = re.sub(
        r"</style",
        lambda match: "<\\/" + match.group(0)[2:],
        KYMOGRAPH_CSS,
        flags=re.IGNORECASE,
    )
    html = f"""<!doctype html>
<html lang="en" data-theme="{theme}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="mtrack-kymograph-build" content="{BUILD_HASH}">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'none'; frame-src 'none'; font-src 'none'; object-src 'none'; media-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>mtrack kymograph</title>
<style>{css}</style>
</head>
<body>
<main id="mtrack-kymograph-root"></main>
<script id="mtrack-kymograph-document" type="application/json">{payload}</script>
<script>{KYMOGRAPH_JS}</script>
<script>
(function () {{
  "use strict";
  var root = document.getElementById("mtrack-kymograph-root");
  var source = document.getElementById("mtrack-kymograph-document");
  var record = JSON.parse(source.textContent);
  if (!window.MTrackKymograph || typeof window.MTrackKymograph.mount !== "function") {{
    throw new Error("mtrack kymograph viewer did not expose mount()");
  }}
  window.MTrackKymograph.mount(root, record);
}}());
</script>
</body>
</html>
"""
    return _write_bytes(path, html.encode("utf-8"), overwrite=overwrite)


def write_measurements_csv(
    document: Mapping[str, Any],
    path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    """Write Python-authoritative reviewed endpoints and rates as CSV."""
    doc = validate_document(document)

    def spreadsheet_text(value: str) -> str:
        """Keep reviewer text from becoming a spreadsheet formula."""
        return (
            "'" + value
            if value.startswith(("=", "+", "-", "@", "\t", "\r"))
            else value
        )

    source_frame_positions = np.arange(
        int(doc["source"]["n_frames"]), dtype=float
    )
    source_frame_values = np.asarray(
        doc["source"]["source_frame_indices"], dtype=float
    )

    def source_frame(loaded_frame: float) -> float:
        return float(
            np.interp(
                loaded_frame,
                source_frame_positions,
                source_frame_values,
            )
        )

    fields = [
        "kymograph_id",
        "source_sha256",
        "measurement_id",
        "roi_id",
        "classification",
        "classification_note",
        "start_row",
        "start_column",
        "start_frame",
        "start_source_frame",
        "start_distance_px",
        "end_row",
        "end_column",
        "end_frame",
        "end_source_frame",
        "end_distance_px",
        "elapsed_frames",
        "duration_s",
        "distance_px",
        "distance_um",
        "slope_px_per_frame",
        "speed_um_min",
        "rate_value",
        "rate_unit",
        "growth_axis_rate_value",
        "growth_axis_rate_unit",
    ]

    stream = io.StringIO(newline="")
    from .io import csv_calibration_preamble  # noqa: PLC0415

    stream.write(
        csv_calibration_preamble(
            doc["source"].get("pixel_size_um"),
            doc["source"].get("pixel_size_calibration_source"),
            doc["source"].get("frame_interval_s"),
            doc["source"].get("frame_interval_calibration_source"),
        )
    )
    stream.write(_csv_record(fields, dict(zip(fields, fields))))
    for measurement in doc["measurements"]:
        growth_rate = measurement.get("growth_axis_rate")
        row = {
            "kymograph_id": doc["kymograph_id"],
            "source_sha256": doc["source"].get("sha256"),
            "measurement_id": spreadsheet_text(measurement["id"]),
            "roi_id": measurement["roi_id"],
            "classification": measurement["classification"],
            "classification_note": spreadsheet_text(
                measurement["classification_note"]
            ),
            "start_row": measurement["start"]["row"],
            "start_column": measurement["start"]["column"],
            "start_frame": measurement["start"]["frame"],
            "start_source_frame": source_frame(measurement["start"]["frame"]),
            "start_distance_px": measurement["start"]["distance_px"],
            "end_row": measurement["end"]["row"],
            "end_column": measurement["end"]["column"],
            "end_frame": measurement["end"]["frame"],
            "end_source_frame": source_frame(measurement["end"]["frame"]),
            "end_distance_px": measurement["end"]["distance_px"],
            "elapsed_frames": measurement["elapsed_frames"],
            "duration_s": measurement["duration_s"],
            "distance_px": measurement["distance_px"],
            "distance_um": measurement["distance_um"],
            "slope_px_per_frame": measurement["slope_px_per_frame"],
            "speed_um_min": measurement["speed_um_min"],
            "rate_value": measurement["rate"]["value"],
            "rate_unit": measurement["rate"]["unit"],
            "growth_axis_rate_value": (
                growth_rate["value"] if growth_rate is not None else None
            ),
            "growth_axis_rate_unit": (
                growth_rate["unit"] if growth_rate is not None else None
            ),
        }
        stream.write(_csv_record(fields, row))
    return _write_bytes(
        path, stream.getvalue().encode("utf-8"), overwrite=overwrite
    )


# The automatic-segment CSV header. The rate columns carry the record's rate
# unit in their names; connector/src/server.ts repeats these lists to recognise
# an earlier file it may replace (python/tests/test_kymo_auto_export.py).
_AUTO_SEGMENTS_CSV_LEAD = (
    "kymograph_id", "source_sha256", "segment_id", "roi_id", "track_id",
    "seeded", "status", "classification", "passes", "reason",
    "start_row", "start_column", "start_frame", "start_time_s",
    "start_distance_px", "start_distance_um",
    "end_row", "end_column", "end_frame", "end_time_s",
    "end_distance_px", "end_distance_um",
    "elapsed_frames", "distance_px", "slope_px_per_frame", "slope_se_px_per_frame",
)
_AUTO_SEGMENTS_CSV_TAIL = (
    "quality_score", "rows", "displacement_px", "rms_px", "snr", "slope_t",
)
_AUTO_RATE_UNIT_COLUMNS = {
    "µm/min": "um_per_min",
    "µm/frame": "um_per_frame",
    "px/min": "px_per_min",
    "px/frame": "px_per_frame",
}


def _auto_segments_csv_fields(unit: str) -> list[str]:
    """The automatic-segment CSV header for a record whose rates are in ``unit``."""
    name = _AUTO_RATE_UNIT_COLUMNS[unit]
    return [
        *_AUTO_SEGMENTS_CSV_LEAD,
        f"rate_{name}",
        f"rate_se_{name}",
        *_AUTO_SEGMENTS_CSV_TAIL,
    ]


def write_auto_segments_csv(
    document: Mapping[str, Any],
    path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    """Write every automatic streak segment, passing or not, as CSV.

    One row per segment in ``auto_measurements``, with its review status,
    quality cut-off verdict, endpoints, slope and rate. ``seeded`` is true for
    the segment measured inside the corridor around the tracker's path: the one
    numbered ``params["seeded_segment_index"]`` on a track-mode ROI. A record
    without automatic measurements gives the header alone.
    """
    doc = validate_document(document)

    def spreadsheet_text(value: str) -> str:
        """Keep record text from becoming a spreadsheet formula."""
        return (
            "'" + value
            if value.startswith(("=", "+", "-", "@", "\t", "\r"))
            else value
        )

    auto = doc.get("auto_measurements")
    if auto is not None:
        unit = auto["pooled"]["unit"]
        segments = auto["segments"]
        seeded_index = auto["params"].get("seeded_segment_index")
    else:
        unit = _rate_unit_and_factor(doc["source"])[0]
        segments = []
        seeded_index = None
    if isinstance(seeded_index, bool) or not isinstance(seeded_index, int):
        seeded_index = None
    # v4: every piece of the tracked comet is seeded (validated as a list).
    seeded_listed = (
        set(auto["params"]["seeded_segment_ids"])
        if auto is not None and isinstance(auto["params"].get("seeded_segment_ids"), list)
        else None
    )
    fields = _auto_segments_csv_fields(unit)
    rate_field, rate_se_field = fields[len(_AUTO_SEGMENTS_CSV_LEAD):][:2]
    rois = {int(roi["id"]): roi for roi in doc["rois"]}

    stream = io.StringIO(newline="")
    stream.write(_csv_record(fields, dict(zip(fields, fields))))
    for seg in segments:
        roi_id = int(seg["roi_id"])
        track_id = rois[roi_id].get("source_track_id")
        quality = seg["quality"]
        reason = quality["reason"]
        row = {
            "kymograph_id": doc["kymograph_id"],
            "source_sha256": doc["source"].get("sha256"),
            "segment_id": spreadsheet_text(seg["id"]),
            "roi_id": roi_id,
            "track_id": track_id,
            "seeded": (
                seg["id"] in seeded_listed
                if seeded_listed is not None
                else (
                    seeded_index is not None
                    and track_id is not None
                    and seg["id"] == f"auto-{roi_id}-{seeded_index}"
                )
            ),
            "status": seg["status"],
            "classification": seg["classification"],
            "passes": quality["passes"],
            "reason": None if reason is None else spreadsheet_text(reason),
            rate_field: seg["rate"]["value"],
            rate_se_field: seg["rate"]["se"],
            "elapsed_frames": seg["elapsed_frames"],
            "distance_px": seg["distance_px"],
            "slope_px_per_frame": seg["slope_px_per_frame"],
            "slope_se_px_per_frame": seg["slope_se_px_per_frame"],
            "quality_score": quality["score"],
            "rows": quality["rows"],
            "displacement_px": quality["displacement_px"],
            "rms_px": quality["rms_px"],
            "snr": quality["snr"],
            "slope_t": quality["slope_t"],
        }
        for name in ("start", "end"):
            point = seg[name]
            row[f"{name}_row"] = point["row"]
            row[f"{name}_column"] = point["column"]
            row[f"{name}_frame"] = point["frame"]
            row[f"{name}_time_s"] = point["time_s"]
            row[f"{name}_distance_px"] = point["distance_px"]
            row[f"{name}_distance_um"] = point["distance_um"]
        stream.write(_csv_record(fields, row))
    return _write_bytes(
        path, stream.getvalue().encode("utf-8"), overwrite=overwrite
    )


def validate_review(
    review: Mapping[str, Any],
    *,
    source_kymograph_id: Optional[str] = None,
    source_sha256: Any = ...,
    projection_sha256: Optional[str] = None,
    roi_intensity_digests: Optional[Mapping[int, str]] = None,
) -> dict[str, Any]:
    """Validate a viewer-exported ``mtrack.kymograph.review.v1`` document."""
    if not isinstance(review, Mapping):
        raise ValueError("kymograph review must be an object")
    out = _strict_json_clone(review, "kymograph review")
    if out.get("schema") != SCHEMA_KYMOGRAPH_REVIEW:
        raise ValueError(
            f"review schema must be {SCHEMA_KYMOGRAPH_REVIEW!r}"
        )
    required = {
        "schema",
        "generated_at",
        "kymograph_id",
        "source_sha256",
        "projection_sha256",
        "roi_intensity_digests",
        "roi_reviews",
        "measurements",
        "authority",
    }
    if set(out) - {"auto_segment_reviews"} != required:
        raise ValueError(
            "review must contain exactly " + ", ".join(sorted(required))
            + " (plus optional auto_segment_reviews)"
        )
    auto_reviews = out.get("auto_segment_reviews", [])
    if not isinstance(auto_reviews, list):
        raise ValueError("review.auto_segment_reviews must be a list")
    for entry in auto_reviews:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"segment_id", "status"}
            or not isinstance(entry["segment_id"], str)
            or not entry["segment_id"]
            or entry["status"] not in AUTO_SEGMENT_STATUSES
        ):
            raise ValueError(
                "each auto segment review needs segment_id and status "
                "(auto, accepted, or rejected)"
            )
    _iso_timestamp(out["generated_at"], "review.generated_at")
    declared = out.get("kymograph_id")
    _prefixed_digest(declared)
    if source_kymograph_id is not None and declared != source_kymograph_id:
        raise ValueError("review was exported from a different kymograph record")
    declared_source_sha = out.get("source_sha256")
    if declared_source_sha is not None:
        declared_source_sha = _prefixed_digest(declared_source_sha)
    if source_sha256 is not ... and declared_source_sha != source_sha256:
        raise ValueError("review source SHA-256 does not match the record")
    declared_projection_sha = _prefixed_digest(
        out.get("projection_sha256")
    )
    if declared_projection_sha is None:
        raise ValueError("review projection_sha256 must be a SHA-256 digest")
    if (
        projection_sha256 is not None
        and declared_projection_sha != projection_sha256
    ):
        raise ValueError(
            "review projection SHA-256 does not match the record"
        )
    digests = out.get("roi_intensity_digests")
    if not isinstance(digests, list):
        raise ValueError("review.roi_intensity_digests must be a list")
    parsed_digests: dict[int, str] = {}
    for entry in digests:
        if not isinstance(entry, dict) or set(entry) != {
            "roi_id",
            "intensity_sha256",
        }:
            raise ValueError(
                "each review ROI digest needs roi_id and intensity_sha256"
            )
        roi_id = _safe_int(entry["roi_id"], "review digest ROI id", minimum=0)
        if roi_id in parsed_digests:
            raise ValueError("review ROI intensity digests contain duplicates")
        parsed_digests[roi_id] = _prefixed_digest(
            entry["intensity_sha256"]
        ) or ""
    if roi_intensity_digests is not None and parsed_digests != dict(
        roi_intensity_digests
    ):
        raise ValueError("review ROI intensity digests do not match the record")
    if not isinstance(out.get("roi_reviews"), list):
        raise ValueError("review.roi_reviews must be a list")
    if not isinstance(out.get("measurements"), list):
        raise ValueError("review.measurements must be a list")
    review_ids: set[int] = set()
    for entry in out["roi_reviews"]:
        if not isinstance(entry, dict) or set(entry) != {
            "roi_id",
            "review_status",
            "growth_direction",
            "direction_source",
        }:
            raise ValueError(
                "each ROI review must contain roi_id, review_status, "
                "growth_direction, and direction_source"
            )
        roi_id = _safe_int(entry.get("roi_id"), "review ROI id", minimum=0)
        if roi_id in review_ids:
            raise ValueError("review ROI updates contain duplicate ids")
        review_ids.add(roi_id)
        if entry.get("review_status") not in KYMOGRAPH_REVIEW_STATUSES:
            raise ValueError("review ROI review_status is invalid")
        direction = entry.get("growth_direction")
        direction_source = entry.get("direction_source")
        if direction not in KYMOGRAPH_DIRECTIONS:
            raise ValueError("review ROI growth_direction is invalid")
        if direction_source not in KYMOGRAPH_DIRECTION_SOURCES:
            raise ValueError("review ROI direction_source is invalid")
        if (direction == "unknown") != (direction_source == "unknown"):
            raise ValueError(
                "review ROI direction and source must both be unknown or known"
            )
    for measurement in out["measurements"]:
        if not isinstance(measurement, dict):
            raise ValueError("each review measurement must be an object")
        if measurement.get("source") != "reviewer":
            raise ValueError("review measurement source must be 'reviewer'")
        if measurement.get("classification") not in _MEASUREMENT_KINDS:
            raise ValueError("review measurement classification is invalid")
        classification_note = measurement.get("classification_note", "")
        if not isinstance(classification_note, str):
            raise ValueError("review measurement classification_note must be a string")
        if len(classification_note) > 2000:
            raise ValueError(
                "review measurement classification_note cannot exceed 2000 characters"
            )
        if (
            measurement.get("classification") == "pause"
            and not classification_note.strip()
        ):
            raise ValueError(
                "a pause measurement requires a non-empty classification_note "
                "stating the review criterion"
            )
        _safe_int(
            measurement.get("roi_id"),
            "review measurement roi_id",
            minimum=0,
        )
        for endpoint_name in ("start", "end"):
            endpoint = measurement.get(endpoint_name)
            if not isinstance(endpoint, dict):
                raise ValueError(
                    f"review measurement {endpoint_name} must be an object"
                )
            for field in ("row", "column", "frame", "distance_px"):
                if field not in endpoint:
                    raise ValueError(
                        f"review measurement {endpoint_name} needs {field}"
                    )
                _finite_float(
                    endpoint[field],
                    f"review measurement {endpoint_name}.{field}",
                )
    authority = out.get("authority")
    if authority != {"measurements": "python_recomputes_from_endpoints"}:
        raise ValueError(
            "review authority.measurements must be "
            "'python_recomputes_from_endpoints'"
        )
    return out


def read_review(
    source: Mapping[str, Any] | str | os.PathLike[str],
) -> dict[str, Any]:
    if isinstance(source, Mapping):
        return validate_review(source)
    from .io import _load_json_file

    review = _load_json_file(source, label="kymograph review")
    return validate_review(review)


def _roi_by_id(document: Mapping[str, Any], roi_id: int) -> Mapping[str, Any]:
    for roi in document["rois"]:
        if roi.get("id") == roi_id:
            return roi
    raise ValueError(f"measurement references unknown ROI {roi_id!r}")


def _measurement_from_endpoints(
    document: Mapping[str, Any],
    spec: Mapping[str, Any],
) -> dict[str, Any]:
    measurement_id = spec.get("id")
    if not isinstance(measurement_id, str) or not measurement_id:
        raise ValueError("measurement id must be a non-empty string")
    roi_id = _safe_int(spec.get("roi_id"), "measurement roi_id", minimum=0)
    roi = _roi_by_id(document, roi_id)
    classification = spec.get(
        "classification", spec.get("kind", "unclassified")
    )
    classification_note = spec.get("classification_note", "")
    if classification not in _MEASUREMENT_KINDS:
        raise ValueError(
            "measurement classification must be one of "
            f"{list(_MEASUREMENT_KINDS)}"
        )
    if not isinstance(classification_note, str):
        raise ValueError("measurement classification_note must be a string")
    if len(classification_note) > 2000:
        raise ValueError(
            "measurement classification_note cannot exceed 2000 characters"
        )
    if classification == "pause" and not classification_note.strip():
        raise ValueError(
            "a pause measurement requires a non-empty classification_note "
            "stating the review criterion"
        )
    if roi["review_status"] != "accepted":
        raise ValueError(
            f"measurement ROI {roi_id} must be accepted before it is measured"
        )
    if (
        roi["growth_direction"] == "unknown"
        and classification != "unclassified"
    ):
        raise ValueError(
            "a measurement with unknown growth direction must remain unclassified"
        )
    if (
        document["observation"]["marker_mode"] == "comet"
        and classification in {"pause", "shrink"}
    ):
        raise ValueError(
            "Comet fluorescence supports growth or unclassified segments; it "
            "does not show shrinkage or pause."
        )
    if (
        document["observation"]["marker_mode"] == "unknown"
        and classification != "unclassified"
    ):
        raise ValueError(
            "an unknown marker mode can only produce an unclassified measurement"
        )
    start_raw, end_raw = spec.get("start"), spec.get("end")
    if not isinstance(start_raw, Mapping) or not isinstance(end_raw, Mapping):
        raise ValueError("measurement start and end must be endpoint objects")
    rows, columns = [int(value) for value in roi["sampling"]["shape"]]
    frames = np.asarray(roi["sampling"]["frame_indices"], dtype=float)
    step = float(roi["step_px"])

    def endpoint(raw: Mapping[str, Any], label: str) -> dict[str, Any]:
        row = _finite_float(raw.get("row"), f"measurement {label}.row")
        column = _finite_float(
            raw.get("column"), f"measurement {label}.column"
        )
        if not 0 <= row <= rows - 1 or not 0 <= column <= columns - 1:
            raise ValueError(f"measurement {label} is outside the kymograph")
        frame = float(np.interp(row, np.arange(rows, dtype=float), frames))
        distance_px = column * step
        if "frame" in raw and not math.isclose(
            _finite_float(raw["frame"], f"measurement {label}.frame"),
            frame,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError(
                f"measurement {label}.frame does not match its kymograph row"
            )
        if "distance_px" in raw and not math.isclose(
            _finite_float(
                raw["distance_px"],
                f"measurement {label}.distance_px",
            ),
            distance_px,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError(
                f"measurement {label}.distance_px does not match its column"
            )
        spatial = roi["axes"]["distance"]["physical"]
        temporal = roi["axes"]["time"]["physical"]
        pixel_size = document["source"].get("pixel_size_um")
        frame_interval = document["source"].get("frame_interval_s")
        return {
            "row": row,
            "column": column,
            "frame": frame,
            "distance_px": distance_px,
            "distance_um": (
                distance_px * float(pixel_size) if spatial else None
            ),
            "time_s": frame * float(frame_interval) if temporal else None,
        }

    start = endpoint(start_raw, "start")
    end = endpoint(end_raw, "end")
    elapsed_frames = end["frame"] - start["frame"]
    if elapsed_frames <= 0:
        raise ValueError(
            "measurement end must be later in time than its start"
        )
    if end["row"] - start["row"] < 1:
        # The page's rule (subFrameSpan): both endpoints between the same pair
        # of sampled rows means no second observation, so no rate.
        raise ValueError(
            "This segment spans less than one frame, so there is no second "
            "observation inside it and no rate can be measured from it. "
            "Extend it to span at least one frame."
        )
    distance_px = end["distance_px"] - start["distance_px"]
    slope = distance_px / elapsed_frames
    pixel_size = document["source"].get("pixel_size_um")
    frame_interval = document["source"].get("frame_interval_s")
    physical_speed = (
        slope * float(pixel_size) * 60.0 / float(frame_interval)
        if pixel_size is not None and frame_interval is not None
        else None
    )
    if pixel_size is not None and frame_interval is not None:
        rate_value, rate_unit = physical_speed, "µm/min"
    elif pixel_size is not None:
        rate_value, rate_unit = slope * float(pixel_size), "µm/frame"
    elif frame_interval is not None:
        rate_value, rate_unit = slope * 60.0 / float(frame_interval), "px/min"
    else:
        rate_value, rate_unit = slope, "px/frame"
    direction = roi["growth_direction"]
    growth_sign = (
        1.0
        if direction == "start_to_end"
        else (-1.0 if direction == "end_to_start" else None)
    )
    growth_axis_slope = (
        slope * growth_sign if growth_sign is not None else None
    )
    if classification == "growth" and (
        growth_axis_slope is None or growth_axis_slope <= 0
    ):
        raise ValueError(
            "growth classification contradicts the endpoint direction"
        )
    if classification == "shrink" and (
        growth_axis_slope is None or growth_axis_slope >= 0
    ):
        raise ValueError(
            "shrink classification contradicts the endpoint direction"
        )
    return {
        "id": measurement_id,
        "roi_id": roi_id,
        "source": "python",
        "classification": classification,
        "classification_note": classification_note,
        "start": start,
        "end": end,
        "elapsed_frames": elapsed_frames,
        "duration_s": (
            elapsed_frames * float(frame_interval)
            if frame_interval is not None
            else None
        ),
        "distance_px": distance_px,
        "distance_um": (
            distance_px * float(pixel_size) if pixel_size is not None else None
        ),
        "slope_px_per_frame": slope,
        "speed_um_min": physical_speed,
        "rate": {"value": rate_value, "unit": rate_unit},
        "growth_axis_slope_px_per_frame": (
            growth_axis_slope
        ),
        "growth_axis_speed_um_min": (
            physical_speed * growth_sign
            if growth_sign is not None and physical_speed is not None
            else None
        ),
        "growth_axis_rate": (
            {"value": rate_value * growth_sign, "unit": rate_unit}
            if growth_sign is not None
            else None
        ),
    }


def _calibration_from_document(document: Mapping[str, Any]) -> Calibration:
    source = document["source"]
    px_source = source.get("pixel_size_calibration_source")
    dt_source = source.get("frame_interval_calibration_source")
    aggregate = source.get("calibration_source", "assumed")
    return Calibration(
        pixel_size_um=source.get("pixel_size_um") or 0.1,
        frame_interval_s=source.get("frame_interval_s") or 1.0,
        source=aggregate,
        pixel_size_source=px_source,
        frame_interval_source=dt_source,
    )


def recompute_measurements(
    document: Mapping[str, Any],
    measurements: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    generated_at: Optional[str] = None,
) -> dict[str, Any]:
    """Authoritatively recompute endpoint measurements from recorded axes."""
    doc = validate_document(document)
    specs = list(doc["measurements"] if measurements is None else measurements)
    ids: set[str] = set()
    computed = []
    for spec in specs:
        measurement = _measurement_from_endpoints(doc, spec)
        if measurement["id"] in ids:
            raise ValueError("measurement ids must be unique")
        ids.add(measurement["id"])
        computed.append(measurement)
    doc["measurements"] = computed
    doc["generated_at"] = generated_at or _now()
    calib = _calibration_from_document(doc)
    doc["summary"] = _summary(doc["rois"], computed, calib=calib)
    doc["kymograph_id"] = document_identity(doc)
    return validate_document(doc)


def apply_review(
    document: Mapping[str, Any],
    review: Mapping[str, Any] | str | os.PathLike[str],
    *,
    generated_at: Optional[str] = None,
) -> dict[str, Any]:
    """Apply reviewed ROI verdicts and recompute exported endpoint measurements."""
    doc = validate_document(document)
    review_doc = read_review(review)
    expected_digests = {
        int(roi["id"]): str(roi["sampling"]["intensity_sha256"])
        for roi in doc["rois"]
    }
    validate_review(
        review_doc,
        source_kymograph_id=doc["kymograph_id"],
        source_sha256=doc["source"].get("sha256"),
        projection_sha256=doc["projection"]["sha256"],
        roi_intensity_digests=expected_digests,
    )
    by_id = {roi["id"]: roi for roi in doc["rois"]}
    seen: set[int] = set()
    for update in review_doc["roi_reviews"]:
        roi_id = update["roi_id"]
        if roi_id in seen:
            raise ValueError(f"duplicate ROI review update {roi_id!r}")
        seen.add(roi_id)
        if roi_id not in by_id:
            raise ValueError(f"review references unknown ROI {roi_id!r}")
        roi = by_id[roi_id]
        roi["review_status"] = update["review_status"]
        roi["growth_direction"] = update["growth_direction"]
        roi["direction_source"] = update["direction_source"]
    doc["generated_at"] = generated_at or _now()
    doc["measurements"] = [
        _measurement_from_endpoints(doc, spec)
        for spec in review_doc["measurements"]
    ]
    ids = [measurement["id"] for measurement in doc["measurements"]]
    if len(ids) != len(set(ids)):
        raise ValueError("measurement ids must be unique")
    _apply_auto_segment_reviews(doc, review_doc.get("auto_segment_reviews", []))
    calib = _calibration_from_document(doc)
    doc["summary"] = _summary(
        doc["rois"], doc["measurements"], calib=calib
    )
    doc["qc"] = _qc(
        calib=calib,
        rois=doc["rois"],
        marker_mode=doc["observation"]["marker_mode"],
        review_complete=all(
            roi["review_status"] != "proposed" for roi in doc["rois"]
        ),
        refused_track_ids=_refused_track_ids(doc),
        planes_merged=_has_flag(doc, "planes_merged"),
    )
    doc["kymograph_id"] = document_identity(doc)
    return validate_document(doc)


# ---------------------------------------------------------------------------
# Automatic streak measurement (``auto_measurements``)
#
# mtrack measures every kymograph it draws: kymo_auto finds the streaks in the
# sampled image, and this block converts them to physical rates, pools them,
# and cross-checks each track-mode path against the tracker for the same
# comet. Segments start with status "auto" (measured by mtrack, not reviewed);
# review changes the status, never whether a number exists. Hand-marked
# ``measurements`` are untouched by all of this.

AUTO_SEGMENT_STATUSES = ("auto", "accepted", "rejected")
REJECTED_PATH_REASON = "path rejected in review"
_AUTO_FIELDS = ("method", "params", "segments", "rois", "pooled")
#: Optional parts of auto_measurements: where each line runs (kymo_lines),
#: the cell body, and the track picked when none was named.
_AUTO_OPTIONAL_FIELDS = ("lines", "cell_body", "track_choice")
#: Counts added to every auto_measurements.rois row and to pooled. A record
#: written before them is still read; its rows simply lack them.
_COUNT_FIELDS = ("n_found", "n_measured", "n_left_out", "left_out")
_DIRECTION_FIELDS = ("n_start_to_end", "n_end_to_start")


def _few_streaks_note(n: int) -> dict[str, str]:
    """{"note": ...} when 1 to 4 streaks were measured: their median is stored but is not a rate.

    The reply, the page and the picture give no median below 5 streaks
    (kymo_lines.MIN_STREAKS_FOR_RATE); the record says so in the same words.
    The note is optional.
    """
    from .kymo_lines import MIN_STREAKS_FOR_RATE

    if not 0 < n < MIN_STREAKS_FOR_RATE:
        return {}
    return {
        "note": f"Too few for a rate: {n} streak{'' if n == 1 else 's'} measured. "
        f"The median is not a rate under {MIN_STREAKS_FOR_RATE} streaks."
    }

#: Why a found streak was not measured, in a biologist's words, by the start
#: of the reason kymo_auto gives (first match wins).
LEFT_OUT_GROUPS = (
    ("rejected", ("rejected in review", "path rejected"), "rejected in review"),
    ("faint", ("faint streak", "contrast below"), "too faint"),
    ("uncertain", ("slope not distinct",), "speed uncertain"),
    ("still", ("moves less than",), "barely moves"),
    ("short", ("shorter than",), "too short"),
    ("scatter", ("scatter above",), "too ragged"),
    ("alias", ("steps ", "streaks repeat every "), "too fast to follow"),
    ("broken", ("ridge points on under",), "broken by gaps"),
    ("crosses", ("crosses the line",), "crosses the line"),
)

#: A streak is left out when the tracked comet that made it, between the
#: streak's first and last frames, moves under CROSS_ALONG of its way along
#: the line: it crosses the line at an angle, so the streak's slope is only
#: the part of its speed along the line (at 0.95 the slope reads at most 5%
#: slow). Only the streak's own frames count, so a comet that turns away
#: later keeps its streak. A comet that moves under CROSS_MIN_MOVE_PX in
#: those frames is not judged.
CROSS_ALONG = 0.95
CROSS_MIN_MOVE_PX = 2.0
#: A tracked point beside the line lies within CROSS_NEAR_PX of it.
#: _crossing_tracks also counts each track's points this close to the line
#: carried on past both ends; the rule does not use that count.
CROSS_NEAR_PX = 3.0
#: A tracked point makes a streak point when it lies this close along the line.
CROSS_MATCH_PX = 3.0
#: Whether build_document and auto_measure apply the rule when a tracking
#: result is given. Off by default; on the control neuron it leaves out none
#: of track 276's 10 measured streaks (median 17.3 µm/min). Turn it on per
#: call to compare.
CROSSING_RULE = False


def _extended_path(coords: np.ndarray) -> np.ndarray:
    """The path with its first and last segments carried straight on, far past both ends."""
    if len(coords) < 2:
        return coords
    reach = 1.0e5

    def _unit(d: np.ndarray) -> np.ndarray:
        n = float(np.hypot(*d))
        return d / n if n > 0 else d

    head = coords[0] - reach * _unit(coords[1] - coords[0])
    tail = coords[-1] + reach * _unit(coords[-1] - coords[-2])
    return np.vstack([head, coords, tail])


def _crossing_tracks(roi: Mapping[str, Any], points: Any) -> Optional[dict[str, Any]]:
    """Every tracked point projected onto the ROI, and each track's share near it.

    The share counts every point of the track, with the line carried straight
    on past both ends: a comet that crosses a short line keeps few of its
    points near it, and one that runs on past an end along the line keeps
    them all. Only points beside the line itself can make a streak point.
    """
    if points is None or len(points) == 0:
        return None
    table = points
    if "gap" in table:
        table = table[~table["gap"].astype(bool)]
    table = table[np.isfinite(table[["y_px", "x_px"]].to_numpy(dtype=float)).all(axis=1)]
    if len(table) == 0:
        return None
    coords = np.asarray(roi["coords_yx"], dtype=float)
    pts = table[["y_px", "x_px"]].to_numpy(dtype=float)
    cols, offset = _project_onto_roi(coords, pts)
    inside = (cols > 0.0) & (cols < len(coords) - 1)
    near = offset <= CROSS_NEAR_PX
    _cols, offset_all = _project_onto_roi(_extended_path(coords), pts)
    near_all = offset_all <= CROSS_NEAR_PX
    ids = table["track_id"].to_numpy()
    share: dict[int, float] = {}
    counts: dict[int, tuple[int, int]] = {}
    for tid in np.unique(ids):
        if not ((ids == tid) & inside).any():
            continue
        mine = ids == tid
        share[int(tid)] = float(near_all[mine].mean())
        counts[int(tid)] = (int(near_all[mine].sum()), int(mine.sum()))
    keep = near & inside
    return {
        # Every finite point, for the comet's own motion during a streak.
        "all": {
            "frame": table["frame"].to_numpy(dtype=float),
            "yx": pts,
            "dist_px": cols * float(roi["step_px"]),
            "track_id": ids,
        },
        "frame": table["frame"].to_numpy(dtype=float)[keep],
        "dist_px": cols[keep] * float(roi["step_px"]),
        "track_id": ids[keep],
        "share": share,
        "counts": counts,
    }


def _crossing_reason(streak: Any, frames: np.ndarray, step: float,
                     projected: Optional[Mapping[str, Any]]) -> Optional[str]:
    """'crosses the line ...' when the streak's tracked comet crosses it, else None."""
    if projected is None or not len(projected["frame"]):
        return None
    rows = np.asarray(streak.rows, dtype=int)
    s_frames = np.asarray(frames, dtype=float)[rows]
    s_dist = np.asarray(streak.columns, dtype=float) * step
    votes: dict[int, int] = {}
    for f, d in zip(s_frames, s_dist):
        hit = (projected["frame"] == f) & (np.abs(projected["dist_px"] - d) <= CROSS_MATCH_PX)
        for tid in set(int(t) for t in projected["track_id"][hit]):
            votes[tid] = votes.get(tid, 0) + 1
    if not votes:
        return None
    tid, n = max(votes.items(), key=lambda kv: (kv[1], -kv[0]))
    if n < max(2, int(0.5 * len(rows))):
        return None
    every = projected.get("all")
    if every is None:
        return None
    during = ((every["track_id"] == tid) & (every["frame"] >= s_frames.min())
              & (every["frame"] <= s_frames.max()))
    if during.sum() < 2:
        return None
    order = np.argsort(every["frame"][during], kind="stable")
    yx = every["yx"][during][order]
    dist = every["dist_px"][during][order]
    moved = float(np.hypot(*(yx[-1] - yx[0])))
    along = abs(float(dist[-1] - dist[0]))
    if moved < CROSS_MIN_MOVE_PX or along >= CROSS_ALONG * moved:
        return None
    across = float(np.sqrt(max(moved ** 2 - along ** 2, 0.0)))
    return (f"crosses the line: tracked comet {tid} moved {across:.1f} px across it "
            f"and {along:.1f} px along it during the streak")


def left_out_group(reason: Optional[str], rejected: bool = False) -> tuple[str, str]:
    """``(code, words)`` for a streak that was found but not measured."""
    if rejected:
        return "rejected", "rejected in review"
    text = str(reason or "")
    for code, starts, words in LEFT_OUT_GROUPS:
        if any(text.startswith(start) or start in text for start in starts):
            return code, words
    return "other", text or "not measured"


def _left_out_rows(segments: Sequence[Mapping[str, Any]], rejected_line: bool) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], int] = {}
    for seg in segments:
        key = left_out_group(
            seg["quality"]["reason"],
            rejected=rejected_line or seg["status"] == "rejected",
        )
        groups[key] = groups.get(key, 0) + 1
    rows = [{"code": code, "reason": words, "n": n} for (code, words), n in groups.items()]
    rows.sort(key=lambda row: (-row["n"], row["code"]))
    return rows


def _rate_unit_and_factor(source: Mapping[str, Any]) -> tuple[str, float]:
    """Unit and multiplier that turn px/frame into the best available rate."""
    pixel_size = source.get("pixel_size_um")
    frame_interval = source.get("frame_interval_s")
    if pixel_size is not None and frame_interval is not None:
        return "µm/min", float(pixel_size) * 60.0 / float(frame_interval)
    if pixel_size is not None:
        return "µm/frame", float(pixel_size)
    if frame_interval is not None:
        return "px/min", 60.0 / float(frame_interval)
    return "px/frame", 1.0


def _auto_endpoint(
    document: Mapping[str, Any], roi: Mapping[str, Any], row: float, column: float
) -> dict[str, Any]:
    rows = int(roi["sampling"]["shape"][0])
    frames = np.asarray(roi["sampling"]["frame_indices"], dtype=float)
    frame = float(np.interp(row, np.arange(rows, dtype=float), frames))
    distance_px = float(column) * float(roi["step_px"])
    pixel_size = document["source"].get("pixel_size_um")
    frame_interval = document["source"].get("frame_interval_s")
    return {
        "row": float(row),
        "column": float(column),
        "frame": frame,
        "distance_px": distance_px,
        "distance_um": (
            distance_px * float(pixel_size)
            if roi["axes"]["distance"]["physical"]
            else None
        ),
        "time_s": (
            frame * float(frame_interval)
            if roi["axes"]["time"]["physical"]
            else None
        ),
    }


def _auto_segment_record(
    document: Mapping[str, Any],
    roi: Mapping[str, Any],
    streak: Any,
    index: int,
) -> dict[str, Any]:
    """One segment in record form; slope is converted from columns to px."""
    step = float(roi["step_px"])
    frames = np.asarray(roi["sampling"]["frame_indices"], dtype=float)
    row_a, row_b = int(streak.rows.min()), int(streak.rows.max())
    frame_a, frame_b = float(frames[row_a]), float(frames[row_b])
    rows_total = int(roi["sampling"]["shape"][0])
    columns_total = int(roi["sampling"]["shape"][1])
    col_a = float(np.clip(streak.column_at(frame_a), 0.0, columns_total - 1))
    col_b = float(np.clip(streak.column_at(frame_b), 0.0, columns_total - 1))
    start = _auto_endpoint(document, roi, float(row_a), col_a)
    end = _auto_endpoint(document, roi, float(min(row_b, rows_total - 1)), col_b)
    slope = float(streak.slope) * step
    slope_se = float(streak.slope_se) * step
    unit, factor = _rate_unit_and_factor(document["source"])
    calibrated = unit == "µm/min"
    marker = document["observation"]["marker_mode"]
    return {
        "id": f"auto-{int(roi['id'])}-{index}",
        "roi_id": int(roi["id"]),
        "status": "auto",
        "classification": "growth" if marker == "comet" else "unclassified",
        "start": start,
        "end": end,
        "n_points": int(streak.rows.size),
        "elapsed_frames": end["frame"] - start["frame"],
        "distance_px": end["distance_px"] - start["distance_px"],
        "slope_px_per_frame": slope,
        "slope_se_px_per_frame": slope_se,
        "speed_um_min": abs(slope) * factor if calibrated else None,
        "speed_se_um_min": slope_se * factor if calibrated else None,
        "rate": {"value": abs(slope) * factor, "se": slope_se * factor, "unit": unit},
        "quality": {
            "score": float(streak.score),
            "rows": int(streak.n_rows),
            "displacement_px": float(streak.displacement) * step,
            "rms_px": float(streak.rms) * step,
            "snr": float(streak.snr),
            "slope_t": (
                float(streak.slope_t) if math.isfinite(streak.slope_t) else 1e9
            ),
            "passes": bool(streak.passes),
            "reason": streak.reason,
        },
    }


def _project_onto_roi(
    coords_yx: np.ndarray, points_yx: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Column (sample index) of each point on a sampled path, and its offset."""
    coords = np.asarray(coords_yx, dtype=float)
    pts = np.asarray(points_yx, dtype=float)
    seg_a = coords[:-1]
    seg_d = coords[1:] - coords[:-1]
    seg_len2 = np.maximum((seg_d**2).sum(axis=1), 1e-12)
    rel = pts[:, None, :] - seg_a[None, :, :]
    u = np.clip((rel * seg_d[None]).sum(axis=2) / seg_len2[None], 0.0, 1.0)
    nearest = seg_a[None] + u[..., None] * seg_d[None]
    dist2 = ((pts[:, None, :] - nearest) ** 2).sum(axis=2)
    best = np.argmin(dist2, axis=1)
    columns = best + u[np.arange(pts.shape[0]), best]
    return columns, np.sqrt(dist2[np.arange(pts.shape[0]), best])


def _tracker_cross_check(
    roi: Mapping[str, Any],
    segments: Sequence[Mapping[str, Any]],
    track: Any,
    factor: float,
    unit: str,
) -> dict[str, Any]:
    """Same comet, two methods: kymograph streak rate beside the tracker's."""
    from .kymo_auto import theil_sen

    track_id = int(roi["source_track_id"])
    out: dict[str, Any] = {
        "track_id": track_id,
        "segment_ids": [],
        "kymograph_rate": None,
        "tracker_rate": None,
        "difference": None,
        "unit": unit,
        "reason": None,
    }
    if track is None or len(track) < 2:
        out["reason"] = "the track has fewer than two points"
        return out
    frames = np.asarray(track["frame"], dtype=float)
    cols, _offset = _project_onto_roi(
        np.asarray(roi["coords_yx"], dtype=float),
        np.column_stack(
            [np.asarray(track["y_px"], float), np.asarray(track["x_px"], float)]
        ),
    )
    step = float(roi["step_px"])
    distance_px = cols * step
    # Both sides use the same estimator over the same frames: for each matched
    # streak, the tracker's Theil-Sen slope over the track points inside that
    # streak's time window, combined with the same duration weights.
    matched: list[tuple[float, float, str, float]] = []
    for seg in segments:
        if seg["status"] == "rejected" or not seg["quality"]["passes"]:
            continue
        f0, f1 = seg["start"]["frame"], seg["end"]["frame"]
        inside = (frames >= f0) & (frames <= f1)
        if inside.sum() < 3:
            continue
        slope = seg["slope_px_per_frame"]
        predicted = seg["start"]["distance_px"] + slope * (frames[inside] - f0)
        miss = float(np.median(np.abs(predicted - distance_px[inside])))
        if miss <= step + 0.5:
            window_slope, _ = theil_sen(frames[inside], distance_px[inside])
            matched.append((f1 - f0, abs(slope), seg["id"], abs(float(window_slope))))
    if not matched:
        whole, _ = theil_sen(frames, distance_px)
        out["tracker_rate"] = abs(float(whole)) * factor
        out["reason"] = "no automatic streak follows this track"
        return out
    weights = np.array([m[0] for m in matched], dtype=float)
    rates = np.array([m[1] for m in matched], dtype=float)
    tracked = np.array([m[3] for m in matched], dtype=float)
    out["segment_ids"] = [m[2] for m in matched]
    out["kymograph_rate"] = float((weights * rates).sum() / weights.sum()) * factor
    out["tracker_rate"] = float((weights * tracked).sum() / weights.sum()) * factor
    out["difference"] = out["kymograph_rate"] - out["tracker_rate"]
    return out


from .kymo_auto import CAP_REASON as _CAP_REASON  # noqa: E402

#: The record's flag when the movie's z planes were merged into one image.
PLANES_MERGED_SENTENCE = "Planes were merged: streaks are in-plane speeds."


def _auto_summaries(
    document: Mapping[str, Any],
    segments: Sequence[Mapping[str, Any]],
    reasons: Mapping[int, Optional[str]],
    cross_checks: Mapping[int, Optional[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Per-ROI and pooled summaries over passing, not rejected segments.

    A streak on a path the reviewer rejected leaves every count: the path's
    row, the pooled rate and the pooled tracker comparison.
    """
    unit, _factor = _rate_unit_and_factor(document["source"])
    rejected_paths = {
        int(roi["id"])
        for roi in document["rois"]
        if roi.get("review_status") == "rejected"
    }
    counted = [
        seg
        for seg in segments
        if seg["quality"]["passes"]
        and seg["status"] != "rejected"
        and int(seg["roi_id"]) not in rejected_paths
    ]
    roi_rows: list[dict[str, Any]] = []
    counted_ids = {seg["id"] for seg in counted}
    all_left_out: list[Mapping[str, Any]] = []
    for roi in document["rois"]:
        roi_id = int(roi["id"])
        mine = [seg["rate"]["value"] for seg in counted if seg["roi_id"] == roi_id]
        found = [seg for seg in segments if int(seg["roi_id"]) == roi_id]
        left_out = [seg for seg in found if seg["id"] not in counted_ids]
        if roi_id in rejected_paths:
            all_left_out += [dict(seg, status="rejected") for seg in left_out]
        else:
            all_left_out += left_out
        measured_slopes = [
            float(seg["slope_px_per_frame"]) for seg in counted if seg["roi_id"] == roi_id
        ]
        reason = None
        if roi_id in rejected_paths:
            reason = REJECTED_PATH_REASON
        elif not mine:
            stored = reasons.get(roi_id)
            reason = (stored if stored != REJECTED_PATH_REASON else None) or (
                "every streak on this path was rejected in review"
                if any(seg["roi_id"] == roi_id for seg in segments)
                else "no streak found"
            )
        elif reasons.get(roi_id) == _CAP_REASON:
            # More streaks than a record keeps: the count is a floor.
            reason = _CAP_REASON
        elif cross_checks.get(roi_id) is not None:
            # v2: on a measured track path, the reason says where the image
            # and the track disagree (no ridge, kink, ridge leaves corridor).
            reason = cross_checks[roi_id].get("reason")
        roi_rows.append(
            {
                "roi_id": roi_id,
                "status": "measured" if mine else "no_streak",
                "reason": reason,
                "n_segments": len(mine),
                "median_rate": float(np.median(mine)) if mine else None,
                "cross_check": cross_checks.get(roi_id),
                # Found = every streak the tool traced on this line; measured
                # = the ones that passed and were not rejected. A count of
                # streaks, never of comets: one comet can leave two pieces.
                "n_found": len(found),
                "n_measured": len(mine),
                "n_left_out": len(left_out),
                "left_out": _left_out_rows(left_out, roi_id in rejected_paths),
                "n_start_to_end": sum(1 for v in measured_slopes if v > 0),
                "n_end_to_start": sum(1 for v in measured_slopes if v < 0),
                **_few_streaks_note(len(mine)),
            }
        )
    values = np.array([seg["rate"]["value"] for seg in counted], dtype=float)
    pairs = [
        row["cross_check"]
        for row in roi_rows
        if row["cross_check"] is not None
        and row["cross_check"]["difference"] is not None
        and row["roi_id"] not in rejected_paths
    ]
    marker = document["observation"]["marker_mode"]
    pooled = {
        "n_segments": int(values.size),
        "n_rois": int(sum(1 for row in roi_rows if row["n_segments"])),
        "median": float(np.median(values)) if values.size else None,
        "q1": float(np.percentile(values, 25)) if values.size else None,
        "q3": float(np.percentile(values, 75)) if values.size else None,
        "mean": float(values.mean()) if values.size else None,
        "sd": float(values.std(ddof=1)) if values.size >= 2 else None,
        "unit": unit,
        "classification": "growth" if marker == "comet" else "unclassified",
        "n_found": len(segments),
        "n_measured": int(values.size),
        "n_left_out": len(segments) - int(values.size),
        "left_out": _left_out_rows(all_left_out, False),
        "cross_check": {
            "n_pairs": len(pairs),
            "median_kymograph": (
                float(np.median([p["kymograph_rate"] for p in pairs]))
                if pairs
                else None
            ),
            "median_tracker": (
                float(np.median([p["tracker_rate"] for p in pairs]))
                if pairs
                else None
            ),
            "median_difference": (
                float(np.median([p["difference"] for p in pairs]))
                if pairs
                else None
            ),
        },
        **_few_streaks_note(int(values.size)),
    }
    return roi_rows, pooled


def _robust_rate_fit(frames: np.ndarray, distance_px: np.ndarray) -> float:
    """The streak fit's estimator (Theil-Sen, inliers, least squares) on any
    (frame, distance) series, so both sides of a cross-check share it."""
    from .kymo_auto import _ols, _robust_sd, theil_sen

    f = np.asarray(frames, dtype=float)
    d = np.asarray(distance_px, dtype=float)
    ts_slope, ts_int = theil_sen(f, d)
    resid = d - (ts_int + ts_slope * f)
    inl = np.abs(resid) <= max(3.0 * _robust_sd(resid), 0.75)
    if inl.sum() < 3 or np.ptp(f[inl]) <= 0:
        return float(ts_slope)
    return float(_ols(f[inl], d[inl])[0])


def _track_on_roi(roi: Mapping[str, Any], track: Any) -> tuple[np.ndarray, np.ndarray]:
    """Track frames and their distance along the ROI, in source px."""
    frames = np.asarray(track["frame"], dtype=float)
    cols, _offset = _project_onto_roi(
        np.asarray(roi["coords_yx"], dtype=float),
        np.column_stack(
            [np.asarray(track["y_px"], float), np.asarray(track["x_px"], float)]
        ),
    )
    return frames, cols * float(roi["step_px"])


def _seeded_cross_check(
    roi: Mapping[str, Any],
    seeded: Optional[Mapping[str, Any]],
    seed_reason: Optional[str],
    track: Any,
    factor: float,
    unit: str,
) -> dict[str, Any]:
    """Same comet, two methods, over the same frames with the same estimator.

    The kymograph side is the seeded segment: the image ridge inside a
    corridor around the track, fitted from image positions. The tracker side
    is the tracker's own positions over the seeded segment's frames. They
    share the comet and the frames; the corridor bounds how far the ridge
    may sit from the track, so close agreement checks linking and
    projection, not localisation noise (docs/KYMOGRAPH.md).
    """
    out: dict[str, Any] = {
        "track_id": int(roi["source_track_id"]),
        "segment_ids": [],
        "kymograph_rate": None,
        "tracker_rate": None,
        "difference": None,
        "unit": unit,
        "reason": seed_reason,
    }
    if track is None or len(track) < 2:
        out["reason"] = "the track has fewer than two points"
        return out
    frames, distance_px = _track_on_roi(roi, track)
    usable = (
        seeded is not None
        and seeded["quality"]["passes"]
        and seeded["status"] != "rejected"
    )
    if usable:
        f0, f1 = seeded["start"]["frame"], seeded["end"]["frame"]
        inside = (frames >= f0 - 1e-9) & (frames <= f1 + 1e-9)
        if inside.sum() >= 3:
            out["segment_ids"] = [seeded["id"]]
            out["kymograph_rate"] = float(seeded["rate"]["value"])
            out["tracker_rate"] = abs(
                _robust_rate_fit(frames[inside], distance_px[inside])
            ) * factor
            out["difference"] = out["kymograph_rate"] - out["tracker_rate"]
            return out
    out["tracker_rate"] = abs(_robust_rate_fit(frames, distance_px)) * factor
    if seeded is not None and not usable:
        # v3: one plain reason, the first that applies; the cut-off itself is
        # in the segment's quality.reason and params.seed_details.
        if seed_reason is None:
            from .kymo_auto import _seeded_reason_for_cut

            seed_reason = (
                "rejected in review"
                if seeded["quality"]["passes"]
                else _seeded_reason_for_cut(
                    str(seeded["quality"]["reason"]), abs(float(seeded["slope_px_per_frame"]))
                )
            )
        out["reason"] = seed_reason
    elif out["reason"] is None:
        out["reason"] = "no streak follows this track"
    return out


def _seeded_pieces_cross_check(
    roi: Mapping[str, Any],
    pieces: Sequence[Mapping[str, Any]],
    seed_reason: Optional[str],
    track: Any,
    factor: float,
    unit: str,
) -> dict[str, Any]:
    """v4: every passing seeded piece beside the tracker over its own frames.

    Each piece is paired with the tracker's speed over that piece's frames
    (same estimator); the two rates are the elapsed-frame weighted means of
    the paired pieces, so a comet that changes speed is compared piece by
    piece, never one side's whole track against the other's part.
    """
    if len(pieces) <= 1:
        return _seeded_cross_check(
            roi, pieces[0] if pieces else None, seed_reason, track, factor, unit
        )
    out: dict[str, Any] = {
        "track_id": int(roi["source_track_id"]),
        "segment_ids": [],
        "kymograph_rate": None,
        "tracker_rate": None,
        "difference": None,
        "unit": unit,
        "reason": seed_reason,
    }
    if track is None or len(track) < 2:
        out["reason"] = "the track has fewer than two points"
        return out
    frames, distance_px = _track_on_roi(roi, track)
    paired: list[tuple[float, float, float, str]] = []
    for seg in pieces:
        if not seg["quality"]["passes"] or seg["status"] == "rejected":
            continue
        f0, f1 = seg["start"]["frame"], seg["end"]["frame"]
        inside = (frames >= f0 - 1e-9) & (frames <= f1 + 1e-9)
        if inside.sum() < 3:
            continue
        tracker = abs(_robust_rate_fit(frames[inside], distance_px[inside])) * factor
        paired.append((f1 - f0, float(seg["rate"]["value"]), tracker, seg["id"]))
    if not paired:
        out["tracker_rate"] = abs(_robust_rate_fit(frames, distance_px)) * factor
        if out["reason"] is None:
            out["reason"] = "no streak follows this track"
        return out
    w = np.array([p[0] for p in paired], dtype=float)
    out["segment_ids"] = [p[3] for p in paired]
    out["kymograph_rate"] = float((w * np.array([p[1] for p in paired])).sum() / w.sum())
    out["tracker_rate"] = float((w * np.array([p[2] for p in paired])).sum() / w.sum())
    out["difference"] = out["kymograph_rate"] - out["tracker_rate"]
    return out


def _alias_cap_px(source: Mapping[str, Any], params: Mapping[str, Any]) -> float:
    """Largest plausible comet step (source px per frame) for the alias guard."""
    pixel_size = source.get("pixel_size_um")
    frame_interval = source.get("frame_interval_s")
    speed = params.get("max_comet_speed_um_min")
    if pixel_size is not None and frame_interval is not None and speed is not None:
        return float(speed) * float(frame_interval) / 60.0 / float(pixel_size)
    return float(params.get("max_comet_step_px", 12.0))


def _alias_downgrade_holds(
    document: Mapping[str, Any], roi: Mapping[str, Any], seg: Mapping[str, Any]
) -> bool:
    """Recompute the alias guard for one stored segment from the stored pixels."""
    from dataclasses import fields as dc_fields

    from .kymo_auto import StreakParams, alias_reason, ridge_points

    cut = document["auto_measurements"]["params"]
    known = {f.name for f in dc_fields(StreakParams)}
    params = StreakParams(
        **{
            k: v
            for k, v in cut.items()
            if k in known and isinstance(v, (int, float)) and not isinstance(v, bool)
        }
    )
    step = float(roi["step_px"])
    _cols, _h, filtered, _sd = ridge_points(_decode_sampling(roi), params)
    frames = np.asarray(roi["sampling"]["frame_indices"], dtype=float)
    why = alias_reason(
        filtered,
        frames,
        int(round(seg["start"]["row"])),
        int(round(seg["end"]["row"])),
        float(seg["start"]["column"]),
        float(seg["end"]["column"]),
        float(seg["slope_px_per_frame"]) / step,
        params,
        step,
        _alias_cap_px(document["source"], cut),
    )
    return why is not None and why.split(" ")[0] == str(seg["quality"]["reason"]).split(" ")[0]


def _overlaps_seeded(streak: Any, seeded: Any, tolerance_columns: float) -> bool:
    """An unseeded streak that retraces the seeded one (same comet twice)."""
    common, ia, ib = np.intersect1d(streak.rows, seeded.rows, return_indices=True)
    if common.size < 0.5 * np.unique(streak.rows).size:
        return False
    gap = np.abs(streak.columns[ia] - seeded.columns[ib])
    return float(np.median(gap)) <= tolerance_columns


def _union_of_pieces(pieces: Sequence[Any]) -> Any:
    """The seeded pieces as one set of fitted rows and columns (they never
    share a row), for :func:`_overlaps_seeded`."""
    if not pieces:
        return None
    from types import SimpleNamespace

    rows = np.concatenate([np.asarray(pc.rows) for pc in pieces])
    cols = np.concatenate([np.asarray(pc.columns) for pc in pieces])
    order = np.argsort(rows)
    return SimpleNamespace(rows=rows[order], columns=cols[order])


def auto_measure(
    document: Mapping[str, Any],
    *,
    track_points: Any = None,
    params: Any = None,
    crossing_rule: Optional[bool] = None,
) -> dict[str, Any]:
    """Measure every streak on every ROI of a record, from its stored pixels.

    With ``track_points`` and the crossing rule on (``CROSSING_RULE`` by
    default), a streak whose tracked comet crosses the line is left out as
    "crosses the line".

    ``track_points`` (the tracking result's points table) adds, on each
    track-mode ROI, the tracked comet's own streak measured inside a corridor
    around the track (segment ``auto-<roi>-0``) and the cross-check against
    the tracker for that comet. Returns the ``auto_measurements`` object; it
    does not modify ``document``.
    """
    from .kymo_auto import DEFAULT_PARAMS, METHOD, measure_seeded_pieces, measure_streaks

    p = DEFAULT_PARAMS if params is None else params
    seeded_ids: list[str] = []
    unit, factor = _rate_unit_and_factor(document["source"])
    segments: list[dict[str, Any]] = []
    reasons: dict[int, Optional[str]] = {}
    cross_checks: dict[int, Optional[dict[str, Any]]] = {}
    seed_details: dict[str, str] = {}
    for roi in document["rois"]:
        roi_id = int(roi["id"])
        step = float(roi["step_px"])
        image = _decode_sampling(roi)
        frames = np.asarray(roi["sampling"]["frame_indices"], dtype=float)
        streaks, info = measure_streaks(
            image, frames, p, step, _alias_cap_px(document["source"], p.as_record())
        )
        pieces: list[Any] = []
        seed_reason = None
        track = None
        if roi.get("source_track_id") is not None and track_points is not None:
            track = track_points[
                track_points["track_id"] == int(roi["source_track_id"])
            ].sort_values("frame")
            if "gap" in track:
                track = track[~track["gap"].astype(bool)]
            if len(track) >= 2:
                t_frames, t_dist = _track_on_roi(roi, track)
                # v4: the tracked comet's whole streak, as consecutive
                # straight pieces auto-<roi>-0 .. auto-<roi>-<k-1>.
                pieces, seed_reason = measure_seeded_pieces(
                    image, frames, t_frames, t_dist / step, p, step,
                    track_id=int(roi["source_track_id"]),
                )
                if pieces and pieces[0].extras.get("detail"):
                    seed_details[str(roi_id)] = str(pieces[0].extras["detail"])
                tol = max(1.5, p.seed_corridor_px) / step
                # Against all pieces at once, so a streak that
                # retraces the end of one piece and the start of the next is
                # dropped too.
                union = _union_of_pieces(pieces)
                streaks = [
                    st for st in streaks
                    if union is None or not _overlaps_seeded(st, union, tol)
                ]
        if (CROSSING_RULE if crossing_rule is None else crossing_rule) and track_points is not None:
            projected = _crossing_tracks(roi, track_points)
            for st in streaks:
                if not st.passes:
                    continue
                why = _crossing_reason(st, frames, step, projected)
                if why is not None:
                    st.passes = False
                    st.reason = why
        piece_records = [
            _auto_segment_record(document, roi, pc, index)
            for index, pc in enumerate(pieces)
        ]
        seeded_ids += [rec["id"] for rec in piece_records]
        mine = piece_records + [
            _auto_segment_record(document, roi, streak, index)
            for index, streak in enumerate(streaks, start=max(len(pieces), 1))
        ]
        seeded_record = piece_records[0] if piece_records else None
        segments.extend(mine)
        reason = info.get("reason")
        # v3: one reason per path, the tracked comet's when there is a track;
        # the other streaks' reason goes to params.seed_details.
        if roi.get("source_track_id") is not None and track is not None and len(track) >= 2:
            tracked_reason = seed_reason
            if tracked_reason is None and seeded_record is not None and not seeded_record["quality"]["passes"]:
                from .kymo_auto import _seeded_reason_for_cut

                tracked_reason = _seeded_reason_for_cut(
                    str(seeded_record["quality"]["reason"]),
                    abs(float(seeded_record["slope_px_per_frame"])),
                )
            if tracked_reason is not None:
                if reason is not None:
                    note = f"other streaks: {reason}"
                    prior = seed_details.get(str(roi_id))
                    seed_details[str(roi_id)] = note if prior is None else prior + "; " + note
                reason = tracked_reason
        reasons[roi_id] = reason
        if roi.get("source_track_id") is not None:
            cross_checks[roi_id] = _seeded_pieces_cross_check(
                roi, piece_records, seed_reason, track, factor, unit
            )
        else:
            cross_checks[roi_id] = None
    roi_rows, pooled = _auto_summaries(document, segments, reasons, cross_checks)
    params_record = p.as_record()
    # v3: one short reason per path in rois[].reason; the long detail of the
    # seeded fit (inlier rows, drift from the track, kink) stays here.
    params_record["seed_details"] = seed_details
    # v4: every seeded piece, in record order (each its own segment).
    params_record["seeded_segment_ids"] = seeded_ids
    return {
        "method": METHOD,
        "params": params_record,
        "segments": segments,
        "rois": roi_rows,
        "pooled": pooled,
    }


def _number_close(left: Any, right: Any, tol: float = 1e-6) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=tol)


def _validate_auto_measurements(document: Mapping[str, Any]) -> None:
    """Structure and arithmetic of ``auto_measurements``.

    Rates must follow from each segment's slope and the record's calibration,
    endpoints from their rows and columns, and the summaries from the segments.
    The fit itself is reproducible with :func:`auto_measure` on the same record.
    """
    auto = document["auto_measurements"]
    if (
        not isinstance(auto, dict)
        or not set(_AUTO_FIELDS) <= set(auto)
        or not set(auto) <= set(_AUTO_FIELDS) | set(_AUTO_OPTIONAL_FIELDS)
    ):
        raise ValueError(
            "auto_measurements must contain " + ", ".join(_AUTO_FIELDS)
            + " and may add " + ", ".join(_AUTO_OPTIONAL_FIELDS)
        )
    lines = auto.get("lines")
    if lines is not None and (
        not isinstance(lines, list)
        or [line.get("roi_id") if isinstance(line, dict) else None for line in lines]
        != [int(roi["id"]) for roi in document["rois"]]
    ):
        raise ValueError("auto_measurements.lines must describe every ROI in order")
    if lines is not None and any(
        "mark_name" in roi and line.get("letter") != roi["mark_name"]
        for line, roi in zip(lines, document["rois"])
    ):
        raise ValueError("auto_measurements.lines must preserve each mark_name")
    if not isinstance(auto["method"], str) or not auto["method"]:
        raise ValueError("auto_measurements.method must be a non-empty string")
    if not isinstance(auto["params"], dict):
        raise ValueError("auto_measurements.params must be an object")
    segments = auto["segments"]
    if not isinstance(segments, list) or len(segments) > 400 * MAX_ROIS:
        raise ValueError("auto_measurements.segments must be a bounded list")
    roi_by_id = {int(roi["id"]): roi for roi in document["rois"]}
    unit, factor = _rate_unit_and_factor(document["source"])
    seen: set[str] = set()
    segment_fields = {
        "id", "roi_id", "status", "classification", "start", "end",
        "n_points", "elapsed_frames", "distance_px", "slope_px_per_frame",
        "slope_se_px_per_frame", "speed_um_min", "speed_se_um_min", "rate",
        "quality",
    }
    quality_fields = {
        "score", "rows", "displacement_px", "rms_px", "snr", "slope_t",
        "passes", "reason",
    }
    marker = document["observation"]["marker_mode"]
    # v4: params.seeded_segment_ids lists the tracked comet's pieces. Each
    # must be a segment on a track-mode ROI, listed once, and the pieces of
    # one ROI must not share a row (no row counted twice).
    seeded_ids_raw = auto["params"].get("seeded_segment_ids")
    seeded_id_set: Optional[set[str]] = None
    if seeded_ids_raw is not None:
        if (
            not isinstance(seeded_ids_raw, list)
            or not all(isinstance(v, str) for v in seeded_ids_raw)
            or len(set(seeded_ids_raw)) != len(seeded_ids_raw)
        ):
            raise ValueError("auto_measurements.params.seeded_segment_ids must list unique ids")
        seeded_id_set = set(seeded_ids_raw)
        by_id = {seg.get("id"): seg for seg in segments if isinstance(seg, dict)}
        spans: dict[int, list[tuple[float, float]]] = {}
        for sid in seeded_ids_raw:
            seg = by_id.get(sid)
            if seg is None:
                raise ValueError(f"seeded segment {sid} is not in the record")
            try:
                sroi = roi_by_id.get(int(seg["roi_id"]))
                span = (float(seg["start"]["row"]), float(seg["end"]["row"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"seeded segment {sid} is malformed") from exc
            if sroi is None or sroi.get("source_track_id") is None:
                raise ValueError(f"seeded segment {sid} is not on a track-mode ROI")
            spans.setdefault(int(seg["roi_id"]), []).append(span)
        for pairs in spans.values():
            pairs.sort()
            if any(b[0] <= a[1] for a, b in zip(pairs[:-1], pairs[1:])):
                raise ValueError("seeded pieces of one ROI share a row")
        # The list must be complete. Segment auto-<roi>-0 on a
        # track-mode ROI is always a seeded piece, and a cross-check pairs
        # only seeded pieces; leaving one out would skip its share check.
        for r in auto.get("rois") or []:
            check = r.get("cross_check") if isinstance(r, dict) else None
            if isinstance(check, dict) and any(
                sid not in seeded_id_set for sid in check.get("segment_ids") or []
            ):
                raise ValueError("a cross-checked segment is missing from seeded_segment_ids")
        for rid, sroi in roi_by_id.items():
            first = f"auto-{rid}-0"
            if sroi.get("source_track_id") is not None and first in by_id and first not in seeded_id_set:
                raise ValueError(f"seeded segment {first} is missing from seeded_segment_ids")
    for seg in segments:
        if not isinstance(seg, dict) or set(seg) != segment_fields:
            raise ValueError("each auto segment must carry the schema fields")
        if not isinstance(seg["id"], str) or not seg["id"] or seg["id"] in seen:
            raise ValueError("auto segment ids must be unique non-empty strings")
        seen.add(seg["id"])
        roi_id = _safe_int(seg["roi_id"], "auto segment roi_id", minimum=0)
        if roi_id not in roi_by_id:
            raise ValueError(f"auto segment {seg['id']} references unknown ROI")
        roi = roi_by_id[roi_id]
        if seg["status"] not in AUTO_SEGMENT_STATUSES:
            raise ValueError("auto segment status must be auto, accepted, or rejected")
        expected_class = "growth" if marker == "comet" else "unclassified"
        if seg["classification"] != expected_class:
            raise ValueError("auto segment classification disagrees with marker mode")
        rows_total, cols_total = [int(v) for v in roi["sampling"]["shape"]]
        for name in ("start", "end"):
            point = seg[name]
            if not isinstance(point, dict):
                raise ValueError(f"auto segment {name} must be an object")
            row = _finite_float(point.get("row"), f"auto {name}.row")
            column = _finite_float(point.get("column"), f"auto {name}.column")
            if not 0 <= row <= rows_total - 1 or not 0 <= column <= cols_total - 1:
                raise ValueError(f"auto segment {name} leaves the kymograph")
            if point != _auto_endpoint(document, roi, row, column):
                expected = _auto_endpoint(document, roi, row, column)
                if set(point) != set(expected) or not all(
                    _number_close(point[k], expected[k]) for k in expected
                ):
                    raise ValueError(
                        f"auto segment {seg['id']} {name} disagrees with its row and column"
                    )
        if seg["end"]["row"] <= seg["start"]["row"]:
            raise ValueError("auto segment end must be later than its start")
        slope = _finite_float(seg["slope_px_per_frame"], "auto slope")
        slope_se = _finite_float(seg["slope_se_px_per_frame"], "auto slope SE")
        if slope_se < 0:
            raise ValueError("auto slope SE cannot be negative")
        checks = (
            (seg["elapsed_frames"], seg["end"]["frame"] - seg["start"]["frame"]),
            (seg["distance_px"], seg["end"]["distance_px"] - seg["start"]["distance_px"]),
            (seg["speed_um_min"], abs(slope) * factor if unit == "µm/min" else None),
            (seg["speed_se_um_min"], slope_se * factor if unit == "µm/min" else None),
        )
        if not all(_number_close(a, b) for a, b in checks):
            raise ValueError(f"auto segment {seg['id']} arithmetic is stale or invalid")
        # The endpoints are the fitted line at the first and last fitted rows,
        # so they carry the slope; only an endpoint clipped to the image edge
        # may depart from it.
        clipped = any(
            seg[name]["column"] in (0.0, float(cols_total - 1)) for name in ("start", "end")
        )
        if not clipped and not math.isclose(
            float(seg["distance_px"]),
            slope * float(seg["elapsed_frames"]),
            rel_tol=1e-6,
            abs_tol=1e-6,
        ):
            raise ValueError(
                f"auto segment {seg['id']} slope disagrees with its endpoints"
            )
        rate = seg["rate"]
        if (
            not isinstance(rate, dict)
            or set(rate) != {"value", "se", "unit"}
            or rate["unit"] != unit
            or not _number_close(rate["value"], abs(slope) * factor)
            or not _number_close(rate["se"], slope_se * factor)
        ):
            raise ValueError(f"auto segment {seg['id']} rate disagrees with its slope")
        quality = seg["quality"]
        if not isinstance(quality, dict) or set(quality) != quality_fields:
            raise ValueError("auto segment quality fields are invalid")
        # v3: the fitted point count backs the seeded inlier share, so it must
        # be a whole number of points, at least one per fitted row.
        n_points = seg["n_points"]
        if (
            isinstance(n_points, bool)
            or not isinstance(n_points, int)
            or not isinstance(quality["rows"], int)
            or isinstance(quality["rows"], bool)
            or quality["rows"] < 1
            or n_points < quality["rows"]
        ):
            raise ValueError(f"auto segment {seg['id']} point count is invalid")
        if not isinstance(quality["passes"], bool):
            raise ValueError("auto segment quality.passes must be boolean")
        if quality["passes"] != (quality["reason"] is None):
            raise ValueError("auto segment quality.reason must explain a failure only")
        # passes must follow from the recorded cut-offs (source pixels).
        cut = auto["params"]
        # v2: the track-seeded segment (auto-<roi>-<seeded_segment_index>)
        # is judged with its own scatter cut-off, seed_max_rms_px.
        seeded_index = cut.get("seeded_segment_index")
        is_seeded = (
            seeded_index is not None
            and roi.get("source_track_id") is not None
            and seg["id"] == f"auto-{roi_id}-{int(seeded_index)}"
        )
        # v4: a record that lists its seeded pieces names every one of them.
        if seeded_id_set is not None:
            is_seeded = seg["id"] in seeded_id_set
        rms_cut = cut.get("seed_max_rms_px") if is_seeded else None
        try:
            if rms_cut is None:
                rms_cut = cut["max_rms_px"]
            meets = (
                int(quality["rows"]) >= int(cut["min_rows"])
                and float(quality["displacement_px"])
                >= float(cut["min_displacement_px"]) - 1e-9
                and float(quality["rms_px"]) <= float(rms_cut) + 1e-9
                and float(quality["snr"]) >= float(cut["min_snr"]) - 1e-9
                and float(quality["slope_t"]) >= float(cut["min_slope_t"]) - 1e-9
            )
            # v3: the seeded segment also needs ridge points on a stated share
            # of the rows it spans (n_points over end.row - start.row + 1).
            share_cut = cut.get("seed_min_inlier_share") if is_seeded else None
            if share_cut is not None:
                spanned = float(seg["end"]["row"]) - float(seg["start"]["row"]) + 1.0
                meets = meets and int(seg["n_points"]) / spanned >= float(share_cut) - 1e-9
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("auto_measurements.params lacks a cut-off") from exc
        # v2: a segment that meets every numeric cut-off may still fail the
        # aliasing guard (downgrade only, and it must say so).
        from .kymo_auto import ALIAS_REASON_PREFIXES

        aliased = (
            not quality["passes"]
            and isinstance(quality["reason"], str)
            and quality["reason"].startswith(ALIAS_REASON_PREFIXES)
        )
        if aliased and meets and not is_seeded:
            # A downgrade must be one the stored pixels reproduce.
            aliased = _alias_downgrade_holds(document, roi, seg)
        # A streak whose tracked comet crosses the line: a downgrade the
        # tracking result decided; the record keeps its reason, not the track.
        crossing = (
            not quality["passes"] and not is_seeded
            and isinstance(quality["reason"], str)
            and quality["reason"].startswith("crosses the line")
        )
        if quality["passes"] != meets and not (meets and (aliased or crossing)):
            raise ValueError(
                f"auto segment {seg['id']} quality.passes disagrees with its cut-offs"
            )
    rois = auto["rois"]
    if (
        not isinstance(rois, list)
        or not all(isinstance(r, dict) for r in rois)
        or [r.get("roi_id") for r in rois] != [int(roi["id"]) for roi in document["rois"]]
    ):
        raise ValueError("auto_measurements.rois must list every ROI in order")
    reasons = {int(r["roi_id"]): r.get("reason") for r in rois}
    checks_by_roi = {int(r["roi_id"]): r.get("cross_check") for r in rois}
    for roi_id, check in checks_by_roi.items():
        if check is None:
            continue
        if not isinstance(check, dict) or set(check) != {
            "track_id", "segment_ids", "kymograph_rate", "tracker_rate",
            "difference", "unit", "reason",
        }:
            raise ValueError("auto cross_check fields are invalid")
        if roi_by_id[roi_id].get("source_track_id") != check["track_id"]:
            raise ValueError("auto cross_check track_id disagrees with its ROI")
        if check["unit"] != unit:
            raise ValueError("auto cross_check unit disagrees with calibration")
        if any(sid not in seen for sid in check["segment_ids"]):
            raise ValueError("auto cross_check names an unknown segment")
        if check["kymograph_rate"] is not None and check["tracker_rate"] is not None:
            if not _number_close(
                check["difference"], check["kymograph_rate"] - check["tracker_rate"]
            ):
                raise ValueError("auto cross_check difference is stale")
    expected_rois, expected_pooled = _auto_summaries(
        document, segments, reasons, checks_by_roi
    )
    # The found and measured counts are optional.
    if rois and "n_found" not in rois[0]:
        for row in expected_rois:
            for key in _COUNT_FIELDS + _DIRECTION_FIELDS:
                row.pop(key, None)
    if "n_found" not in auto["pooled"]:
        for key in _COUNT_FIELDS:
            expected_pooled.pop(key, None)
    # The few-streaks note is optional.
    if "note" not in auto["pooled"]:
        expected_pooled.pop("note", None)
    for row, expected_row in zip(rois, expected_rois):
        if isinstance(row, Mapping) and "note" not in row:
            expected_row.pop("note", None)
    if _strict_json_clone(rois) != _strict_json_clone(expected_rois):
        raise ValueError("auto_measurements.rois disagrees with its segments")
    if _strict_json_clone(auto["pooled"]) != _strict_json_clone(expected_pooled):
        raise ValueError("auto_measurements.pooled disagrees with its segments")


def _apply_auto_segment_reviews(
    document: dict[str, Any], updates: Sequence[Mapping[str, Any]]
) -> None:
    """Set reviewed statuses and recompute the auto summaries in place."""
    auto = document.get("auto_measurements")
    if auto is None:
        if updates:
            raise ValueError("review has auto_segment_reviews but the record has none")
        return
    # Recomputed even with no segment updates: a path decision alone moves
    # the counts, because a rejected path's streaks leave the pool.
    by_id = {seg["id"]: seg for seg in auto["segments"]}
    seen: set[str] = set()
    for update in updates:
        segment_id = update["segment_id"]
        if segment_id in seen:
            raise ValueError(f"duplicate auto segment review {segment_id!r}")
        seen.add(segment_id)
        if segment_id not in by_id:
            raise ValueError(f"review references unknown auto segment {segment_id!r}")
        by_id[segment_id]["status"] = update["status"]
    reasons = {int(r["roi_id"]): r.get("reason") for r in auto["rois"]}
    # A path whose only streaks were rejected keeps the detector's reason only
    # when the detector gave one; otherwise _auto_summaries says "rejected".
    for row in auto["rois"]:
        if row["status"] == "measured":
            reasons[int(row["roi_id"])] = None
    checks: dict[int, Optional[dict[str, Any]]] = {}
    for row in auto["rois"]:
        check = row.get("cross_check")
        if check is not None and check.get("tracker_rate") is not None:
            kept = [
                seg
                for seg in auto["segments"]
                if seg["id"] in check["segment_ids"]
                and seg["status"] != "rejected"
                and seg["quality"]["passes"]
            ]
            check = dict(check)
            if len(kept) < len(check["segment_ids"]):
                # The tracker side covered the rejected streak's frames too and
                # the record has no track points to refit it, so the pair is
                # withdrawn rather than compared over different frames.
                check["kymograph_rate"] = None
                check["tracker_rate"] = None
                check["difference"] = None
                check["reason"] = (
                    "a streak matched to this track was rejected in review; "
                    "rebuild the kymograph to compare again"
                )
        checks[int(row["roi_id"])] = check
    auto["rois"], auto["pooled"] = _auto_summaries(
        document, auto["segments"], reasons, checks
    )

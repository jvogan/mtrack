"""CPU-only bridge from reviewed segmentation labels to observed track groups.

No detector, segmenter, registration or cell-identity inference runs here. Keep
model output and its provenance separately; membership is a deterministic audit
sidecar over the existing tracking result.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

from .types import MAX_SAFE_INTEGER, SCHEMA_REGIONS, Result, _safe_whole_number

__all__ = ["RegionLabels", "labels_from_masks", "load_region_labels", "assign_regions"]


def _integer_labels(labels: Any) -> np.ndarray:
    array = np.asarray(labels)
    if array.ndim not in (2, 3) or any(n == 0 for n in array.shape):
        raise ValueError("labels must be a nonempty YX or TYX array")
    if array.dtype.kind not in "iu":
        raise ValueError("labels must have integer dtype, not bool or floating point")
    if np.any(array < 0) or np.any(array > MAX_SAFE_INTEGER):
        raise ValueError("labels must contain nonnegative JSON-safe integer IDs")
    return array


def _json_object(value: Any, label: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    def check(item: Any) -> None:
        if isinstance(item, dict):
            if not all(isinstance(k, str) for k in item):
                raise ValueError(f"{label} keys must be strings")
            for entry in item.values():
                check(entry)
        elif isinstance(item, list):
            for entry in item:
                check(entry)
        elif item is not None and not isinstance(item, (str, bool, int, float)):
            raise ValueError(f"{label} must contain JSON values")
    check(value)
    try:
        return json.loads(json.dumps(value, allow_nan=False, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain finite JSON values") from exc


@dataclass(frozen=True)
class RegionLabels:
    """Label pixels with separately retained overlap ambiguity.

    Arrays are copied and made read-only. Positive labels cannot coexist with
    ambiguity at the same pixel. Use :func:`labels_from_masks` for SAM output.
    """
    labels: np.ndarray
    ambiguous: np.ndarray | None = None
    provenance: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        labels = _integer_labels(self.labels).astype(np.uint64, copy=True)
        ambiguous = (
            np.zeros(labels.shape, dtype=bool)
            if self.ambiguous is None else np.asarray(self.ambiguous)
        )
        if ambiguous.dtype != bool or ambiguous.shape != labels.shape:
            raise ValueError("ambiguous must be a boolean array matching labels")
        if np.any(ambiguous & (labels > 0)):
            raise ValueError("ambiguous pixels must have label zero")
        ambiguous = ambiguous.copy()
        labels.setflags(write=False)
        ambiguous.setflags(write=False)
        object.__setattr__(self, "labels", labels)
        object.__setattr__(self, "ambiguous", ambiguous)
        object.__setattr__(self, "provenance", _json_object(self.provenance, "mask provenance"))


def labels_from_masks(
    masks: Any, *, shape: tuple[int, ...] | None = None,
    overlap: str = "unassigned",
) -> RegionLabels:
    """Convert binary masks or SAM ``segmentation`` records to labels.

    Input order defines region IDs; overlapping pixels remain unassigned by
    default. A video mask for a single object may be TYX, but assignment of the
    resulting TYX labels still requires explicit temporal identity confirmation.
    """
    if overlap not in {"unassigned", "error"}:
        raise ValueError("overlap must be 'unassigned' or 'error'")
    if isinstance(masks, np.ndarray):
        if masks.ndim not in (3, 4):
            raise ValueError("mask stack must have shape NYX or NTYX")
        items = list(masks)
        inferred_shape = masks.shape[1:]
    elif isinstance(masks, (list, tuple)):
        items = list(masks)
        inferred_shape = None
    else:
        raise ValueError("masks must be a binary stack or list of masks/SAM records")
    if shape is not None:
        try:
            shape = tuple(_safe_whole_number(n, "shape") for n in shape)
        except TypeError as exc:
            raise ValueError("shape must be YX or TYX dimensions") from exc
        if len(shape) not in (2, 3) or any(n <= 0 for n in shape):
            raise ValueError("shape must have positive YX or TYX dimensions")
    arrays = []
    for item in items:
        if isinstance(item, Mapping):
            if "segmentation" not in item:
                raise ValueError("SAM records require a segmentation array")
            item = item["segmentation"]
        mask = np.asarray(item)
        if mask.ndim not in (2, 3) or any(n == 0 for n in mask.shape):
            raise ValueError("each mask must be a nonempty YX or TYX array")
        if mask.dtype.kind not in "biuf" or not np.all((mask == 0) | (mask == 1)):
            raise ValueError("masks must contain only binary zero/one values")
        inferred_shape = inferred_shape or mask.shape
        if mask.shape != inferred_shape:
            raise ValueError("all masks must have the same shape")
        arrays.append(mask.astype(bool, copy=False))
    inferred_shape = inferred_shape or shape
    if inferred_shape is None:
        raise ValueError("an empty mask list requires an explicit shape")
    if shape is not None and tuple(inferred_shape) != shape:
        raise ValueError("mask dimensions disagree with shape")
    # This also validates an empty stack's dimensions.
    labels = np.zeros(inferred_shape, dtype=np.uint64)
    _integer_labels(labels)
    covered = np.zeros(inferred_shape, dtype=bool)
    ambiguous = np.zeros(inferred_shape, dtype=bool)
    for region_id, mask in enumerate(arrays, 1):
        ambiguous |= covered & mask
        labels[mask & ~covered] = region_id
        covered |= mask
    if overlap == "error" and np.any(ambiguous):
        raise ValueError("overlapping masks have ambiguous membership")
    labels[ambiguous] = 0
    return RegionLabels(labels, ambiguous, {
        "adapter": "binary_masks", "n_masks": len(arrays),
        "region_id_basis": "input_order_starting_at_1", "overlap_policy": overlap,
    })


#: A label TIFF that decodes to more than 512 MiB may decode to at most this
#: many times its file size, whether or not its header matches the tracked
#: movie: a matching shape says nothing about how many bytes the file holds.
#: Integer label images compress well, but deflate (zlib) and LZW stop near
#: 1,000:1 even on constant data; a header that claims more describes pixels
#: the file lacks, or a codec (zstd, LZMA) a label file can be re-saved without.
_MAX_LABEL_TIFF_BYTES_UNCHECKED = 512 << 20
_MAX_LABEL_TIFF_DECODE_RATIO = 4096


def _label_shape_complaint(
    shape: tuple[int, ...], expected: tuple[int, int, int]
) -> str | None:
    if tuple(shape) in (tuple(expected), tuple(expected[1:])):
        return None
    return (
        f"label image shape {list(shape)} does not match the tracked movie: expected "
        f"{list(expected[1:])} (YX) or {list(expected)} (TYX, one plane per analysed frame). "
        "Resize masks back to source resolution with nearest-neighbour sampling first"
    )


def _check_label_header(
    path: Path,
    shape: tuple[int, ...],
    dtype: np.dtype,
    expected_shape: tuple[int, int, int] | None,
) -> None:
    """Refuse a label file by its header, before any pixel is read."""
    if len(shape) not in (2, 3) or any(int(n) == 0 for n in shape):
        raise ValueError(
            f"{path.name}: labels must be a nonempty YX or TYX array; the header "
            f"declares shape {[int(n) for n in shape]}"
        )
    if dtype.kind not in "iu":
        raise ValueError(
            f"{path.name}: labels must have integer dtype, not {dtype}"
        )
    if expected_shape is not None:
        complaint = _label_shape_complaint(tuple(int(n) for n in shape), expected_shape)
        if complaint is not None:
            raise ValueError(complaint)


def _refuse_labels_over_budget(path: Path, elements: int, itemsize: int) -> None:
    """Hold a label file to the decode budget before its pixels are read.

    Beside the labels, region assignment holds a boolean ambiguity mask (1 byte
    a pixel) while ``np.unique`` makes a flat copy of the labels (``itemsize``)
    and, on numpy releases that sort rather than hash, two boolean masks (2
    bytes). The digest reads the labels a block of rows at a time
    (:func:`_label_digest`), so its copies stay small. uint16 labels of
    40 x 1024 x 2048 (168 MB) are charged 587 MB, and ``python -m
    mtrack.regions`` peaked at 587 MB on them under that budget; a whole
    uint64 copy for the digest had taken the peak to 1,896 MB.
    """
    from .io import DECODE_BUDGET_ENV, _refuse_over_decode_budget

    _refuse_over_decode_budget(
        path.name,
        elements * itemsize,
        elements * (itemsize + 3),
        subject="these labels",
        working_copy="the copy and masks region assignment makes",
        advice=(
            "Labels must match the tracked movie, so track a shorter frame "
            "range or a cropped movie and give labels for that, save the "
            "labels as uint16 or uint32 if their IDs fit, or raise "
            f"{DECODE_BUDGET_ENV} on a machine with more memory."
        ),
    )


def load_region_labels(
    path: str | Path,
    *,
    expected_shape: tuple[int, int, int] | None = None,
) -> np.ndarray:
    """Read explicit YX/TYX integer labels, without axis guessing or pickle.

    The header is checked before any pixel is read: dimensions, integer dtype
    and, when ``expected_shape`` gives the tracked movie's ``(T, Y, X)``, the
    shape. A ``.npy`` file must hold every byte its header declares. Both
    formats are held to the decode budget and a TIFF to the 4096:1 ratio
    bound, with or without ``expected_shape``.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".npy":
        try:
            # A memory map reads only the header, and refuses a file shorter
            # than the array its header declares.
            mapped = np.load(path, mmap_mode="r", allow_pickle=False)
        except ValueError as exc:
            if "Python objects" in str(exc):
                raise ValueError(
                    "Object arrays cannot be loaded when allow_pickle=False"
                ) from exc
            raise ValueError(f"{path.name} is not a readable label array: {exc}") from exc
        if not isinstance(mapped, np.ndarray):
            raise ValueError(f"{path.name} is not a single .npy array")
        _check_label_header(path, mapped.shape, mapped.dtype, expected_shape)
        _refuse_labels_over_budget(path, int(mapped.size), int(mapped.dtype.itemsize))
        array = np.array(mapped)
        del mapped
    elif suffix in {".tif", ".tiff"}:
        from .io import _open_tiff, _refuse_other_tiff_files

        with _open_tiff(path) as tif:
            series = tif.series[0]
            _refuse_other_tiff_files(tif, series, path)
            shape = tuple(int(n) for n in series.shape)
            dtype = np.dtype(series.dtype)
            _check_label_header(path, shape, dtype, expected_shape)
            elements = int(np.prod(shape, dtype=object))
            decoded = elements * dtype.itemsize
            file_bytes = max(1, path.stat().st_size)
            if (
                decoded > _MAX_LABEL_TIFF_BYTES_UNCHECKED
                and decoded > file_bytes * _MAX_LABEL_TIFF_DECODE_RATIO
            ):
                raise ValueError(
                    f"{path.name}: the TIFF header declares {decoded / (1 << 20):.1f} MiB "
                    f"of labels in a {file_bytes:,}-byte file, more than "
                    f"{_MAX_LABEL_TIFF_DECODE_RATIO} times its size, so the header is "
                    "wrong or the file is damaged. If the labels are genuine, save "
                    "them again uncompressed or with zlib (deflate) compression, "
                    "which stays far below that ratio, and load that file."
                )
            _refuse_labels_over_budget(path, elements, dtype.itemsize)
            array = series.asarray()
    else:
        raise ValueError("region labels must be a .npy, .tif or .tiff file")
    return _integer_labels(array)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _label_digest(labels: np.ndarray, ambiguous: np.ndarray) -> str:
    """SHA-256 of the labels as little-endian uint64, then the ambiguity mask.

    Fed one frame (TYX) or row (YX) at a time, grouped up to 65,536 pixels:
    the bytes, and so the digest, are those of the whole arrays in C order,
    but the uint64 and uint8 copies are the size of one block, not of the
    label stack.
    """
    digest = hashlib.sha256()
    digest.update(json.dumps(list(labels.shape), separators=(",", ":")).encode("ascii"))
    digest.update(b"\0")
    for array, dtype in ((labels, "<u8"), (ambiguous, np.uint8)):
        rows = max(1, (1 << 16) // max(1, int(np.prod(array.shape[1:]))))
        for start in range(0, array.shape[0], rows):
            digest.update(np.ascontiguousarray(array[start:start + rows], dtype=dtype))
    return "sha256:" + digest.hexdigest()


def _median(values: list[float]) -> float | None:
    return float(np.median(values)) if values else None


def source_growth_trust(result: Result) -> dict[str, Any] | None:
    """The source run's growth-rate trust, as the region page prints it.

    ``{status, line, calibration_blocked, path_speed_shown}``, copied from
    ``result.qc["trust"]["growth_rate"]``; nothing is decided here. A result
    written before ``qc.trust`` existed gives None, and the page keeps its
    older flag-count sentence. A block of the wrong shape gives the status
    ``"unreadable"`` and no number is shown, by the rule the tracking page and
    the gallery apply (:func:`mtrack.gallery.read_trust_block`).
    ``calibration_blocked`` is true when a blocking reason names the
    calibration; the page then shows path speeds in px/frame.
    ``path_speed_shown`` is false beside a rate withheld for any reason but its
    calibration, or an unreadable block (:func:`mtrack.gallery._path_speed_shown`);
    the page then prints no regional path-speed median. The region
    report itself (``mtrack.regions.v1``) does not carry this: it is page data
    only.
    """
    from .gallery import UNREADABLE, _path_speed_shown, read_trust_block, unreadable_line

    qc = result.qc if isinstance(getattr(result, "qc", None), Mapping) else {}
    state, block, problem = read_trust_block(dict(qc))
    if state == "absent":
        return None
    if block is None:
        return {"status": UNREADABLE, "line": unreadable_line(problem)[:1000],
                "calibration_blocked": False, "path_speed_shown": False}
    entry = block["growth_rate"]
    calibration = any(
        isinstance(reason, Mapping) and reason.get("source") == "calibration"
        for quantity in ("growth_rate", "event_rates")
        for reason in block[quantity].get("blocking") or []
    )
    return {"status": entry["status"], "line": entry["line"][:1000],
            "calibration_blocked": calibration,
            "path_speed_shown": _path_speed_shown({"qc": dict(qc)})}


def assign_regions(
    result: Result, labels: Any, *, names: Mapping[int, str] | None = None,
    provenance: dict[str, Any] | None = None,
    temporal_identity_confirmed: bool = False,
    check_orientation: bool = True,
) -> dict[str, Any]:
    """Group observed detector centroids by already registered object labels.

    ``check_orientation`` False skips the swapped-axes check, for labels mtrack drew
    itself from named parts or y,x polygons, which cannot be transposed.

    Entire cross-region/mixed tracks are excluded from regional measurements.
    Existing result measurements and QC are reused; this function never reruns
    detection, linking, dynamics, or model inference, and never mutates result.
    """
    if not isinstance(result, Result):
        raise ValueError("result must be an mtrack Result")
    if not isinstance(temporal_identity_confirmed, bool):
        raise ValueError("temporal_identity_confirmed must be a boolean")
    if isinstance(labels, RegionLabels):
        array = _integer_labels(labels.labels)
        ambiguous = labels.ambiguous
        adapter = _json_object(labels.provenance, "mask provenance")
    else:
        array = _integer_labels(labels)
        ambiguous = np.zeros(array.shape, dtype=bool)
        adapter = {}
    if array.ndim == 3 and not temporal_identity_confirmed:
        raise ValueError("TYX labels require temporal_identity_confirmed=True; framewise IDs are not tracks")
    dimensions = tuple(_safe_whole_number(getattr(result.source, name), name)
                       for name in ("n_frames", "height_px", "width_px"))
    if any(n <= 0 for n in dimensions):
        raise ValueError("result source must declare positive frame, height and width dimensions")
    if array.shape != (dimensions if array.ndim == 3 else dimensions[1:]):
        raise ValueError("labels shape must match result source YX or TYX dimensions")
    # The serializer validates all tables and withholds uncalibrated physical
    # quantities. A shallow Result copy isolates its only side effect: result_id.
    from .io import result_to_dict
    source = result_to_dict(copy(result), include_detections=False)
    height, width = dimensions[1:]
    params = source.get("params") if isinstance(source.get("params"), dict) else {}
    load = params.get("load") if isinstance(params.get("load"), dict) else {}
    # A region-restricted result analysed only part of the field. Each region
    # records the share of its label pixels inside that area, so a region
    # outside it reads as not analysed rather than as empty.
    roi_record = params.get("roi") if isinstance(params.get("roi"), dict) else None
    analysed = None
    if roi_record is not None:
        from .types import AnalysisRegion
        grid_y, grid_x = np.mgrid[0:height, 0:width]
        analysed = AnalysisRegion.from_record(roi_record).contains(
            grid_y.ravel(), grid_x.ravel()).reshape(height, width)
    # Validate original coordinates too: rounding must not rescue invalid input.
    for point in result.points.to_dict(orient="records"):
        if not (0 <= point["frame"] < dimensions[0]
                and 0 <= point["y_px"] < height and 0 <= point["x_px"] < width):
            raise ValueError("track point coordinates/frame lie outside result source dimensions")
    # A label image saved with x and y swapped passes the shape check on a
    # square movie and silently moves comets between cells.
    from .interop import check_labels_against_points
    observed = result.points
    if "gap" in observed:
        observed = observed[~observed["gap"].to_numpy(dtype=bool)]
    if check_orientation:
        check_labels_against_points(
            array, observed["frame"].to_numpy(), observed["y_px"].to_numpy(),
            observed["x_px"].to_numpy(),
        )
    region_ids = [int(n) for n in np.unique(array) if n > 0]
    region_names: dict[int, str] = {}
    if names is not None:
        if not isinstance(names, Mapping):
            raise ValueError("names must map integer region IDs to strings")
        for key, value in names.items():
            region_id = _safe_whole_number(key, "names region ID")
            if region_id not in region_ids or not isinstance(value, str):
                raise ValueError("names must use existing positive region IDs and string values")
            region_names[region_id] = value
    counters = ("n_observed_points", "n_assigned_points", "n_outside_points",
                "n_ambiguous_points", "n_boundary_points", "n_unassigned_points")
    points: list[dict[str, Any]] = []
    tracks: list[dict[str, Any]] = []
    measurements: dict[int, dict[str, Any]] = {}
    total_gaps = 0
    for track in source["tracks"]:
        counts = dict.fromkeys(counters, 0)
        membership_counts: dict[int, int] = {}
        gaps = 0
        for point in track["points"]:
            if point["gap"]:
                gaps += 1
                continue
            frame = point["frame"]
            # Canonical rounding can produce a coordinate equal to H or W at
            # the outermost edge. Original coordinates were checked above.
            y = min(int(np.floor(point["y_px"] + .5)), height - 1)
            x = min(int(np.floor(point["x_px"] + .5)), width - 1)
            plane = array[frame] if array.ndim == 3 else array
            ambiguous_plane = ambiguous[frame] if array.ndim == 3 else ambiguous
            is_ambiguous = bool(ambiguous_plane[y, x])
            region_id = int(plane[y, x]) or None
            membership = "ambiguous" if is_ambiguous else ("inside" if region_id else "outside")
            boundary = False
            if region_id is not None:
                boundary = any(
                    yy < 0 or yy >= height or xx < 0 or xx >= width
                    or plane[yy, xx] != region_id or ambiguous_plane[yy, xx]
                    for yy, xx in ((y-1, x), (y+1, x), (y, x-1), (y, x+1))
                )
                membership_counts[region_id] = membership_counts.get(region_id, 0) + 1
            counts["n_observed_points"] += 1
            counts["n_assigned_points"] += int(region_id is not None)
            counts["n_unassigned_points"] += int(region_id is None)
            counts["n_outside_points"] += int(membership == "outside")
            counts["n_ambiguous_points"] += int(is_ambiguous)
            counts["n_boundary_points"] += int(boundary)
            points.append({"track_id": track["id"], "frame": frame,
                           "det_id": point["det_id"], "y_px": point["y_px"],
                           "x_px": point["x_px"], "sample_y_px": y, "sample_x_px": x,
                           "region_id": region_id, "membership": membership,
                           "boundary": bool(boundary)})
        ids = sorted(membership_counts)
        status = ("no_observations" if not counts["n_observed_points"] else
                  "crossing" if len(ids) > 1 else "unassigned" if not ids else
                  "mixed" if counts["n_unassigned_points"] else "stable")
        tracks.append({"track_id": track["id"], "status": status,
                       "stable_region_id": ids[0] if status == "stable" else None,
                       "region_ids": ids, "region_point_counts": [
                           {"region_id": rid, "n_points": membership_counts[rid]} for rid in ids],
                       "source_track_status": track.get("status", "unreviewed"),
                       "n_gap_points": gaps, **counts})
        measurements[track["id"]] = track
        total_gaps += gaps
    unreliable = set(source["qc"].get("path_speed_unreliable_track_ids", []))
    regions = []
    for region_id in region_ids:
        touching = [t for t in tracks if region_id in t["region_ids"]]
        stable = [t for t in touching if t["stable_region_id"] == region_id]
        eligible = [t for t in stable if t["source_track_status"] != "rejected"]
        raw_speeds, speeds, growth, growth_tracks = [], [], [], set()
        for record in eligible:
            tid = record["track_id"]
            track = measurements[tid]
            speed = track.get("mean_speed_um_min")
            if speed is not None:
                raw_speeds.append(speed)
                if tid not in unreliable:
                    speeds.append(speed)
            for segment in track.get("segments", []):
                if (segment["kind"] == "growth" and not segment.get("backward", False)
                        # Only the segments the growth rate counts.
                        and segment.get("counts_for_growth_rate", True) is not False
                        and segment["speed_um_min"] is not None):
                    growth.append(segment["speed_um_min"])
                    growth_tracks.add(tid)
        region_points = [p for p in points if p["region_id"] == region_id]
        analysed_fraction = 1.0
        if analysed is not None:
            region_pixels = array == region_id
            analysed_fraction = float(np.count_nonzero(region_pixels & analysed)
                                      / np.count_nonzero(region_pixels))
        regions.append({
            "region_id": region_id, "name": region_names.get(region_id, f"Region {region_id}"),
            "n_observed_points": len(region_points),
            "n_boundary_points": sum(p["boundary"] for p in region_points),
            "touching_track_ids": [t["track_id"] for t in touching],
            "stable_track_ids": [t["track_id"] for t in stable],
            "measurement_track_ids": [t["track_id"] for t in eligible],
            "n_mixed_or_crossing_tracks": sum(t["status"] != "stable" for t in touching),
            "fraction_in_analysis_region": analysed_fraction,
            "raw_median_path_speed_um_min": _median(raw_speeds),
            "median_path_speed_um_min": _median(speeds),
            "n_path_speed_tracks": len(speeds),
            "n_path_speed_tracks_excluded": len(raw_speeds) - len(speeds),
            "path_speed_qc_applied": "path_speed_unreliable_track_ids" in source["qc"],
            "growth_rate_um_min": {"median": _median(growth),
                "iqr": [float(n) for n in np.percentile(growth, [25, 75])] if growth else None,
                "n": len(growth), "n_tracks_contributing": len(growth_tracks)},
        })
    indices = load.get("source_frame_indices")
    plane_source_frames = (
        [int(n) for n in indices]
        if array.ndim == 3 and isinstance(indices, list) and len(indices) == array.shape[0]
        else None
    )
    report: dict[str, Any] = {
        "schema": SCHEMA_REGIONS, "source_result_id": source["result_id"],
        "source": source["source"],
        "labels": {"axes": "TYX" if array.ndim == 3 else "YX", "shape": list(array.shape),
                   "sha256": _label_digest(array, ambiguous), "region_ids": region_ids,
                   "temporal_identity_confirmed": temporal_identity_confirmed,
                   "n_ambiguous_pixels": int(np.count_nonzero(ambiguous)),
                   "overlap_policy": adapter.get("overlap_policy", "explicit_integer_labels"),
                   # Plane k of a TYX stack is analysed frame k; this names its
                   # source frame when the result recorded the mapping.
                   "plane_source_frames": plane_source_frames,
                   "source_frame_range": load.get("frame_range")},
        "analysis_region": (None if roi_record is None else
                            {"roi": roi_record, **((source.get("summary") or {}).get("analysis_region") or {})}),
        "coordinate_convention": {
            "order": "yx", "index_base": 0, "coordinate_source": "detector_centroid",
            "sampling": "nearest_pixel_center_half_ties_up_clamped_at_image_edge",
            "coordinate_precision": "mtrack.result.v1_four_decimal_px",
            "boundary": "four_connected_label_change_ambiguity_or_image_exterior",
        },
        "provenance": _json_object(provenance, "provenance"), "mask_adapter": adapter,
        "points": points, "tracks": tracks, "regions": regions,
        "summary": {"n_points": len(points) + total_gaps, "n_gap_points": total_gaps,
                    "n_tracks": len(tracks), "n_regions": len(regions),
                    **{key: sum(t[key] for t in tracks) for key in counters},
                    "track_status_counts": {status: sum(t["status"] == status for t in tracks)
                        for status in ("stable", "crossing", "mixed", "unassigned", "no_observations")}},
        "source_flags": source["qc"].get("flags", []),
        "limitations": [
            "Segmentation accuracy, registration and biological identity are not validated by membership assignment.",
            "Time-varying labels require caller-confirmed stable object identity; framewise instances are not cell tracks.",
            "Membership samples observed centroids only; gaps and motion between observations are not assigned.",
            "Boundary points remain assigned with an explicit boundary flag; model confidence is not a calibrated membership probability.",
            "Regional measurements reuse stable non-rejected whole tracks; crossing and mixed tracks contribute no whole-track rates.",
            "Source calibration, tracking, QC and marker limitations apply; EB comets report growth only, and comet loss is not proof of catastrophe.",
        ],
    }
    if roi_record is not None:
        report["limitations"].append(
            "Tracking analysed only the region of interest in analysis_region. A label region "
            "outside it has no observed points because it was not analysed; "
            "fraction_in_analysis_region gives the share of each region's pixels inside it.")
    report["report_id"] = _digest(report)
    return report


# --------------------------------------------------------------------------
# Command line: ``python -m mtrack.regions``
#
# Brings an externally produced label image into an existing tracking result
# without running any model. It is the analysis behind the connector's
# ``mt_regions`` tool and is equally usable from a terminal or a cell.
# --------------------------------------------------------------------------

#: How the label image was produced and checked. Recorded verbatim.
REVIEW_STATUSES = ("unreviewed", "reviewed", "corrected", "manual")

#: The limits every regions run states, in the same words wherever they appear.
CLI_LIMITS = (
    "Masks are spatial context only: membership samples the tracker's own "
    "detector coordinates, and mask centroids never replace comet coordinates.",
    "Regions from one field of view are descriptive groups, not biological "
    "replicates; aggregate per cell and per replicate before any test.",
    "TYX labels count as tracked cells only when a video segmenter or cell "
    "tracker preserved identities and the caller confirmed it.",
    "Overlapping masks leave the shared pixels ambiguous; points there are "
    "assigned to no region.",
)

_CONTRACT_DECIMALS = 6


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def _read_tracking_result(path: Path) -> tuple[Result, str]:
    """Read a result from an ``mtrack.result.v1`` or ``mtrack.viewer.v1`` file.

    A bundle's embedded result is validated by the same reader as a result
    file. A display bundle that strided frames carries remapped frame indices,
    which would assign points to the wrong label planes, so it is refused.
    """
    import tempfile
    from .io import _load_json_file, describe_document_schema, read_result
    from .types import SCHEMA_RESULT, SCHEMA_VIEWER

    document = _load_json_file(path, label="tracking input", reject_nonfinite=False)
    schema = document.get("schema") if isinstance(document, dict) else None
    if schema == SCHEMA_RESULT:
        return read_result(path), SCHEMA_RESULT
    if schema != SCHEMA_VIEWER:
        raise ValueError(
            f"--result must be an {SCHEMA_RESULT} or {SCHEMA_VIEWER} document; "
            f"{path.name} declares schema {describe_document_schema(document)}"
        )
    embedded = document.get("result")
    if not isinstance(embedded, dict):
        raise ValueError(f"{path.name} is a viewer bundle with no embedded result")
    params = embedded.get("params")
    viewer = params.get("viewer") if isinstance(params, dict) else None
    stride = viewer.get("frame_stride", 1) if isinstance(viewer, dict) else 1
    if stride != 1:
        raise ValueError(
            f"{path.name} is a display bundle that keeps every {stride}th frame, so its "
            "frame indices are remapped. Pass the full-resolution mtrack.result.v1 "
            "written by the same run instead."
        )
    with tempfile.TemporaryDirectory(prefix="mtrack-regions-") as scratch:
        extracted = Path(scratch) / "result.json"
        extracted.write_text(
            json.dumps(embedded, allow_nan=False, ensure_ascii=False), encoding="utf-8"
        )
        return read_result(extracted), SCHEMA_VIEWER


def _refuse_drift_corrected(result: Result) -> None:
    preprocess = result.params.get("preprocess") if isinstance(result.params, dict) else None
    drift = preprocess.get("drift") if isinstance(preprocess, dict) else None
    if isinstance(drift, dict) and drift.get("applied") is True:
        raise ValueError(
            "this result was tracked on drift-corrected frames, so its coordinates are "
            "not source-pixel coordinates and a label image drawn on the source movie "
            "would not line up. Re-track without correct_drift, or register the labels "
            "to the corrected frames in a visible Python cell and call "
            "mtrack.regions.assign_regions directly."
        )


def _movie_for_result(path: Path, result: Result):
    """Reload the movie exactly as the result loaded it, or refuse.

    The result rounds calibration to six decimals while the loader keeps the
    file's full value, so metadata axes are compared at that precision. After
    the comparison the movie carries the result's calibration, which is what
    every measurement in the result used.
    """
    from .io import load_movie, refuse_other_replayed_image, replay_series
    from .types import Movie

    source = result.source
    if source.z_reduction is None and not source.filename:
        raise ValueError(
            "this result records no source file, so it was tracked from an in-memory "
            "array (mtrack synth tracks this way) and the movie cannot be reloaded the "
            "way it was tracked. Track the movie file with mtrack track and pass that result"
        )
    if source.z_reduction is None:
        raise ValueError(
            "the result predates Z-reduction provenance, so the movie cannot be "
            "reloaded the same way; re-track it first"
        )
    load = result.params.get("load") if isinstance(result.params, dict) else None
    load = load if isinstance(load, dict) else {}
    frame_range = load.get("frame_range")
    kwargs: dict[str, Any] = {
        "channel": int(source.channel),
        "z": source.z_reduction,
        "axes": source.axes_override,
    }
    if frame_range is not None:
        kwargs["frame_range"] = tuple(frame_range)
    kwargs["series"] = replay_series(load)
    movie = load_movie(path, **kwargs)
    refuse_other_replayed_image(movie, source, load)
    for axis, value, axis_source in (
        ("pixel size", "pixel_size_um", "pixel_size_source"),
        ("frame interval", "frame_interval_s", "frame_interval_source"),
    ):
        recorded = getattr(result.calib, axis_source)
        if recorded != "metadata":
            continue  # user-supplied or assumed in the result; nothing to compare
        loaded = getattr(movie.calib, value)
        if (getattr(movie.calib, axis_source) != "metadata"
                or round(float(loaded), _CONTRACT_DECIMALS)
                != round(float(getattr(result.calib, value)), _CONTRACT_DECIMALS)):
            raise ValueError(
                f"the movie's {axis} metadata ({loaded}) does not match the result's "
                f"{getattr(result.calib, value)}; this is not the movie that produced it"
            )
    return Movie(frames=movie.frames, calib=copy(result.calib), meta=movie.meta)


def _check_destination(path: Path, label: str, suffix: str, overwrite: bool) -> Path:
    if path.suffix.lower() != suffix:
        raise ValueError(f"{label} must end in {suffix}; received {path.name}")
    if not path.parent.is_dir():
        raise ValueError(f"{label}'s parent directory does not exist: {path.parent}")
    if path.is_symlink():
        raise ValueError(f"{label} is a symbolic link; name the destination directly: {path}")
    if path.exists() and not overwrite:
        raise FileExistsError(f"{label} already exists: {path}. Pass --overwrite to replace it.")
    return path


def _same_file(left: Path, right: Path) -> bool:
    try:
        return left.exists() and right.exists() and left.samefile(right)
    except OSError:
        return False


def _build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m mtrack.regions",
        description=(
            "Assign an existing tracking result's observed points to regions from an "
            "integer label image produced by another tool (micro-SAM, InstanSeg, "
            "Cellpose, SAM 2.1, or manual annotation), or to named parts of the image or "
            "polygons, and write mtrack.regions.v1 with each region's growth rate and comet "
            "disappearance rate, a picture of where comets disappear, and the endings as CSV. "
            "With no region given it compares distance bands from the cell body (with --movie) "
            "or the four quarters. No segmentation model runs here."
        ),
    )
    parser.add_argument("--result", required=True,
                        help="mtrack.result.v1 JSON or mtrack.viewer.v1 bundle from the tracking run")
    parser.add_argument("--labels",
                        help="integer label image (.tif, .tiff or .npy): 0 is outside, positive "
                             "integers are regions; YX, or TYX with one plane per analysed frame, "
                             "in the tracked movie's pixel coordinates")
    parser.add_argument("--part", action="append", default=[], metavar="NAME",
                        help="a named part of the image instead of a label image: left, right, "
                             "top, bottom, upper left, upper right, lower left, lower right, "
                             "centre; with --movie also cell body, near the cell body, middle of "
                             "the processes, far from the cell body. Repeat for several; parts "
                             "must not overlap")
    parser.add_argument("--region", action="append", default=[], metavar="NAME=Y,X;Y,X;Y,X",
                        help="a polygon in pixels (y,x vertices separated by ';'), optionally "
                             "named with NAME=. Repeat for several")
    parser.add_argument("--roi-file", metavar="RoiSet.zip|AREA.roi",
                        help="areas drawn in ImageJ or Fiji; use instead of --labels, "
                             "--part or --region")
    parser.add_argument("--picture",
                        help="write the regions picture (PNG) here; default: beside --output, "
                             "same name with .png")
    parser.add_argument("--output", required=True, help="write the mtrack.regions.v1 JSON here")
    parser.add_argument("--movie",
                        help="the source movie the result was tracked from; required for --html-output")
    parser.add_argument("--html-output",
                        help="also write the offline cell-context HTML workbench here")
    parser.add_argument("--imagej-rois", metavar="FILE.zip",
                        help="also export the measured YX regions to a Fiji ROI Manager ZIP")
    parser.add_argument("--model",
                        help="segmentation model or method that produced the labels, e.g. "
                             "'Cellpose-SAM' or 'manual annotation'; required with --labels")
    parser.add_argument("--checkpoint", help="checkpoint name, revision or version")
    parser.add_argument("--input-channel", help="image channel the segmentation used")
    parser.add_argument("--review-status", choices=REVIEW_STATUSES,
                        help="unreviewed model output, reviewed (accepted unchanged), "
                             "corrected (edited by a person), or manual annotation")
    parser.add_argument("--note", help="free-text provenance note (prompts, transforms, frame mapping)")
    parser.add_argument("--temporal-identity-confirmed", action="store_true",
                        help="TYX labels keep the same ID for the same cell in every frame")
    parser.add_argument("--title", default="Regions", help="title of the regions page")
    parser.add_argument("--theme", choices=("light", "dark", "auto"), default="light",
                        help="page theme of the HTML workbench (default light); dark is the neutral "
                             "dark theme, auto follows the reader's colour-scheme setting, and the "
                             "imagery sits on a black matte in every theme")
    parser.add_argument("--overwrite", action="store_true", help="replace existing outputs")
    return parser


def _parse_polygon(text: str, index: int) -> tuple[str, list[tuple[float, float]]]:
    """``NAME=Y,X;Y,X;Y,X`` or ``Y,X;Y,X;Y,X`` as (name, vertices)."""
    name, _sep, body = text.rpartition("=")
    name = name.strip() or f"Region {index}"
    vertices = []
    for pair in body.replace(" ", "").strip(";").split(";"):
        try:
            y, x = (float(v) for v in pair.split(","))
        except ValueError:
            raise ValueError(
                f"--region {text!r}: write each vertex as y,x in pixels, separated by ';', "
                "for example 'lower left=256,0;511,0;511,255;256,255'") from None
        vertices.append((y, x))
    if len(vertices) < 3:
        raise ValueError(f"--region {text!r}: a polygon needs at least three y,x vertices")
    return name, vertices


def _generate_labels(args, result, movie, output: Path) -> dict[str, Any]:
    """Labels from --part and --region, or the automatic division, written as a TIFF.

    The file sits beside --output (same name, ``-labels.tif``) so the record binds
    to it by SHA-256 like any label image, and it can be reused.
    """
    import tifffile

    from . import events

    shape = (int(result.source.height_px), int(result.source.width_px))
    zones = None
    body_reason = None
    wants_body = any(events.canonical_part(p) in events.BODY_PARTS for p in args.part)
    automatic = not (args.part or args.region or args.roi_file)
    if wants_body or automatic:
        if movie is None:
            body_reason = "no movie was given to outline the cell"
        else:
            found = events.cell_body_zones(movie.frames, float(result.calib.pixel_size_um))
            zones = found["zones"] or None
            body_reason = None if zones else (found.get("reason") or "no cell body was found")
    if automatic:
        if zones and len(zones) == len(events.BODY_PARTS):
            parts, division = list(events.BODY_PARTS), "distance from the cell body"
        else:
            parts, division = list(events.QUARTERS), "quarters"
    else:
        parts, division = list(args.part), "named parts and polygons"
    polygons = [_parse_polygon(text, i) for i, text in enumerate(args.region, start=len(parts) + 1)]
    roi_note = None
    area_masks = ()
    if args.roi_file:
        from .imagej import area_rois, require_channel, roi_mask

        if ((result.params.get("load") or {}).get("pixel_resample")):
            raise ValueError("--roi-file uses the original pixel grid. Draw areas on the "
                             "square-pixel image used for tracking.")
        rois, roi_note = area_rois(args.roi_file)
        for roi in rois:
            require_channel(roi.channel, result.source.channel, f"ImageJ ROI {roi.entry!r}",
                            input_name="--channel when tracking, then use that result")
        area_masks = ((roi.name or f"ROI {index}", roi_mask(roi, shape))
                      for index, roi in enumerate(rois, 1))
        division = "ImageJ ROIs"
    labels, names = events.part_labels(shape, parts, polygons, body_zones=zones,
                                       area_masks=area_masks)
    labels_path = output.with_name(output.stem + "-labels.tif")
    if labels_path.is_symlink():
        raise ValueError(f"{labels_path} is a symbolic link; name the destination directly.")
    if labels_path.exists() and not args.overwrite:
        raise FileExistsError(f"{labels_path} exists; pass --overwrite to replace it")
    # Written beside the record and swapped in whole, so a link made meanwhile is replaced, not followed.
    import io as _io

    from .io import _atomic_write_bytes
    buffer = _io.BytesIO()
    tifffile.imwrite(buffer, labels.astype(np.uint16))
    _atomic_write_bytes(labels_path, buffer.getvalue())
    described = "; ".join(names[i] for i in sorted(names))
    return {"path": labels_path, "names": names, "division": division, "roi_note": roi_note,
            "body_reason": body_reason,
            "model": f"mtrack named regions ({division}): {described}"[:200]}


def _run(args) -> int:
    result_path = Path(args.result).expanduser()
    movie_path = Path(args.movie).expanduser() if args.movie else None
    output = _check_destination(Path(args.output).expanduser(), "--output", ".json", args.overwrite)
    imagej_output = (
        _check_destination(Path(args.imagej_rois).expanduser(), "--imagej-rois", ".zip", args.overwrite)
        if args.imagej_rois else None
    )
    generated = None
    preloaded = None
    movie = None
    if args.roi_file:
        if args.labels is not None or args.part or args.region:
            raise ValueError("--roi-file replaces --labels, --part and --region; pass one")
        roi_path = Path(args.roi_file).expanduser()
        destinations = [output, output.with_name(output.stem + "-labels.tif"),
                        output.with_name(output.stem + "-endings.csv"),
                        Path(args.picture).expanduser() if args.picture else output.with_suffix(".png")]
        if args.html_output:
            destinations.append(Path(args.html_output).expanduser())
        if imagej_output is not None:
            destinations.append(imagej_output)
        if any(_same_file(path, roi_path) for path in destinations):
            raise ValueError("an output is the same file as --roi-file; it would be overwritten")
    if args.labels is not None:
        if args.part or args.region:
            raise ValueError("give either --labels or --part/--region, not both")
        if not args.model or not args.review_status:
            raise ValueError("--labels needs --model (what made the labels) and --review-status")
    else:
        if not result_path.is_file():
            raise FileNotFoundError(f"--result is not a readable file: {result_path}")
        if movie_path is not None and not movie_path.is_file():
            raise FileNotFoundError(f"--movie is not a readable file: {movie_path}")
        preloaded = _read_tracking_result(result_path)
        _refuse_drift_corrected(preloaded[0])
        if movie_path is not None:
            movie = _movie_for_result(movie_path, preloaded[0])
        generated = _generate_labels(args, preloaded[0], movie, output)
        args.labels = str(generated["path"])
        args.model = args.model or ("ImageJ ROI Manager" if args.roi_file else generated["model"])
        # mtrack drew these regions and no person has reviewed them yet.
        args.review_status = args.review_status or ("manual" if args.roi_file else "unreviewed")
    labels_path = Path(args.labels).expanduser()
    html_output = (
        _check_destination(Path(args.html_output).expanduser(), "--html-output", ".html", args.overwrite)
        if args.html_output else None
    )
    if html_output is not None and movie_path is None:
        raise ValueError("--html-output needs --movie: the workbench draws the source frames")
    inputs = [("--result", result_path), ("--labels", labels_path)]
    if movie_path is not None:
        inputs.append(("--movie", movie_path))
    for label, path in inputs:
        if not path.is_file():
            raise FileNotFoundError(f"{label} is not a readable file: {path}")
    destinations = [("--output", output)] + ([("--html-output", html_output)] if html_output else [])
    if imagej_output is not None:
        destinations.append(("--imagej-rois", imagej_output))
    for out_label, out_path in destinations:
        for in_label, in_path in inputs:
            if _same_file(out_path, in_path):
                raise ValueError(f"{out_label} is the same file as {in_label}; it would be overwritten")
    if html_output is not None and _same_file(output, html_output):
        raise ValueError("--output and --html-output are the same file")
    if html_output is not None and output.resolve() == html_output.resolve():
        raise ValueError("--output and --html-output are the same file")

    result, result_schema = preloaded or _read_tracking_result(result_path)
    _refuse_drift_corrected(result)
    expected =(result.source.n_frames, result.source.height_px, result.source.width_px)
    try:
        labels = load_region_labels(labels_path, expected_shape=expected)
    except ValueError as exc:
        if "pickle" in str(exc).lower() or "object array" in str(exc).lower():
            raise ValueError(
                f"{labels_path.name} holds pickled Python objects, which mtrack never loads. A "
                "Cellpose _seg.npy is a pickled dict: in a visible cell, read it with "
                "numpy.load(path, allow_pickle=True).item()['masks'] only if you trust the file, "
                "then save that integer array with tifffile.imwrite('labels.tif', masks)"
            ) from exc
        raise
    axes = "TYX" if labels.ndim == 3 else "YX"
    if imagej_output is not None and axes != "YX":
        raise ValueError("--imagej-rois needs a fixed YX region label image. Export one frame's labels first.")
    if axes == "TYX" and not args.temporal_identity_confirmed:
        raise ValueError(
            "the label image is TYX, but --temporal-identity-confirmed was not given. Pass it "
            "only when a video segmenter or cell tracker kept each cell's ID across frames; "
            "otherwise export one YX label image (a fixed spatial partition)"
        )
    complaint = _label_shape_complaint(labels.shape, expected)
    if complaint is not None:
        raise ValueError(complaint)
    provenance = {
        "model": args.model,
        "checkpoint": args.checkpoint,
        "input_channel": args.input_channel,
        "review_status": args.review_status,
        "note": args.note,
        "label_file": {
            "filename": labels_path.name,
            "sha256": _file_sha256(labels_path),
            "dtype": str(labels.dtype),
            "axes": axes,
            "shape": [int(n) for n in labels.shape],
        },
        "tracking_input": {
            "filename": result_path.name,
            "schema": result_schema,
            "sha256": _file_sha256(result_path),
        },
        "assigned_by": "python -m mtrack.regions",
    }
    confirmed = bool(args.temporal_identity_confirmed)
    names = generated["names"] if generated is not None else None
    if generated is not None:
        provenance["generated_by"] = generated["division"]
    report = assign_regions(result, labels, names=names, provenance=provenance,
                            temporal_identity_confirmed=confirmed,
                            check_orientation=generated is None)
    picture_path = (Path(args.picture).expanduser() if args.picture
                    else output.with_suffix(".png"))
    if picture_path.suffix.lower() != ".png":
        raise ValueError("--picture must end in .png")
    endings_path = output.with_name(output.stem + "-endings.csv")
    for path in (picture_path, endings_path):
        if imagej_output is not None and _same_file(path, imagej_output):
            raise ValueError("--imagej-rois would overwrite another regions output")
        if path.is_symlink():
            raise ValueError(f"{path} is a symbolic link; name the destination directly.")
        if path.exists() and not args.overwrite and not _same_file(path, labels_path):
            raise FileExistsError(f"{path} exists; pass --overwrite to replace it")
    if movie is None and movie_path is not None:
        movie = _movie_for_result(movie_path, result)
    add_disappearance(report, result, labels, names, generated=generated)
    written = []
    if html_output is not None:
        from . import region_viewer
        region_viewer.write_html(result, labels, html_output, movie=movie, names=names,
                                 provenance=provenance, title=args.title,
                                 temporal_identity_confirmed=confirmed, theme=args.theme,
                                 disappearance=report.get("disappearance"))
        written.append(html_output)
    files = write_event_files(report, result, labels, picture_path, endings_path,
                              movie_frames=None if movie is None else movie.frames)
    # File names only: the record carries no folder of the machine that wrote it.
    report["files"] = {
        "picture": Path(files["picture"]).name if files.get("picture") else None,
        "endings_csv": Path(files["endings_csv"]).name if files.get("endings_csv") else None,
        "labels": labels_path.name if generated else None,
    }
    from .io import _atomic_write_bytes
    if imagej_output is not None:
        from .imagej import write_region_roi_set

        write_region_roi_set(imagej_output, labels, names)
        written.append(imagej_output)
    payload = json.dumps(report, indent=2, allow_nan=False, ensure_ascii=False) + "\n"
    _atomic_write_bytes(output, payload.encode("utf-8"))
    written.insert(0, output)
    written.extend(Path(p) for p in files.values() if p)
    disappearance = report.get("disappearance") or {}
    if disappearance.get("first_line"):
        print(disappearance["first_line"])
        for line in disappearance.get("lines", []) + disappearance.get("detail_lines", []):
            print(line)
    for path in written:
        print(f"wrote {path}")
    if generated and generated["roi_note"]:
        print(generated["roi_note"])
    print(json.dumps({
        "report_id": report["report_id"],
        "source_result_id": report["source_result_id"],
        "n_regions": report["summary"]["n_regions"],
        "n_tracks": report["summary"]["n_tracks"],
        "picture": files.get("picture"),
        "endings_csv": files.get("endings_csv"),
        "first_line": disappearance.get("first_line"),
    }, separators=(",", ":"), ensure_ascii=False))
    return 0


def _region_line(block: Mapping[str, Any], field_status: str | None = None) -> str:
    """One region's rate in a line: name, rate with interval, endings, minutes.

    The status is named only when it differs from ``field_status`` (the first
    line names the whole field's).
    """
    from .events import MIN_ENDINGS, _fmt_rate, _status_words

    name = block["name"][:1].upper() + block["name"][1:]
    status = "" if block["status"] == field_status else f"; {_status_words(block['status'])}"
    if "catastrophes" in block and block["status"] == "withheld":
        # Counts, never a frequency: the line says the frequency is withheld.
        why = str(block.get("reason") or "the source result withholds it").strip().rstrip(".")
        why = why[:1].lower() + why[1:]
        return (f"{name}: withheld, {why} ({block['catastrophes']} catastrophes, "
                f"{block['rescues']} rescues).")
    if "catastrophes" in block:
        cat = block.get("catastrophe_per_min")
        resc = block.get("rescue_per_min")
        return (f"{name}: {block['catastrophes']} catastrophes in {block['growth_time_min']:.1f} min of "
                f"growth ({_fmt_rate(cat)} per min), {block['rescues']} rescues in "
                f"{block['shrink_time_min']:.1f} min of shrinkage ({_fmt_rate(resc)} per min){status}.")
    if block["status"] == "withheld":
        endings = block["endings"]
        if block.get("upper_bound_per_min") is not None:
            return (f"{name}: withheld, only {endings} ending{'' if endings == 1 else 's'} in "
                    f"{block['growth_time_at_risk_min']:.1f} min of growth (a rate needs {MIN_ENDINGS}); "
                    f"below {_fmt_rate(block['upper_bound_per_min'])} per min (95% bound).")
        return f"{name}: withheld, {block['reason']}."
    lo, hi = block["ci95_per_min"] or (None, None)
    ci = f" (95% CI {_fmt_rate(lo)} to {_fmt_rate(hi)})" if lo is not None else ""
    return (f"{name}: {_fmt_rate(block['rate_per_min'])} per min{ci}, {block['endings']:,} endings in "
            f"{block['growth_time_at_risk_min']:.1f} min of growth{status}.")


def add_disappearance(report: dict[str, Any], result: Result, labels: Any,
                      names: Mapping[int, str] | None = None, *,
                      generated: Mapping[str, Any] | None = None) -> None:
    """Add the comet disappearance rate (or tip events) by region to a regions record.

    ``report["disappearance"]`` is :func:`mtrack.events.region_rates` plus
    ``lines`` (one per region, the rest and the whole field) and ``division``;
    each ``report["regions"][i]`` gains its own ``disappearance`` block. When
    the result holds no estimate, the block says why and no rate is given.
    """
    from . import events

    array = labels.labels if isinstance(labels, RegionLabels) else np.asarray(labels)
    ambiguous = labels.ambiguous if isinstance(labels, RegionLabels) else None
    region_names = {int(r["region_id"]): r["name"] for r in report["regions"]}
    if names:
        region_names.update({int(k): v for k, v in names.items()})
    by_body = generated is not None and generated.get("division") == "distance from the cell body"
    try:
        block = events.region_rates(
            result, array, region_names, ambiguous=ambiguous,
            rest_name="outside the traced cell outline" if by_body else "rest of the field",
            compare_within_regions=by_body)
    except ValueError as exc:
        report["disappearance"] = {"first_line": None, "unavailable": str(exc), "lines": [
            f"No disappearance rate by region: {exc}."]}
        return
    # The reply's lines come from events (short sentences); one line per region,
    # with its interval and growth time, is kept for the terminal and the record.
    field_status = block["whole_field"]["status"]
    detail = [_region_line(r, field_status) for r in block["regions"]]
    rest = block["rest"]
    if rest.get("intervals_at_risk", 0) or rest.get("catastrophes", 0) or rest.get("growth_time_min"):
        detail.append(_region_line(rest, field_status))
    detail.append(_region_line(block["whole_field"], field_status))
    block["detail_lines"] = detail
    block.setdefault("lines", [])
    if generated is not None:
        block["division"] = generated["division"]
        if generated.get("body_reason") and generated["division"] == "quarters":
            block["division_reason"] = f"Divided into quarters: {generated['body_reason']}."
    report["disappearance"] = block
    by_id = {int(r["region_id"]): r for r in block["regions"]}
    for region in report["regions"]:
        region["disappearance"] = by_id.get(int(region["region_id"]))


def write_event_files(report: Mapping[str, Any], result: Result, labels: Any, picture_path: Path,
                      endings_path: Path, *, movie_frames: Any = None) -> dict[str, str | None]:
    """Write the regions picture and the endings CSV; return their absolute paths."""
    import csv
    import io

    from . import events
    from .io import _atomic_write_bytes

    disappearance = report.get("disappearance") or {}
    if disappearance.get("first_line") is None:
        return {"picture": None, "endings_csv": None}
    array = labels.labels if isinstance(labels, RegionLabels) else np.asarray(labels)
    names = {int(r["region_id"]): r["name"] for r in report["regions"]}
    events.picture(result, array, names, disappearance, picture_path, movie_frames=movie_frames)
    table = events.comet_endings(result)
    frames = table["frame"].to_numpy()
    region = events._sample(array, frames, table["y_px"].to_numpy(), table["x_px"].to_numpy(),
                            labels.ambiguous if isinstance(labels, RegionLabels) else None)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([*events.COLUMNS, "region"])
    for row, rid in zip(table.itertuples(index=False), region):
        writer.writerow([row.track_id, row.frame, f"{row.time_s:.4f}", f"{row.y_px:.4f}",
                         f"{row.x_px:.4f}", row.kind, str(bool(row.at_field_edge)).lower(),
                         names.get(int(rid), "rest of the field")])
    _atomic_write_bytes(endings_path, buffer.getvalue().encode("utf-8"))
    return {"picture": str(picture_path.resolve()), "endings_csv": str(endings_path.resolve())}


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m mtrack.regions``. Returns a process exit code."""
    import sys

    from .cli import print_answer
    from .io import MovieAnswer

    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except MovieAnswer as answer:
        return print_answer(answer)
    except (FileExistsError, FileNotFoundError, NotImplementedError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # Run the canonical module, not this ``__main__`` copy, so RegionLabels and
    # every other class keep one identity when region_viewer imports them.
    import sys as _sys
    from mtrack.regions import main as _canonical_main

    _sys.exit(_canonical_main())

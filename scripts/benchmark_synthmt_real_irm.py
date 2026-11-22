#!/usr/bin/env python
"""Evaluate mtrack's static filament proposals on human-annotated real IRM.

This is intentionally a separate validation surface from ``benchmark.py`` and
``benchmark_real.py``:

* the inputs are single static frames of whole microtubules, not EB comets;
* no temporal linking, dynamics, or kymograph rate is run;
* ``mtrack.filaments.detect_filaments`` returns ridge components for review,
  not a crossing-resolving instance segmenter.

The command verifies a pinned 29 MB Parquet artifact, decodes all 66 annotated
images, runs the existing fixed detector defaults with dark-ridge polarity, and
reports three deliberately distinct metric families:

1. semantic union precision/recall/IoU over accepted ridge components;
2. component-to-instance SKIoU and precision/recall at a fixed 0.5 match;
3. tolerance-based centerline coverage for line-ROI proposal utility.

The second family is an *approximation*: a connected ridge component is not a
biological instance at crossings or in bundles.  The report carries that caveat
beside the number.  No label-derived threshold, postprocessing range, HPO,
learned model, or release gate is present.

Examples
--------
    .venv/bin/python scripts/fetch_synthmt_real_irm.py
    PYTHONPATH=python/src .venv/bin/python \
      scripts/benchmark_synthmt_real_irm.py --overlays
    PYTHONPATH=python/src .venv/bin/python \
      scripts/benchmark_synthmt_real_irm.py --smoke --overlays

Parquet decoding is validation-only and optional:

    .venv/bin/python -m pip install -e './python[synthmt-validation]'
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import sys
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi
from scipy.optimize import linear_sum_assignment
from skimage import measure, morphology
from skimage.draw import line

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON_SRC = REPO_ROOT / "python" / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(PYTHON_SRC) not in sys.path:
    sys.path.insert(0, str(PYTHON_SRC))

from mtrack import __version__ as MTRACK_VERSION  # noqa: E402
from mtrack import filaments  # noqa: E402
from scripts.fetch_synthmt_real_irm import (  # noqa: E402
    AcquisitionError,
    DEFAULT_MANIFEST,
    load_manifest,
    sha256_file,
    verify_artifact,
)

REPORT_TYPE = "synthmt_real_irm_static_filament_validation"
REPORT_VERSION = 1
DEFAULT_REPORT = REPO_ROOT / "out" / "synthmt_real_irm" / "report.json"
DEFAULT_OVERLAY_DIR = REPO_ROOT / "out" / "synthmt_real_irm" / "overlays"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class BenchmarkInputError(ValueError):
    """The pinned data cannot support the declared static-filament evaluation."""


def _json_ready(value: Any) -> Any:
    """Convert NumPy scalars and reject non-finite JSON extensions."""
    if isinstance(value, dict):
        return {str(k): _json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _relative_or_absolute(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        return str(path.resolve())


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _ordered_ids_digest(ids: Sequence[str]) -> str:
    return _sha256_bytes(("\n".join(ids) + "\n").encode("utf-8"))


def load_parquet_rows(
    path: Path, manifest: dict[str, Any]
) -> tuple[list[dict[str, Any]], str]:
    """Read the exact three-column HF Parquet schema with an optional dependency."""
    try:
        import pyarrow
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise BenchmarkInputError(
            "reading the SynthMT validation artifact needs optional pyarrow; "
            "install it with: .venv/bin/python -m pip install -e "
            "'./python[synthmt-validation]'"
        ) from exc

    parquet = pq.ParquetFile(path)
    expected_columns = list(manifest["dataset"]["columns"])
    observed_columns = list(parquet.schema_arrow.names)
    if observed_columns != expected_columns:
        raise BenchmarkInputError(
            f"{path}: expected columns {expected_columns}, found {observed_columns}"
        )
    expected_rows = int(manifest["dataset"]["rows"])
    if parquet.metadata.num_rows != expected_rows:
        raise BenchmarkInputError(
            f"{path}: expected {expected_rows} rows, found "
            f"{parquet.metadata.num_rows}"
        )
    rows = parquet.read().to_pylist()
    if len(rows) != expected_rows:
        raise BenchmarkInputError(
            f"{path}: metadata says {expected_rows} rows but decoded {len(rows)}"
        )
    ids = [row.get("id") for row in rows]
    if not all(isinstance(value, str) and value for value in ids):
        raise BenchmarkInputError(f"{path}: every row needs a non-empty string id")
    if len(set(ids)) != len(ids):
        raise BenchmarkInputError(f"{path}: duplicate row ids")
    observed_ids_digest = _ordered_ids_digest(ids)
    expected_ids_digest = manifest["dataset"]["ordered_ids_sha256"]
    if observed_ids_digest != expected_ids_digest:
        raise BenchmarkInputError(
            f"{path}: ordered id digest mismatch; expected {expected_ids_digest}, "
            f"found {observed_ids_digest}"
        )
    return rows, str(pyarrow.__version__)


def _decode_png(blob: Any, *, where: str, mode: str) -> np.ndarray:
    if not isinstance(blob, (bytes, bytearray)) or not blob.startswith(_PNG_MAGIC):
        raise BenchmarkInputError(f"{where}: expected embedded PNG bytes")
    try:
        with Image.open(BytesIO(blob)) as image:
            image.load()
            converted = image.convert(mode)
            return np.asarray(converted).copy()
    except Exception as exc:  # noqa: BLE001 - Pillow has format-specific errors
        raise BenchmarkInputError(f"{where}: cannot decode PNG: {exc}") from exc


def decode_row(
    row: dict[str, Any], manifest: dict[str, Any]
) -> tuple[str, np.ndarray, np.ndarray]:
    """Decode one HF row and enforce image/mask integrity before scoring."""
    row_id = row.get("id")
    if not isinstance(row_id, str) or not row_id:
        raise BenchmarkInputError("row id must be a non-empty string")
    image_field = row.get("image")
    mask_field = row.get("mask")
    if not isinstance(image_field, dict):
        raise BenchmarkInputError(f"{row_id}: image must be a struct")
    if image_field.get("path") is not None:
        raise BenchmarkInputError(f"{row_id}: image.path must be null for pinned bytes")
    if not isinstance(mask_field, list) or not mask_field:
        raise BenchmarkInputError(f"{row_id}: mask must be a non-empty list")

    rgb = _decode_png(image_field.get("bytes"), where=f"{row_id}.image", mode="RGB")
    expected_shape = tuple(int(v) for v in manifest["dataset"]["shape_yx"])
    if rgb.shape != (*expected_shape, 3):
        raise BenchmarkInputError(
            f"{row_id}: expected RGB shape {(*expected_shape, 3)}, found {rgb.shape}"
        )
    # The provider's conversion puts the IRM intensity in G and B, and seed
    # fluorescence only in R.  Equality is an integrity check for the fixed
    # channel interpretation, not a statistic fitted from the labels.
    if not np.array_equal(rgb[..., 1], rgb[..., 2]):
        raise BenchmarkInputError(
            f"{row_id}: green and blue differ; the fixed IRM-channel "
            "interpretation no longer applies"
        )

    masks: list[np.ndarray] = []
    for index, item in enumerate(mask_field):
        if not isinstance(item, dict) or item.get("path") is not None:
            raise BenchmarkInputError(
                f"{row_id}.mask[{index}]: expected embedded bytes and null path"
            )
        mask = _decode_png(
            item.get("bytes"), where=f"{row_id}.mask[{index}]", mode="L"
        )
        if mask.shape != expected_shape:
            raise BenchmarkInputError(
                f"{row_id}.mask[{index}]: expected {expected_shape}, "
                f"found {mask.shape}"
            )
        unique = np.unique(mask)
        if not set(unique.tolist()).issubset({0, 255}) or not np.any(mask):
            raise BenchmarkInputError(
                f"{row_id}.mask[{index}]: expected a non-empty binary 0/255 mask, "
                f"found values {unique.tolist()}"
            )
        masks.append(mask > 0)
    return row_id, rgb, np.stack(masks, axis=0)


def rasterize_path(path_yx: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """Rasterize a simplified ``detect_filaments`` polyline without a spline."""
    output = np.zeros(shape, dtype=bool)
    points = np.asarray(path_yx, dtype=float)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) == 0:
        return output
    rounded = np.rint(points).astype(int)
    if len(rounded) == 1:
        y, x = rounded[0]
        if 0 <= y < shape[0] and 0 <= x < shape[1]:
            output[y, x] = True
        return output
    for start, end in zip(rounded[:-1], rounded[1:]):
        yy, xx = line(int(start[0]), int(start[1]), int(end[0]), int(end[1]))
        valid = (
            (yy >= 0)
            & (yy < shape[0])
            & (xx >= 0)
            & (xx < shape[1])
        )
        output[yy[valid], xx[valid]] = True
    return output


def accepted_component_masks(
    detection: filaments.FilamentDetection,
) -> tuple[np.ndarray, np.ndarray]:
    """Recover full threshold masks for only the length-accepted components.

    ``FilamentDetection.mask`` also retains components rejected by the later
    length filter, while ``paths`` contains one path per accepted component.
    Relabeling the mask and looking up the component under each path binds the
    semantic output to the components users can actually select as ROIs.
    """
    shape = detection.mask.shape
    component_labels = measure.label(detection.mask, connectivity=2)
    masks: list[np.ndarray] = []
    path_union = np.zeros(shape, dtype=bool)
    used_labels: set[int] = set()
    for index, path in enumerate(detection.paths):
        path_mask = rasterize_path(path, shape)
        path_union |= path_mask
        values = component_labels[path_mask]
        values = values[values > 0]
        if values.size == 0:
            raise RuntimeError(
                f"accepted filament path {index} does not touch its threshold mask"
            )
        counts = np.bincount(values)
        label_id = int(np.argmax(counts))
        if label_id in used_labels:
            raise RuntimeError(
                f"accepted filament paths map twice to component label {label_id}"
            )
        used_labels.add(label_id)
        masks.append(component_labels == label_id)
    if not masks:
        return np.zeros((0, *shape), dtype=bool), path_union
    return np.stack(masks, axis=0), path_union


def semantic_overlap(gt_union: np.ndarray, pred_union: np.ndarray) -> dict[str, Any]:
    """Pixel-level semantic overlap, with hand-checkable TP/FP/FN counts."""
    gt = np.asarray(gt_union, dtype=bool)
    pred = np.asarray(pred_union, dtype=bool)
    if gt.shape != pred.shape or gt.ndim != 2:
        raise ValueError(f"semantic masks must share a 2-D shape, got {gt.shape}/{pred.shape}")
    tp = int(np.count_nonzero(gt & pred))
    fp = int(np.count_nonzero(~gt & pred))
    fn = int(np.count_nonzero(gt & ~pred))
    precision = tp / (tp + fp) if tp + fp else (1.0 if not np.any(gt) else 0.0)
    recall = tp / (tp + fn) if tp + fn else 1.0
    iou = tp / (tp + fp + fn) if tp + fp + fn else 1.0
    dice = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 1.0
    return {
        "tp_px": tp,
        "fp_px": fp,
        "fn_px": fn,
        "precision": float(precision),
        "recall": float(recall),
        "iou": float(iou),
        "dice": float(dice),
    }


def _bbox(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    yy, xx = np.nonzero(mask)
    if yy.size == 0:
        return None
    return int(yy.min()), int(xx.min()), int(yy.max()) + 1, int(xx.max()) + 1


def skiou_matrix(
    gt_instance_masks: Sequence[np.ndarray] | np.ndarray,
    pred_component_masks: Sequence[np.ndarray] | np.ndarray,
) -> np.ndarray:
    """Pairwise published Skeleton Intersection over Union (SKIoU).

    Despite the name, the published formula is Dice-like:

    ``2 * |S(G intersection P)| / (|S(G)| + |S(P)|)``

    where ``S`` skeletonizes a binary mask.  Skeletonizing the mask
    intersection before counting is important: it tolerates small thickness
    differences while still penalizing missing length and topology.
    """
    gt = [np.asarray(mask, dtype=bool) for mask in gt_instance_masks]
    pred = [np.asarray(mask, dtype=bool) for mask in pred_component_masks]
    if not gt and not pred:
        return np.zeros((0, 0), dtype=float)
    shape = (gt or pred)[0].shape
    if len(shape) != 2:
        raise ValueError(f"SKIoU masks must be 2-D, got {shape}")
    if any(mask.shape != shape for mask in [*gt, *pred]):
        raise ValueError("all SKIoU masks must share one shape")
    output = np.zeros((len(gt), len(pred)), dtype=float)
    if not gt or not pred:
        return output

    gt_skeleton_n = [int(np.count_nonzero(morphology.skeletonize(mask))) for mask in gt]
    pred_skeleton_n = [
        int(np.count_nonzero(morphology.skeletonize(mask))) for mask in pred
    ]
    gt_boxes = [_bbox(mask) for mask in gt]
    pred_boxes = [_bbox(mask) for mask in pred]
    for gi, (gmask, gbox) in enumerate(zip(gt, gt_boxes)):
        if gbox is None:
            continue
        for pi, (pmask, pbox) in enumerate(zip(pred, pred_boxes)):
            if pbox is None:
                continue
            y0 = max(gbox[0], pbox[0])
            x0 = max(gbox[1], pbox[1])
            y1 = min(gbox[2], pbox[2])
            x1 = min(gbox[3], pbox[3])
            if y0 >= y1 or x0 >= x1:
                continue
            intersection = gmask[y0:y1, x0:x1] & pmask[y0:y1, x0:x1]
            if not np.any(intersection):
                continue
            # False padding recreates the background surrounding this crop and
            # prevents crop edges from being interpreted as image boundaries.
            intersection_skeleton = morphology.skeletonize(
                np.pad(intersection, 1, mode="constant", constant_values=False)
            )
            numerator = 2 * int(np.count_nonzero(intersection_skeleton))
            denominator = gt_skeleton_n[gi] + pred_skeleton_n[pi]
            output[gi, pi] = numerator / denominator if denominator else 0.0
    return output


def instance_skiou_metrics(
    matrix: np.ndarray, *, threshold: float
) -> dict[str, Any]:
    """Summarize SKIoU without hiding its false-positive blind spot."""
    raw_scores = np.asarray(matrix, dtype=float)
    if raw_scores.ndim != 2:
        raise ValueError(f"SKIoU matrix must be 2-D, got {raw_scores.shape}")
    if not np.all(np.isfinite(raw_scores)):
        raise ValueError("SKIoU matrix contains a non-finite value")
    # Skeletonization is not additive: in rare fragmented intersections
    # |S(G∩P)| can exceed either whole-mask skeleton enough for the published
    # formula to produce a value slightly above one. A similarity must remain
    # in [0,1], so clamp for matching and summaries while exposing the raw
    # pathology as a diagnostic instead of silently passing it through.
    scores = np.clip(raw_scores, 0.0, 1.0)
    raw_above_one = int(np.count_nonzero(raw_scores > 1.0))
    raw_max = float(np.max(raw_scores)) if raw_scores.size else 0.0
    n_gt, n_pred = scores.shape
    if n_gt and n_pred:
        raw_gt_index, raw_pred_index = linear_sum_assignment(-raw_scores)
        raw_assignments = [
            (int(g), int(p), float(raw_scores[g, p]))
            for g, p in zip(raw_gt_index, raw_pred_index)
        ]
        gt_index, pred_index = linear_sum_assignment(-scores)
        assignments = [
            (int(g), int(p), float(scores[g, p]))
            for g, p in zip(gt_index, pred_index)
        ]
    else:
        raw_assignments = []
        assignments = []

    accepted = [item for item in assignments if item[2] >= threshold]
    tp = len(accepted)
    fp = n_pred - tp
    fn = n_gt - tp
    precision = tp / n_pred if n_pred else (1.0 if n_gt == 0 else 0.0)
    recall = tp / n_gt if n_gt else 1.0
    f1 = (
        2 * tp / (2 * tp + fp + fn)
        if 2 * tp + fp + fn
        else 1.0
    )

    # This is the mean described in the paper: best prediction per GT, zero
    # when no prediction exists. It intentionally does not penalize extra
    # predicted components, so precision/F1 must be read beside it.
    best_per_gt = (
        np.max(scores, axis=1)
        if n_gt and n_pred
        else np.zeros(n_gt, dtype=float)
    )
    raw_best_per_gt = (
        np.max(raw_scores, axis=1)
        if n_gt and n_pred
        else np.zeros(n_gt, dtype=float)
    )
    # Current upstream code additionally uses one-to-one assignment and gives
    # every unmatched GT *and prediction* a zero. Report that variant under an
    # explicit name rather than letting two meanings share "mean SKIoU".
    assigned_values = [item[2] for item in assignments]
    assigned_values.extend([0.0] * (abs(n_gt - n_pred)))
    symmetric_assignment_mean = (
        float(np.mean(assigned_values)) if assigned_values else 0.0
    )
    # Preserve an explicitly named compatibility result for the upstream code,
    # which applies Hungarian assignment to the unbounded raw formula and
    # appends one zero for every unmatched GT or prediction.  It is not a
    # well-bounded similarity, but retaining it makes external comparisons
    # auditable instead of silently changing the published implementation.
    raw_assigned_values = [item[2] for item in raw_assignments]
    raw_assigned_values.extend([0.0] * abs(n_gt - n_pred))
    raw_symmetric_assignment_mean = (
        float(np.mean(raw_assigned_values)) if raw_assigned_values else 0.0
    )
    return {
        "threshold": float(threshold),
        "tp_components": int(tp),
        "fp_components": int(fp),
        "fn_instances": int(fn),
        "precision": float(precision),
        "recall": float(recall),
        "f1": float(f1),
        "skiou_gt_best_mean": (
            float(np.mean(best_per_gt)) if best_per_gt.size else 0.0
        ),
        "skiou_gt_best_median": (
            float(np.median(best_per_gt)) if best_per_gt.size else 0.0
        ),
        "skiou_symmetric_assignment_mean": symmetric_assignment_mean,
        "skiou_raw_gt_best_mean": (
            float(np.mean(raw_best_per_gt)) if raw_best_per_gt.size else 0.0
        ),
        "skiou_raw_symmetric_assignment_mean": raw_symmetric_assignment_mean,
        "raw_skiou_pairs_above_one": raw_above_one,
        "raw_skiou_max": raw_max,
        "scores_clipped_to_unit_interval": True,
        "n_gt_instances": int(n_gt),
        "n_pred_components": int(n_pred),
    }


def centerline_overlap(
    gt_instance_masks: Sequence[np.ndarray] | np.ndarray,
    pred_path_union: np.ndarray,
    *,
    tolerance_px: float,
) -> dict[str, Any]:
    """Symmetric near-centerline coverage for automatic ROI proposal utility."""
    gt_masks = [np.asarray(mask, dtype=bool) for mask in gt_instance_masks]
    shape = pred_path_union.shape
    gt_skeleton = np.zeros(shape, dtype=bool)
    for mask in gt_masks:
        gt_skeleton |= morphology.skeletonize(mask)
    pred = np.asarray(pred_path_union, dtype=bool)
    n_gt = int(np.count_nonzero(gt_skeleton))
    n_pred = int(np.count_nonzero(pred))
    if n_gt == 0 and n_pred == 0:
        precision = recall = 1.0
    elif n_pred == 0:
        precision, recall = 0.0, 0.0
    elif n_gt == 0:
        precision, recall = 0.0, 1.0
    else:
        distance_to_gt = ndi.distance_transform_edt(~gt_skeleton)
        distance_to_pred = ndi.distance_transform_edt(~pred)
        precision = float(np.mean(distance_to_gt[pred] <= tolerance_px))
        recall = float(np.mean(distance_to_pred[gt_skeleton] <= tolerance_px))
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "tolerance_px": float(tolerance_px),
        "precision": float(precision),
        "recall": float(recall),
        "f1": float(f1),
        "gt_skeleton_px": n_gt,
        "pred_path_px": n_pred,
    }


def evaluate_decoded_row(
    row_id: str,
    rgb: np.ndarray,
    gt_masks: np.ndarray,
    manifest: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Run the one fixed static-filament method and score one image."""
    fixed = manifest["fixed_evaluation"]
    params = dict(fixed["method_parameters"])
    params["sigmas"] = tuple(float(value) for value in params["sigmas"])
    channel_index = int(fixed["input_channel_index"])
    image = rgb[..., channel_index]
    detection = filaments.detect_filaments(image, **params)
    pred_masks, pred_path_union = accepted_component_masks(detection)
    gt_union = np.any(gt_masks, axis=0)
    pred_union = (
        np.any(pred_masks, axis=0)
        if len(pred_masks)
        else np.zeros_like(gt_union, dtype=bool)
    )
    semantic = semantic_overlap(gt_union, pred_union)
    matrix = skiou_matrix(gt_masks, pred_masks)
    instance = instance_skiou_metrics(
        matrix, threshold=float(fixed["skiou_match_threshold"])
    )
    centerline = centerline_overlap(
        gt_masks,
        pred_path_union,
        tolerance_px=float(fixed["centerline_tolerance_px"]),
    )
    red_only = rgb[..., 0].astype(np.int16) > rgb[..., 1].astype(np.int16)
    row = {
        "id": row_id,
        "gt_instances": int(len(gt_masks)),
        "pred_components": int(len(pred_masks)),
        "component_minus_instance_count": int(len(pred_masks) - len(gt_masks)),
        "red_overlay_pixel_fraction": float(np.mean(red_only)),
        "realized_ridge_threshold": float(detection.params["threshold"]),
        "semantic_union": semantic,
        "instance_approximation": instance,
        "centerline_proposal": centerline,
    }
    visual = {
        "rgb": rgb,
        "gt_union": gt_union,
        "pred_union": pred_union,
        "pred_path_union": pred_path_union,
    }
    return row, visual


def _distribution(values: Iterable[float]) -> dict[str, float]:
    array = np.asarray(list(values), dtype=float)
    if array.size == 0:
        return {
            "mean": 0.0,
            "median": 0.0,
            "q25": 0.0,
            "q75": 0.0,
            "min": 0.0,
            "max": 0.0,
        }
    return {
        "mean": float(np.mean(array)),
        "median": float(np.median(array)),
        "q25": float(np.percentile(array, 25)),
        "q75": float(np.percentile(array, 75)),
        "min": float(np.min(array)),
        "max": float(np.max(array)),
    }


def _micro_semantic(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    tp = sum(int(row["semantic_union"]["tp_px"]) for row in rows)
    fp = sum(int(row["semantic_union"]["fp_px"]) for row in rows)
    fn = sum(int(row["semantic_union"]["fn_px"]) for row in rows)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    iou = tp / (tp + fp + fn) if tp + fp + fn else 0.0
    dice = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0
    return {
        "tp_px": int(tp),
        "fp_px": int(fp),
        "fn_px": int(fn),
        "precision": float(precision),
        "recall": float(recall),
        "iou": float(iou),
        "dice": float(dice),
    }


def _micro_instance(
    rows: Sequence[dict[str, Any]], threshold: float
) -> dict[str, Any]:
    tp = sum(
        int(row["instance_approximation"]["tp_components"]) for row in rows
    )
    fp = sum(
        int(row["instance_approximation"]["fp_components"]) for row in rows
    )
    fn = sum(
        int(row["instance_approximation"]["fn_instances"]) for row in rows
    )
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0
    return {
        "threshold": float(threshold),
        "tp_components": int(tp),
        "fp_components": int(fp),
        "fn_instances": int(fn),
        "precision": float(precision),
        "recall": float(recall),
        "f1": float(f1),
    }


def aggregate_metrics(rows: Sequence[dict[str, Any]], manifest: dict[str, Any]) -> dict[str, Any]:
    """Aggregate by pixels/components and by image without inferential statistics."""
    fixed = manifest["fixed_evaluation"]
    semantic_keys = ("precision", "recall", "iou", "dice")
    instance_keys = (
        "precision",
        "recall",
        "f1",
        "skiou_gt_best_mean",
        "skiou_gt_best_median",
        "skiou_symmetric_assignment_mean",
        "skiou_raw_gt_best_mean",
        "skiou_raw_symmetric_assignment_mean",
    )
    centerline_keys = ("precision", "recall", "f1")
    return {
        "n_images": int(len(rows)),
        "n_gt_instances": int(sum(row["gt_instances"] for row in rows)),
        "n_pred_components": int(sum(row["pred_components"] for row in rows)),
        "component_to_instance_count_ratio": (
            float(
                sum(row["pred_components"] for row in rows)
                / sum(row["gt_instances"] for row in rows)
            )
            if rows and sum(row["gt_instances"] for row in rows)
            else 0.0
        ),
        "semantic_union_micro": _micro_semantic(rows),
        "semantic_union_per_image": {
            key: _distribution(row["semantic_union"][key] for row in rows)
            for key in semantic_keys
        },
        "instance_approximation_micro": _micro_instance(
            rows, float(fixed["skiou_match_threshold"])
        ),
        "instance_approximation_per_image": {
            key: _distribution(row["instance_approximation"][key] for row in rows)
            for key in instance_keys
        },
        "skiou_raw_formula_diagnostic": {
            "pairs_above_one_before_clipping": int(
                sum(
                    row["instance_approximation"]["raw_skiou_pairs_above_one"]
                    for row in rows
                )
            ),
            "maximum_before_clipping": (
                float(
                    max(
                        row["instance_approximation"]["raw_skiou_max"]
                        for row in rows
                    )
                )
                if rows
                else 0.0
            ),
            "scores_clipped_to_unit_interval": True,
        },
        "centerline_proposal_per_image": {
            key: _distribution(row["centerline_proposal"][key] for row in rows)
            for key in centerline_keys
        },
        "realized_ridge_threshold_per_image": _distribution(
            row["realized_ridge_threshold"] for row in rows
        ),
    }


def _software_versions(pyarrow_version: str) -> dict[str, str]:
    import PIL
    import scipy
    import skimage

    return {
        "mtrack": MTRACK_VERSION,
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "scikit_image": skimage.__version__,
        "pillow": PIL.__version__,
        "pyarrow": pyarrow_version,
    }


def build_report(
    *,
    rows: Sequence[dict[str, Any]],
    selected_ids: Sequence[str],
    selection_mode: str,
    data_path: Path,
    manifest_path: Path,
    manifest: dict[str, Any],
    pyarrow_version: str,
) -> dict[str, Any]:
    """Build a deterministic, self-limiting report document."""
    fixed = manifest["fixed_evaluation"]
    full = selection_mode == "all"
    report = {
        "report_type": REPORT_TYPE,
        "report_version": REPORT_VERSION,
        "status": "descriptive_only_not_a_release_gate",
        "scope": manifest["scientific_scope"],
        "dataset": {
            "id": manifest["dataset"]["id"],
            "revision": manifest["dataset"]["revision"],
            "split": manifest["dataset"]["split"],
            "artifact_path": _relative_or_absolute(data_path),
            "artifact_bytes": manifest["artifact"]["bytes"],
            "artifact_sha256": manifest["artifact"]["sha256"],
            "selection_mode": selection_mode,
            "is_full_66_image_evaluation": full,
            "selected_ids": list(selected_ids),
            "licence_declaration": manifest["licence"]["declared"],
            "licence_file_present_at_revision": manifest["licence"][
                "licence_file_present_at_revision"
            ],
            "attribution": manifest["licence"]["attribution"],
        },
        "method": {
            "implementation": fixed["method"],
            "parameters": fixed["method_parameters"],
            "input_channel_index": fixed["input_channel_index"],
            "input_channel_name": fixed["input_channel_name"],
            "input_channel_reason": fixed["input_channel_reason"],
            "skiou_match_threshold": fixed["skiou_match_threshold"],
            "centerline_tolerance_px": fixed["centerline_tolerance_px"],
            "seed": fixed["seed"],
            "label_derived_parameters": fixed["label_derived_parameters"],
            "learned_models": fixed["learned_models"],
            "sam_inference": False,
            "gate": fixed["gate"],
        },
        "metric_interpretation": {
            "semantic_union": "Pixel overlap after unioning all human instances and all accepted ridge-component masks. This is static foreground geometry, not instance identity.",
            "skiou": "Published Skeleton Intersection over Union formula, 2|S(G intersection P)|/(|S(G)|+|S(P)|). Skeletonization of fragmented intersections can make the raw formula exceed one; bounded scores are clipped to [0,1], while explicitly named raw GT-best and upstream-code-compatible assignment means plus the raw count/maximum preserve auditability. The GT-best mean ignores false positives by definition, so precision/recall/F1@0.5 are reported beside it.",
            "instance_approximation": "Predicted connected ridge components are matched one-to-one to human instances. Crossings merge and fragmentation splits, so these are approximate proposal metrics, not proof of per-filament instance segmentation.",
            "centerline_proposal": "Fraction of predicted/ground-truth centerline pixels within a fixed two-pixel radius. This measures line-ROI proposal coverage only.",
            "component_count": "A connected-component diagnostic. It must not be interpreted as a biological microtubule count at crossings or in bundles.",
        },
        "metrics": aggregate_metrics(rows, manifest),
        "study_design": manifest["study_design_limits"],
        "limitations": [
            "Static 512x512 whole-filament IRM frames only; no temporal axis is present.",
            "No pixel-size or frame-interval calibration is released, so every geometric distance remains in pixels.",
            "The method's connected ridge components do not resolve crossing or bundled instances.",
            "The release provides no source-video, lab, microscope, condition, experiment, or biological-replicate mapping per row.",
            "The 66 image rows are not independent biological replicates and support no p-values or population inference.",
            "For comparisons with upstream SynthMT claims, the annotated evaluation frame was also one of each crop's ten unlabeled DINOv2 appearance references; that is same-domain/transductive, not a strict external pixel holdout.",
            "The upstream paper used ground-truth-derived length/area postprocessing ranges. This benchmark does not reproduce or adopt that label-derived filtering.",
            "Only one annotator's masks are present in the pinned artifact schema, so the reported human inter-annotator baseline cannot be recomputed from this file.",
            "No SAM-family weights or learned model are downloaded, invoked, or packaged.",
        ],
        "provenance": {
            "manifest_path": _relative_or_absolute(manifest_path),
            "manifest_sha256": sha256_file(manifest_path),
            "benchmark_script_sha256": sha256_file(Path(__file__)),
            "filaments_module_sha256": sha256_file(Path(filaments.__file__)),
            "software_versions": _software_versions(pyarrow_version),
        },
        "per_image": list(rows),
    }
    return _json_ready(report)


def _blend_mask(image: np.ndarray, mask: np.ndarray, color: tuple[int, int, int]) -> np.ndarray:
    output = image.astype(np.float32).copy()
    color_array = np.asarray(color, dtype=np.float32)
    output[mask] = 0.45 * output[mask] + 0.55 * color_array
    return np.clip(output, 0, 255).astype(np.uint8)


def _caption_panel(panel: np.ndarray, text: str) -> Image.Image:
    image = Image.new("RGB", (panel.shape[1], panel.shape[0] + 24), "black")
    image.paste(Image.fromarray(panel), (0, 24))
    draw = ImageDraw.Draw(image)
    draw.text((6, 5), text, fill="white")
    return image


def write_overlay(
    row_id: str, visual: dict[str, np.ndarray], destination: Path
) -> Path:
    """Write source, human union, and accepted ridge component/path panels."""
    rgb = visual["rgb"]
    source = _caption_panel(rgb, f"{row_id}: source RGB")
    truth = _caption_panel(
        _blend_mask(rgb, visual["gt_union"], (255, 40, 220)),
        "human instance masks, union (magenta)",
    )
    prediction_array = _blend_mask(
        rgb, visual["pred_union"], (20, 220, 255)
    )
    prediction_array = _blend_mask(
        prediction_array, visual["pred_path_union"], (255, 230, 20)
    )
    prediction = _caption_panel(
        prediction_array,
        "accepted ridge components (cyan), ROI paths (yellow)",
    )
    output = Image.new(
        "RGB", (source.width + truth.width + prediction.width, source.height), "black"
    )
    output.paste(source, (0, 0))
    output.paste(truth, (source.width, 0))
    output.paste(prediction, (source.width + truth.width, 0))
    destination.parent.mkdir(parents=True, exist_ok=True)
    output.save(destination)
    return destination


def write_contact_sheet(paths: Sequence[Path], destination: Path) -> Path:
    images = [Image.open(path).convert("RGB") for path in paths]
    try:
        if not images:
            raise ValueError("no overlays to place in contact sheet")
        width = max(image.width for image in images)
        height = sum(image.height for image in images)
        sheet = Image.new("RGB", (width, height), "black")
        y = 0
        for image in images:
            sheet.paste(image, (0, y))
            y += image.height
        destination.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(destination)
    finally:
        for image in images:
            image.close()
    return destination


def _flatten_per_image(row: dict[str, Any]) -> dict[str, Any]:
    output = {
        "id": row["id"],
        "gt_instances": row["gt_instances"],
        "pred_components": row["pred_components"],
        "component_minus_instance_count": row["component_minus_instance_count"],
        "red_overlay_pixel_fraction": row["red_overlay_pixel_fraction"],
        "realized_ridge_threshold": row["realized_ridge_threshold"],
    }
    for block_name in ("semantic_union", "instance_approximation", "centerline_proposal"):
        for key, value in row[block_name].items():
            output[f"{block_name}_{key}"] = value
    return output


def write_report(path: Path, report: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging_fd, staging_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".part", dir=path.parent
    )
    staging = Path(staging_name)
    try:
        with os.fdopen(staging_fd, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
                + "\n"
            )
        staging.replace(path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    return path


def write_per_image_csv(path: Path, rows: Sequence[dict[str, Any]]) -> Path:
    flat = [_flatten_per_image(row) for row in rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    staging_fd, staging_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".part", dir=path.parent
    )
    staging = Path(staging_name)
    try:
        with os.fdopen(
            staging_fd, "w", newline="", encoding="utf-8"
        ) as handle:
            if flat:
                writer = csv.DictWriter(handle, fieldnames=list(flat[0]))
                writer.writeheader()
                writer.writerows(flat)
        staging.replace(path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    return path


def _print_summary(report: dict[str, Any]) -> None:
    metrics = report["metrics"]
    semantic = metrics["semantic_union_micro"]
    instance = metrics["instance_approximation_micro"]
    skiou = metrics["instance_approximation_per_image"]["skiou_gt_best_mean"]
    center = metrics["centerline_proposal_per_image"]
    print(
        f"static IRM images: {metrics['n_images']}  "
        f"human instances: {metrics['n_gt_instances']}  "
        f"ridge components: {metrics['n_pred_components']}"
    )
    print(
        "semantic union, micro: "
        f"precision {semantic['precision']:.3f}  "
        f"recall {semantic['recall']:.3f}  "
        f"IoU {semantic['iou']:.3f}  Dice {semantic['dice']:.3f}"
    )
    print(
        "component-to-instance SKIoU@0.50, micro: "
        f"precision {instance['precision']:.3f}  "
        f"recall {instance['recall']:.3f}  F1 {instance['f1']:.3f}; "
        f"per-image GT-best SKIoU mean {skiou['mean']:.3f}"
    )
    print(
        "centerline proposal, per-image mean: "
        f"precision {center['precision']['mean']:.3f}  "
        f"recall {center['recall']['mean']:.3f}  "
        f"F1 {center['f1']['mean']:.3f}"
    )
    print(
        "scope: STATIC WHOLE-FILAMENT IRM ONLY — not EB tracking, dynamics, "
        "or kymograph validation"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--data",
        type=Path,
        help="override the gitignored Parquet path declared by the manifest",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORT)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="run only the manifest's fixed six-id hash sample; not a full result",
    )
    parser.add_argument(
        "--overlays",
        action="store_true",
        help="write overlays for the manifest's fixed identifier-only sample",
    )
    parser.add_argument("--overlay-dir", type=Path, default=DEFAULT_OVERLAY_DIR)
    args = parser.parse_args(argv)

    np.random.seed(0)
    try:
        manifest = load_manifest(args.manifest)
        data_path = (
            args.data
            if args.data is not None
            else REPO_ROOT / manifest["artifact"]["local_path"]
        )
        verified = verify_artifact(data_path, manifest)
        print(
            f"verified {data_path}  {verified['bytes']:,} bytes  "
            f"sha256:{verified['sha256']}"
        )
        parquet_rows, pyarrow_version = load_parquet_rows(data_path, manifest)
    except (AcquisitionError, BenchmarkInputError) as exc:
        parser.exit(2, f"benchmark_synthmt_real_irm: {exc}\n")

    visual_ids = list(manifest["fixed_visual_sample"]["ids"])
    by_id = {row["id"]: row for row in parquet_rows}
    missing_visual = [row_id for row_id in visual_ids if row_id not in by_id]
    if missing_visual:
        parser.exit(
            2,
            "benchmark_synthmt_real_irm: fixed visual ids missing: "
            + ", ".join(missing_visual)
            + "\n",
        )
    selected_source = (
        [by_id[row_id] for row_id in visual_ids] if args.smoke else parquet_rows
    )
    selection_mode = "fixed_six_id_smoke" if args.smoke else "all"

    per_image: list[dict[str, Any]] = []
    visuals: dict[str, dict[str, np.ndarray]] = {}
    for index, source_row in enumerate(selected_source, 1):
        try:
            row_id, rgb, gt_masks = decode_row(source_row, manifest)
            scored, visual = evaluate_decoded_row(row_id, rgb, gt_masks, manifest)
        except (BenchmarkInputError, RuntimeError, ValueError) as exc:
            parser.exit(2, f"benchmark_synthmt_real_irm: {exc}\n")
        per_image.append(scored)
        if args.overlays and row_id in visual_ids:
            visuals[row_id] = visual
        print(
            f"[{index:02d}/{len(selected_source):02d}] {row_id:<34} "
            f"GT {scored['gt_instances']:>2d}  "
            f"components {scored['pred_components']:>3d}  "
            f"SKIoU {scored['instance_approximation']['skiou_gt_best_mean']:.3f}",
            flush=True,
        )

    report = build_report(
        rows=per_image,
        selected_ids=[row["id"] for row in per_image],
        selection_mode=selection_mode,
        data_path=data_path,
        manifest_path=args.manifest,
        manifest=manifest,
        pyarrow_version=pyarrow_version,
    )
    overlay_paths: list[Path] = []
    if args.overlays:
        for row_id in visual_ids:
            if row_id not in visuals:
                continue
            overlay_paths.append(
                write_overlay(
                    row_id, visuals[row_id], args.overlay_dir / f"{row_id}.png"
                )
            )
        if overlay_paths:
            contact_sheet = write_contact_sheet(
                overlay_paths, args.overlay_dir / "contact_sheet.png"
            )
            report["visual_checks"] = {
                "selection": manifest["fixed_visual_sample"]["selection"],
                "overlays": [_relative_or_absolute(path) for path in overlay_paths],
                "contact_sheet": _relative_or_absolute(contact_sheet),
                "gitignored_derived_cc_by_data": True,
            }

    report_path = write_report(args.out, report)
    csv_path = write_per_image_csv(
        args.out.with_name(args.out.stem + ".per_image.csv"), per_image
    )
    _print_summary(report)
    print(f"wrote {report_path}")
    print(f"wrote {csv_path}")
    if args.overlays and overlay_paths:
        print(f"wrote {args.overlay_dir / 'contact_sheet.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

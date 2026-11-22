"""Self-contained cell-context microscopy workbench; presentation only."""
from __future__ import annotations

import base64
from dataclasses import asdict
import hashlib
import html
import io
import json
import math
from pathlib import Path
import re
from typing import Any

import numpy as np
from PIL import Image

from .regions import RegionLabels, assign_regions, source_growth_trust
from .types import Movie, Result, _safe_whole_number

__all__ = ["write_html"]

THEMES = ("light", "dark", "auto")
_TEMPLATE = Path(__file__).with_name("_region_viewer.html")


def template_text() -> str:
    """Return the page template that :func:`write_html` fills."""
    return _TEMPLATE.read_text(encoding="utf-8")


def template_sha256() -> str:
    """Identify the page template; generated pages carry it in a meta tag."""
    return hashlib.sha256(_TEMPLATE.read_bytes()).hexdigest()


def _image_uri(array: np.ndarray, *, jpeg: bool = False, cap: int | None = None) -> str:
    image = Image.fromarray(array)
    if cap and max(image.size) > cap:
        image.thumbnail((cap, cap), Image.Resampling.LANCZOS)
    stream = io.BytesIO()
    image.save(stream, format="JPEG" if jpeg else "PNG", **({"quality": 76} if jpeg else {}))
    return f"data:image/{'jpeg' if jpeg else 'png'};base64," + base64.b64encode(stream.getvalue()).decode("ascii")


def _gray(array: np.ndarray, limits: tuple[float, float]) -> np.ndarray:
    lo, hi = limits
    return np.rint(np.clip((array.astype(float) - lo) / max(hi - lo, 1e-12), 0, 1) * 255).astype(np.uint8)


def _limits(array: np.ndarray) -> tuple[float, float]:
    # Deterministic subsampling bounds contrast work on large movies.
    flat = array.reshape(-1)
    sample = flat[::max(1, flat.size // 1_000_000)]
    lo, hi = np.percentile(sample, [1, 99.8])
    return float(lo), float(hi)


def _marker_mode(result: Result) -> str:
    contract = result.params.get("measurement_contract", {})
    mode = contract.get("marker_mode", "unknown") if isinstance(contract, dict) else "unknown"
    return mode if mode in {"comet", "labelled_tip", "lattice", "unknown"} else "unknown"


def _kymographs(result: Result, movie: Movie, report: dict, requested: Any) -> list[dict]:
    from .filaments import track_kymograph
    stable = {t["track_id"]: t for t in report["tracks"] if t["status"] == "stable"
              and t["source_track_status"] != "rejected" and t["n_observed_points"] >= 2}
    explicit = requested is not None
    if explicit:
        if not isinstance(requested, (list, tuple)) or len(requested) > 6:
            raise ValueError("kymograph_track_ids must be a list of at most six track IDs")
        ids = [_safe_whole_number(tid, "kymograph_track_ids") for tid in requested]
        if len(set(ids)) != len(ids) or any(tid not in stable for tid in ids):
            raise ValueError("kymograph tracks must be distinct stable non-rejected tracks with at least two observations")
    else:
        ids = sorted(stable, key=lambda tid: (-stable[tid]["n_observed_points"], tid))[:6]
    observed = result.points.loc[~result.points["gap"]].copy()
    previews = []
    for tid in ids:
        try:
            kymo = track_kymograph(movie, observed, tid, marker_mode=_marker_mode(result),
                                   review_status="proposed", all_frames=True)
        except ValueError:
            if explicit:
                raise
            continue  # A degenerate ROI is not a measurable intensity preview.
        previews.append({
            "track_id": tid, "region_id": stable[tid]["stable_region_id"],
            "image": _image_uri(_gray(kymo.image, _limits(kymo.image))),
            "shape": list(kymo.image.shape), "vertices_yx": kymo.vertices_yx.tolist(),
            "distance_px": kymo.distance_values_px.tolist(),
            "frame_indices": kymo.frame_indices.tolist(),
            "width_px": kymo.width_px, "step_px": kymo.step_px,
            "interpolation": kymo.interpolation, "reduce": kymo.reduce,
            "review_status": "proposed", "marker_mode": kymo.marker_mode,
            "image_stage": "loaded", "roi_source": "track_axis",
        })
    return previews


def write_html(
    result: Result, labels: Any, path: str | Path, *, movie: Movie,
    context_image: np.ndarray | None = None, names: Any = None,
    provenance: dict[str, Any] | None = None,
    temporal_identity_confirmed: bool = False, title: str = "Regions",
    kymograph_track_ids: list[int] | None = None, theme: str = "light",
    disappearance: dict[str, Any] | None = None,
) -> Path:
    """Write one offline HTML artifact with mask groups and proposed kymographs.

    ``movie`` must be the raw loaded source used by ``result``. ``context_image``
    is an optional already registered static YX projection from another channel;
    it supplies visual context only and is never used for measurements.
    ``theme`` is ``"light"`` (default), ``"dark"`` for the neutral dark theme,
    or ``"auto"`` to follow the reader's ``prefers-color-scheme``; the imagery
    sits on a black matte in every theme.
    """
    if not isinstance(result, Result) or not isinstance(movie, Movie):
        raise ValueError("result and movie must be mtrack Result and Movie objects")
    if not isinstance(title, str):
        raise ValueError("title must be a string")
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    from .io import _atomic_write_bytes, _csv_calibration_axes
    from .kymograph import _assert_result_matches_movie
    _assert_result_matches_movie(movie, result.source, result_params=result.params,
                                same_source_object=result.source is movie.meta)
    for name in ("raw_axes", "effective_axes", "axis_interpretation_source"):
        if getattr(result.source, name) != getattr(movie.meta, name):
            raise ValueError(f"result source {name} does not match the movie axes provenance")
    if asdict(result.calib) != asdict(movie.calib):
        raise ValueError("result calibration does not match the movie calibration")
    if tuple(movie.frames.shape) != (result.source.n_frames, result.source.height_px, result.source.width_px):
        raise ValueError("movie frame shape does not match the result source")
    context_uri = None
    if context_image is not None:
        context = np.asarray(context_image)
        if (context.shape != movie.frames.shape[1:] or context.dtype.kind not in "uif"
                or not np.isfinite(context).all()):
            raise ValueError("context_image must be a finite numeric YX image matching the movie")
        context_uri = _image_uri(_gray(context, _limits(context)), jpeg=True, cap=768)
    report = assign_regions(result, labels, names=names, provenance=provenance,
                            temporal_identity_confirmed=temporal_identity_confirmed)
    array = labels.labels if isinstance(labels, RegionLabels) else np.asarray(labels)
    ambiguity = labels.ambiguous if isinstance(labels, RegionLabels) else np.zeros(array.shape, bool)
    region_ids = report["labels"]["region_ids"]
    if len(region_ids) >= 0xFFFFFF:
        raise ValueError("the display supports fewer than 16,777,215 regions")
    encoded = np.zeros(array.shape, dtype=np.uint32)
    for index, region_id in enumerate(region_ids, 1):
        encoded[array == region_id] = index
    encoded[ambiguity] = 0xFFFFFF
    planes = encoded if encoded.ndim == 3 else encoded[None]
    label_images = []
    for plane in planes:
        rgba = np.stack([plane & 255, (plane >> 8) & 255, (plane >> 16) & 255,
                         np.where(plane > 0, 255, 0)], axis=-1).astype(np.uint8)
        label_images.append(_image_uri(rgba))
    limits = _limits(movie.frames)
    frames = [_image_uri(_gray(frame, limits), jpeg=True, cap=768) for frame in movie.frames]
    space_known, time_known = _csv_calibration_axes(result)
    growth_trust = source_growth_trust(result)
    if (space_known and time_known and growth_trust
            and growth_trust["status"] in ("usable", "usable_with_caveats")):
        growth = result.summary.get("growth_rate_um_min")
        median = growth.get("median") if isinstance(growth, dict) else None
        if isinstance(median, (int, float)) and not isinstance(median, bool) and math.isfinite(median):
            growth_trust["median"] = float(median)
    payload = {
        "title": title, "report": report, "shape": list(movie.frames.shape),
        "frames": frames, "context_image": context_uri, "label_images": label_images,
        "region_ids": region_ids, "marker_mode": _marker_mode(result),
        "source_growth_trust": growth_trust,
        "calibration": {"pixel_size_um": movie.calib.pixel_size_um if space_known else None,
                        "frame_interval_s": movie.calib.frame_interval_s if time_known else None},
        "display": {"frame_contrast_percentiles": [1, 99.8], "frame_contrast_limits": list(limits),
                    "frame_max_dimension_px": 768, "label_resolution": "native",
                    "context_role": "visual_only_static_projection"},
        "kymographs": _kymographs(result, movie, report, kymograph_track_ids),
        "disappearance": disappearance,
    }
    # JSON is data, never executable source. Escape HTML-significant characters,
    # including mixed-case closing script text, before embedding in script.
    serialized = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    serialized = serialized.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = template_text()
    replacements = {"__MTRACK_TITLE__": html.escape(title, quote=True),
                    "__MTRACK_DATA__": serialized, "__MTRACK_THEME__": theme,
                    "__MTRACK_TEMPLATE_SHA__": template_sha256(),
                    "__MTRACK_PAYLOAD_SHA__": hashlib.sha256(serialized.encode()).hexdigest()}
    # Single-pass substitution never interprets placeholder-like user text.
    artifact = re.sub(r"__MTRACK_(?:TITLE|DATA|THEME|TEMPLATE_SHA|PAYLOAD_SHA)__",
                      lambda match: replacements[match.group()], template)
    return _atomic_write_bytes(path, artifact.encode("utf-8"))

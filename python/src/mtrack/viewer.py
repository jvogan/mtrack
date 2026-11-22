"""Sprite-sheet encoding and self-contained HTML emission.

This module turns a :class:`~mtrack.types.Result` into ``mtrack.viewer.v1``
(see ``docs/CONTRACT.md`` §2) and writes it either as raw JSON — for the Claude
Science MCP App, which loads the browser bundle from its own ``ui://`` resource
— or inlined into a single HTML file that opens anywhere with no network access
at all.

Design notes
------------
**Contrast is computed once over the whole stack**, not per frame. Per-frame
autoscaling is the default in a lot of viewers and it is actively misleading for
this data: it hides photobleaching, flattens intensity changes, and makes a
dimming comet look constant. ``contrast="minmax"`` and ``contrast="manual"``
exist for when you know better.

**Frames are never silently dropped.** If the byte budget cannot be met by
downscaling and re-quantising, the encoder falls back to a temporal stride, and
then it is the caller's job (handled here in :func:`build_bundle`) to remap
every frame index in the result document and record the stride in
``result.params.viewer.frame_stride``, exactly as the contract requires.

**The sprite mapping is per axis, and it is published as geometry.** Tile
dimensions are rounded independently, so the single ``display_scale`` scalar
cannot describe both axes. The bundle carries ``source_h_px``/``source_w_px``
beside ``tile_h_px``/``tile_w_px``; a renderer converting between source and
image pixels divides those integers rather than trusting the scalar. See
:func:`_tile_size` for what the scalar costs on a non-square movie.

**The movie has to be the movie that was analysed.** ``result_id`` covers the
result document, and the movie block sits outside it, so nothing about the
identity of a bundle notices that the imagery was swapped.
:func:`build_bundle` therefore refuses to pair a result with a movie whose
frame count, geometry, source digest or channel contradicts what the result
declares.

**No module-level imports of sibling analysis modules.** The viewer must be
importable — and testable — without ``detect``/``link``/``dynamics`` being
present or working.
"""

from __future__ import annotations

import base64
import copy
import io as _io
import json
import math
import re
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from .types import (
    MAX_SAFE_INTEGER,
    SCHEMA_RESULT,
    SCHEMA_VIEWER,
    Movie,
    Result,
)

__all__ = [
    "encode_movie",
    "encode_movie_with_report",
    "build_bundle",
    "write_bundle",
    "write_html",
    "result_to_dict",
    "MAX_SHEET_SIDE_PX",
]

#: Safe canvas dimension on every browser we target. A sheet never exceeds this
#: on either axis (``docs/CONTRACT.md`` §2).
MAX_SHEET_SIDE_PX = 4096

#: Floor for JPEG/WebP quality during byte-budget degradation. Below this,
#: comet centroids start to smear and the overlay stops looking registered.
MIN_QUALITY = 45

#: Floor for the tile side during byte-budget degradation.
MIN_TILE_SIDE_PX = 128

#: How far over the budget a cheap probe has to land before the encoder degrades
#: without measuring the real thing first. See the ladder in
#: :func:`encode_movie_with_report`.
_PROBE_TRUST_MARGIN = 1.35

Encoding = Literal["jpeg", "png", "webp"]
ContrastMode = Literal["percentile", "minmax", "manual"]

_PIL_MODES = {"jpeg": "L", "png": "L", "webp": "RGB"}
_PIL_FORMATS = {"jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
_MIME = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


# ─────────────────────────────────────────────────────────────────────────────
# intensity mapping
# ─────────────────────────────────────────────────────────────────────────────


def _stack_percentiles(
    frames: np.ndarray, lo_pct: float, hi_pct: float, max_samples: int = 4_000_000
) -> tuple[float, float]:
    """Robust intensity limits over the *whole* stack.

    Subsamples large stacks — a percentile of 10^8 pixels is the same to three
    decimal places as a percentile of a few million of them, and the difference
    is not visible at 8-bit output depth.
    """
    flat = frames.reshape(-1)
    finite = np.isfinite(flat)
    if not finite.all():
        flat = flat[finite]
    if flat.size == 0:
        return 0.0, 1.0
    if flat.size > max_samples:
        step = int(math.ceil(flat.size / max_samples))
        flat = flat[::step]
    # NumPy's percentile interpolation changed at the last few float32 bits
    # across supported dependency floors (1.24 versus 2.x).  Those bits have no
    # display meaning, but they made an otherwise byte-identical viewer bundle
    # differ between the Python 3.10 minimum lane and the release lane. Five
    # significant digits are the narrowest evidence-backed boundary: the
    # supported NumPy 1.24 and 2.x stacks disagreed at 309.2463 vs 309.2472,
    # which becomes 309.25 on both. Five digits are still far finer than the
    # 8-bit intensity quantisation performed below, remain scale-independent
    # for normalised images, and make the recorded display transform a
    # canonical part of the artifact instead of a NumPy-version fingerprint.
    lo = float(f"{float(np.percentile(flat, lo_pct)):.5g}")
    hi = float(f"{float(np.percentile(flat, hi_pct)):.5g}")
    return lo, hi


def _resolve_contrast(
    frames: np.ndarray,
    mode: ContrastMode,
    lo_pct: float,
    hi_pct: float,
    manual_lo: Optional[float],
    manual_hi: Optional[float],
) -> tuple[float, float]:
    if mode == "manual":
        if manual_lo is None or manual_hi is None:
            raise ValueError('contrast="manual" requires both lo= and hi=')
        lo, hi = float(manual_lo), float(manual_hi)
    elif mode == "minmax":
        finite = frames[np.isfinite(frames)]
        if finite.size == 0:
            lo, hi = 0.0, 1.0
        else:
            lo, hi = float(finite.min()), float(finite.max())
    elif mode == "percentile":
        lo, hi = _stack_percentiles(frames, lo_pct, hi_pct)
    else:
        raise ValueError(
            f'contrast must be "percentile", "minmax" or "manual"; got {mode!r}'
        )
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        # An all-NaN or perfectly flat stack still has to render *something*.
        lo = 0.0 if not math.isfinite(lo) else lo
        hi = lo + 1.0
    return lo, hi


def _to_uint8(frame: np.ndarray, lo: float, hi: float, invert: bool) -> np.ndarray:
    """Map one frame to 0-255. NaNs become 0 (black), never a random value."""
    scaled = (np.nan_to_num(frame, nan=lo, posinf=hi, neginf=lo) - lo) * (255.0 / (hi - lo))
    np.clip(scaled, 0.0, 255.0, out=scaled)
    if invert:
        scaled = 255.0 - scaled
    return scaled.astype(np.uint8)


# ─────────────────────────────────────────────────────────────────────────────
# sheet geometry
# ─────────────────────────────────────────────────────────────────────────────


def _tile_size(height: int, width: int, max_side_px: int) -> tuple[int, int, float]:
    """Tile height, tile width and the *nominal* ``display_scale``.

    The two tile dimensions are rounded independently, so one scalar cannot
    describe both axes. The longest axis is always exact — ``round(longest *
    max_side/longest)`` is ``max_side`` — but the shorter one is not: 1000×4096
    into ``max_side_px=128`` gives ``tile_w = 128`` (exactly 0.03125 tile px per
    source px) and ``tile_h = round(31.25) = 31``, which is 0.031. Inverting the
    mapping with the nominal 0.03125 puts the bottom edge of the tile at source
    row 992 of 1000, so the last 7 rows cannot be pointed at — and a click on a
    comet at row 999 is recorded 8 px away from it.

    Rounding to the nearest integer tile is not the problem and cannot be
    avoided: for most aspect ratios no scale makes both ``height * s`` and
    ``width * s`` integral within the budget (1000×4096 at ≤128 px has no such
    scale at all). The fix is to publish what was actually done, so
    :func:`encode_movie_with_report` emits ``source_h_px``/``source_w_px``
    beside the tile size and the authoritative per-axis scale is
    ``tile_h_px / source_h_px`` — exact, integral, and incapable of disagreeing
    with the pixels that were packed.
    """
    longest = max(int(height), int(width))
    scale = 1.0 if longest <= max_side_px else max_side_px / longest
    tile_h = max(1, int(round(height * scale)))
    tile_w = max(1, int(round(width * scale)))
    return tile_h, tile_w, scale


def _grid(n_frames: int, tile_h: int, tile_w: int) -> tuple[int, int]:
    """Columns and rows per sheet: as square as possible in pixels, never over
    :data:`MAX_SHEET_SIDE_PX` on either axis."""
    max_cols = max(1, MAX_SHEET_SIDE_PX // tile_w)
    max_rows = max(1, MAX_SHEET_SIDE_PX // tile_h)
    if n_frames <= 1:
        return 1, 1
    # Aim for a square sheet: cols * tile_w ≈ rows * tile_h.
    ideal_cols = math.sqrt(n_frames * tile_h / tile_w)
    cols = max(1, min(max_cols, int(round(ideal_cols)) or 1))
    rows = max(1, min(max_rows, int(math.ceil(n_frames / cols))))
    # If one sheet cannot hold everything, fill the grid completely so that the
    # contract's frame → tile mapping stays exact for every full sheet.
    if cols * rows < n_frames:
        cols = max_cols
        rows = max_rows
    return int(cols), int(rows)


def _sheet_rows_needed(n_in_sheet: int, cols: int) -> int:
    return max(1, int(math.ceil(n_in_sheet / cols)))


# ─────────────────────────────────────────────────────────────────────────────
# encoding
# ─────────────────────────────────────────────────────────────────────────────


def _as_frames(movie_or_array: Any) -> np.ndarray:
    """Accept a :class:`Movie`, a ``(T, Y, X)`` array or a single ``(Y, X)`` frame."""
    if isinstance(movie_or_array, Movie):
        return movie_or_array.frames
    arr = np.asarray(movie_or_array)
    if arr.ndim == 2:
        arr = arr[None, ...]
    if arr.ndim != 3:
        raise ValueError(
            f"expected a Movie, a (T, Y, X) stack or a (Y, X) frame; got shape {arr.shape}"
        )
    if arr.shape[0] == 0:
        raise ValueError("cannot encode a movie with zero frames")
    return arr


def _encode_sheet(tile: np.ndarray, encoding: Encoding, quality: int) -> bytes:
    from PIL import Image  # imported lazily so `import mtrack` stays cheap

    mode = _PIL_MODES[encoding]
    if mode == "RGB":
        img = Image.fromarray(np.repeat(tile[:, :, None], 3, axis=2), mode="RGB")
    else:
        img = Image.fromarray(tile, mode="L")
    buf = _io.BytesIO()
    if encoding == "png":
        img.save(buf, format="PNG", optimize=True)
    elif encoding == "webp":
        img.save(buf, format="WEBP", quality=int(quality), method=4)
    else:
        # Pillow 10.1/libjpeg-turbo 6.2 can alternate the baseline encoder's
        # final MCUs between fresh Python 3.10 processes.  The JPEG bytes then
        # differ and, worse, the streams decode to different pixels.  Fixed
        # Huffman tables alone are insufficient; a progressive stream makes
        # libjpeg buffer the complete image and was byte- and pixel-exact across
        # the supported stacks.  Browsers have decoded progressive JPEG since
        # long before the viewer's minimum platform, and it is slightly smaller
        # than the former optimized baseline stream on the canonical movie.
        img.save(
            buf,
            format="JPEG",
            quality=int(quality),
            optimize=False,
            progressive=True,
            subsampling=0,
        )
    return buf.getvalue()


def _resize_frame(frame_u8: np.ndarray, tile_h: int, tile_w: int) -> np.ndarray:
    if frame_u8.shape == (tile_h, tile_w):
        return frame_u8
    from PIL import Image

    img = Image.fromarray(frame_u8, mode="L")
    return np.asarray(img.resize((tile_w, tile_h), Image.BILINEAR))


def _pack(
    frames: np.ndarray,
    indices: Sequence[int],
    tile_h: int,
    tile_w: int,
    cols: int,
    rows: int,
    lo: float,
    hi: float,
    invert: bool,
    encoding: Encoding,
    quality: int,
) -> tuple[list[bytes], int]:
    """Encode `indices` of `frames` into row-major sprite sheets."""
    per_sheet = cols * rows
    sheets: list[bytes] = []
    total = 0
    for start in range(0, len(indices), per_sheet):
        chunk = indices[start : start + per_sheet]
        sheet_rows = _sheet_rows_needed(len(chunk), cols)
        canvas = np.zeros((sheet_rows * tile_h, cols * tile_w), dtype=np.uint8)
        for k, frame_index in enumerate(chunk):
            u8 = _to_uint8(frames[frame_index], lo, hi, invert)
            u8 = _resize_frame(u8, tile_h, tile_w)
            r, c = divmod(k, cols)
            canvas[r * tile_h : (r + 1) * tile_h, c * tile_w : (c + 1) * tile_w] = u8
        blob = _encode_sheet(canvas, encoding, quality)
        sheets.append(blob)
        total += len(blob)
    return sheets, total


def _probe_total_bytes(
    frames: np.ndarray,
    indices: Sequence[int],
    tile_h: int,
    tile_w: int,
    cols: int,
    lo: float,
    hi: float,
    invert: bool,
    encoding: Encoding,
    quality: int,
    n_probe: int = 6,
) -> int:
    """Estimate the encoded size of the whole movie from a few sample frames.

    The sample is packed at the real tile size and column count so the codec sees
    the same block structure. Accurate to roughly ±15 %, which is all the
    degradation ladder needs to pick a starting point.
    """
    n = len(indices)
    if n == 0:
        return 0
    probe_count = min(n, max(1, n_probe))
    if probe_count >= n:
        picks = list(indices)
    else:
        step = n / probe_count
        picks = [indices[min(n - 1, int(i * step))] for i in range(probe_count)]
    _, probe_bytes = _pack(
        frames, picks, tile_h, tile_w, cols, max(1, _sheet_rows_needed(len(picks), cols)),
        lo, hi, invert, encoding, quality,
    )
    return int(probe_bytes / len(picks) * n)


def encode_movie_with_report(
    movie_or_array: Any,
    *,
    max_frames: Optional[int] = None,
    max_side_px: int = 1024,
    byte_budget_mb: float = 24.0,
    encoding: Encoding = "jpeg",
    quality: int = 82,
    contrast: ContrastMode = "percentile",
    lo_pct: float = 1.0,
    hi_pct: float = 99.7,
    lo: Optional[float] = None,
    hi: Optional[float] = None,
    invert: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Like :func:`encode_movie`, but also returns the degradation report.

    The report is what :func:`build_bundle` writes to
    ``result.params.viewer`` — in particular ``frame_stride``, which a caller
    that subsamples frames **must** propagate into the track coordinates.
    """
    frames = _as_frames(movie_or_array)
    n_source = int(frames.shape[0])
    height, width = int(frames.shape[1]), int(frames.shape[2])

    if encoding not in _PIL_FORMATS:
        raise ValueError(f"encoding must be one of {sorted(_PIL_FORMATS)}; got {encoding!r}")
    if max_side_px < 1:
        raise ValueError("max_side_px must be >= 1")

    contrast_lo, contrast_hi = _resolve_contrast(frames, contrast, lo_pct, hi_pct, lo, hi)
    budget_bytes = int(byte_budget_mb * 1024 * 1024)

    applied: list[str] = []
    stride = 1
    if max_frames is not None and max_frames >= 1 and n_source > max_frames:
        stride = int(math.ceil(n_source / max_frames))
        applied.append(f"frame_stride={stride} (max_frames={max_frames})")

    side = int(max_side_px)
    q = int(quality)

    def indices_for(stride_: int) -> list[int]:
        return list(range(0, n_source, stride_))

    # Degradation ladder, in the documented order: downscale → lower quality →
    # frame stride. Each rung is only taken when the previous ones are exhausted,
    # and every step is recorded in the report.
    #
    # A full pack of a 300-frame movie takes seconds, so each candidate setting
    # is first checked with a cheap probe over a few sample frames; the full pack
    # runs only once the probe says the budget is met, and its real byte count
    # then supersedes the estimate.
    sheets: list[bytes] = []
    total = 0
    predicted: Optional[int] = None
    packed = False
    while True:
        indices = indices_for(stride)
        tile_h, tile_w, scale = _tile_size(height, width, side)
        cols, rows = _grid(len(indices), tile_h, tile_w)

        if predicted is None:
            predicted = _probe_total_bytes(
                frames, indices, tile_h, tile_w, cols,
                contrast_lo, contrast_hi, invert, encoding, q,
            )
        # The probe is only trusted to *reject* a setting when it overshoots by a
        # wide margin. Near the budget, measure for real rather than throwing
        # away resolution on an estimate that is only good to ±15 %.
        if predicted <= budget_bytes * _PROBE_TRUST_MARGIN:
            sheets, total = _pack(
                frames, indices, tile_h, tile_w, cols, rows,
                contrast_lo, contrast_hi, invert, encoding, q,
            )
            packed = True
            if total <= budget_bytes:
                break
            predicted = total  # the probe was optimistic; degrade on real bytes

        over = max(1.001, predicted / budget_bytes)
        current_side = max(tile_h, tile_w)
        if current_side > MIN_TILE_SIDE_PX:
            # Encoded bytes scale roughly with pixel area, so shrink the longest
            # side by the square root of the overshoot (plus a little margin).
            new_side = max(MIN_TILE_SIDE_PX, int(current_side / math.sqrt(over) * 0.97))
            if new_side < current_side:
                side = new_side
                predicted = None
                packed = False
                applied.append(f"downscale to max_side_px={side}")
                continue
        if encoding != "png" and q > MIN_QUALITY:
            q = max(MIN_QUALITY, q - 12)
            predicted = None
            packed = False
            applied.append(f"quality={q}")
            continue
        if len(indices) > 2:
            stride += 1
            predicted = None
            packed = False
            applied.append(f"frame_stride={stride}")
            continue
        applied.append("byte budget not reachable; kept the smallest encoding")
        if not packed:
            sheets, total = _pack(
                frames, indices, tile_h, tile_w, cols, rows,
                contrast_lo, contrast_hi, invert, encoding, q,
            )
        break

    indices = indices_for(stride)
    movie_block = {
        "encoding": encoding,
        "n_frames": len(indices),
        "tile_w_px": tile_w,
        "tile_h_px": tile_h,
        # The source geometry the tiles were resampled from. Two integers, not a
        # second scale factor: the per-axis mapping is `tile_?_px / source_?_px`
        # and so cannot drift from the packed pixels. `display_scale` below is
        # the nominal isotropic scale, kept for readers that predate these
        # fields; it is exact on the longer axis and can be wrong on the shorter
        # one (see :func:`_tile_size`).
        "source_h_px": height,
        "source_w_px": width,
        "display_scale": round(scale, 6),
        "cols": cols,
        "rows": rows,
        "frames_per_sheet": cols * rows,
        "sheets": [
            f"data:{_MIME[encoding]};base64,{base64.b64encode(blob).decode('ascii')}"
            for blob in sheets
        ],
        "contrast": {
            "mode": contrast,
            "lo": contrast_lo,
            "hi": contrast_hi,
            "invert": bool(invert),
        },
        "bytes": total,
    }
    report = {
        "encoding": encoding,
        "quality": None if encoding == "png" else q,
        "max_side_px": side,
        "display_scale": round(scale, 6),
        # Report-only, and deliberately not in the movie block: the block
        # carries the source geometry and nothing derived from it, so there is
        # one place a renderer can read the mapping from. These two exist
        # because "0.031 on y, 0.03125 on x" is the fact a human needs in
        # ``params.viewer`` when an overlay looks a pixel off.
        "display_scale_y": tile_h / height,
        "display_scale_x": tile_w / width,
        "tile_h_px": tile_h,
        "tile_w_px": tile_w,
        "source_h_px": height,
        "source_w_px": width,
        "cols": cols,
        "rows": rows,
        "frames_per_sheet": cols * rows,
        "n_sheets": len(sheets),
        "frame_stride": stride,
        "frames_remapped": stride > 1,
        "n_source_frames": n_source,
        "n_encoded_frames": len(indices),
        "byte_budget_mb": float(byte_budget_mb),
        "bytes": total,
        "contrast": dict(movie_block["contrast"]),
        "degradation": applied,
    }
    return movie_block, report


def encode_movie(movie_or_array: Any, **kwargs: Any) -> dict[str, Any]:
    """Encode a movie into the ``movie`` block of ``mtrack.viewer.v1``.

    Returns exactly the fields the contract specifies and nothing else. If you
    care about *how* the encoder met the byte budget — and you must, if frames
    might be subsampled — call :func:`encode_movie_with_report` instead, or go
    through :func:`build_bundle`, which records it in ``params.viewer``.

    Parameters
    ----------
    movie_or_array
        A :class:`~mtrack.types.Movie`, a ``(T, Y, X)`` array, or one ``(Y, X)``
        frame.
    max_frames
        Cap on encoded frames. Applied as a temporal stride, never as a truncation.
    max_side_px
        Longest tile side, in display pixels. Sets ``display_scale`` and,
        through the rounded tile dimensions, the per-axis mapping
        ``tile_h_px / source_h_px`` that a renderer must actually use.
    byte_budget_mb
        Ceiling on the total encoded size of all sheets.
    encoding, quality
        ``jpeg`` (default), ``png`` (lossless, much larger) or ``webp``.
    contrast, lo_pct, hi_pct, lo, hi, invert
        Intensity mapping. ``percentile`` uses robust limits across the whole
        stack; ``minmax`` uses the stack extremes; ``manual`` requires ``lo``
        and ``hi``.
    """
    movie_block, _ = encode_movie_with_report(movie_or_array, **kwargs)
    return movie_block


# ─────────────────────────────────────────────────────────────────────────────
# Result → mtrack.result.v1
# ─────────────────────────────────────────────────────────────────────────────


def _jsonable(value: Any) -> Any:
    """Recursively convert numpy/pandas scalars and containers to JSON types."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.ndarray):
        return [_jsonable(v) for v in value.tolist()]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, pd.Series):
        return [_jsonable(v) for v in value.tolist()]
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if hasattr(value, "to_dict"):
        return _jsonable(value.to_dict())
    return value


def result_to_dict(
    result: Result, *, include_detections: bool = True
) -> dict[str, Any]:
    """Serialise a :class:`~mtrack.types.Result` to an ``mtrack.result.v1`` document.

    The archival writer owns the one canonical table-to-document conversion.
    Reusing it here is important: rounding, optional comet measurements and
    result identity must not depend on whether the same :class:`Result` was
    written to disk or embedded in a viewer.

    Every value is JSON-safe on return: no numpy scalars, and non-finite floats
    become ``null`` rather than the invalid JSON that ``NaN`` would be.
    """
    # Local import keeps the viewer's lightweight import boundary documented at
    # module top while still sharing the canonical serializer at call time.
    from .io import result_to_dict as _canonical_result_to_dict  # noqa: PLC0415

    doc = _canonical_result_to_dict(
        result, include_detections=include_detections
    )
    return _jsonable(doc)


# ─────────────────────────────────────────────────────────────────────────────
# frame remapping for temporally strided movies
# ─────────────────────────────────────────────────────────────────────────────


def _remap_frames(doc: dict[str, Any], stride: int, n_encoded: int) -> None:
    """Rewrite every frame index in `doc` onto the strided display timeline.

    The contract forbids dropping frames, so an off-stride point is moved to the
    nearest encoded frame rather than discarded. `doc` is modified in place and
    must already be a private copy.
    """
    if stride <= 1:
        return
    limit = max(0, n_encoded - 1)

    def remap(value: Any) -> Any:
        if value is None:
            return None
        try:
            f = int(value)
        except (TypeError, ValueError):
            return value
        return min(limit, max(0, int(round(f / stride))))

    source = doc.get("source")
    if isinstance(source, dict):
        source["n_frames"] = int(n_encoded)

    for track in doc.get("tracks") or []:
        if not isinstance(track, dict):
            continue

        # Several source points can land on one displayed frame. Keep the point
        # nearest the source frame actually encoded for that tile; ties choose
        # the earlier source point. This is deterministic and preserves the
        # overlay registration better than keeping the first arbitrary row.
        candidates: dict[int, tuple[int, dict[str, Any]]] = {}
        for point in track.get("points") or []:
            if not isinstance(point, dict) or "frame" not in point:
                continue
            try:
                original = int(point["frame"])
            except (TypeError, ValueError):
                continue
            displayed = int(remap(original))
            previous = candidates.get(displayed)
            if previous is None:
                candidates[displayed] = (original, point)
                continue
            encoded_source_frame = displayed * stride
            previous_distance = abs(previous[0] - encoded_source_frame)
            distance = abs(original - encoded_source_frame)
            if (distance, original) < (previous_distance, previous[0]):
                candidates[displayed] = (original, point)

        remapped_points: list[dict[str, Any]] = []
        for displayed in sorted(candidates):
            point = candidates[displayed][1]
            point["frame"] = displayed
            remapped_points.append(point)
        if "points" in track:
            track["points"] = remapped_points
        if remapped_points:
            track["start_frame"] = int(remapped_points[0]["frame"])
            track["end_frame"] = int(remapped_points[-1]["frame"])
            n_gaps = sum(point.get("gap") is True for point in remapped_points)
            track["n_gaps"] = n_gaps
            track["n_points"] = len(remapped_points) - n_gaps
        else:
            for key in ("start_frame", "end_frame"):
                if key in track:
                    track[key] = remap(track[key])

        for seg in track.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            start = remap(seg.get("start_frame"))
            end = remap(seg.get("end_frame"))
            if start is not None and end is not None:
                seg["start_frame"] = min(start, end)
                seg["end_frame"] = max(start, end)

        # Segments are contractually contained by their track. A rounding edge
        # at either end is clipped rather than producing an invalid bundle.
        if remapped_points:
            for seg in track.get("segments") or []:
                if not isinstance(seg, dict):
                    continue
                seg["start_frame"] = max(
                    track["start_frame"], int(seg.get("start_frame", track["start_frame"]))
                )
                seg["end_frame"] = min(
                    track["end_frame"], int(seg.get("end_frame", track["end_frame"]))
                )
    for det in doc.get("detections") or []:
        if isinstance(det, dict) and "frame" in det:
            det["frame"] = remap(det["frame"])


# ─────────────────────────────────────────────────────────────────────────────
# bundle
# ─────────────────────────────────────────────────────────────────────────────


def _as_result_doc(result: Any, include_detections: bool) -> dict[str, Any]:
    if isinstance(result, Result):
        return result_to_dict(result, include_detections=include_detections)
    if isinstance(result, dict):
        if result.get("schema") != SCHEMA_RESULT:
            raise ValueError(
                f"expected a {SCHEMA_RESULT} document or an mtrack.types.Result; "
                f'got a dict with schema={result.get("schema")!r}'
            )
        # _jsonable also deep-copies, so the caller's document is never mutated.
        return _jsonable(copy.deepcopy(result))
    raise TypeError(
        f"result must be an mtrack.types.Result or an {SCHEMA_RESULT} dict; "
        f"got {type(result).__name__}"
    )


def _refreshed_trust(result: Any, doc: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The trust block these rules give a result whose stored block is older.

    ``qc.trust`` is identity-covered, and a curation log binds to the result
    identity, so a page built from an older result keeps the stored block and
    carries this one in ``params.viewer.trust``, which identity excludes. It
    is offered only when it decides the same status for the same reasons as
    the stored block: the same blocking reasons in the same order, and for a
    number usable with caveats the same caveats, so the line names the reason
    it named before. The page checks the statuses again
    (``viewer/src/model.js``). None when the stored block is current, the rules
    cannot run on this document, or they decide differently.
    """
    from types import SimpleNamespace  # noqa: PLC0415

    from .trust import current_trust_block, is_trust_block, trust_for_result  # noqa: PLC0415

    qc = doc.get("qc")
    if not isinstance(qc, dict) or not is_trust_block(qc.get("trust")):
        return None
    if current_trust_block(qc) is not None:
        return None
    if isinstance(result, Result):
        subject: Any = result
    else:
        # The same adaptation ``mtrack.table`` uses for a result document.
        source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
        calib = SimpleNamespace(
            pixel_size_um=source.get("pixel_size_um"),
            frame_interval_s=source.get("frame_interval_s"),
            source=source.get("calibration_source", "assumed"),
            pixel_size_source=source.get("pixel_size_calibration_source"),
            frame_interval_source=source.get("frame_interval_calibration_source"),
        )
        subject = SimpleNamespace(
            qc=copy.deepcopy(qc),
            summary=copy.deepcopy(doc.get("summary") or {}),
            flags=copy.deepcopy(qc.get("flags") or []),
            calib=calib,
            source=SimpleNamespace(**source),
            params=copy.deepcopy(doc.get("params") or {}),
        )
    try:
        block = trust_for_result(subject)
    except Exception:  # noqa: BLE001 - an old document the rules cannot read keeps its block
        return None
    if not is_trust_block(block):
        return None

    def decision(entry: Any) -> tuple[Any, ...]:
        caveats = entry.get("caveats") if entry.get("status") == "usable_with_caveats" else []
        return (
            entry.get("status"),
            tuple(r.get("code") for r in entry.get("blocking") or [] if isinstance(r, dict)),
            tuple(r.get("code") for r in caveats or [] if isinstance(r, dict)),
        )

    stored = qc["trust"]
    if any(decision(stored[q]) != decision(block[q]) for q in ("growth_rate", "event_rates")):
        return None
    return _jsonable(block)


def _pick_movie(result: Any, movie: Any) -> Any:
    if movie is not None:
        return movie
    if isinstance(result, Result):
        return result.movie
    return None


def _movie_identity_mismatches(
    declared: dict[str, Any], report: dict[str, Any], source: Any,
    declared_load: Optional[Mapping[str, Any]] = None,
) -> list[str]:
    """Check that the encoded imagery describes the same movie as the result.
    ``result_id`` covers ``result.source`` but does not cover the sibling image
    payload. Compare the geometry recorded by the encoder and, when a
    :class:`~mtrack.types.Movie` is supplied, the available digest, channel selection
    and z reduction. Use the selected channel index because the decoded frames already
    contain one intensity per pixel. The source dtype describes the file and differs
    from the decoded float32 frames.
    """
    mismatches: list[str] = []

    def compare(
        field: str, actual: Any, kind: type | tuple[type, ...], unset: Any = None
    ) -> None:
        stated = declared.get(field)
        if not isinstance(stated, kind) or isinstance(stated, bool):
            return
        if unset is not None and stated == unset:
            return
        if stated != actual:
            mismatches.append(f"{field} {actual!r} != {stated!r} declared by the result")

    compare("n_frames", report["n_source_frames"], int)
    # ``SourceMeta`` defaults both dimensions to 0, and 0 means "never stated" —
    # the same reading ``curation.py`` takes of these two fields. A result built
    # by hand rather than by a loader has no geometry to contradict, and
    # "unknown" must not be reported as "wrong". ``channel`` gets no such
    # exemption: 0 there is the ordinary first channel, and a movie from
    # channel 1 paired with a result that analysed channel 0 is exactly the
    # same-shape, same-digest swap nothing else can see.
    compare("height_px", report["source_h_px"], int, unset=0)
    compare("width_px", report["source_w_px"], int, unset=0)
    if isinstance(source, Movie):
        # A digest of the frames themselves would cost a full pass over the
        # pixels (a 300×512×512 float32 stack is 300 MB) and there is nothing in
        # the result to compare it against: `source.sha256` is the digest of the
        # *file*, not of the decoded array. So use the file digest, which both
        # sides already carry, costs nothing here, and survives preprocessing —
        # `preprocess._respawn` deep-copies the meta.
        if isinstance(source.meta.sha256, str) and isinstance(declared.get("sha256"), str):
            compare("sha256", source.meta.sha256, str)
        compare("channel", int(source.meta.channel), int)
        compare("z_reduction", source.meta.z_reduction, (str, int))
        # Two images of one file share its digest; the image index tells them apart.
        from .io import image_index, movie_image_index  # noqa: PLC0415

        stated_image = image_index(declared_load)
        if movie_image_index(source) != stated_image:
            mismatches.append(
                f"series {movie_image_index(source)} != {stated_image} declared by the result"
            )
    return mismatches


def _event_marks(result: Any, doc: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Where the result's counted events happened, for the viewer's events layer.

    The rows of :func:`mtrack.events.events_record` (comet endings the
    disappearance rate counts, or a labelled tip's catastrophes and rescues),
    and for comets the rate and the position of every growth interval at risk,
    so the page can count an area it is drawn on by the regions rule (each
    interval where it starts, each ending where the comet was last seen) with
    no estimator of its own. ``None`` when the events cannot be listed.
    """
    if not isinstance(result, Result):
        return None
    try:
        from . import events as _events  # noqa: PLC0415 - optional stage

        record = _events.events_record(result)
    except (ImportError, AttributeError, KeyError, TypeError, ValueError):
        return None
    block: dict[str, Any] = {
        "marker": record["marker"], "columns": list(record["columns"]),
        "rows": record["rows"], "counts": record["counts"],
    }
    if record["marker"] != "comet":
        return _jsonable(block)
    cat = (((doc.get("summary") or {}).get("dynamics") or {}).get("catastrophe") or {})
    risk = cat.get("risk_set") or {}
    if record["n_rows"] != risk.get("n_events_upper"):
        return None  # the rows must be the rate's own endings, or no layer
    fpm = cat.get("freq_per_min") or {}
    rate = fpm.get("upper") if isinstance(fpm, dict) else None
    block["rate_per_min"] = float(rate) if isinstance(rate, (int, float)) else None
    block["min_endings"] = int(_events.MIN_ENDINGS)
    # A rate the result withholds or did not measure is not shown on the page
    # either, in the whole field or in an area: the layer keeps the endings,
    # not the rate. A file saved before trust statuses keeps its rate.
    trust = ((doc.get("qc") or {}).get("trust") or {}).get("event_rates") or {}
    status = trust.get("status") if isinstance(trust, dict) else "unreadable"
    if status is not None and status not in ("usable", "usable_with_caveats"):
        block["rate_per_min"] = None
        return _jsonable(block)
    try:
        at_risk = _events._RiskSet(result)
        n_end, n_iv = at_risk.totals()
        if n_end == record["n_rows"] and n_iv == risk.get("intervals_at_risk_upper"):
            yx = at_risk.intervals[["y_px", "x_px"]].to_numpy(dtype=float).round(4)
            block["at_risk_yx"] = yx.reshape(-1).tolist()
            block["frame_interval_s"] = float(at_risk.dt_s)
    except (AttributeError, KeyError, TypeError, ValueError):
        pass  # the page then counts endings in an area, without a rate
    return _jsonable(block)


def kymograph_lines(record: Any, doc: dict[str, Any]) -> Optional[list[dict[str, Any]]]:
    """The paths of an ``mtrack.kymograph.v1`` record, for the viewer's layer.

    Only when the record sampled the movie this result analysed (the same file
    digest and the same image of that file); each path as its label,
    ``vertices_yx`` in source px, band width and growth direction. ``None``
    otherwise.
    """
    if isinstance(record, (str, Path)):
        record = json.loads(Path(record).read_text(encoding="utf-8"))
    if not isinstance(record, dict) or not isinstance(record.get("rois"), list):
        return None

    def digest(block: Any) -> str:
        # The result writes bare hex, the kymograph record "sha256:<hex>".
        value = (block or {}).get("sha256") if isinstance(block, dict) else None
        return value.removeprefix("sha256:").lower() if isinstance(value, str) else ""

    mine, theirs = digest(doc.get("source")), digest(record.get("source"))
    if not (mine and mine == theirs):
        return None
    from .io import image_index  # noqa: PLC0415

    # Two images of one file share its digest; a kymograph records its image
    # as source.series, as a result does as params.load.series.
    params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
    if image_index(record.get("source")) != image_index(params.get("load")):
        return None
    auto = record.get("auto_measurements") if isinstance(record.get("auto_measurements"), dict) else {}
    letters = {
        line.get("roi_id"): line.get("letter")
        for line in (auto.get("lines") or []) if isinstance(line, dict)
    }
    out = []
    for roi in record["rois"]:
        vertices = roi.get("vertices_yx") if isinstance(roi, dict) else None
        if not isinstance(vertices, list) or len(vertices) < 2:
            continue
        out.append({
            "label": str(roi.get("label") or roi.get("id")),
            "letter": letters.get(roi.get("id")) if isinstance(letters.get(roi.get("id")), str) else None,
            "vertices_yx": [[round(float(y), 3), round(float(x), 3)] for y, x in vertices],
            "width_px": roi.get("width_px"),
            "growth_direction": roi.get("growth_direction"),
        })
    return out or None


def load_viewer_marks(
    path: str | Path, source: dict[str, Any], result_ids: list[str],
    load: dict[str, Any], analysis_frames: int | None,
) -> dict[str, Any]:
    """Check a marks sidecar before embedding it in a page for this movie."""
    from .marks import _clipboard_name, _one_line, load_for_movie

    # Subsampling a viewer changes its timeline, not the source movie clock.
    analysis_frames = analysis_frames or source["n_frames"]
    total = load.get("source_n_frames")
    if type(total) is not int or not analysis_frames <= total <= MAX_SAFE_INTEGER:
        total = None
    indices = load.get("source_frame_indices")
    selection = load.get("frame_range")
    if not isinstance(indices, list) and isinstance(selection, list):
        start, _, step = (selection + [None] * 3)[:3]
        start = 0 if start is None else start
        step = 1 if step is None else step
        if type(start) is int and abs(start) <= MAX_SAFE_INTEGER and type(step) is int and 0 < step <= MAX_SAFE_INTEGER:
            if start >= 0 or total is not None:
                first = start if start >= 0 else max(0, total + start)
                indices = range(first, first + analysis_frames * step, step)
    source_frames = total or analysis_frames
    if isinstance(indices, (list, range)) and len(indices) == analysis_frames and all(
        type(frame) is int and 0 <= frame <= MAX_SAFE_INTEGER and (total is None or frame < total)
        and (index == 0 or frame > indices[index - 1])
        for index, frame in enumerate(indices)
    ):
        source_frames = max(source_frames, indices[-1] + 1)
    name = source.get("filename")
    marks = load_for_movie(path, name=name, sha256=source.get("sha256"),
                           result_ids=result_ids, label="The marks file",
                           bounds=(source_frames, source["height_px"], source["width_px"]),
                           rebind_to=next(iter(result_ids), None))
    if name and "sha256" in marks["movie"]:
        # The verified file may have been renamed since the marks were saved.
        marks["movie"]["name"] = name if _one_line(name) and " · " not in name else _clipboard_name(name)
    return marks


def build_bundle(
    result: Any,
    *,
    movie: Any = None,
    include_detections: bool = True,
    cell_body: Optional[dict[str, Any]] = None,
    kymograph: Any = None,
    simulation: Optional[dict[str, Any]] = None,
    **encode_kw: Any,
) -> dict[str, Any]:
    """Build a complete ``mtrack.viewer.v1`` document.

    Parameters
    ----------
    result
        A :class:`~mtrack.types.Result`, or an already-serialised
        ``mtrack.result.v1`` dict.
    movie
        Imagery to embed. Defaults to ``result.movie`` when `result` is a
        :class:`Result`. Pass ``movie=False`` to force a tracks-only bundle.
    include_detections
        Embed the per-frame detections table. Off makes the bundle much smaller
        on dense movies; the viewer simply hides its "Detections" toggle.
    **encode_kw
        Forwarded to :func:`encode_movie_with_report`.
    """
    doc = _as_result_doc(result, include_detections)
    from .io import _document_result_identity  # noqa: PLC0415

    # Never propagate or re-sign a stale declaration. Dict input is useful for
    # connector paths, but it is still untrusted input and must identify the
    # content it actually carries before viewer-only adaptation begins.
    source_result_id = _document_result_identity(doc)
    declared_result_id = doc.get("result_id")
    if (
        declared_result_id is not None
        and declared_result_id != source_result_id
    ):
        raise ValueError(
            "result_id does not match the result content; refuse to build a "
            "viewer from a stale or modified result document"
        )
    doc["result_id"] = source_result_id
    source = _pick_movie(result, movie)
    refreshed = _refreshed_trust(result, doc)
    transport = {"trust": refreshed} if refreshed is not None else {}
    if cell_body is not None:
        # Display context from mtrack.biology.viewer_cell_body (transport, outside
        # the result's identity): the viewer's away/toward colours read it.
        transport["cell_body"] = copy.deepcopy(cell_body)
    events = _event_marks(result, doc)
    if events is not None:
        # Where the counted events happened (transport, outside identity): the
        # viewer's events layer draws them and recounts them inside a region.
        transport["events"] = events
    lines = kymograph_lines(kymograph, doc) if kymograph is not None else None
    if lines:
        # The paths of kymographs made from this movie, as an optional layer.
        transport["kymograph_lines"] = lines
    if isinstance(simulation, dict):
        # A simulated movie's known answer, so the page says it is simulated
        # and shows the true rate beside the measured one (mtrack synth --html).
        true_rate = simulation.get("true_growth_rate_um_min")
        transport["simulation"] = {
            "preset": str(simulation.get("preset") or ""),
            "true_growth_rate_um_min": (
                float(true_rate) if isinstance(true_rate, (int, float)) else None
            ),
        }

    bundle: dict[str, Any] = {"schema": SCHEMA_VIEWER, "result": doc, "movie": None}
    if source is None or source is False:
        params = doc.setdefault("params", {})
        if isinstance(params, dict):
            params["viewer"] = {"movie_embedded": False, "frame_stride": 1, **transport}
        doc["result_id"] = _document_result_identity(doc)
        return bundle

    movie_block, report = encode_movie_with_report(source, **encode_kw)
    result_source = doc.get("source")
    if isinstance(result_source, dict):
        params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
        mismatches = _movie_identity_mismatches(
            result_source, report, source, params.get("load")
        )
        if mismatches:
            # A hard error, like the stale-``result_id`` refusal above: a bundle
            # whose imagery is not the imagery that was analysed is not a
            # degraded viewer, it is a wrong one, and everything curated from it
            # would be filed against a result_id that verifies.
            raise ValueError(
                "the movie does not match the result it illustrates ("
                + "; ".join(mismatches)
                + "); refuse to build a viewer whose imagery is not the "
                "imagery that was analysed"
            )
    params = doc.setdefault("params", {})
    if isinstance(params, dict):
        params["viewer"] = {"movie_embedded": True, **report, **transport}

    if report["frame_stride"] > 1:
        if isinstance(params, dict):
            params["viewer"]["source_result_id"] = source_result_id
        _remap_frames(doc, report["frame_stride"], report["n_encoded_frames"])
        body_block = params["viewer"].get("cell_body") if isinstance(params, dict) else None
        if isinstance(body_block, dict) and isinstance(body_block.get("segments"), dict):
            st, last = int(report["frame_stride"]), max(0, int(report["n_encoded_frames"]) - 1)
            for rows in body_block["segments"].values():
                for row in rows:
                    row[1] = min(last, max(0, int(round(row[1] / st))))
                    row[2] = min(last, max(0, int(round(row[2] / st))))
        events_block = params["viewer"].get("events") if isinstance(params, dict) else None
        if isinstance(events_block, dict):
            st, last = int(report["frame_stride"]), max(0, int(report["n_encoded_frames"]) - 1)
            for row in events_block.get("rows") or []:
                row[1] = min(last, max(0, int(round(row[1] / st))))
        qc = doc.setdefault("qc", {})
        if isinstance(qc, dict):
            # ``params.viewer`` is deliberately excluded from scientific
            # identity. Mirror every timeline-changing field under QC, which
            # *is* identity-covered, so deleting or rewriting the transport
            # metadata cannot silently re-enable curation or compress time.
            qc["viewer_adaptation"] = {
                "frame_stride": report["frame_stride"],
                "source_result_id": source_result_id,
                "n_source_frames": report["n_source_frames"],
                "n_encoded_frames": report["n_encoded_frames"],
            }
            flags = qc.setdefault("flags", [])
            if isinstance(flags, list):
                flags.append(
                    {
                        "level": "info",
                        "code": "viewer_frames_subsampled",
                        "message": (
                            f"The embedded movie keeps every {report['frame_stride']}th frame "
                            f"({report['n_encoded_frames']} of {report['n_source_frames']}) to fit "
                            "the viewer byte budget. Track frame indices in this bundle were "
                            "remapped to match; the analysis itself used every frame."
                        ),
                    }
                )
    bundle["movie"] = movie_block
    # Viewer transport metadata itself is excluded from identity. A stride-1
    # bundle therefore keeps the analysis ID; a strided bundle changes source
    # and track frames (plus QC) and receives a distinct, internally valid
    # display-document ID.
    doc["result_id"] = _document_result_identity(doc)
    return bundle


#: Set by the MCP connector to the largest bundle whose offline page still fits
#: in one tool reply. Unset (the Python API, the CLI on its own), nothing changes.
VIEWER_MAX_BYTES_ENV = "MTRACK_VIEWER_MAX_BYTES"


def _viewer_max_bytes_from_env() -> Optional[int]:
    import os  # noqa: PLC0415

    raw = os.environ.get(VIEWER_MAX_BYTES_ENV, "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,15}", raw):
        return None
    return int(raw)


def build_bundle_within(
    result: Any,
    *,
    max_bundle_bytes: Optional[int],
    movie: Any = None,
    include_detections: bool = True,
    **encode_kw: Any,
) -> tuple[dict[str, Any], str]:
    """Build a bundle and, only when its JSON exceeds `max_bundle_bytes`, rebuild it smaller.

    The encoder's byte budget counts raw image bytes, but the bundle carries the
    sheets as base64 (4 characters per 3 bytes) beside the result JSON, so a movie
    inside the budget can still produce a bundle over the limit. A bundle at or
    under the limit is returned exactly as :func:`build_bundle` made it. Over it,
    the movie is re-encoded with a budget sized to the room the sheets actually
    have; the encoder's own ladder (downscale, then quality) does the reducing.
    A rebuild that would need a frame stride is discarded, because a stride moves
    points to the nearest kept frame and changes per-track frame counts. The
    tracks, summary and QC are not recomputed. Sizes are counted as the page
    carries the bundle (:func:`_page_bytes`). Any bundle that was over the limit
    records it in ``result.params.viewer.fitted_to_bytes``, outside the result
    identity, so the connector knows writing it again will not shrink it more.

    Returns the bundle and its JSON text. The text can still exceed the limit
    (no stride-free encoding fits); the caller decides what to do then.
    """
    bundle = build_bundle(
        result, movie=movie, include_detections=include_detections, **encode_kw
    )
    text = _dump_json(bundle)
    size = _page_bytes(text)
    if max_bundle_bytes is None or size <= max_bundle_bytes or not bundle.get("movie"):
        return bundle, text
    original = bundle
    original_stride = original["result"]["params"]["viewer"]["frame_stride"]
    budget_mb = float(encode_kw.pop("byte_budget_mb", 24.0))
    for _attempt in range(4):
        movie_block = bundle["movie"]
        sheet_chars = sum(len(sheet) for sheet in movie_block["sheets"])
        room = max_bundle_bytes - (size - sheet_chars) - 64 * len(movie_block["sheets"])
        if room <= 0:
            # The result JSON alone is over the limit (dense detections), so
            # no movie encoding can fit. Mark the attempt so the connector does
            # not promise that writing the bundle again would fit.
            params = bundle["result"].get("params")
            if isinstance(params, dict) and isinstance(params.get("viewer"), dict):
                params["viewer"]["fitted_to_bytes"] = int(max_bundle_bytes)
            text = _dump_json(bundle)
            break
        # 3 raw bytes per 4 base64 characters, less 2% for the remapped track
        # text and the encoder's measured-versus-budget slack.
        target_mb = (room * 3 / 4) * 0.98 / (1024 * 1024)
        budget_mb = min(target_mb, budget_mb * 0.9)
        bundle = build_bundle(
            result,
            movie=movie,
            include_detections=include_detections,
            byte_budget_mb=budget_mb,
            **encode_kw,
        )
        if bundle["result"]["params"]["viewer"]["frame_stride"] != original_stride:
            # A frame stride moves points to the nearest kept frame and changes
            # per-track frame counts, so fitting never adds one: keep the
            # original, marked, and let the connector refuse it.
            bundle = original
            original["result"]["params"]["viewer"]["fitted_to_bytes"] = int(max_bundle_bytes)
            text = _dump_json(original)
            break
        params = bundle["result"].get("params")
        if isinstance(params, dict) and isinstance(params.get("viewer"), dict):
            params["viewer"]["fitted_to_bytes"] = int(max_bundle_bytes)
        text = _dump_json(bundle)
        size = _page_bytes(text)
        if size <= max_bundle_bytes:
            break
    return bundle, text


def _page_bytes(text: str) -> int:
    """Bytes the bundle takes inside the page: the connector writes <, > and & as \\u003C-style escapes."""
    return len(text.encode("utf-8")) + 5 * (text.count("<") + text.count(">") + text.count("&"))


def _dump_json(bundle: dict[str, Any]) -> str:
    return json.dumps(bundle, allow_nan=False, separators=(",", ":"), default=_jsonable)


def write_bundle(
    result: Any,
    path: str | Path,
    *,
    movie: Any = None,
    include_detections: bool = True,
    **encode_kw: Any,
) -> tuple[Path, int]:
    """Write the ``mtrack.viewer.v1`` JSON alone (the MCP App path).

    Returns the path written and its size in bytes. The complete bundle
    atomically replaces the destination after a successful private temporary
    write.
    """
    # Fit only when the connector asks (MTRACK_VIEWER_MAX_BYTES); otherwise this
    # is exactly build_bundle followed by _dump_json.
    _bundle, text = build_bundle_within(
        result,
        max_bundle_bytes=_viewer_max_bytes_from_env(),
        movie=movie,
        include_detections=include_detections,
        **encode_kw,
    )
    from .io import _atomic_write_bytes

    out = _atomic_write_bytes(path, text.encode("utf-8"))
    return out, len(text.encode("utf-8"))


# ─────────────────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────────────────

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en"{theme_attr}>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; font-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="mtrack-title" content="{title_attr}">
<meta name="mtrack-build" content="{build_hash}">
<title>{title_text}</title>
<!-- An empty data: icon: without it the browser would issue a /favicon.ico
     request, which is the one network access an otherwise offline file makes. -->
<link rel="icon" href="data:,">
<style>
{css}
</style>
</head>
<body>
<div id="mtrack-root"></div>
<script type="application/json" id="mtrack-bundle">{bundle}</script>
<script>
{js}
</script>
</body>
</html>
"""


def _escape_html_text(value: str) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _escape_attr(value: str) -> str:
    return _escape_html_text(value).replace('"', "&quot;")


def _escape_js_for_script(text: str) -> str:
    """Neutralise sequences that would close the inlined ``<script>`` element.

    ``viewer/build.mjs`` already refuses to emit a bundle containing these, so
    this is the second line of defence — it matters when assets are supplied by
    something other than that build. ``</script`` can only occur inside a string,
    comment or regex in valid JavaScript, and ``<\\/script`` is equivalent in all
    three, so the substitution is safe wherever it can possibly apply.
    """
    return (
        text.replace("</script", "<\\/script")
        .replace("<!--", "<\\!--")
        .replace("]]>", "]\\]>")
    )


def _escape_css_for_style(text: str) -> str:
    """Neutralise a closing tag inside the inlined ``<style>`` element.

    HTML raw-text parsing ignores CSS string and comment boundaries, so even a
    literal ``</style>`` inside ``content: "..."`` ends the element. Escaping
    the slash is CSS-equivalent wherever valid CSS can contain the sequence and
    leaves malformed hostile input inert rather than executable.
    """
    return re.sub(
        r"</style",
        lambda match: "<\\/" + match.group(0)[2:],
        text,
        flags=re.IGNORECASE,
    )


def _escape_json_for_script(text: str) -> str:
    """Make a JSON payload safe inside ``<script type="application/json">``.

    Only ``</`` can terminate the element early, and ``<!--`` can start a
    comment in the legacy HTML parser. Escaping the ``<`` as ``\\u003c`` keeps
    the document valid JSON while making both impossible. Line separators are
    escaped for the benefit of older parsers.
    """
    return (
        text.replace("<", "\\u003c")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def _load_assets() -> tuple[str, str, str]:
    try:
        from ._viewer_assets import BUILD_HASH, VIEWER_CSS, VIEWER_JS
    except ImportError as exc:  # pragma: no cover - only when the build is missing
        raise RuntimeError(
            "The browser bundle has not been built. Run `node viewer/build.mjs` "
            "from the repository root to generate python/src/mtrack/_viewer_assets.py."
        ) from exc
    return VIEWER_JS, VIEWER_CSS, BUILD_HASH


def write_html(
    result: Any,
    path: str | Path,
    *,
    movie: Any = None,
    title: Optional[str] = None,
    theme: Literal["dark", "light", "auto"] = "light",
    include_detections: bool = True,
    **encode_kw: Any,
) -> tuple[Path, int]:
    """Write one self-contained interactive HTML file.

    Everything is inlined: the CSS, the JavaScript, and the
    ``mtrack.viewer.v1`` bundle as a JSON script element with
    ``id="mtrack-bundle"``. There are no external requests of any kind, so the
    file works offline, from ``file://``, and under a strict Content-Security
    Policy — which is what Claude Science's MCP App sandbox applies.

    ``theme`` pins the colour scheme of the page around the movie. The default
    is ``"light"``; the movie itself always sits on a black matte, in every
    theme. ``"dark"`` pins the dark theme, and ``"auto"`` follows the reader's
    ``prefers-color-scheme``. The theme is written as ``data-theme`` on
    ``<html>`` in all three cases, because a page with no attribute renders
    light. The viewer's own toggle overrides whichever you choose.

    Returns the path written and its size in bytes. The complete HTML file
    atomically replaces the destination after a successful private temporary
    write.
    """
    if theme not in ("dark", "light", "auto"):
        raise ValueError(f'theme must be "dark", "light" or "auto"; got {theme!r}')
    bundle = build_bundle(
        result, movie=movie, include_detections=include_detections, **encode_kw
    )
    js, css, build_hash = _load_assets()

    if title is None:
        source = bundle["result"].get("source") or {}
        sim = ((bundle["result"].get("params") or {}).get("viewer") or {}).get("simulation")
        if not source.get("filename") and isinstance(sim, dict):
            preset = str(sim.get("preset") or "")
            title = "Simulated movie" + (f" ({preset})" if preset else "")
        else:
            title = str(source.get("filename") or "mtrack tracking result")

    html = _HTML_TEMPLATE.format(
        title_attr=_escape_attr(title),
        title_text=_escape_html_text(f"{title} — mtrack"),
        build_hash=_escape_attr(build_hash),
        theme_attr=f' data-theme="{theme}"',
        css=_escape_css_for_style(css),
        bundle=_escape_json_for_script(_dump_json(bundle)),
        js=_escape_js_for_script(js),
    )
    data = html.encode("utf-8")
    from .io import _atomic_write_bytes

    out = _atomic_write_bytes(path, data)
    return out, len(data)


def bundle_size_report(bundle: dict[str, Any]) -> dict[str, int]:
    """Byte accounting for a built bundle — handy when tuning the budget."""
    movie = bundle.get("movie") or {}
    sheets: Iterable[str] = movie.get("sheets") or []
    sheet_chars = sum(len(s) for s in sheets)
    total = len(_dump_json(bundle).encode("utf-8"))
    return {
        "total_json_bytes": total,
        "sheet_base64_bytes": sheet_chars,
        "sheet_binary_bytes": int(movie.get("bytes") or 0),
        "result_bytes": total - sheet_chars,
    }

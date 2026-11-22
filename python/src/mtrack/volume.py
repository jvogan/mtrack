"""The data behind the 3D view of a z-stack's plane gallery.

``mtrack planes`` writes a gallery page of the tracked planes; for its 3D
view this module reads every plane of the stack at the frames the plane tiles
show, shrinks each plane to at most :data:`MAX_SIDE_PX` on its long side (by
averaging blocks of pixels, then a light blur of :data:`SMOOTH_PX`), maps the
recorded intensities to 0-255 by the rule of :func:`tone` and stores each
time point as one JPEG sheet of all planes. The page draws the brightest
point along each line of sight.

The block measures nothing: it holds pictures and the file's calibration.
"""

from __future__ import annotations

import base64
import io as _io
import math
import os
import re
from typing import Any, Mapping, Optional, Sequence

import numpy as np

__all__ = ["SCHEMA_VOLUME", "VOLUME_MAX_BYTES", "z_step_um", "levels", "tone", "build"]

SCHEMA_VOLUME = "mtrack.gallery.volume.v1"
#: Most bytes the 3D view may add to a page (its sheets, base64).
VOLUME_MAX_BYTES = 4_000_000
#: Longest side of a plane in the 3D view, in pixels.
MAX_SIDE_PX = 160
#: Most voxels in one time point.
MAX_VOXELS = 1_500_000
#: Fewest time points worth playing; below this the view keeps one.
MIN_TIME_POINTS = 8
#: JPEG quality of the sheets.
QUALITY = 60
#: Blur (Gaussian sigma, in shrunk pixels) after shrinking: the brightest point
#: along a line of sight otherwise picks up pixel noise as haze, and the noise
#: costs most of the bytes.
SMOOTH_PX = 0.7
#: The percentiles the plane tiles map to black and white; 3D's black never goes below theirs.
DISPLAY_PERCENTILES = (1.0, 99.7)
#: 3D's black and white: these percentiles of the brightest-point picture seen from above.
TOP_PERCENTILES = (5.0, 99.7)
#: 3D's curve between black and white: a power below 1 lifts dim values.
GAMMA = 0.6
#: Pixels read at a time per plane: bounds memory on long movies.
CHUNK_BYTES = 64_000_000


def z_step_um(path: str | os.PathLike[str], series: Optional[int | str] = None) -> Optional[float]:
    """The distance between planes in µm, as a TIFF file records it, or ``None``.

    OME-TIFF: ``PhysicalSizeZ`` of the image read (its unit, µm by default).
    ImageJ TIFF: ``spacing`` in ``zunit`` or ``unit``. Other files, and values
    outside the believable optical-section range, give ``None``.
    """
    from .io import MAX_Z_SPACING_UM, MIN_Z_SPACING_UM, _length_to_um  # noqa: PLC0415

    name = str(path).lower()
    if not name.endswith((".tif", ".tiff", ".btf", ".tf2", ".tf8")):
        return None
    try:
        import tifffile  # noqa: PLC0415

        with tifffile.TiffFile(str(path)) as tif:
            value: Optional[float] = None
            if tif.is_ome and tif.ome_metadata:
                value = _ome_z_step(tif.ome_metadata, series)
            elif tif.is_imagej and tif.imagej_metadata:
                meta = tif.imagej_metadata
                spacing = meta.get("spacing")
                unit = meta.get("zunit") or meta.get("unit")
                value = _length_to_um(float(spacing), unit) if spacing else None
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return None
    if value is None or not math.isfinite(value) or not MIN_Z_SPACING_UM <= value <= MAX_Z_SPACING_UM:
        return None
    return float(f"{value:.6g}")


def _ome_z_step(xml: str, series: Optional[int | str]) -> Optional[float]:
    from .io import _length_to_um  # noqa: PLC0415

    pixels = re.findall(r"<(?:\w+:)?Pixels\b[^>]*>", xml)
    index = series if isinstance(series, int) else 0
    if not pixels or not 0 <= index < len(pixels):
        return None
    attrs = dict(re.findall(r'(\w+)="([^"]*)"', pixels[index]))
    if "PhysicalSizeZ" not in attrs:
        return None
    return _length_to_um(float(attrs["PhysicalSizeZ"]), attrs.get("PhysicalSizeZUnit") or "µm")


def _shrink(frames: np.ndarray, factor: int) -> np.ndarray:
    """Average ``factor`` x ``factor`` blocks; the last odd rows and columns drop."""
    if factor == 1:
        return frames.astype(np.float32, copy=False)
    t, h, w = frames.shape
    h2, w2 = h // factor, w // factor
    cut = frames[:, :h2 * factor, :w2 * factor].astype(np.float32, copy=False)
    return cut.reshape(t, h2, factor, w2, factor).mean(axis=(2, 4))


def _plane_frames(path: str, axes: Optional[str], channel: int, plane: int,
                  frames: Sequence[int], series: Optional[int | str], factor: int) -> np.ndarray:
    """One plane at ``frames``, shrunk by ``factor`` and blurred, as float32 (for a worker)."""
    from .io import load_movie  # noqa: PLC0415

    out = []
    first = 0
    while first < len(frames):
        start = int(frames[first])
        head = load_movie(path, axes=axes, channel=channel, z=plane, compute_hash=False,
                          frame_range=(start, start + 1), series=series)
        per = max(1, CHUNK_BYTES // max(1, head.frames[0].size * 4))
        chunk = [int(f) for f in frames[first:first + per]]
        movie = head if len(chunk) == 1 else load_movie(
            path, axes=axes, channel=channel, z=plane, compute_hash=False,
            frame_range=(chunk[0], chunk[-1] + 1), series=series)
        picked = np.asarray(movie.frames)[[f - chunk[0] for f in chunk]]
        out.append(_shrink(picked, factor))
        first += len(chunk)
    from scipy.ndimage import gaussian_filter  # noqa: PLC0415

    return gaussian_filter(np.concatenate(out, axis=0), (0, SMOOTH_PX, SMOOTH_PX)).astype(np.float32, copy=False)


def levels(stack: np.ndarray, floor: float) -> tuple[float, float]:
    """3D's black and white: :data:`TOP_PERCENTILES` of the brightest point down each column.

    ``stack`` is (time, plane, y, x); ``floor`` is the tiles' black, the
    lowest the black may go (a padded edge of zeros would otherwise set it).
    """
    top = stack.max(axis=1)
    black, white = (float(v) for v in np.nanpercentile(top, TOP_PERCENTILES))
    black = max(black, floor) if math.isfinite(black) else floor
    return black, white if math.isfinite(white) and white > black else black + 1.0


def tone(values: np.ndarray, black: float, white: float) -> np.ndarray:
    """Recorded intensities to 0-255 for the 3D view.

    The rule: black and white come from the brightest-point picture itself
    (:func:`levels`): its 5th percentile, so the space around the cell is
    dark, and its 99.7th, so the spindle poles and the cell's bright middle
    keep their structure instead of burning out to flat white; between them
    the power :data:`GAMMA`, a gentle curve that lifts dim values, so faint
    comets near the cell's edge stay visible.
    """
    share = np.clip(np.nan_to_num((values - black) / (white - black), nan=0.0), 0.0, 1.0)
    return (255.0 * share ** GAMMA).round().astype(np.uint8)


def _display_range(path: str, axes: Optional[str], channel: int, plane: int,
                   series: Optional[int | str]) -> tuple[float, float]:
    """The best plane's 1st and 99.7th percentile over the whole movie (the tiles' range)."""
    from .io import load_movie  # noqa: PLC0415
    from .viewer import _stack_percentiles  # noqa: PLC0415

    movie = load_movie(path, axes=axes, channel=channel, z=plane, compute_hash=False, series=series)
    lo, hi = _stack_percentiles(np.asarray(movie.frames, dtype=np.float32), *DISPLAY_PERCENTILES)
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        hi = lo + 1.0
    return lo, hi


def _sheet(volume: np.ndarray, cols: int, quality: int) -> str:
    """All planes of one time point as one JPEG, row by row, base64."""
    from PIL import Image  # noqa: PLC0415

    n_z, h, w = volume.shape
    rows = math.ceil(n_z / cols)
    sheet = np.zeros((rows * h, cols * w), dtype=np.uint8)
    for k in range(n_z):
        r, c = divmod(k, cols)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = volume[k]
    buf = _io.BytesIO()
    Image.fromarray(sheet).save(buf, "JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _keep(sizes: Sequence[int], budget: int) -> list[int]:
    """Indices of the time points to keep: all, every n-th, or only the first."""
    n = len(sizes)
    for step in range(1, n + 1):
        kept = list(range(0, n, step))
        if len(kept) < MIN_TIME_POINTS and step > 1:
            break
        if sum(sizes[i] for i in kept) <= budget:
            return kept
    return [0]


def build(
    path: str | os.PathLike[str],
    *,
    n_z: int,
    n_frames: int,
    height_px: int,
    width_px: int,
    best_plane: int,
    pixel_size_um: Optional[float],
    axes: Optional[str] = None,
    channel: int = 0,
    series: Optional[int | str] = None,
    max_frames: int = 60,
    budget: int = VOLUME_MAX_BYTES,
    pool: Any = None,
) -> dict[str, Any]:
    """The 3D view's block: every plane at the frames the tiles show, within ``budget`` bytes.

    The tiles show every n-th frame when a movie has more than ``max_frames``
    (n rounded up); the block takes the same frames, then every second, third
    and so on of them until its sheets fit ``budget``, keeping at least
    :data:`MIN_TIME_POINTS`; failing that it keeps the first frame alone.
    ``pool`` (``planes._pool``) reads the planes side by side.
    """
    from .planes import _in_order  # noqa: PLC0415

    path = str(path)
    stride = math.ceil(n_frames / max_frames) if n_frames > max_frames else 1
    frames = list(range(0, n_frames, stride))
    factor = max(1, math.ceil(max(height_px, width_px) / MAX_SIDE_PX))
    while (height_px // factor) * (width_px // factor) * n_z > MAX_VOXELS:
        factor += 1
    lo, _ = _display_range(path, axes, channel, best_plane, series)
    planes = _in_order(pool, _plane_frames,
                       [(path, axes, channel, z, frames, series, factor) for z in range(n_z)])
    _, h, w = planes[0].shape
    stack = np.empty((len(frames), n_z, h, w), np.float32)  # (time, z, y, x)
    for z in range(n_z):
        stack[:, z] = planes[z]
        planes[z] = None
    black, white = levels(stack, lo)
    cols = max(1, min(n_z, math.ceil(math.sqrt(n_z * h / max(1, w)))))
    sheets = [_sheet(tone(stack[i], black, white), cols, QUALITY) for i in range(len(frames))]
    kept = _keep([len(s) for s in sheets], budget)
    z_step = z_step_um(path, series)
    return {
        "schema": SCHEMA_VOLUME,
        "n_z": int(n_z),
        "best_plane": int(best_plane),
        "source_width_px": int(width_px),
        "source_height_px": int(height_px),
        "width": int(w),
        "height": int(h),
        "factor": int(factor),
        "cols": int(cols),
        "pixel_size_um": pixel_size_um,
        "z_step_um": z_step,
        "n_frames": int(n_frames),
        "frames": [frames[i] for i in kept],
        "display": {"black": black, "white": white, "gamma": GAMMA, "percentiles": list(TOP_PERCENTILES),
                    "floor": lo, "plane": int(best_plane)},
        "sheets": [sheets[i] for i in kept],
    }


def sheet_bytes(block: Optional[Mapping[str, Any]]) -> int:
    """Bytes the block's sheets take in a page (0 without a block)."""
    return sum(len(s) for s in block["sheets"]) if block else 0

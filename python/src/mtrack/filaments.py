"""Kymograph sampling and ridge-component geometry.

Kymographs
----------
A kymograph samples intensity along a line through a microtubule and stacks one
sampled row per selected source frame. A moving end produces a sloped trace.
The sampled matrix is derived from the movie using the recorded interpolation
and strip-reduction settings. The review artifact shows the source projection
and ROI beside the matrix so the reviewer can check the sampling geometry
before measuring a segment.

The slope arithmetic, stated once::

    speed [µm/min] = slope [px/frame] * pixel_size [µm/px] * 60 [s/min]
                                      / frame_interval [s/frame]

with the kymograph's **x axis in pixels along the line** and its **y axis in
frames**. Note that the conventional way of drawing a kymograph puts time on the
vertical axis, so what is measured with a line tool is usually
``frames per pixel`` — the reciprocal. :func:`kymograph_slope_to_um_min` takes
px/frame; divide 1 by your measurement first if you read it the other way, or
use :func:`kymograph_slope_from_um_min` to go back.

Filament detection
------------------
Ridge filters (Frangi, Sato, Meijering) respond to locally tubular structure.
This module uses them for two purposes:

* **ROI generation** — propose line ROIs for reviewer selection, and
* **QC** — is there filamentous structure here at all, how long are the
  filaments, are they oriented (a bundled or aligned array behaves differently
  from an isotropic one)?

Ridge components do not provide per-filament segmentation accuracy. Crossing
microtubules merge into one skeleton component and are
reported as one filament; bundles read as a single thick filament; the reported
length of a crossed filament is an underestimate. Every function here reports
the number of components and their sizes so those failures are visible rather
than hidden. Do not build a length distribution for a paper out of
:func:`detect_filaments`.
"""

from __future__ import annotations

import math
from numbers import Integral, Real
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence, Union

import numpy as np
from scipy import ndimage as ndi

from .types import (
    Calibration,
    Kymograph,
    KymographDirection,
    KymographDirectionSource,
    KymographImageStage,
    KymographMarkerMode,
    KymographReviewStatus,
    Movie,
)

__all__ = [
    "Kymograph",
    "LineROI",
    "FilamentDetection",
    "kymograph",
    "kymograph_coords",
    "line_kymograph",
    "sample_kymograph",
    "track_kymograph",
    "kymograph_slope_to_um_min",
    "kymograph_slope_from_um_min",
    "detect_filaments",
    "auto_kymograph_lines",
    "RIDGE_FILTERS",
    "DEFAULT_RIDGE_FILTER",
]

#: Ridge filters available in scikit-image 0.26, verified present at import
#: time. ``sato`` is the default: it is the cheapest of the three, has a single
#: meaningful parameter (``sigmas``), and responds most cleanly to the thin,
#: near-uniform-width lines that microtubules actually are. ``frangi`` adds
#: vesselness shape terms that matter more for branching vasculature than for
#: microtubules; ``meijering`` was designed for neurites and is the most
#: sensitive to faint structure but also to noise.
RIDGE_FILTERS = ("sato", "frangi", "meijering")

#: The default, and the only one held to strict accuracy criteria by the test
#: suite. Measured on a fixture of three straight lines at known lengths and
#: angles: sato recovers 3/3 filaments with exact orientations and no spurious
#: components, where frangi yields 4 spurious components and its three longest
#: components skip the 0-degree line entirely. Frangi's vesselness combines both
#: Hessian eigenvalues with a blobness term tuned for tubular structures of a
#: particular contrast profile, so on thin straight lines it fires at junctions
#: and fragments; sato's simpler ridge measure suits one-pixel-wide filaments.
DEFAULT_RIDGE_FILTER = "sato"

_EPS = 1e-12
_MovieLike = Union[Movie, np.ndarray]


def _frames(movie: _MovieLike) -> np.ndarray:
    """Accept a :class:`~mtrack.types.Movie` or a bare ``(T, Y, X)`` array."""
    arr = movie.frames if isinstance(movie, Movie) else np.asarray(movie)
    if arr.ndim == 2:
        arr = arr[None, ...]
    if arr.ndim != 3:
        raise ValueError(f"expected a (T, Y, X) movie, got shape {arr.shape}")
    return arr


def _frame_indices(
    frames: Optional[Sequence[int]],
    n_frames: int,
) -> list[int]:
    """Validate a loaded-view frame selection without lossy coercion.

    Frame numbers are provenance, not generic numeric controls. Converting a
    value such as ``1.9`` with ``int()`` silently samples frame 1 while making
    the caller believe frame 1.9 was used. Integral real values remain accepted
    for parity with the public record validators.
    """
    if frames is None:
        if n_frames <= 0:
            raise ValueError("frames must select at least one movie frame")
        return list(range(n_frames))
    try:
        raw_values = list(frames)
    except TypeError as exc:
        raise ValueError("frames must be a sequence of integral indices") from exc
    if not raw_values:
        raise ValueError("frames must select at least one movie frame")
    indices: list[int] = []
    for value in raw_values:
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
            raise ValueError(
                f"frames must contain integral indices, got {value!r}"
            )
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"frames must contain integral indices, got {value!r}"
            ) from exc
        if not math.isfinite(number) or not number.is_integer():
            raise ValueError(
                f"frames must contain integral indices, got {value!r}"
            )
        index = int(number)
        if index < 0 or index >= n_frames:
            raise ValueError(
                f"frames must be within 0..{n_frames - 1}; got {value!r}"
            )
        indices.append(index)
    return indices


def _calib_of(movie: _MovieLike, calib: Optional[Calibration]) -> Calibration:
    if calib is not None:
        return calib
    if isinstance(movie, Movie):
        return movie.calib
    return Calibration()


def _axis_calibrated(calib: Calibration, axis: str) -> bool:
    if calib.source != "assumed":
        return True
    source = (
        calib.pixel_size_source
        if axis == "spatial"
        else calib.frame_interval_source
    )
    return source in {"metadata", "user"}


def _require_physical_calibration(
    calib: Calibration,
    operation: str,
    *,
    spatial: bool = True,
    temporal: bool = True,
) -> None:
    """Reject conversions requiring an unmeasured calibration axis."""
    missing = []
    if spatial and not _axis_calibrated(calib, "spatial"):
        missing.append("pixel size")
    if temporal and not _axis_calibrated(calib, "temporal"):
        missing.append("frame interval")
    if missing:
        raise ValueError(
            f"{operation} requires calibrated {' and '.join(missing)}; "
            "calibration source is assumed."
        )


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a finite number, got {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    return number


def _positive_number(value: Any, label: str, *, allow_zero: bool = False) -> float:
    number = _finite_number(value, label)
    if number < 0 or (number == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{label} must be a {qualifier} finite number, got {value!r}")
    return number


def _positive_integer(value: Any, label: str) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Integral):
        raise ValueError(f"{label} must be a positive integer, got {value!r}")
    number = int(value)
    if number < 1:
        raise ValueError(f"{label} must be a positive integer, got {value!r}")
    return number


def _nonnegative_integer(value: Any, label: str) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Integral):
        raise ValueError(f"{label} must be a non-negative integer, got {value!r}")
    number = int(value)
    if number < 0:
        raise ValueError(f"{label} must be a non-negative integer, got {value!r}")
    return number


def _order_of(interpolation: str) -> int:
    m = {"nearest": 0, "linear": 1, "cubic": 3}
    if interpolation not in m:
        raise ValueError(
            f"interpolation must be one of {sorted(m)}, got {interpolation!r}"
        )
    return m[interpolation]


# --------------------------------------------------------------------------- #
# containers
# --------------------------------------------------------------------------- #


@dataclass
class LineROI:
    """A proposed line ROI: a polyline in source pixels, plus why it was chosen."""

    vertices_yx: np.ndarray
    length_px: float
    score: float
    filament_id: int
    mean_response: float
    orientation_rad: float

    @property
    def is_straight(self) -> bool:
        return len(self.vertices_yx) == 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "vertices_yx": [[float(v[0]), float(v[1])] for v in self.vertices_yx],
            "length_px": float(self.length_px),
            "score": float(self.score),
            "filament_id": int(self.filament_id),
            "mean_response": float(self.mean_response),
            "orientation_rad": float(self.orientation_rad),
        }


@dataclass
class FilamentDetection:
    """Output of :func:`detect_filaments`.

    ``segments`` is one row per connected skeleton component — see the module
    docstring for why "one component" is not the same thing as "one filament".
    """

    mask: np.ndarray
    ridge: np.ndarray
    skeleton: np.ndarray
    labels: np.ndarray
    segments: "Any"  # pandas.DataFrame, imported lazily to keep this module light
    calib: Calibration = field(default_factory=Calibration)
    params: dict[str, Any] = field(default_factory=dict)
    paths: list[np.ndarray] = field(default_factory=list)

    @property
    def n_filaments(self) -> int:
        return int(len(self.segments))


# --------------------------------------------------------------------------- #
# kymograph sampling
# --------------------------------------------------------------------------- #


def _polyline_sample_count(
    V: np.ndarray, step: float
) -> tuple[int, np.ndarray, float]:
    """Number of uniform arc-length samples, before any of them is allocated."""
    seg = np.hypot(np.diff(V[:, 0]), np.diff(V[:, 1]))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if total <= _EPS:
        raise ValueError("line has zero length")
    ratio = total / step
    if not math.isfinite(ratio):
        raise ValueError(
            f"step_px={step!r} is too small for a {total:g} px line"
        )
    return int(math.floor(ratio)) + 1, cum, total


def _band_offset_count(width_px: float) -> int:
    """Perpendicular samples across a band ``width_px`` wide: odd, so one is on the line."""
    if width_px <= 1.0:
        return 1
    n_off = max(2, int(round(width_px)))
    return n_off + 1 if n_off % 2 == 0 else n_off


def kymograph_sample_count(
    line: Sequence[Sequence[float]],
    *,
    step_px: float = 1.0,
) -> int:
    """How many samples :func:`kymograph_coords` would return, without making them.

    A size check needs the count, and a tiny ``step_px`` makes the coordinate
    array itself the allocation the check exists to prevent.
    """
    try:
        step = float(step_px)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"step_px must be a positive finite number, got {step_px!r}"
        ) from exc
    if not math.isfinite(step) or step <= 0:
        raise ValueError(
            f"step_px must be a positive finite number, got {step_px!r}"
        )
    V = np.asarray(line, dtype=float)
    if V.ndim != 2 or V.shape[1] != 2 or V.shape[0] < 2:
        raise ValueError(f"line must be at least 2 (y, x) vertices, got {V.shape}")
    return _polyline_sample_count(V, step)[0]


def _resample_polyline(vertices: np.ndarray, step_px: float) -> np.ndarray:
    """Sample a polyline at uniform arc length. Returns ``(L, 2)`` in ``(y, x)``.

    Uniform arc-length spacing is what makes the horizontal axis of the
    kymograph linear in distance, which is what makes the slope a velocity. A
    polyline sampled per-vertex instead would compress distance wherever the
    vertices bunch up.
    """
    try:
        step = float(step_px)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"step_px must be a positive finite number, got {step_px!r}"
        ) from exc
    if not math.isfinite(step) or step <= 0:
        raise ValueError(
            f"step_px must be a positive finite number, got {step_px!r}"
        )
    V = np.asarray(vertices, dtype=float)
    if V.ndim != 2 or V.shape[1] != 2:
        raise ValueError(f"line must be a sequence of (y, x) vertices, got {V.shape}")
    if V.shape[0] < 2:
        raise ValueError("a line needs at least 2 vertices")
    n, cum, total = _polyline_sample_count(V, step)
    s = np.arange(n, dtype=float) * step
    s[-1] = min(s[-1], total)
    y = np.interp(s, cum, V[:, 0])
    x = np.interp(s, cum, V[:, 1])
    return np.column_stack([y, x])


def _perpendiculars(coords: np.ndarray) -> np.ndarray:
    """Unit normals at each sample point, from the local tangent.

    Central differences inside, one-sided at the ends, so a polyline's corner
    gets the average of the two adjacent directions rather than a discontinuity.
    """
    n = coords.shape[0]
    t = np.empty_like(coords)
    if n == 1:
        t[0] = (0.0, 1.0)
    else:
        t[1:-1] = coords[2:] - coords[:-2]
        t[0] = coords[1] - coords[0]
        t[-1] = coords[-1] - coords[-2]
    norm = np.hypot(t[:, 0], t[:, 1])
    norm[norm < _EPS] = 1.0
    t = t / norm[:, None]
    # rotate by 90 degrees in (y, x): (ty, tx) -> (-tx, ty)
    return np.column_stack([-t[:, 1], t[:, 0]])


def kymograph_coords(
    line: Sequence[Sequence[float]],
    *,
    step_px: float = 1.0,
) -> np.ndarray:
    """Sample centres along a line ROI, ``(L, 2)`` in ``(y, x)`` source pixels.

    Exposed separately so the viewer can draw exactly the pixels that were
    sampled, and so a caller can check an ROI before paying for the sampling.
    """
    return _resample_polyline(np.asarray(line, dtype=float), float(step_px))


def kymograph(
    movie: _MovieLike,
    line: Sequence[Sequence[float]],
    width_px: float = 3,
    interpolation: str = "linear",
    *,
    step_px: float = 1.0,
    reduce: str = "mean",
    frames: Optional[Sequence[int]] = None,
    max_cells: Optional[int] = None,
) -> np.ndarray:
    """Sample a line ROI across every frame. Returns ``(T, L)``.

    Parameters
    ----------
    movie
        A :class:`~mtrack.types.Movie` or a ``(T, Y, X)`` array.
    line
        Sequence of ``(y, x)`` vertices in source pixels. Two vertices give a
        straight line; more give a polyline, which is what a curved microtubule
        needs.
    width_px
        Width of the band averaged perpendicular to the line, in pixels. The
        default 3 covers a diffraction-limited microtubule (FWHM ~2.5 px at
        0.107 µm/px) and averages down shot noise without pulling in
        neighbouring filaments. ``width_px <= 1`` samples the line itself.
    interpolation
        ``"nearest"``, ``"linear"`` (default), or ``"cubic"``. Nearest
        quantises the tip position to whole pixels. Cubic can overshoot at a
        sharp intensity edge and produce negative values.
    step_px
        Arc-length spacing of samples along the line. 1.0 keeps the horizontal
        axis in source pixels; use 0.5 to oversample for a smoother slope fit.
    reduce
        How to combine the perpendicular samples: ``"mean"`` (default),
        ``"max"``, or ``"sum"``. ``"max"`` is more robust when the ROI is not
        perfectly centred on the filament, at the cost of a positive noise bias.
    frames
        Optional subset/order of frame indices. Defaults to all frames.
    max_cells
        Optional ceiling, checked before any sample is allocated, on both the
        output (frames x samples) and the perpendicular band sampled in one
        frame (offsets x samples). ``None`` applies no ceiling.

    Returns
    -------
    numpy.ndarray
        ``(T, L)`` float32. Row ``r`` samples source frame ``frames[r]`` when a
        frame list is supplied, or source frame ``r`` otherwise. Column ``i`` is
        distance ``i * step_px`` pixels along the line. Samples outside the
        image are 0.
    """
    arr = _frames(movie)
    idx = _frame_indices(frames, arr.shape[0])
    step = float(step_px)
    if not math.isfinite(step) or step <= 0:
        raise ValueError(f"step_px must be a positive finite number, got {step_px!r}")
    w = float(width_px)
    if not math.isfinite(w) or w <= 0:
        raise ValueError(
            f"width_px must be a positive finite number, got {width_px!r}"
        )
    n_off = _band_offset_count(w)
    if max_cells is not None:
        n_samples = kymograph_sample_count(line, step_px=step)
        if len(idx) * n_samples > max_cells:
            raise ValueError(
                f"the kymograph would hold {len(idx)} frames x {n_samples:,} samples "
                f"= {len(idx) * n_samples:,} float cells; limit is {max_cells:,}. "
                "Raise step_px, shorten the line, or use fewer frames."
            )
        if n_off * n_samples > max_cells:
            raise ValueError(
                f"a {w:g} px band samples {n_off} offsets x {n_samples:,} points "
                f"= {n_off * n_samples:,} per frame; limit is {max_cells:,}. "
                "Narrow width_px or raise step_px."
            )
    coords = _resample_polyline(np.asarray(line, dtype=float), step)
    order = _order_of(interpolation)
    if n_off == 1:
        offsets = np.array([0.0])
    else:
        offsets = np.linspace(-w / 2.0, w / 2.0, n_off)
    normals = _perpendiculars(coords)

    # (n_off, L) grids of sample positions
    ys = coords[None, :, 0] + offsets[:, None] * normals[None, :, 0]
    xs = coords[None, :, 1] + offsets[:, None] * normals[None, :, 1]
    flat = np.stack([ys.ravel(), xs.ravel()])

    if reduce not in ("mean", "max", "sum"):
        raise ValueError(f"reduce must be 'mean', 'max' or 'sum', got {reduce!r}")

    out = np.zeros((len(idx), coords.shape[0]), dtype=np.float32)
    for row, t in enumerate(idx):
        frame = arr[t]
        if not np.issubdtype(frame.dtype, np.floating):
            # map_coordinates returns the input dtype: an integer frame would
            # round every interpolated sample and clip cubic undershoot at 0.
            # float32 matches what load_movie hands the same pixels.
            frame = frame.astype(np.float32)
        v = ndi.map_coordinates(
            frame, flat, order=order, mode="constant", cval=0.0, prefilter=order > 1
        ).reshape(ys.shape)
        if reduce == "mean":
            out[row] = v.mean(axis=0)
        elif reduce == "max":
            out[row] = v.max(axis=0)
        else:
            out[row] = v.sum(axis=0)
    return out


def line_kymograph(
    movie: _MovieLike,
    line: Sequence[Sequence[float]],
    width_px: float = 3,
    interpolation: str = "linear",
    *,
    step_px: float = 1.0,
    reduce: str = "mean",
    frames: Optional[Sequence[int]] = None,
    calib: Optional[Calibration] = None,
    review_status: KymographReviewStatus = "proposed",
    growth_direction: KymographDirection = "unknown",
    direction_source: KymographDirectionSource = "unknown",
    marker_mode: KymographMarkerMode = "unknown",
    image_stage: KymographImageStage = "loaded",
    max_cells: Optional[int] = None,
) -> Kymograph:
    """Sample an explicit line ROI and retain the mapping and provenance.

    :func:`kymograph` remains the compact array-returning primitive. This wrapper
    is the artifact-facing API: it records which rows and source pixels produced
    every intensity value, along with the sampling, direction, marker, and
    review state needed to interpret a measurement.
    Explicit coordinates start as a proposal; pass ``review_status="accepted"``
    only to record an actual reviewer decision.
    """
    arr = _frames(movie)
    frame_indices = np.asarray(
        _frame_indices(frames, arr.shape[0]), dtype=np.int64
    )
    vertices = np.asarray(line, dtype=float)
    image = kymograph(
        arr,
        vertices,
        width_px=width_px,
        interpolation=interpolation,
        step_px=step_px,
        reduce=reduce,
        frames=frame_indices,
        max_cells=max_cells,
    )
    return Kymograph(
        image=image,
        coords_yx=kymograph_coords(vertices, step_px=step_px),
        vertices_yx=vertices,
        width_px=float(width_px),
        step_px=float(step_px),
        calib=_calib_of(movie, calib),
        frame_indices=frame_indices,
        interpolation=interpolation,
        reduce=reduce,
        roi_source="manual",
        review_status=review_status,
        growth_direction=growth_direction,
        direction_source=direction_source,
        marker_mode=marker_mode,
        image_stage=image_stage,
    )


# Descriptive alias for callers that think in terms of sampling rather than ROI
# origin. Keeping one implementation prevents provenance fields from diverging.
sample_kymograph = line_kymograph


def track_kymograph(
    movie: _MovieLike,
    points: "Any",
    track_id: Optional[int] = None,
    *,
    calib: Optional[Calibration] = None,
    width_px: float = 3,
    interpolation: str = "linear",
    step_px: float = 1.0,
    extend_px: Optional[float] = None,
    extend_fraction: float = 0.25,
    curved: bool = False,
    all_frames: bool = True,
    frames: Optional[Sequence[int]] = None,
    reduce: str = "mean",
    review_status: KymographReviewStatus = "proposed",
    growth_direction: KymographDirection = "unknown",
    direction_source: KymographDirectionSource = "unknown",
    marker_mode: KymographMarkerMode = "unknown",
    image_stage: KymographImageStage = "loaded",
    max_cells: Optional[int] = None,
    follow_shape: bool = False,
    padding: Optional[np.ndarray] = None,
) -> Kymograph:
    """Build a kymograph along a tracked trajectory.

    This helper derives an ROI from one point track and samples that ROI over
    the whole movie by default. The dedicated kymograph artifact can therefore
    show intensity before the track starts and after it ends.

    The line is the track's principal axis (the same total-least-squares axis
    :mod:`mtrack.dynamics` projects onto), extended past both ends so a tip
    that grows out of the tracked range is still on the image. A slope read
    off this kymograph and a rate reported by ``segment_tracks`` lie on the same
    geometric axis but can have opposite signs: the kymograph's distance axis
    points along the net start-to-end displacement, while dynamics orients by
    an explicit growth direction or by the first resolvable phase. For
    ``x = 20, 21, 22, 21, 20, 19, 18, 17`` px at 0.1 µm/px and 2 s per frame,
    the kymograph axis points toward -x, so the first phase reads -3 µm/min
    along it and +3 µm/min along a known outward +x axis. Net motion does not
    establish growth polarity for lattice or tip markers; a reviewer has to
    confirm it.

    Parameters
    ----------
    points
        A point table with ``track_id``, ``frame``, ``y_px``, ``x_px``.
    track_id
        Which track. May be omitted only when the table holds exactly one.
    extend_px, extend_fraction
        How far to extend the line beyond the track's extremes. ``extend_px``
        wins if given; otherwise ``extend_fraction`` of the track's own length,
        with a 5 px floor so a nearly stationary track still yields a usable
        window.
    curved
        Follow the track's actual (smoothed) path as a polyline instead of
        fitting a straight axis. Use for a curved microtubule; the straight fit
        is better for a comet, because it does not fold localisation noise into
        the ROI geometry.
    all_frames
        Sample every frame of the movie (default). ``False`` restricts to the
        frames the track spans.
    frames
        Explicit increasing movie-frame indices to sample. When supplied this
        takes precedence over ``all_frames`` and is recorded row-for-row.
    follow_shape
        Let the track's own points choose the path (:func:`track_path_shape`):
        a straight track keeps the principal axis unchanged, a bent one gets
        its fitted curve, and one that zigzags or wanders raises
        :class:`TrackPathRefused`. Ignored when ``curved`` is set.
    padding
        Padded-area mask (:func:`mtrack.detect.movie_padding_mask`). The
        extensions stop before the sampled band reaches it.
    """
    import pandas as pd  # local: keeps module import cheap

    df = points
    if track_id is None:
        ids = pd.unique(df["track_id"])
        if len(ids) != 1:
            raise ValueError(
                f"points holds {len(ids)} tracks; pass track_id to choose one"
            )
        track_id = int(ids[0])
    g = df[df["track_id"] == track_id].sort_values("frame")
    if len(g) < 2:
        raise ValueError(f"track {track_id} has {len(g)} points; need at least 2")

    arr = _frames(movie)
    cal = _calib_of(movie, calib)
    h, w = arr.shape[1], arr.shape[2]
    y = g["y_px"].to_numpy(dtype=float)
    x = g["x_px"].to_numpy(dtype=float)

    shape = (
        track_path_shape(y, x, width_px)
        if follow_shape and not curved
        else TrackPathShape("straight", 0.0, 0.0, 0.0)
    )
    if shape.kind == "refused":
        raise TrackPathRefused(int(track_id), shape)
    ends_on_track: Optional[tuple[int, int]] = None

    if shape.kind == "bend":
        verts, first_on, last_on = _bend_vertices(
            y, x, shape, extend_px, extend_fraction
        )
        ends_on_track = (first_on, last_on)
    elif curved:
        k = max(1, min(5, len(y) // 4))
        if k > 1:
            ker = np.ones(k) / k
            ys = np.convolve(y, ker, mode="valid")
            xs = np.convolve(x, ker, mode="valid")
        else:
            ys, xs = y, x
        verts = np.column_stack([ys, xs])
        # thin out to roughly one vertex every 5 px of arc length
        seg = np.hypot(np.diff(verts[:, 0]), np.diff(verts[:, 1]))
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        want = np.arange(0.0, cum[-1] + 1e-9, 5.0)
        if want.size < 2:
            want = np.array([0.0, cum[-1]])
        verts = np.column_stack(
            [np.interp(want, cum, verts[:, 0]), np.interp(want, cum, verts[:, 1])]
        )
        ext = _extension(verts[0], verts[1], verts[-2], verts[-1], cum[-1], extend_px, extend_fraction)
        verts = np.vstack([ext[0], verts, ext[1]])
        ends_on_track = (1, len(verts) - 2)
    else:
        P = np.column_stack([y, x])
        C = P - P.mean(axis=0)
        _, s, Vt = np.linalg.svd(C, full_matrices=False)
        axis = Vt[0] if s[0] > _EPS else np.array([0.0, 1.0])
        # SVD axes have arbitrary sign. Orient the distance axis in temporal
        # order so a track moving from its first to last point produces a
        # positive slope rather than changing sign across LAPACK builds. This
        # fixes the sign of the ROI axis only; it does not establish the
        # growth direction, which dynamics may orient the other way.
        if float(np.dot(axis, P[-1] - P[0])) < 0:
            axis = -axis
        proj = C @ axis
        lo, hi = float(proj.min()), float(proj.max())
        span = hi - lo
        pad = _pad_amount(span, extend_px, extend_fraction)
        centre = P.mean(axis=0)
        a = centre + (lo - pad) * axis
        b = centre + (hi + pad) * axis
        verts = np.vstack([a, b])
        if padding is not None:
            # The track's own ends sit on the line between the extensions.
            line = np.vstack([a, centre + lo * axis, centre + hi * axis, b])
            clipped = _clip_extensions_at_padding(line, 1, 2, padding, width_px)
            if clipped is not line:
                verts = clipped[[0, 3]]

    if ends_on_track is not None and padding is not None:
        verts = _clip_extensions_at_padding(
            verts, ends_on_track[0], ends_on_track[1], padding, width_px
        )
    verts = _clip_to_image(verts, h, w)
    if frames is not None:
        frames_idx = np.asarray(
            _frame_indices(frames, arr.shape[0]), dtype=np.int64
        )
    elif all_frames:
        frames_idx = np.arange(arr.shape[0], dtype=np.int64)
    else:
        frames_idx = np.arange(
            int(g["frame"].iloc[0]),
            int(g["frame"].iloc[-1]) + 1,
            dtype=np.int64,
        )
    img = kymograph(
        arr,
        verts,
        width_px=width_px,
        interpolation=interpolation,
        step_px=step_px,
        reduce=reduce,
        frames=frames_idx,
        max_cells=max_cells,
    )
    coords = _resample_polyline(verts, float(step_px))
    return Kymograph(
        image=img,
        coords_yx=coords,
        vertices_yx=verts,
        width_px=float(width_px),
        step_px=float(step_px),
        calib=cal,
        track_id=int(track_id),
        source_track_id=int(track_id),
        frame_indices=frames_idx,
        interpolation=interpolation,
        reduce=reduce,
        roi_source="track_axis",
        review_status=review_status,
        growth_direction=growth_direction,
        direction_source=direction_source,
        marker_mode=marker_mode,
        image_stage=image_stage,
    )


#: A track whose own points scatter about their fitted smooth curve by more
#: than this many sampling-band widths (RMS) zigzags or wanders: no band-wide
#: path holds its comet, so it gets no kymograph. Measured 2026-11-16 on the
#: 2633 tracks with 15 or more real detections on the twelve demo neurons:
#: 114 (4.3 %) exceed one width, among them control-neuron tracks 238 and 330.
TRACK_PATH_MAX_SCATTER_WIDTHS = 1.0

#: A track is followed along its fitted bend only when that bend leaves the
#: straight path by more than this many band widths ...
TRACK_PATH_MIN_BEND_WIDTHS = 1.0

#: ... and when reading it along the straight path would shorten its speed by
#: more than this fraction (1 - chord / arc of the fitted curve). Below both,
#: today's straight path stands unchanged.
TRACK_PATH_MAX_STRAIGHT_SHORTFALL = 0.05

#: Fewer real detections than this give no curvature worth fitting: straight.
TRACK_PATH_MIN_POINTS_FOR_SHAPE = 5

TRACK_PATH_REFUSED_SENTENCE = (
    "Track {track_id} has no kymograph: its points do not follow one smooth "
    "path. Draw a line along its microtubule by hand instead."
)


class TrackPathRefused(ValueError):
    """A track whose points follow no single smooth path, so no ROI is drawn."""

    def __init__(self, track_id: int, shape: "TrackPathShape") -> None:
        self.track_id = int(track_id)
        self.shape = shape
        super().__init__(TRACK_PATH_REFUSED_SENTENCE.format(track_id=int(track_id)))


@dataclass
class TrackPathShape:
    """How a track's own points lie: on a straight line, on a bend, or neither.

    Measured in the track's principal-axis frame: ``u`` along the axis, ``v``
    across it. A quadratic ``v(u)`` is the fitted smooth curve. ``scatter_px``
    is the RMS distance of the points from that curve; ``bend_px`` is how far
    the curve leaves the straight axis over the track; ``straight_shortfall``
    is ``1 - chord / arc`` of the curve, the fraction by which a comet moving
    along the curve reads slow on the straight path.
    """

    kind: str  # "straight", "bend" or "refused"
    scatter_px: float
    bend_px: float
    straight_shortfall: float
    coeffs: Optional[np.ndarray] = None


def _principal_frame(P: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Centre and unit axis exactly as the straight path computes them, plus normal."""
    C = P - P.mean(axis=0)
    _, s, Vt = np.linalg.svd(C, full_matrices=False)
    axis = Vt[0] if s[0] > _EPS else np.array([0.0, 1.0])
    if float(np.dot(axis, P[-1] - P[0])) < 0:
        axis = -axis
    normal = np.array([-axis[1], axis[0]])
    return P.mean(axis=0), axis, normal


def track_path_shape(
    y: Sequence[float], x: Sequence[float], width_px: float = 3.0
) -> TrackPathShape:
    """Classify a track's points for a kymograph path (see the constants above)."""
    P = np.column_stack([np.asarray(y, dtype=float), np.asarray(x, dtype=float)])
    if len(P) < 2:
        return TrackPathShape("straight", 0.0, 0.0, 0.0)
    centre, axis, normal = _principal_frame(P)
    u = (P - centre) @ axis
    v = (P - centre) @ normal
    if len(P) < TRACK_PATH_MIN_POINTS_FOR_SHAPE:
        # Too few points to fit a bend: judge their scatter about the line.
        scatter = float(np.sqrt(np.mean(v**2)))
        kind = (
            "refused"
            if scatter > TRACK_PATH_MAX_SCATTER_WIDTHS * float(width_px)
            else "straight"
        )
        return TrackPathShape(kind, scatter, 0.0, 0.0)
    if float(np.ptp(u)) <= _EPS:
        return TrackPathShape("straight", 0.0, 0.0, 0.0)
    coeffs = np.polyfit(u, v, 2)
    scatter = float(np.sqrt(np.mean((v - np.polyval(coeffs, u)) ** 2)))
    uu = np.linspace(float(u.min()), float(u.max()), 401)
    vv = np.polyval(coeffs, uu)
    bend = float(np.abs(vv).max())
    arc = float(np.hypot(np.diff(uu), np.diff(vv)).sum())
    shortfall = 1.0 - float(uu[-1] - uu[0]) / arc if arc > _EPS else 0.0
    w = float(width_px)
    if scatter > TRACK_PATH_MAX_SCATTER_WIDTHS * w:
        kind = "refused"
    elif (
        bend > TRACK_PATH_MIN_BEND_WIDTHS * w
        and shortfall > TRACK_PATH_MAX_STRAIGHT_SHORTFALL
    ):
        kind = "bend"
    else:
        kind = "straight"
    return TrackPathShape(kind, scatter, bend, shortfall, coeffs)


def _bend_vertices(
    y: np.ndarray,
    x: np.ndarray,
    shape: TrackPathShape,
    extend_px: Optional[float],
    extend_fraction: float,
) -> tuple[np.ndarray, int, int]:
    """Vertices along a track's fitted bend, extended along its end tangents.

    Returns the vertices and the indices of the first and last vertex on the
    track itself (the extensions lie outside them).
    """
    P = np.column_stack([y, x])
    centre, axis, normal = _principal_frame(P)
    u = (P - centre) @ axis
    lo, hi = float(u.min()), float(u.max())
    n = max(2, int(math.ceil((hi - lo) / 2.0)) + 1)
    uu = np.linspace(lo, hi, n)
    vv = np.polyval(shape.coeffs, uu)
    on = centre[None, :] + uu[:, None] * axis[None, :] + vv[:, None] * normal[None, :]
    a, b = _extension(on[0], on[1], on[-2], on[-1], hi - lo, extend_px, extend_fraction)
    return np.vstack([a, on, b]), 1, n


def _stop_before_padding(
    inner: np.ndarray, outer: np.ndarray, room: np.ndarray, need: float
) -> np.ndarray:
    """Farthest point from ``inner`` toward ``outer`` before the band nears padding.

    ``room`` is each pixel's Euclidean distance to the nearest padded pixel.
    The walk stops at the first sample with less than ``need`` room that is
    also closer to the padding than ``inner`` is, so an extension that runs
    alongside or away from the padding is left alone.
    """
    d = outer - inner
    length = float(np.hypot(d[0], d[1]))
    if length <= _EPS:
        return outer
    h, w = room.shape

    def room_at(p: np.ndarray) -> float:
        r, c = int(round(p[0])), int(round(p[1]))
        if 0 <= r < h and 0 <= c < w:
            return float(room[r, c])
        return math.inf

    start = room_at(inner)
    ts = np.linspace(0.0, 1.0, int(math.ceil(length / 0.25)) + 1)
    for i, t in enumerate(ts):
        here = room_at(inner + t * d)
        if here < need and here < start:
            return inner + ts[max(i - 1, 0)] * d
    return outer


def _clip_extensions_at_padding(
    verts: np.ndarray,
    first_on: int,
    last_on: int,
    padding: Optional[np.ndarray],
    width_px: float,
) -> np.ndarray:
    """Shorten the extensions so the sampled band stays out of padded area.

    ``padding`` is :func:`mtrack.detect.padding_mask`'s mask. Only the two
    extension segments move, and only when one reaches the padding, so a path
    that never meets it is returned bit-for-bit unchanged.
    """
    if padding is None or not np.asarray(padding).any():
        return verts
    pad = np.asarray(padding, dtype=bool)
    room = ndi.distance_transform_edt(~pad)
    # Half the band, one pixel of linear interpolation, and the rounding of a
    # sample to its pixel (at most sqrt(2) / 2).
    need = float(width_px) / 2.0 + 1.0 + math.sqrt(0.5)
    out = verts
    for end, inner in ((0, first_on), (len(verts) - 1, last_on)):
        stop = _stop_before_padding(verts[inner], verts[end], room, need)
        if not np.array_equal(stop, verts[end]):
            if out is verts:
                out = np.array(verts, dtype=float, copy=True)
            out[end] = stop
    if out is not verts:
        seg = np.hypot(np.diff(out[:, 0]), np.diff(out[:, 1]))
        if float(seg.sum()) <= _EPS:
            # A stationary track beside padding: keep a path rather than none.
            return verts
    return out


def _pad_amount(
    span: float, extend_px: Optional[float], extend_fraction: float
) -> float:
    if extend_px is not None:
        return float(extend_px)
    return max(5.0, float(extend_fraction) * float(span))


def _extension(
    p0: np.ndarray,
    p1: np.ndarray,
    q0: np.ndarray,
    q1: np.ndarray,
    span: float,
    extend_px: Optional[float],
    extend_fraction: float,
) -> tuple[np.ndarray, np.ndarray]:
    """End points extending a polyline along its terminal directions."""
    pad = _pad_amount(span, extend_px, extend_fraction)
    d0 = p0 - p1
    d1 = q1 - q0
    for d in (d0, d1):
        n = np.linalg.norm(d)
        if n > _EPS:
            d /= n
    return p0 + d0 * pad, q1 + d1 * pad


def _clip_to_image(verts: np.ndarray, h: int, w: int) -> np.ndarray:
    """Keep vertices inside the frame. Samples outside would read as 0 and put a
    fake dark band on the kymograph, which reads as a real feature."""
    out = np.array(verts, dtype=float, copy=True)
    out = _shorten_ends_along_path(out, h, w)
    out[:, 0] = np.clip(out[:, 0], 0.0, h - 1.0)
    out[:, 1] = np.clip(out[:, 1], 0.0, w - 1.0)
    return out


def _segment_inside_range(
    p: np.ndarray, q: np.ndarray, h: int, w: int
) -> Optional[tuple[float, float]]:
    """Range of ``t`` in [0, 1] with ``p + t (q - p)`` inside the image box
    (Liang-Barsky), or ``None`` when the segment misses the box."""
    lo, hi = (0.0, 0.0), (h - 1.0, w - 1.0)
    t0, t1 = 0.0, 1.0
    d = q - p
    for k in range(2):
        if abs(d[k]) < _EPS:
            if p[k] < lo[k] or p[k] > hi[k]:
                return None
            continue
        ta, tb = (lo[k] - p[k]) / d[k], (hi[k] - p[k]) / d[k]
        if ta > tb:
            ta, tb = tb, ta
        t0, t1 = max(t0, ta), min(t1, tb)
        if t0 > t1:
            return None
    return t0, t1


def _shorten_ends_along_path(out: np.ndarray, h: int, w: int) -> np.ndarray:
    """Pull an end vertex that left the image back along its own segment.

    Clamping y and x separately moves an extended end off the line, so the ROI
    rotates and a comet near the edge walks out of the sampled band (a fading
    streak that reads as a comet ending). Shortening along the segment keeps
    the direction exactly. Vertices already inside are left bit-for-bit alone.
    """

    def inside(p: np.ndarray) -> bool:
        return bool(0.0 <= p[0] <= h - 1.0 and 0.0 <= p[1] <= w - 1.0)

    n = out.shape[0]
    if n < 2:
        return out
    if n == 2:
        a, b = out[0].copy(), out[1].copy()
        if inside(a) and inside(b):
            return out
        span = _segment_inside_range(a, b, h, w)
        if span is not None:
            if not inside(a):
                out[0] = a + span[0] * (b - a)
            if not inside(b):
                out[1] = a + span[1] * (b - a)
        return out
    for end, inner in ((0, 1), (n - 1, n - 2)):
        if not inside(out[end]) and inside(out[inner]):
            span = _segment_inside_range(out[inner], out[end], h, w)
            if span is not None:
                out[end] = out[inner] + span[1] * (out[end] - out[inner])
    return out


# --------------------------------------------------------------------------- #
# slope conversion
# --------------------------------------------------------------------------- #


def kymograph_slope_to_um_min(
    slope_px_per_frame: float, calib: Calibration, step_px: float = 1.0
) -> float:
    """Convert a kymograph slope in px/frame to a velocity in µm/min.

    The kymograph's horizontal axis is distance along the line and its vertical
    axis is frames, so a streak advancing ``m`` pixels per frame corresponds to::

        speed [µm/min] = m [px/frame] * step_px [source px / kymo px]
                           * pixel_size_um [µm / source px]
                           * 60 [s/min] / frame_interval_s [s/frame]

    Worked example: 1 px/frame at 0.107 µm/px and a 2 s frame interval is
    ``1 * 1 * 0.107 * 60 / 2 = 3.21 µm/min``.

    ``step_px`` matters only when the kymograph was sampled at other than one
    source pixel per column (``step_px=0.5`` halves the µm/min a given slope
    means). A negative slope is a tip moving back toward the start of the line,
    i.e. shrinkage if the line was drawn outward.
    """
    _require_physical_calibration(calib, "kymograph slope conversion")
    slope = _finite_number(slope_px_per_frame, "slope_px_per_frame")
    step = _positive_number(step_px, "step_px")
    return (
        slope
        * step
        * float(calib.pixel_size_um)
        * 60.0
        / float(calib.frame_interval_s)
    )


def kymograph_slope_from_um_min(
    speed_um_min: float, calib: Calibration, step_px: float = 1.0
) -> float:
    """Inverse of :func:`kymograph_slope_to_um_min`: µm/min to px/frame.

    ``slope = speed * frame_interval_s / (60 * pixel_size_um * step_px)``.

    Worked example: 20 µm/min at 0.107 µm/px and 2 s/frame is
    ``20 * 2 / (60 * 0.107) = 6.23 px/frame`` — the same sanity anchor
    :mod:`mtrack.qc` reports as ``expected_step_px_at_20um_min``.
    """
    _require_physical_calibration(calib, "kymograph slope conversion")
    speed = _finite_number(speed_um_min, "speed_um_min")
    step = _positive_number(step_px, "step_px")
    denom = 60.0 * float(calib.pixel_size_um) * step
    return speed * float(calib.frame_interval_s) / denom


# --------------------------------------------------------------------------- #
# ridge detection
# --------------------------------------------------------------------------- #


def _ridge_response(
    image: np.ndarray, method: str, sigmas: Sequence[float], black_ridges: bool
) -> np.ndarray:
    from skimage import filters as skfilters

    if method not in RIDGE_FILTERS:
        raise ValueError(f"method must be one of {RIDGE_FILTERS}, got {method!r}")
    fn = getattr(skfilters, method)
    img = np.asarray(image, dtype=float)
    # Ridge filters are scale-sensitive; normalise so the same thresholds work
    # across cameras and bit depths.
    lo, hi = float(np.min(img)), float(np.max(img))
    if hi - lo > _EPS:
        img = (img - lo) / (hi - lo)
    out = fn(img, sigmas=list(sigmas), black_ridges=black_ridges)
    return np.nan_to_num(np.asarray(out, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)


def _threshold_value(
    resp: np.ndarray, threshold: Any, noise_floor_sd: float = 5.0
) -> float:
    """Threshold for the ridge response, with a significance floor.

    Otsu (and Li, and Yen) always return *a* threshold, because they split
    whatever distribution they are given. On a structureless image the ridge
    response is unimodal noise, so they split it in the middle and roughly half
    of the noise ridges become "filaments" — measured on a 128x128 field of pure
    Gaussian noise, plain Otsu on the sato response yields 23 spurious filaments
    longer than 25 px.

    So an automatic threshold is floored at ``median + noise_floor_sd * sigma``
    of the response, with ``sigma`` from the median absolute deviation. On pure
    noise that floor sits well above the whole distribution and the mask empties
    out; on an image containing real filaments the background response is near
    zero and its spread is tiny, so the floor falls far below Otsu and changes
    nothing. Measured on the sato response: pure noise gives Otsu 0.035 against
    a floor of 0.126 (floor wins, mask empty), while three real filaments in
    noise give Otsu 0.106 against a floor of 0.020 (Otsu wins, unchanged).

    The floor is *not* applied to an explicit numeric threshold or to a
    ``"pNN"`` percentile — those are the caller's decision.
    """
    from skimage import filters as skfilters

    v = resp[np.isfinite(resp)]
    if v.size == 0:
        return 0.0

    auto = {"otsu": skfilters.threshold_otsu, "li": skfilters.threshold_li,
            "yen": skfilters.threshold_yen}
    key = "otsu" if threshold is None else threshold
    if isinstance(key, str) and key in auto:
        nz = v[v > 0]
        if nz.size < 16:
            return float(np.max(v)) + 1.0  # nothing to threshold
        thr = float(auto[key](nz))
        if noise_floor_sd and noise_floor_sd > 0:
            med = float(np.median(v))
            sigma = 1.4826 * float(np.median(np.abs(v - med)))
            thr = max(thr, med + float(noise_floor_sd) * sigma)
        return thr
    if isinstance(threshold, str) and threshold.startswith("p"):
        return float(np.percentile(v, float(threshold[1:])))
    return float(threshold)


def _remove_small(labels: np.ndarray, min_size: int) -> np.ndarray:
    """Zero out components below ``min_size`` pixels.

    Written out rather than using ``skimage.morphology.remove_small_objects``,
    whose ``min_size`` argument is deprecated in scikit-image 0.26.
    """
    if labels.max() == 0:
        return labels
    counts = np.bincount(labels.ravel())
    small = np.flatnonzero(counts < min_size)
    if small.size:
        keep = np.ones(counts.size, dtype=bool)
        keep[small] = False
        keep[0] = False
        labels = np.where(keep[labels], labels, 0)
    return labels


_NEIGH = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def _skeleton_longest_path(pix: np.ndarray) -> tuple[np.ndarray, float]:
    """Longest geodesic path through one skeleton component.

    ``pix`` is ``(n, 2)`` integer ``(y, x)`` coordinates. Builds the 8-connected
    pixel graph with unit and sqrt(2) edge weights and runs Dijkstra twice — from
    an arbitrary pixel to find one far end, then from that end — which is the
    standard double-sweep diameter estimate. It is exact on a tree, and a
    skeleton with a loop only makes it a slight underestimate.

    Returns the path as ``(m, 2)`` coordinates and its weighted length in pixels.
    """
    import heapq

    n = pix.shape[0]
    if n == 1:
        return pix.copy(), 0.0
    index = {(int(p[0]), int(p[1])): i for i, p in enumerate(pix)}
    adj: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    for (y, x), i in index.items():
        for dy, dx in _NEIGH:
            j = index.get((y + dy, x + dx))
            if j is not None and j > i:
                wgt = math.sqrt(2.0) if dy and dx else 1.0
                adj[i].append((j, wgt))
                adj[j].append((i, wgt))

    def dijkstra(src: int) -> tuple[np.ndarray, np.ndarray]:
        dist = np.full(n, np.inf)
        prev = np.full(n, -1, dtype=int)
        dist[src] = 0.0
        pq = [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u] + _EPS:
                continue
            for v, wgt in adj[u]:
                nd = d + wgt
                if nd < dist[v] - _EPS:
                    dist[v] = nd
                    prev[v] = u
                    heapq.heappush(pq, (nd, v))
        return dist, prev

    d0, _ = dijkstra(0)
    d0[~np.isfinite(d0)] = -1.0
    a = int(np.argmax(d0))
    d1, prev = dijkstra(a)
    d1f = np.where(np.isfinite(d1), d1, -1.0)
    b = int(np.argmax(d1f))
    length = float(d1[b]) if np.isfinite(d1[b]) else 0.0
    path = []
    cur = b
    guard = 0
    while cur != -1 and guard <= n:
        path.append(cur)
        cur = int(prev[cur])
        guard += 1
    path.reverse()
    return pix[np.array(path, dtype=int)], length


def _rdp(points: np.ndarray, eps: float) -> np.ndarray:
    """Ramer-Douglas-Peucker polyline simplification, iterative."""
    n = points.shape[0]
    if n < 3:
        return points
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        p, q = points[i], points[j]
        d = q - p
        # perpendicular distance of every interior point from the chord
        L = float(np.hypot(d[0], d[1]))
        seg = points[i + 1 : j]
        if L < _EPS:
            dist = np.hypot(seg[:, 0] - p[0], seg[:, 1] - p[1])
        else:
            dist = np.abs(d[1] * (seg[:, 0] - p[0]) - d[0] * (seg[:, 1] - p[1])) / L
        k = int(np.argmax(dist))
        if dist[k] > eps:
            m = i + 1 + k
            keep[m] = True
            stack.append((i, m))
            stack.append((m, j))
    return points[keep]


def detect_filaments(
    frame: np.ndarray,
    *,
    method: str = DEFAULT_RIDGE_FILTER,
    sigmas: Sequence[float] = (1.0, 2.0, 3.0),
    black_ridges: bool = False,
    threshold: Any = None,
    min_length_px: float = 10.0,
    min_size_px: int = 12,
    calib: Optional[Calibration] = None,
    max_component_px: int = 200_000,
    simplify_eps_px: float = 1.0,
    noise_floor_sd: float = 5.0,
) -> FilamentDetection:
    """Ridge-detect filaments in one frame and measure their geometry.

    Pipeline: ridge filter -> threshold -> drop small components -> skeletonise
    -> per component, longest geodesic path, length, orientation.

    Parameters
    ----------
    method
        ``"sato"`` (default), ``"frangi"`` or ``"meijering"``. All three exist in
        scikit-image 0.26. See :data:`DEFAULT_RIDGE_FILTER` for the measurement
        behind the default: on a fixture of three straight lines at known angles,
        sato recovers 3/3 with exact orientations while frangi produces 4
        spurious components.
    sigmas
        Ridge scales in pixels. The default ``(1, 2, 3)`` brackets the
        diffraction-limited width of a single microtubule (sigma ~1-1.5 px at
        0.107 µm/px) and reaches thin bundles, without responding to cell-scale
        structure.
    black_ridges
        ``False`` (default) for the normal case of bright filaments on a dark
        background. scikit-image's own default is ``True``, so this is
        deliberately flipped — passing a fluorescence image with ``True`` returns
        a nearly empty mask.
    threshold
        ``None``/``"otsu"`` (default) for Otsu on the non-zero response,
        ``"li"``, ``"yen"``, ``"pNN"`` for the NNth percentile, or a float.
    noise_floor_sd
        Significance floor on an automatic threshold, in robust standard
        deviations of the ridge response above its median. Default 5.0. Without
        it, Otsu finds "filaments" in pure noise — see :func:`_threshold_value`
        for the measured numbers. Set to 0 to disable.
    min_length_px
        Discard components whose skeleton is shorter than this. The default 10 px
        is ~1 µm at 0.107 µm/px: shorter than that is not a measurable filament.
    min_size_px
        Discard components with fewer than this many mask pixels, before
        skeletonising.
    max_component_px
        Skip the geodesic path for components larger than this and fall back to
        a PCA extent, so a frame where thresholding produced one giant blob
        cannot hang the call.

    Returns
    -------
    FilamentDetection
        ``segments`` is a DataFrame with ``filament_id, length_px, length_um,
        orientation_rad, orientation_deg, straightness, n_pixels,
        n_skeleton_px, mean_response, y0_px, x0_px, y1_px, x1_px, cy_px, cx_px``.
        ``paths`` holds the simplified skeleton polyline of each filament, in the
        same order, which is what :func:`auto_kymograph_lines` turns into ROIs.

        **Read the module docstring before using the lengths.** Crossing
        filaments become one component and their individual lengths are lost.
        When calibration is assumed, ``length_um`` is NaN rather than a
        conversion through the fallback pixel size; ``calib`` and
        ``params["calibration_source"]`` preserve that provenance.
    """
    import pandas as pd
    from skimage import measure as skmeasure
    from skimage import morphology as skmorph

    img = np.asarray(frame, dtype=float)
    if img.ndim != 2:
        raise ValueError(f"detect_filaments takes one 2-D frame, got shape {img.shape}")
    if img.size == 0:
        raise ValueError("detect_filaments takes a non-empty 2-D frame")
    if not np.isfinite(img).all():
        raise ValueError("detect_filaments frame must contain only finite pixels")
    if isinstance(sigmas, (str, bytes)):
        raise ValueError("sigmas must be a non-empty sequence of positive numbers")
    try:
        sigma_values = tuple(_positive_number(value, "sigma") for value in sigmas)
    except TypeError as exc:
        raise ValueError(
            "sigmas must be a non-empty sequence of positive numbers"
        ) from exc
    if not sigma_values:
        raise ValueError("sigmas must be a non-empty sequence of positive numbers")
    if not isinstance(black_ridges, (bool, np.bool_)):
        raise ValueError(f"black_ridges must be boolean, got {black_ridges!r}")
    if threshold is not None:
        if isinstance(threshold, str):
            if threshold not in {"otsu", "li", "yen"}:
                if not threshold.startswith("p"):
                    raise ValueError(
                        "threshold must be a finite number, otsu/li/yen, or p0..p100"
                    )
                try:
                    percentile = float(threshold[1:])
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(
                        "threshold percentile must be between p0 and p100"
                    ) from exc
                if not math.isfinite(percentile) or not 0 <= percentile <= 100:
                    raise ValueError(
                        "threshold percentile must be between p0 and p100"
                    )
        else:
            _finite_number(threshold, "threshold")
    min_length = _positive_number(
        min_length_px, "min_length_px", allow_zero=True
    )
    min_size = _positive_integer(min_size_px, "min_size_px")
    max_component = _nonnegative_integer(max_component_px, "max_component_px")
    simplify_eps = _positive_number(
        simplify_eps_px, "simplify_eps_px", allow_zero=True
    )
    noise_floor = _positive_number(
        noise_floor_sd, "noise_floor_sd", allow_zero=True
    )
    if calib is not None and not isinstance(calib, Calibration):
        raise ValueError(f"calib must be a Calibration, got {type(calib).__name__}")
    cal = calib or Calibration()

    resp = _ridge_response(img, method, sigma_values, bool(black_ridges))
    thr = _threshold_value(resp, threshold, noise_floor)
    mask = resp > thr
    labels = skmeasure.label(mask, connectivity=2)
    labels = _remove_small(labels, min_size)
    mask = labels > 0

    skel = skmorph.skeletonize(mask)
    skel_labels = skmeasure.label(skel, connectivity=2)

    rows: list[dict[str, Any]] = []
    paths: list[np.ndarray] = []
    next_id = 0
    for props in skmeasure.regionprops(skel_labels):
        pix = np.asarray(props.coords, dtype=int)
        if pix.shape[0] < 2:
            continue
        if pix.shape[0] > max_component:
            path = pix
            length = float(
                np.hypot(*(pix.max(axis=0) - pix.min(axis=0)))
            )
        else:
            path, length = _skeleton_longest_path(pix)
        if length < min_length:
            continue
        # orientation from the principal axis of the skeleton pixels
        C = pix.astype(float) - pix.mean(axis=0)
        if C.shape[0] >= 2:
            _, s, Vt = np.linalg.svd(C, full_matrices=False)
            axis = Vt[0] if s[0] > _EPS else np.array([0.0, 1.0])
        else:
            axis = np.array([0.0, 1.0])
        # atan2(dy, dx), wrapped to [0, pi) since a filament has no direction
        ang = math.atan2(float(axis[0]), float(axis[1])) % math.pi
        end_dist = float(np.hypot(*(path[-1] - path[0])))
        comp_mask = skel_labels == props.label
        # response is measured on the dilated skeleton so it reflects the ridge,
        # not just the one-pixel centreline
        mean_resp = float(resp[comp_mask].mean()) if comp_mask.any() else 0.0
        simple = _rdp(path.astype(float), simplify_eps)
        rows.append(
            {
                "filament_id": next_id,
                "length_px": float(length),
                "length_um": (
                    float(length * cal.pixel_size_um)
                    if _axis_calibrated(cal, "spatial")
                    else np.nan
                ),
                "orientation_rad": ang,
                "orientation_deg": math.degrees(ang),
                "straightness": (end_dist / length) if length > _EPS else np.nan,
                "n_pixels": int(np.sum(labels == _label_at(labels, pix))),
                "n_skeleton_px": int(pix.shape[0]),
                "mean_response": mean_resp,
                "y0_px": float(path[0, 0]),
                "x0_px": float(path[0, 1]),
                "y1_px": float(path[-1, 0]),
                "x1_px": float(path[-1, 1]),
                "cy_px": float(pix[:, 0].mean()),
                "cx_px": float(pix[:, 1].mean()),
            }
        )
        paths.append(simple)
        next_id += 1

    cols = [
        "filament_id", "length_px", "length_um", "orientation_rad", "orientation_deg",
        "straightness", "n_pixels", "n_skeleton_px", "mean_response",
        "y0_px", "x0_px", "y1_px", "x1_px", "cy_px", "cx_px",
    ]
    seg = pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame({c: [] for c in cols})
    return FilamentDetection(
        mask=mask,
        ridge=resp,
        skeleton=skel,
        labels=skel_labels,
        segments=seg,
        paths=paths,
        calib=cal,
        params={
            "method": method,
            "sigmas": [float(s) for s in sigma_values],
            "black_ridges": bool(black_ridges),
            "threshold": thr,
            "threshold_spec": threshold,
            "noise_floor_sd": noise_floor,
            "min_length_px": min_length,
            "min_size_px": min_size,
            "max_component_px": max_component,
            "simplify_eps_px": simplify_eps,
            "n_components_before_length_filter": int(skel_labels.max()),
            "calibration_source": cal.source,
            "pixel_size_um": (
                float(cal.pixel_size_um)
                if _axis_calibrated(cal, "spatial")
                else None
            ),
        },
    )


def _label_at(labels: np.ndarray, pix: np.ndarray) -> int:
    """The mask label under a skeleton component (they share connectivity)."""
    y, x = int(pix[0, 0]), int(pix[0, 1])
    return int(labels[y, x])


# --------------------------------------------------------------------------- #
# automatic ROI proposal
# --------------------------------------------------------------------------- #


def project_movie(movie: _MovieLike, how: str = "max") -> np.ndarray:
    """Collapse a movie over time into one image.

    ``"max"`` (default) is the right projection for finding where filaments were:
    a growing tip sweeps out its whole trajectory, so a maximum projection of an
    EB-comet movie shows the comet *trails* as bright lines even though no single
    frame contains one. ``"std"`` highlights only what changed, which suppresses
    static background but also suppresses a filament that never moved.
    ``"mean"`` is the least sensitive and the least noisy.
    """
    arr = _frames(movie)
    if how == "max":
        return arr.max(axis=0)
    if how == "mean":
        return arr.mean(axis=0)
    if how == "std":
        return arr.std(axis=0)
    if how == "sum":
        return arr.sum(axis=0)
    raise ValueError(f"how must be 'max', 'mean', 'std' or 'sum', got {how!r}")


def auto_kymograph_lines(
    movie: _MovieLike,
    n_lines: int = 5,
    *,
    projection: str = "max",
    method: str = DEFAULT_RIDGE_FILTER,
    sigmas: Sequence[float] = (1.0, 2.0, 3.0),
    threshold: Any = None,
    min_length_px: float = 15.0,
    extend_px: float = 5.0,
    straight: bool = False,
    min_separation_px: float = 8.0,
    noise_floor_sd: float = 5.0,
    calib: Optional[Calibration] = None,
    detection: Optional[FilamentDetection] = None,
) -> list[LineROI]:
    """Propose line ROIs from a ridge-filtered time projection.

    Ridge-detects filaments on a time projection of the movie — a maximum
    projection, so an EB-comet trail counts as a filament even though no single
    frame shows one — then returns the best ``n_lines`` skeleton paths as
    polylines ready to hand to :func:`kymograph`.

    Candidates are scored by ``length_px * mean_ridge_response``: long and bright
    beats long and faint, and both beat short. Overlapping proposals are
    suppressed — a new line is rejected if its midpoint is within
    ``min_separation_px`` of an accepted one — so the output covers different
    filaments instead of five variations on the brightest.

    Parameters
    ----------
    n_lines
        How many ROIs to return. Fewer are returned if fewer filaments qualify;
        an empty list means no filamentous structure was found, which is itself
        the answer.
    straight
        Return two-vertex straight lines through each filament's endpoints
        instead of following its skeleton. Straight lines make a cleaner
        kymograph for a straight microtubule and a badly wrong one for a curved
        filament, so the default follows the skeleton.
    extend_px
        Extend each line past the detected component ends so the sampled strip
        includes nearby positions beyond the ridge.
    detection
        Reuse an existing :func:`detect_filaments` result instead of recomputing
        it.

    Returns
    -------
    list[LineROI]
        Best first. ``roi.vertices_yx`` goes straight into :func:`kymograph`.
    """
    arr = _frames(movie)
    h, w = arr.shape[1], arr.shape[2]
    if detection is None:
        proj = project_movie(arr, projection)
        detection = detect_filaments(
            proj,
            method=method,
            sigmas=sigmas,
            threshold=threshold,
            min_length_px=min_length_px,
            calib=calib,
            noise_floor_sd=noise_floor_sd,
        )
    seg = detection.segments
    if len(seg) == 0:
        return []

    order = np.argsort(
        -(
            seg["length_px"].to_numpy(dtype=float)
            * np.maximum(seg["mean_response"].to_numpy(dtype=float), _EPS)
        )
    )
    out: list[LineROI] = []
    taken: list[np.ndarray] = []
    for i in order:
        row = seg.iloc[int(i)]
        path = detection.paths[int(i)]
        if straight or path.shape[0] < 2:
            verts = np.array(
                [[row["y0_px"], row["x0_px"]], [row["y1_px"], row["x1_px"]]], dtype=float
            )
        else:
            verts = np.asarray(path, dtype=float)
        if extend_px and verts.shape[0] >= 2:
            a, b = _extension(
                verts[0], verts[1], verts[-2], verts[-1], float(row["length_px"]),
                float(extend_px), 0.0,
            )
            # A straight ROI stays a two-point line: the extension moves its
            # endpoints rather than adding collinear vertices.
            verts = np.vstack([a, b]) if verts.shape[0] == 2 else np.vstack([a, verts, b])
        verts = _clip_to_image(verts, h, w)
        mid = verts[verts.shape[0] // 2]
        if any(float(np.hypot(*(mid - t))) < min_separation_px for t in taken):
            continue
        taken.append(mid)
        out.append(
            LineROI(
                vertices_yx=verts,
                length_px=float(row["length_px"]),
                score=float(row["length_px"] * max(row["mean_response"], _EPS)),
                filament_id=int(row["filament_id"]),
                mean_response=float(row["mean_response"]),
                orientation_rad=float(row["orientation_rad"]),
            )
        )
        if len(out) >= n_lines:
            break
    return out

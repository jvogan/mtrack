"""Detection and sub-pixel localisation of EB comets and diffraction-limited spots.

Three detectors, all producing the same :data:`~mtrack.types.DETECTION_COLUMNS`
table:

``"dog"``
    Difference of Gaussians. The workhorse. A matched band-pass for a
    Gaussian-like spot, two convolutions per frame, and the right default for
    anything approximately round.
``"log"``
    Laplacian of Gaussian via :func:`skimage.feature.blob_log`. Kept as an
    independent cross-check path: it uses a different scale-space
    implementation, so agreement between ``dog`` and ``log`` is real evidence
    that a detection is not an artefact of one filter's tuning.
``"steerable"``
    An oriented, *anisotropic* ridge filter bank. EB comets are elongated
    (typically 2-4:1), and an isotropic band-pass throws that away. This
    detector integrates along the comet's long axis, which both raises its
    detection SNR and yields a genuine orientation estimate.

    **Score its** ``tip_*`` **columns, not its** ``y_px``/``x_px``. Where a
    detector puts its centroid is a per-method property, and this one puts it
    further back than ``"dog"`` does: measured against the simulator's recorded
    profile peak, the steerable centroid sits **-2.23 px** along the growth axis
    where ``"dog"``'s sits at **-0.75 px**. That is a definitional offset, not
    error — comparing the two methods on centroid position alone charges this
    one for a convention it never claimed.

    Scored on the quantity it actually estimates, it is the most accurate
    plus-end *localiser* in the package. Raw detections at
    ``threshold_snr=8`` on ``realistic_tirf``, 1506 ground-truth points,
    conventions paired (``examples/steerable_tip_scores.csv``, written by
    ``scripts/method_snapshots.py``):

    ==================  =========  =========  ==========  ========
    ground truth        predicted  recall     RMSE        along
    ==================  =========  =========  ==========  ========
    tip                 centroid   0.164      2.28 px     -2.39
    as_recorded         centroid   0.552      2.17 px     -2.23
    **tip**             **tip**    **0.566**  **0.67 px** **+0.09**
    ==================  =========  =========  ==========  ========

    Precision in the tip/tip row is 0.597. 0.67 px is 71 nm at a 107 nm pixel,
    and the +0.09 px along-axis median (9 nm) is close to unbiased.

    ``"dog"`` is the default at every entry point (``mtrack.cli.DEFAULT_METHOD``)
    because it finds and links comets more reliably. Through the shipped
    pipeline on all six ``mtrack.synth`` presets at three seeds, DoG had the
    higher detection F1 and IDF1 on all 18 runs, against this detector scored
    either way; on ``realistic_tirf`` the means are F1 0.946 and IDF1 0.919
    for DoG, against 0.621 and 0.596 for the steerable plus end scored
    tip-to-tip (``examples/detector_comparison.csv``, written by
    ``scripts/detector_evidence.py``). DoG's centroid sits about 1.9 px behind
    the plus end. Reach for ``"steerable"`` when the plus-end position, comet
    length or orientation is the quantity you need: its tip-to-tip RMSE is
    0.64 px on the same runs, and it recovers orientation to better than 12
    degrees, which ``"dog"`` cannot supply at all.

Thresholds
----------
Detection thresholds are expressed in units of the filter response's own noise
(``threshold_snr``), not raw intensity. A biologist can reason about "5 sigma
above noise"; nobody can guess that the right DoG response for their camera is
37.2. The noise is a robust (MAD-based) estimate recomputed **per frame**, so a
bleaching movie does not silently lose detections as it dims. ``threshold_abs``
is available when an absolute cut is genuinely wanted.

A MAD of exactly zero is a **failure to measure the noise, not a noise-free
frame**: it means over half the response pixels are bit-identical, which happens
on synthetic data but equally on a saturated frame, on registration or ROI
padding, and on a background subtraction that clipped at zero. There is then no
cut in units of the noise, and the detector says so rather than inventing one —
it keeps every strictly positive response, warns, and records the frames at
``result.attrs["mtrack_detect"]``. Deriving a stand-in floor from the frame's
own maximum instead (a fixed fraction of the brightest response) is the one
thing that must not happen: it silently converts the requested SNR criterion
into a brightness-relative one, so a single bright artefact raises the bar for
the whole frame and erases real dim comets, and the caller sees only a
detection count.

Coordinates are ``(y, x)`` row/column throughout, sub-pixel, in source pixels.
"""

from __future__ import annotations

from copy import deepcopy
import math
import warnings
from typing import Any, Literal, Optional, Sequence

import numpy as np
import pandas as pd
import scipy.ndimage as ndi

from .types import DETECTION_COLUMNS, Movie, empty_frame

__all__ = [
    "detect_spots",
    "suggest_params",
    "find_threshold_knee",
    "estimate_noise",
    "dog_response",
    "steerable_response",
]

DetectMethod = Literal["dog", "log", "steerable"]
SubpixelMethod = Literal["centroid", "parabolic", "none"]

#: 1 / Phi^-1(3/4). Scales a median absolute deviation to the standard deviation
#: of an equivalent Gaussian.
MAD_TO_SIGMA = 1.4826022185056018

#: DoG scale ratio. 1.6 is the value at which the difference of two Gaussians
#: best approximates the Laplacian of a Gaussian, div-grad-squared G (Marr &
#: Hildreth 1980, Appendix B), so
#: the DoG here is a genuine LoG approximation rather than an arbitrary band-pass.
DOG_RATIO = 1.6

#: Default ``threshold_snr`` per method, in units of the filter response's own
#: robust sigma. These differ by method because a threshold in response-sigmas
#: does **not** correspond to the same false-positive rate for a single filter
#: as it does for a max-over-a-bank statistic: taking the per-pixel maximum over
#: 12 orientations is 12 times as many chances to draw a large value, which
#: lifts the noise-only peak height from ~4.3 response-sigmas to ~7.1.
#:
#: Measured on pure Gaussian noise (mean false peaks per frame, 512x512,
#: sigma_px=1.5, min_separation_px=3):
#:
#: ===========  ======  ======  ======  ======  ======
#: threshold      4.0     5.0     6.0     7.0     8.0
#: ===========  ======  ======  ======  ======  ======
#: dog             5.0     0.0     0.0     0.0     0.0
#: steerable     964.5   167.5    14.8     0.2     0.0
#: ===========  ======  ======  ======  ======  ======
#:
#: The defaults are the first value at which the noise-only yield is
#: essentially zero, leaving the threshold as tight as it can be without
#: manufacturing detections. :func:`suggest_params` re-measures this on the
#: actual data rather than trusting the table.
DEFAULT_THRESHOLD_SNR = {"dog": 5.0, "log": 5.0, "steerable": 8.0}

#: An uncapped low threshold can turn every other image pixel into a candidate.
#: Refinement then materialises one image patch per candidate, so memory grows
#: as candidates * patch area rather than as image area. Refuse that accidental
#: path before patch gathering; callers who intentionally work with dense fields
#: can make the truncation explicit through ``max_detections_per_frame``.
MAX_UNCAPPED_CANDIDATES_PER_FRAME = 25_000


# --------------------------------------------------------------------------
# noise and filter responses
# --------------------------------------------------------------------------


def estimate_noise(image: np.ndarray) -> float:
    """Robust standard deviation of ``image``, via the median absolute deviation.

    MAD rather than ``std`` because the image is mostly background with a small
    fraction of bright spots, and those spots inflate a plain standard deviation
    by exactly the amount that would make the threshold miss them.

    Returns 0.0 when more than half the finite pixels are bit-identical, which
    is a **failure to measure** rather than a measurement of zero — see
    :func:`_tied_fraction` and the "Thresholds" section of the module docstring
    for what callers must not do with it.
    """
    flat = np.asarray(image, dtype=np.float64).ravel()
    finite = flat[np.isfinite(flat)]
    if finite.size == 0:
        return 0.0
    med = np.median(finite)
    mad = np.median(np.abs(finite - med))
    return float(MAD_TO_SIGMA * mad)


def _tied_fraction(image: np.ndarray) -> float:
    """Fraction of finite pixels exactly equal to the median.

    Reported alongside an unmeasurable noise estimate as a measure of *how*
    degenerate the response is. It is only that, and in particular it does
    **not** say which cause is in play: a genuinely noise-free 128x128 frame
    with two Gaussian spots ties at 0.596, because the float32 DoG leaves a
    subnormal ripple across the background, while a frame that is 60-95% padded
    but otherwise real ties at 0.6-0.95 too. The ranges overlap, so the caller
    is told the number and the candidate causes, and nothing here guesses
    between them.

    Estimating the noise from the untied pixels was tried and does not survive
    either: on a part-padded frame it under-reads the true response noise by
    53-66% (the tied pixels sit at the bottom of the deviation distribution),
    and on a genuinely noise-free frame the untied pixels *are* the spots, so
    the "noise" it returns is the signal — which is the failure this whole path
    exists to avoid. Escalating to a higher quantile of the absolute deviation
    fails the same way: on the noise-free frame above the 0.99 quantile is
    3.45, which at 5 sigma would cut a real spot whose response is 4.38.
    """
    flat = np.asarray(image, dtype=np.float64).ravel()
    finite = flat[np.isfinite(flat)]
    if finite.size == 0:
        return 1.0
    return float(np.count_nonzero(finite == np.median(finite)) / finite.size)


# --------------------------------------------------------------------------
# padding: pixels outside the recorded field
# --------------------------------------------------------------------------

#: Fewest frames that count as temporal evidence. Two frames of low-count data
#: can tie by chance; three identical frames beside varying data do not.
PADDING_MIN_FRAMES = 3

#: Largest share of the neighbouring samples (pixels x frames) that may reach
#: the fill value. Deskew padding in the demo z-stack sits at 0 beside data
#: whose lowest neighbour sample is 17 (share 0). Clipped background, a
#: noise-free synthetic background and a dim static region all put their own
#: value in the neighbours often, so they fail this test and stay in the image.
PADDING_RING_TIE_FRACTION = 0.01

#: At most this many distinct fill values are examined per movie.
PADDING_MAX_FILL_VALUES = 8


def padding_mask(frames: np.ndarray) -> Optional[np.ndarray]:
    """Pixels outside the recorded field: fill that touches the image border.

    A pixel is padding when all three hold:

    1. it holds the same value in every frame (or is NaN in every frame);
    2. it connects to the image border through such constant pixels;
    3. its value lies below the data beside the block: at most
       :data:`PADDING_RING_TIE_FRACTION` of the samples in the varying pixels
       around that constant block reach down to it (NaN fill needs no such
       check). A constant value above the data is a saturated core and stays.

    Why this cannot hide a comet. A comet raises a pixel above its background
    in the frames it crosses, so a pixel equal in every frame held no comet in
    any frame (rule 1). Rule 3 keeps real but dark pixels: clipped
    background-subtracted data, a noise-free synthetic background and a dim
    static region all record the same value in the pixels beside them, so
    they stay in the image. Comets beside padding stay too, because the mask
    covers only the constant pixels themselves.

    Deskewed light-sheet stacks pad with wedges as well as bands, so this is
    a mask, not a border width. Returns ``None`` when no pixel qualifies, or
    when the movie has fewer than :data:`PADDING_MIN_FRAMES` frames.
    """
    arr = np.asarray(frames)
    if arr.ndim != 3 or arr.shape[0] < PADDING_MIN_FRAMES:
        return None
    first = arr[0]
    floating = np.issubdtype(arr.dtype, np.floating)
    # Frame by frame, stopping as soon as nothing is left: on a noisy movie
    # this ends after one comparison and allocates one frame of booleans.
    same = np.ones(first.shape, dtype=bool)
    nan_all = np.isnan(first) if floating else None
    for t in range(1, arr.shape[0]):
        same &= arr[t] == first
        if nan_all is not None:
            nan_all &= np.isnan(arr[t])
        if not same.any() and (nan_all is None or not nan_all.any()):
            return None
    if nan_all is not None:
        same |= nan_all
    if not same.any():
        return None
    border = np.zeros(same.shape, dtype=bool)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    if not (same & border).any():
        return None

    structure = np.ones((3, 3), dtype=bool)
    varying = ~same
    mask = np.zeros(same.shape, dtype=bool)
    finite_first = np.isfinite(first) if floating else np.ones(same.shape, dtype=bool)

    # A deskew can leave a one-pixel seam of a second constant value (1 beside
    # a 0 band) between the fill and the data. Each border-connected block of
    # constant pixels is therefore judged as a whole, against the varying
    # pixels around the whole block, one fill value at a time.
    labels, _ = ndi.label(same, structure=structure)
    block_ids = np.unique(labels[border & same])
    for block_id in block_ids[block_ids > 0]:
        block = labels == block_id
        if nan_all is not None:
            mask |= block & nan_all
        ring = ndi.binary_dilation(block, structure=structure) & varying
        if not ring.any():
            continue
        samples = arr[:, ring]
        samples = samples[np.isfinite(samples)] if floating else samples.ravel()
        if samples.size == 0:
            continue
        median = np.median(samples)
        values, counts = np.unique(first[block & finite_first], return_counts=True)
        order = np.argsort(-counts, kind="stable")[:PADDING_MAX_FILL_VALUES]
        for value in values[order]:
            # Fill sits below the data. A constant value above it is a
            # saturated core, which can hold a comet, so it stays.
            if value > median:
                continue
            tied = np.count_nonzero(samples <= value)
            if tied <= PADDING_RING_TIE_FRACTION * samples.size:
                mask |= block & finite_first & (first == value)
    return mask if mask.any() else None


def movie_padding_mask(movie: Movie) -> Optional[np.ndarray]:
    """The padding mask a movie carries, or the one its own pixels show.

    :func:`mtrack.preprocess.preprocess` measures the mask on the loaded movie
    and attaches it, because background subtraction smears the fill and the
    evidence is gone afterwards. A movie without an attached mask is measured
    here only when it is still the loaded image.
    """
    attached = movie.meta.__dict__.get("_padding_mask")
    if attached is not None:
        attached = np.asarray(attached, dtype=bool)
        if attached.shape == tuple(movie.shape_yx) and attached.any():
            return attached
        return None
    if str(movie.meta.__dict__.get("_image_stage", "loaded")) != "loaded":
        return None
    return padding_mask(movie.frames)


def _padding_fill_index(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Index of the nearest recorded pixel for every pixel (itself if recorded)."""
    _, index = ndi.distance_transform_edt(mask, return_indices=True)
    return index[0], index[1]


def fill_padding(frames: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Copy of ``frames`` with each padding pixel set to its nearest recorded pixel.

    The step between fill and data then gives no filter response, exactly as
    the ``mode="nearest"`` image border gives none.
    """
    iy, ix = _padding_fill_index(mask)
    arr = np.asarray(frames)
    return np.ascontiguousarray(arr[..., iy, ix])


def dog_response(image: np.ndarray, sigma: float, ratio: float = DOG_RATIO) -> np.ndarray:
    """Difference-of-Gaussians response of one frame: ``G(sigma) - G(sigma*ratio)``.

    Bright spots on a dark background give a **positive** response.

    No extra ``sigma**2`` factor is applied, and that is deliberate: because
    ``dG/dsigma = sigma * laplacian(G)``, the difference of two nearby Gaussians
    is already the *scale-normalised* Laplacian,

        G(sigma) - G(k*sigma)  ~=  -(k - 1) * sigma**2 * laplacian(G(sigma)),

    so responses at different ``sigma`` are directly comparable as they stand.
    Multiplying by ``sigma**2`` a second time makes the response asymptote to a
    constant as ``sigma`` grows, and a scale sweep then always returns the
    largest sigma offered rather than the spot size (verified: it pinned to the
    range maximum for every true spot width tested).

    For a Gaussian spot of width ``sigma_s`` this response peaks at
    ``sigma = sigma_s / sqrt(ratio)`` — differentiate
    ``1/(sigma_s**2 + sigma**2) - 1/(sigma_s**2 + ratio**2 * sigma**2)`` — which
    is the correction :func:`suggest_params` applies when converting a measured
    argmax back into a spot width.
    """
    img = np.asarray(image, dtype=np.float32)
    inner = ndi.gaussian_filter(img, sigma=float(sigma), mode="nearest")
    outer = ndi.gaussian_filter(img, sigma=float(sigma) * float(ratio), mode="nearest")
    return inner - outer


def _steerable_kernels(
    sigma_across: float, sigma_along: float, n_orientations: int
) -> tuple[np.ndarray, np.ndarray]:
    """Build the oriented ridge filter bank.

    Each kernel is the second derivative, *across* the ridge, of an anisotropic
    Gaussian elongated *along* it, negated so a bright ridge gives a positive
    response. In the rotated frame (``t`` along the ridge, ``n`` across it)::

        G(t, n) = exp(-t^2 / 2 sl^2 - n^2 / 2 sa^2)
        K       = -d^2 G / dn^2 = G * (1/sa^2 - n^2/sa^4)

    ``K`` integrates to exactly zero, so it is DC-free: a flat or linearly
    varying background produces no response, which is what lets the threshold be
    expressed against noise alone.

    Returns ``(kernels, angles)`` with ``kernels`` of shape
    ``(n_orientations, k, k)`` and ``angles`` in radians spanning ``[0, pi)`` —
    orientation is defined modulo pi because a ridge has no head or tail.
    """
    n_orientations = int(n_orientations)
    if n_orientations < 2:
        raise ValueError(f"n_orientations must be >= 2; got {n_orientations}")
    radius = int(math.ceil(3.0 * max(sigma_along, sigma_across)))
    grid = np.arange(-radius, radius + 1, dtype=np.float64)
    yy, xx = np.meshgrid(grid, grid, indexing="ij")

    angles = np.linspace(0.0, math.pi, n_orientations, endpoint=False)
    kernels = np.empty((n_orientations, grid.size, grid.size), dtype=np.float32)
    sa2, sl2 = sigma_across ** 2, sigma_along ** 2
    for i, theta in enumerate(angles):
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        # Ridge axis is (dx, dy) = (cos, sin); the across axis is its normal.
        along = xx * cos_t + yy * sin_t
        across = -xx * sin_t + yy * cos_t
        gauss = np.exp(-0.5 * (along ** 2 / sl2 + across ** 2 / sa2))
        k = gauss * (1.0 / sa2 - across ** 2 / (sa2 * sa2))
        k -= k.mean()  # enforce exact DC-freedom after discretisation
        norm = np.sqrt((k ** 2).sum())
        if norm > 0:
            k /= norm  # unit L2 norm, so responses are comparable across angles
        kernels[i] = k.astype(np.float32)
    return kernels, angles


class _SteerableBank:
    """An oriented ridge filter bank with per-image-shape spectra cached.

    The kernel spectra depend only on the bank and the padded frame shape, both
    constant across a movie, so computing them once instead of once per frame
    removes half the FFT work.
    """

    __slots__ = ("kernels", "angles", "khalf", "_spectra", "_shape")

    def __init__(self, sigma_across: float, sigma_along: float, n_orientations: int):
        self.kernels, self.angles = _steerable_kernels(
            sigma_across, sigma_along, n_orientations
        )
        self.khalf = self.kernels.shape[1] // 2
        self._spectra: Optional[np.ndarray] = None
        self._shape: Optional[tuple[int, int]] = None

    def spectra(self, shape: tuple[int, int]) -> np.ndarray:
        from scipy.fft import rfft2

        if self._spectra is None or self._shape != shape:
            self._spectra = np.stack(
                [rfft2(k, s=shape, workers=-1) for k in self.kernels]
            )
            self._shape = shape
        return self._spectra


def steerable_response(
    image: np.ndarray,
    sigma_across: float = 1.5,
    elongation: float = 3.0,
    n_orientations: int = 12,
    bank: Optional["_SteerableBank"] = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Max response and orientation of the oriented ridge bank on one frame.

    Every orientation is applied by multiplication in the Fourier domain, which
    turns ``n_orientations`` large 2-D correlations into one forward FFT plus
    ``n_orientations`` cheap inverse FFTs. Measured at 15 ms per 512x512 frame
    for 12 orientations — 4.5 s for a 300-frame movie — against ~30x that for
    direct spatial correlation.

    Parameters
    ----------
    sigma_across
        Gaussian sigma across the comet, in pixels: essentially the PSF width.
    elongation
        Ratio of along-axis to across-axis sigma. 3 matches a typical EB3 comet
        of ~0.5-1 µm at a 100 nm pixel. Raising it improves orientation
        estimates and SNR on long comets but blurs short ones together.
    n_orientations
        Filters in the bank, spanning ``[0, pi)``. 12 gives 15° spacing, which
        after the parabolic refinement below resolves orientation to a few
        degrees. More orientations cost linearly and buy little.
    bank
        A prebuilt :class:`_SteerableBank`, to reuse kernels and their spectra
        across the frames of a movie.

    Returns
    -------
    (response, angle)
        ``response`` is the per-pixel maximum over the bank; ``angle`` is the
        orientation attaining it, in radians in ``[0, pi)``, refined to
        sub-bin accuracy by a parabolic fit across the three best orientations
        (the response is smooth and near-quadratic in angle around its peak).
    """
    from scipy.fft import irfft2, rfft2

    if bank is None:
        bank = _SteerableBank(sigma_across, sigma_across * elongation, n_orientations)
    kernels, angles, khalf = bank.kernels, bank.angles, bank.khalf
    n_or = kernels.shape[0]

    img = np.asarray(image, dtype=np.float32)
    # Reflect-pad by the kernel half-width so the circular convolution the FFT
    # performs never wraps signal from one edge onto the other. The kernels are
    # symmetric under (y, x) -> (-y, -x), so convolution and correlation agree
    # and no kernel flip is needed.
    padded = np.pad(img, khalf, mode="reflect")
    shape = padded.shape
    spec = rfft2(padded, s=shape, workers=-1)
    kspectra = bank.spectra(shape)

    best = np.full(img.shape, -np.inf, dtype=np.float32)
    best_idx = np.zeros(img.shape, dtype=np.int16)
    stack = np.empty((n_or,) + img.shape, dtype=np.float32)
    for i in range(n_or):
        full = irfft2(spec * kspectra[i], s=shape, workers=-1)
        # 'same'-style crop, accounting for the convolution origin offset.
        resp = full[2 * khalf : 2 * khalf + img.shape[0],
                    2 * khalf : 2 * khalf + img.shape[1]].astype(np.float32)
        stack[i] = resp
        better = resp > best
        best = np.where(better, resp, best)
        best_idx = np.where(better, np.int16(i), best_idx)

    # Parabolic refinement of the argmax along the (periodic) orientation axis.
    lo = (best_idx - 1) % n_or
    hi = (best_idx + 1) % n_or
    rows, cols = np.indices(img.shape)
    r_lo = stack[lo, rows, cols]
    r_hi = stack[hi, rows, cols]
    denom = 2.0 * (2.0 * best - r_lo - r_hi)
    with np.errstate(divide="ignore", invalid="ignore"):
        delta = np.where(np.abs(denom) > 1e-12, (r_hi - r_lo) / denom, 0.0)
    delta = np.clip(delta, -0.5, 0.5)
    step = math.pi / n_or
    angle = np.mod(angles[best_idx] + delta * step, math.pi)
    return best, angle.astype(np.float32)


# --------------------------------------------------------------------------
# peak finding and refinement
# --------------------------------------------------------------------------


def _local_maxima(
    response: np.ndarray, threshold: float, min_separation_px: float
) -> tuple[np.ndarray, np.ndarray]:
    """Integer-pixel local maxima of ``response`` above ``threshold``.

    A maximum filter over a square of side ``2 * ceil(min_separation) + 1`` gives
    both the peak test and the ``min_separation_px`` duplicate suppression in one
    pass: a pixel that equals its own neighbourhood maximum is, by construction,
    the brightest thing within that radius.
    """
    size = max(3, int(2 * math.ceil(max(min_separation_px, 1.0)) + 1))
    peak = ndi.maximum_filter(response, size=size, mode="nearest")
    mask = (response == peak) & (response > threshold)
    yy, xx = np.nonzero(mask)
    return yy, xx


def _sorted_local_maximum_values(
    response: np.ndarray, min_separation_px: float
) -> np.ndarray:
    """Response values at every local maximum, sorted in ascending order.

    Peak locations depend only on the response and suppression radius, not on
    the threshold applied afterward.  Keeping the same maximum-filter mode and
    equality test as :func:`_local_maxima` preserves edge and plateau handling;
    sorting the values lets a threshold sweep count strict ``> threshold``
    matches with ``searchsorted(..., side="right")``.
    """
    size = max(3, int(2 * math.ceil(max(min_separation_px, 1.0)) + 1))
    peak = ndi.maximum_filter(response, size=size, mode="nearest")
    values = response[response == peak]
    return np.sort(values)


def _gather_patches(image: np.ndarray, yy: np.ndarray, xx: np.ndarray, radius: int) -> np.ndarray:
    """Stack of ``(2r+1, 2r+1)`` windows centred on each ``(yy, xx)``.

    Fully vectorised: builds the index grids once and gathers with a single
    fancy-index, which is what keeps per-frame cost independent of the number of
    detections. Coordinates are clipped to the array, so callers must have
    already rejected peaks that sit inside ``edge_margin_px``.
    """
    offs = np.arange(-radius, radius + 1)
    dy, dx = np.meshgrid(offs, offs, indexing="ij")
    ry = np.clip(yy[:, None, None] + dy[None], 0, image.shape[0] - 1)
    rx = np.clip(xx[:, None, None] + dx[None], 0, image.shape[1] - 1)
    return image[ry, rx]


def _refine_centroid(
    patches: np.ndarray, radius: int, weight_sigma: float
) -> tuple[np.ndarray, np.ndarray]:
    """Sub-pixel offsets by Gaussian-weighted centroid over the window.

    Weights are ``max(patch, 0) * exp(-r^2 / 2 sw^2)``. This is the default
    refinement (over the 3-point parabolic fit) because it pools *every* pixel in
    the window instead of putting the whole estimate on the three noisiest
    samples, so its precision degrades gracefully as SNR falls, and the Gaussian
    envelope suppresses the contribution of a neighbouring spot that intrudes on
    the window's corner. Clipping at zero is what makes it a centroid of signal
    rather than of signal-plus-signed-noise; on a DC-free response (DoG,
    steerable) the negative flanks would otherwise drag the estimate around.
    """
    offs = np.arange(-radius, radius + 1, dtype=np.float64)
    dy, dx = np.meshgrid(offs, offs, indexing="ij")
    envelope = np.exp(-0.5 * (dy ** 2 + dx ** 2) / (weight_sigma ** 2))
    w = np.clip(patches.astype(np.float64), 0.0, None) * envelope[None]
    total = w.sum(axis=(1, 2))
    ok = total > 0
    off_y = np.zeros(patches.shape[0])
    off_x = np.zeros(patches.shape[0])
    off_y[ok] = (w[ok] * dy[None]).sum(axis=(1, 2)) / total[ok]
    off_x[ok] = (w[ok] * dx[None]).sum(axis=(1, 2)) / total[ok]
    # A centroid that ran further than the window half-width is not a refinement
    # of this peak any more; leave it at the integer maximum.
    bad = (np.abs(off_y) > radius) | (np.abs(off_x) > radius)
    off_y[bad] = 0.0
    off_x[bad] = 0.0
    return off_y, off_x


def _refine_parabolic(
    response: np.ndarray, yy: np.ndarray, xx: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Sub-pixel offsets by a 1-D quadratic through the 3 pixels per axis.

    Exact for a well-sampled quadratic peak and essentially free, but it uses
    only three samples per axis so its variance is higher than the centroid's at
    low SNR, and it pixel-locks when the peak is under-sampled (sigma < 1 px).
    Offered for speed and for parity with implementations that use it.
    """
    def axis(center: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        denom = 2.0 * (2.0 * center - lo - hi)
        with np.errstate(divide="ignore", invalid="ignore"):
            d = np.where(np.abs(denom) > 1e-12, (hi - lo) / denom, 0.0)
        return np.clip(d, -0.5, 0.5)

    h, w = response.shape
    c = response[yy, xx].astype(np.float64)
    y_lo = response[np.clip(yy - 1, 0, h - 1), xx].astype(np.float64)
    y_hi = response[np.clip(yy + 1, 0, h - 1), xx].astype(np.float64)
    x_lo = response[yy, np.clip(xx - 1, 0, w - 1)].astype(np.float64)
    x_hi = response[yy, np.clip(xx + 1, 0, w - 1)].astype(np.float64)
    return axis(c, y_lo, y_hi), axis(c, x_lo, x_hi)


def _shape_stats(
    patches: np.ndarray, radius: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Second-moment shape descriptors of each window.

    Diagonalising the intensity-weighted covariance of the window gives the
    major and minor axis widths directly. Returns ``(sigma_px, angle_rad,
    elongation)`` where ``sigma_px`` is the geometric mean of the two axis
    sigmas — the width to quote for a spot that is not round — ``angle_rad`` is
    the major-axis orientation in ``[0, pi)`` from ``atan2(v_y, v_x)`` of the
    major eigenvector, and ``elongation`` is ``sigma_major / sigma_minor``
    (>= 1 by construction).
    """
    offs = np.arange(-radius, radius + 1, dtype=np.float64)
    dy, dx = np.meshgrid(offs, offs, indexing="ij")
    w = np.clip(patches.astype(np.float64), 0.0, None)
    total = w.sum(axis=(1, 2))
    n = patches.shape[0]
    sigma = np.full(n, np.nan)
    angle = np.full(n, np.nan)
    elong = np.full(n, np.nan)
    ok = total > 0
    if not np.any(ok):
        return sigma, angle, elong

    wk = w[ok]
    tot = total[ok]
    my = (wk * dy[None]).sum(axis=(1, 2)) / tot
    mx = (wk * dx[None]).sum(axis=(1, 2)) / tot
    cy = dy[None] - my[:, None, None]
    cx = dx[None] - mx[:, None, None]
    vyy = (wk * cy * cy).sum(axis=(1, 2)) / tot
    vxx = (wk * cx * cx).sum(axis=(1, 2)) / tot
    vyx = (wk * cy * cx).sum(axis=(1, 2)) / tot

    # Closed-form eigenvalues of the symmetric 2x2 [[vyy, vyx], [vyx, vxx]].
    half_tr = 0.5 * (vyy + vxx)
    disc = np.sqrt(np.maximum(0.25 * (vyy - vxx) ** 2 + vyx ** 2, 0.0))
    lam_major = half_tr + disc
    lam_minor = np.maximum(half_tr - disc, 0.0)

    sig_major = np.sqrt(np.maximum(lam_major, 0.0))
    sig_minor = np.sqrt(lam_minor)
    sigma_ok = np.sqrt(np.maximum(sig_major * sig_minor, 0.0))
    with np.errstate(divide="ignore", invalid="ignore"):
        elong_ok = np.where(sig_minor > 1e-9, sig_major / sig_minor, np.nan)
    # Major eigenvector of [[vyy, vyx], [vyx, vxx]] is (vyx, lam_major - vyy)
    # in (y, x) ordering, i.e. dy = vyx, dx = lam_major - vyy.
    angle_ok = np.mod(np.arctan2(vyx, lam_major - vyy), math.pi)

    sigma[ok] = sigma_ok
    elong[ok] = elong_ok
    angle[ok] = angle_ok
    return sigma, angle, elong


def _estimate_tip(
    raw: np.ndarray,
    y_sub: np.ndarray,
    x_sub: np.ndarray,
    angle: np.ndarray,
    sigma_px: float,
    elongation: float,
    tip_fraction: float = 0.5,
    sample_step_px: float = 0.25,
    background: Optional[np.ndarray] = None,
    reach_px: Optional[float] = None,
    max_samples: int = 601,
    support_complete: Optional[np.ndarray] = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Estimate the plus-end tip position and comet length along each comet's axis.

    An EB comet is not symmetric. Its intensity rises sharply at the growing
    plus end and decays away behind it, tracking the EB-binding GTP cap, so the
    *centroid* — which is what ``y_px``/``x_px`` report — sits systematically
    **behind** the actual plus end by a fraction of the comet length. For a
    biologist the plus end is usually the quantity of interest (distance from
    the centrosome, microtubule length, where the tip is now), so it is worth
    reporting separately rather than conflating the two.

    Method: sample the detector-input intensity along the line through the centroid at the
    detected orientation, subtract the local background, and walk out in both
    directions to where the profile falls to ``tip_fraction`` of its peak. The
    two crossings bracket the comet, and their separation is
    ``comet_length_px``. The **leading** end is the one nearer the peak,
    because that is the sharp edge; the long side is the decaying tail. That
    asymmetry is also what resolves the orientation's 180-degree ambiguity —
    the filter bank reports an axis, not a direction, and the intensity profile
    is what says which way the comet is pointing.

    Accuracy, scored against synthetic ground truth with the tip convention on
    both sides (``realistic_tirf``, 1506 points): **0.65 px RMSE (69 nm at a
    107 nm pixel), +0.08 px along-axis bias, -0.01 px across**. Essentially
    unbiased, and the right quantity to compute growth rates from — growth and
    catastrophe are defined on the plus end, not on a centroid.

    ``comet_halfmax_extent_px`` is the operational distance between the two
    half-height crossings.  ``comet_front_halfwidth_px`` and
    ``comet_rear_halfwidth_px`` retain the two peak-to-crossing components.
    These are image-profile widths after the detector's smoothing, not polymer
    length or a universal biochemical cap length.  ``comet_length_px`` remains
    a byte-equal v1 compatibility alias at the public table boundary.

    It is **0.89x the rearward HWHM, flat to ~1% across ``sigma_px`` 1.0-1.8** —
    but only when the reference width includes the detector's own smoothing.
    A detector measures the profile *after* filtering, so the comparison has to
    be against ``sqrt(psf**2 + filter**2)``, not against the optical PSF alone.
    Referenced correctly the ratio is a constant; referenced to the optics it
    appears to drift with ``sigma_px`` and no single number can be quoted:

    ==========  ==========  =============  ================
    ``sigma_px``  measured    vs optics      vs effective
    ==========  ==========  =============  ================
    1.0          5.094 px    0.923          0.875
    1.2          5.213 px    0.945          0.879
    1.3          5.305 px    0.961          0.886
    1.5          5.452 px    0.988          0.892
    1.8          5.638 px    1.022          0.893
    **drift**                **0.099**      **0.018**
    ==========  ==========  =============  ================

    The apparent ``sigma_px`` dependence was therefore an artefact of an
    incomplete reference, not a property of this measurement.
    ``mtrack.synth.comet_profile_widths(..., extra_smoothing_px=)`` computes the
    effective width; pass the filter sigma explicitly (see the warning on
    ``sigma_px`` in :func:`detect_spots` for why it cannot be inferred).

    It is deliberately *not* rescaled to match the simulator's decay constant.
    Both are correct for what they measure, and tuning this to make that ratio
    read 1.0 would be fitting the tool to one simulator's internal
    parameterisation — the ratios depend on the PSF-to-decay ratio, so no
    universal conversion factor exists. Comet length is a publishable quantity
    in its own right and scales with growth rate.

    Constant sample spacing keeps the resolution independent of the window
    length. The photometry annulus supplies the background so the comet tail
    can extend to the end of the sample window. ``sigma_px`` controls smoothing
    and annulus geometry.

    Note that :func:`mtrack.link.link` still tracks on ``y_px``/``x_px``, and
    that is deliberate: the tip is derived from the centroid *plus* an
    orientation and a profile walk, so it carries strictly more variance. The
    centroid is the better thing to link on; the tip is the better thing to
    report.

    Returns ``(tip_y, tip_x, halfmax_extent, front_halfwidth,
    rear_halfwidth, direction_asymmetry)``, all NaN where the profile had no
    usable peak or where the complete sampling support was outside the image.
    ``direction_asymmetry = (rear - front) / (rear + front)`` is a descriptive
    number in ``[0, 1]``.  It is deliberately not called a probability and no
    acceptance threshold is imposed without biological ground truth.
    """
    n = y_sub.size
    if n == 0:
        empty = np.zeros(0)
        return empty, empty.copy(), empty.copy(), empty.copy(), empty.copy(), empty.copy()
    if support_complete is None:
        usable = np.ones(n, dtype=bool)
    else:
        usable = np.asarray(support_complete, dtype=bool)
        if usable.shape != (n,):
            raise ValueError("support_complete must have one value per detection")
    usable &= np.isfinite(y_sub) & np.isfinite(x_sub) & np.isfinite(angle)

    # Sample far enough to contain the whole comet plus its tail. `elongation` is
    # a *filter* parameter — how anisotropic the detection kernel is — and says
    # nothing about how long a real comet's tail runs, so the window is set
    # generously rather than tied to it. Over-reaching costs only a longer
    # interpolation; under-reaching truncates the measurement.
    reach = float(reach_px) if reach_px else max(6.0 * sigma_px * max(elongation, 1.0), 20.0)
    # Constant *spacing*, not a constant sample count. With a fixed count the
    # resolution degrades as the window grows (0.78 px per sample at reach 23,
    # 2.08 px at reach 62), and the crossing is then interpolated between
    # ever-more-distant samples, so the measured width grows with the window
    # rather than with the comet: 5.66 / 6.19 / 6.78 px for the same data.
    n_samples = int(min(max(2.0 * reach / float(sample_step_px) + 1.0, 21), max_samples))
    steps = np.linspace(-reach, reach, n_samples)
    # Invalid rows are still represented in the output but use harmless
    # coordinates for the vectorised sampler; the loop below leaves them null.
    safe_angle = np.where(usable, angle, 0.0)
    safe_y = np.where(usable, y_sub, 0.0)
    safe_x = np.where(usable, x_sub, 0.0)
    dy = np.sin(safe_angle)[:, None] * steps[None, :]
    dx = np.cos(safe_angle)[:, None] * steps[None, :]
    rows = safe_y[:, None] + dy
    cols = safe_x[:, None] + dx

    profile = ndi.map_coordinates(
        raw, [rows.ravel(), cols.ravel()], order=1, mode="nearest"
    ).reshape(n, steps.size)

    # Background comes from the photometry annulus, measured on the 2-D image
    # outside the spot, NOT from the extremes of this profile.
    #
    # Taking it from the profile's own ends makes the width depend on how far
    # the profile happens to reach: a window too short to clear the comet's tail
    # puts its "background" samples inside the tail, over-subtracts, and
    # truncates the measured width. That is not hypothetical — with the
    # background read off the profile ends, the same comets measured
    # 5.47 / 6.12 / 7.01 px as ``reach`` grew from 11.7 to 31.2 px, against a
    # true FWHM of 6.95. An external background makes the estimate depend on the
    # comet instead of on the window.
    if background is None:
        edge = max(1, steps.size // 8)
        background = np.median(
            np.concatenate([profile[:, :edge], profile[:, -edge:]], axis=1), axis=1
        )
    profile = profile - np.asarray(background, dtype=float)[:, None]

    peak_idx = np.argmax(profile, axis=1)
    peak_val = profile[np.arange(n), peak_idx]

    tip_y = np.full(n, np.nan)
    tip_x = np.full(n, np.nan)
    length = np.full(n, np.nan)
    front_width = np.full(n, np.nan)
    rear_width = np.full(n, np.nan)
    direction_asymmetry = np.full(n, np.nan)

    for k in range(n):
        if not usable[k] or not np.isfinite(peak_val[k]) or peak_val[k] <= 0:
            continue
        level = float(tip_fraction) * peak_val[k]
        prof = profile[k]
        i0 = int(peak_idx[k])

        forward = _cross_position(prof, steps, i0, +1, level)
        backward = _cross_position(prof, steps, i0, -1, level)
        if forward is None or backward is None:
            continue
        forward_width = abs(forward - steps[i0])
        backward_width = abs(backward - steps[i0])
        front_width[k] = min(forward_width, backward_width)
        rear_width[k] = max(forward_width, backward_width)
        length[k] = front_width[k] + rear_width[k]
        if length[k] > 0:
            direction_asymmetry[k] = (
                rear_width[k] - front_width[k]
            ) / length[k]
        # The tip is the sharp edge: the crossing closer to the intensity peak.
        peak_s = steps[i0]
        lead = forward if abs(forward - peak_s) <= abs(backward - peak_s) else backward
        tip_y[k] = y_sub[k] + math.sin(angle[k]) * lead
        tip_x[k] = x_sub[k] + math.cos(angle[k]) * lead
    return tip_y, tip_x, length, front_width, rear_width, direction_asymmetry


def _circular_support_complete(
    yy: np.ndarray,
    xx: np.ndarray,
    radius_px: float,
    height: int,
    width: int,
) -> np.ndarray:
    """Whether a circular measurement support lies wholly inside the image."""
    radius = int(math.ceil(radius_px))
    return (
        (yy - radius >= 0)
        & (yy + radius < height)
        & (xx - radius >= 0)
        & (xx + radius < width)
    )


def _profile_support_complete(
    y_sub: np.ndarray,
    x_sub: np.ndarray,
    angle: np.ndarray,
    reach_px: float,
    height: int,
    width: int,
) -> np.ndarray:
    """Whether both endpoints of a straight profile lie inside the image."""
    dy = np.sin(angle) * float(reach_px)
    dx = np.cos(angle) * float(reach_px)
    return (
        np.isfinite(y_sub)
        & np.isfinite(x_sub)
        & np.isfinite(angle)
        & (y_sub - np.abs(dy) >= 0)
        & (y_sub + np.abs(dy) <= height - 1)
        & (x_sub - np.abs(dx) >= 0)
        & (x_sub + np.abs(dx) <= width - 1)
    )


def _cross_position(
    profile: np.ndarray, steps: np.ndarray, start: int, direction: int, level: float
) -> Optional[float]:
    """Where the profile first falls below ``level``, walking from ``start``.

    Linearly interpolated between the bracketing samples, so the crossing is
    resolved finer than the sample spacing.
    """
    n = profile.size
    i = start
    while 0 <= i + direction < n:
        j = i + direction
        if profile[j] <= level:
            span = profile[i] - profile[j]
            frac = 0.0 if span <= 0 else (profile[i] - level) / span
            return float(steps[i] + frac * (steps[j] - steps[i]))
        i = j
    return None


def _photometry(
    raw: np.ndarray,
    yy: np.ndarray,
    xx: np.ndarray,
    inner_radius: float,
    annulus_outer: float,
    frame_noise: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Honest per-detection intensity and SNR from the **raw** frame.

    ``intensity`` is the peak of the window minus the median of a surrounding
    annulus — the local background. ``snr`` is that same numerator divided by a
    MAD-based robust standard deviation of the *same annulus*, so it is a real
    signal-to-noise ratio measured on the detector-input pixels: the amplitude a
    detection has above its own neighbourhood, in units of that neighbourhood's
    noise. Nothing here is taken from the filter response, which would conflate
    the filter's gain with the data's quality.

    The annulus (rather than a plain box) is what keeps the spot itself out of
    its own background and noise estimate, and the median/MAD pair is what keeps
    a *neighbouring* spot that falls inside the annulus from inflating the
    background and burying a real detection.

    Parameters
    ----------
    frame_noise
        Robust noise of the whole frame, used as the denominator when a
        particular annulus is exactly flat. A local MAD of zero happens on
        noise-free synthetic data and inside saturated regions, and it is a
        failure to *measure* the noise rather than evidence that there is none —
        so the estimate falls back to a wider region where it is measurable.
        When the frame MAD is zero as well, the SNR is ``NaN``: a zero MAD
        needs only a majority of tied background values, not a flat frame, so
        it does not show that the physical noise is zero.

    Returns
    -------
    amplitude, snr, background, noise_measurable
        ``noise_measurable`` is false where neither the annulus nor the frame
        gave a positive noise estimate; ``snr`` is ``NaN`` there.
    """
    r_out = int(math.ceil(annulus_outer))
    offs = np.arange(-r_out, r_out + 1, dtype=np.float64)
    dy, dx = np.meshgrid(offs, offs, indexing="ij")
    rr = np.sqrt(dy ** 2 + dx ** 2)
    ann_mask = (rr > inner_radius) & (rr <= annulus_outer)
    core_mask = rr <= max(inner_radius, 1.0)

    patches = _gather_patches(raw, yy, xx, r_out).astype(np.float64)
    n = patches.shape[0]
    if n == 0:
        return np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0, dtype=bool)

    ann = patches[:, ann_mask]
    bg = np.median(ann, axis=1)
    mad = np.median(np.abs(ann - bg[:, None]), axis=1)
    noise = MAD_TO_SIGMA * mad
    noise = np.where(noise > 1e-12, noise, float(frame_noise))

    peak = patches[:, core_mask].max(axis=1)
    amplitude = peak - bg
    noise_measurable = noise > 1e-12
    with np.errstate(divide="ignore", invalid="ignore"):
        snr = np.where(noise_measurable, amplitude / noise, np.nan)
    return amplitude, snr, bg, noise_measurable


def _dedupe(
    yy: np.ndarray, xx: np.ndarray, strength: np.ndarray, min_separation_px: float
) -> np.ndarray:
    """Indices surviving a brightest-wins merge of peaks closer than the gate.

    The maximum filter in :func:`_local_maxima` already enforces separation on
    the integer grid; this second pass catches pairs that only violate the gate
    after sub-pixel refinement, and is where a non-integer
    ``min_separation_px`` actually takes effect. Uses a KD-tree, so it stays
    cheap at 10^4 detections per frame.
    """
    n = yy.size
    if n < 2 or min_separation_px <= 0:
        return np.arange(n)
    from scipy.spatial import cKDTree

    pts = np.column_stack([yy, xx])
    pairs = cKDTree(pts).query_pairs(r=float(min_separation_px), output_type="ndarray")
    if pairs.size == 0:
        return np.arange(n)
    # Walk candidates brightest-first, killing any dimmer partner still alive.
    neighbours: dict[int, list[int]] = {}
    for a, b in pairs:
        neighbours.setdefault(int(a), []).append(int(b))
        neighbours.setdefault(int(b), []).append(int(a))
    alive = np.ones(n, dtype=bool)
    for i in np.argsort(-strength, kind="stable"):
        i = int(i)
        if not alive[i]:
            continue
        for j in neighbours.get(i, ()):
            if j != i:
                alive[j] = False
    return np.nonzero(alive)[0]


# --------------------------------------------------------------------------
# the detector
# --------------------------------------------------------------------------


def detect_spots(
    movie: Movie,
    method: DetectMethod = "dog",
    sigma_px: float = 1.5,
    threshold_snr: Optional[float] = None,
    threshold_abs: Optional[float] = None,
    min_separation_px: float = 3.0,
    edge_margin_px: float = 3.0,
    subpixel: SubpixelMethod = "centroid",
    elongation: float = 3.0,
    n_orientations: int = 12,
    dog_ratio: float = DOG_RATIO,
    max_detections_per_frame: Optional[int] = None,
    log_max_sigma_px: Optional[float] = None,
    log_num_sigma: int = 5,
    estimate_tip: Optional[bool] = None,
    tip_fraction: float = 0.5,
) -> pd.DataFrame:
    """Detect spots or comets in every frame.

    Parameters
    ----------
    movie
        A :class:`~mtrack.types.Movie`. Background subtraction is *not* required
        — the DoG and steerable responses are both DC-free — but it improves the
        ``intensity`` and ``snr`` columns, which are measured on this exact
        input movie. In the product pipeline that is normally the preprocessed
        analysis movie, not the original camera image; the resolved image stage
        is recorded in ``.attrs["mtrack_detect"]``.
    method
        ``"dog"``, ``"log"`` or ``"steerable"``; see the module docstring.
    sigma_px
        Expected spot radius as a Gaussian sigma, in pixels. For a
        diffraction-limited spot, ``sigma ~= 0.21 * lambda / NA / pixel_size``,
        so ~0.68 px for 520 nm emission at NA 1.49 with a 107 nm pixel. This is
        the single most important parameter; :func:`suggest_params` measures it
        from the data.

        .. warning::
           The ``sigma_px`` **column** in the returned table is not this
           parameter and must not be used to recover it. That column is a
           windowed second-moment estimate of each spot, and it depends on both
           the true spot width *and* this filter setting (the moment window is
           sized from it): running this detector at filter sigma 1.0 / 1.2 / 1.5
           / 1.8 / 2.2 gives median reported widths of 0.86 / 1.22 / 1.24 / 1.69
           / 2.21. It tracks neither cleanly. Anything needing the filter sigma
           — an effective-width reference, for instance — has to be told it.
    threshold_snr
        Cut on the filter response, in units of that frame's robust response
        noise. ``None`` (default) uses the per-method value in
        :data:`DEFAULT_THRESHOLD_SNR` — 5.0 for ``dog``/``log``, 8.0 for
        ``steerable`` — which are the measured points at which each filter stops
        detecting pure noise. They differ because a max-over-orientations
        statistic has a much heavier extreme-value tail than a single filter;
        see :data:`DEFAULT_THRESHOLD_SNR` for the measured false-positive table.
        Use :func:`suggest_params` to re-measure the right value for your data.

        On a frame whose response noise is not measurable this cut cannot be
        formed at all; see the module docstring's "Thresholds" section for what
        happens instead and where it is recorded.
    threshold_abs
        Absolute cut on the filter response, used *instead of* ``threshold_snr``
        when given. Only useful when the response scale is already known and
        stable across a dataset.
    min_separation_px
        Minimum distance between accepted detections; of any closer pair the
        brighter survives. Set it near ``2 * sigma_px``: two Gaussians closer
        than that are not separable in the first place, and admitting both
        creates a pair of detections that will swap identities during linking.
    edge_margin_px
        Reject detections within this distance of the frame border, where the
        filter window runs off the edge and the local background annulus is
        truncated, so both localisation and SNR are unreliable.
    subpixel
        ``"centroid"`` (default), ``"parabolic"`` or ``"none"`` — see
        :func:`_refine_centroid` for why the centroid is the default.
    elongation, n_orientations
        ``"steerable"`` only; see :func:`steerable_response`.
    dog_ratio
        ``"dog"`` only. Ratio of the two Gaussian sigmas.
    max_detections_per_frame
        Keep only the strongest N per frame. A safety valve against a
        pathological frame (a bright artefact, a mis-set threshold) generating
        10^6 detections and stalling the linker. ``None`` preserves every
        ordinary candidate, but an uncapped frame above
        :data:`MAX_UNCAPPED_CANDIDATES_PER_FRAME` fails before allocating one
        refinement patch per peak. Pass a deliberate cap to process such a
        dense field rather than silently publishing a truncated table.
    log_max_sigma_px, log_num_sigma
        ``"log"`` only. ``blob_log`` searches scales from ``sigma_px`` to
        ``log_max_sigma_px`` (default ``2 * sigma_px``) in ``log_num_sigma``
        steps, and reports the best-fitting scale per blob.
    estimate_tip
        Add the ``tip_y_px``, ``tip_x_px`` and ``comet_length_px`` columns —
        the estimated **plus-end** position and the comet's extent along its own
        axis. ``None`` (default) enables it for ``"steerable"``, whose
        orientation estimate is reliable, and disables it otherwise. See
        :func:`_estimate_tip`. ``y_px``/``x_px`` remain the intensity
        **centroid** either way, so nothing downstream changes.
    tip_fraction
        Fraction of the background-subtracted peak at which the comet is
        considered to have ended, for both the tip and the length. 0.5 makes
        ``comet_length_px`` a full width at half maximum, which is the
        convention comet-length measurements in the literature use.

    Returns
    -------
    pandas.DataFrame
        Exactly :data:`~mtrack.types.DETECTION_COLUMNS`, sorted by
        ``(frame, det_id)``, with ``det_id`` unique across the whole movie.
        ``angle_rad`` and ``elongation`` are populated for every method (from
        image second moments), with ``"steerable"`` additionally overriding
        ``angle_rad`` with the filter bank's own orientation estimate, which is
        more robust at low SNR because it pools the whole comet.

        ``.attrs["mtrack_detect"]`` carries the criterion the counts were
        actually produced under: the threshold in force, the noise estimator,
        and ``frames_without_measurable_noise`` — the frames on which
        ``threshold_snr`` could not be applied, which is also warned about. See
        :func:`_record_threshold_provenance`.
    """
    def finite_parameter(value, name, *, positive=False, minimum=None):
        if isinstance(value, (bool, np.bool_)):
            raise ValueError(f"{name} must be a finite number; got {value!r}")
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"{name} must be a finite number; got {value!r}"
            ) from exc
        if not math.isfinite(numeric):
            raise ValueError(f"{name} must be a finite number; got {value!r}")
        if positive and numeric <= 0:
            raise ValueError(f"{name} must be positive; got {value!r}")
        if minimum is not None and numeric < minimum:
            raise ValueError(f"{name} must be at least {minimum}; got {value!r}")
        return numeric

    def integer_parameter(value, name, *, minimum):
        numeric = finite_parameter(value, name)
        if not numeric.is_integer() or numeric < minimum:
            raise ValueError(
                f"{name} must be an integer >= {minimum}; got {value!r}"
            )
        return int(numeric)

    sigma_px = finite_parameter(sigma_px, "sigma_px", positive=True)
    if method not in ("dog", "log", "steerable"):
        raise ValueError(
            f"Unknown detect method {method!r}; expected 'dog', 'log' or 'steerable'"
        )
    if subpixel not in ("centroid", "parabolic", "none"):
        raise ValueError(
            f"Unknown subpixel method {subpixel!r}; expected 'centroid', "
            "'parabolic' or 'none'"
        )
    if estimate_tip is not None and not isinstance(estimate_tip, (bool, np.bool_)):
        raise ValueError("estimate_tip must be a boolean or None")
    min_separation_px = finite_parameter(
        min_separation_px, "min_separation_px", minimum=0
    )
    edge_margin_px = finite_parameter(edge_margin_px, "edge_margin_px", minimum=0)
    elongation = finite_parameter(elongation, "elongation", positive=True)
    dog_ratio = finite_parameter(dog_ratio, "dog_ratio", positive=True)
    if dog_ratio <= 1:
        raise ValueError(f"dog_ratio must be greater than 1; got {dog_ratio!r}")
    tip_fraction = finite_parameter(tip_fraction, "tip_fraction", positive=True)
    if tip_fraction > 1:
        raise ValueError(f"tip_fraction must be <= 1; got {tip_fraction!r}")
    n_orientations = integer_parameter(
        n_orientations, "n_orientations", minimum=2
    )
    log_num_sigma = integer_parameter(log_num_sigma, "log_num_sigma", minimum=1)
    if log_max_sigma_px is not None:
        log_max_sigma_px = finite_parameter(
            log_max_sigma_px, "log_max_sigma_px", positive=True
        )
        if log_max_sigma_px < sigma_px:
            raise ValueError("log_max_sigma_px must be at least sigma_px")
    if max_detections_per_frame is not None:
        max_detections_per_frame = integer_parameter(
            max_detections_per_frame,
            "max_detections_per_frame",
            minimum=1,
        )
    if threshold_abs is not None:
        threshold_abs = finite_parameter(threshold_abs, "threshold_abs")
    if threshold_snr is None:
        threshold_snr = DEFAULT_THRESHOLD_SNR[method]
    else:
        threshold_snr = finite_parameter(
            threshold_snr, "threshold_snr", minimum=0
        )
    if threshold_abs is None and threshold_snr < 0.8 * DEFAULT_THRESHOLD_SNR[method]:
        # Guardrail against the one mistake that silently destroys a run: reusing
        # a threshold calibrated for a different detector. Response-sigmas are
        # not interchangeable between methods, and feeding the dog-calibrated
        # value (~5) to the steerable bank (which needs ~8) drops detection
        # precision from 0.88 to 0.08 — measured against synthetic ground truth —
        # with nothing in the output to say why.
        warnings.warn(
            f"threshold_snr={threshold_snr:g} is well below the calibrated floor "
            f"for method={method!r} ({DEFAULT_THRESHOLD_SNR[method]:g}); expect "
            "detections in empty background. A threshold in response-sigmas is "
            "not transferable between detectors — call "
            f"suggest_params(movie, method={method!r}) to get one for this "
            "detector, or pass threshold_abs to set an absolute cut deliberately.",
            UserWarning,
            stacklevel=2,
        )

    frames = movie.frames
    n_t, height, width = frames.shape
    margin = float(edge_margin_px)

    # Padding (see `padding_mask`) is outside the image: it is filled from the
    # nearest recorded pixel before filtering, left out of every noise sample,
    # never a peak, and the edge margin applies to its boundary too.
    padding = movie_padding_mask(movie)
    if padding is not None:
        pad_iy, pad_ix = _padding_fill_index(padding)
        pad_distance = ndi.distance_transform_edt(~padding)

    # Window radius for refinement/shape: 2 sigma captures ~95% of a Gaussian's
    # mass while staying small enough that a neighbour rarely intrudes.
    win_radius = max(2, int(math.ceil(2.0 * sigma_px)))
    ann_inner = max(1.5 * sigma_px, 2.0)
    ann_outer = ann_inner + max(2.0, 2.0 * sigma_px)
    weight_sigma = max(sigma_px, 1.0)

    # Tip estimation needs a trustworthy orientation, which the steerable bank
    # supplies directly; for the other methods the angle comes from image second
    # moments and is much noisier on a near-round spot, so it is opt-in there.
    want_tip = (method == "steerable") if estimate_tip is None else bool(estimate_tip)

    bank = None
    if method == "steerable":
        bank = _SteerableBank(sigma_px, sigma_px * float(elongation), n_orientations)

    chunks: list[pd.DataFrame] = []
    next_id = 0
    # Frames on which `threshold_snr` could not be applied, as (frame, tied
    # fraction). Populated below and reported on the result; never silently
    # swallowed.
    unmeasurable: list[tuple[int, float]] = []
    capped_frames: list[tuple[int, int]] = []
    incomplete_localisation_support: list[int] = []
    incomplete_photometry_support: list[int] = []
    unmeasurable_noise: list[int] = []
    incomplete_tip_profile_support: list[int] = []
    tip_reach_px = max(6.0 * sigma_px * max(elongation, 1.0), 20.0)

    for t in range(n_t):
        raw = frames[t]
        if padding is not None:
            raw = np.ascontiguousarray(raw[pad_iy, pad_ix])
        bank_angle = None
        if method == "steerable":
            response, bank_angle = steerable_response(
                raw, sigma_px, elongation, n_orientations, bank=bank
            )
        else:
            # 'log' uses the DoG response for thresholding, ranking and
            # sub-pixel refinement; blob_log only supplies the peak list and
            # per-blob scale, so all three methods share one localisation path.
            response = dog_response(raw, sigma_px, ratio=dog_ratio)
        stats_response = response
        raw_for_noise = raw
        if padding is not None:
            stats_response = np.array(response, copy=True)
            stats_response[padding] = -np.inf
            raw_for_noise = np.array(raw, dtype=np.float64, copy=True)
            raw_for_noise[padding] = np.nan

        if threshold_abs is not None:
            thresh = float(threshold_abs)
        else:
            noise = estimate_noise(stats_response)
            if noise <= 0:
                # The response noise is not measurable on this frame, so no cut
                # in units of it exists. Keep every strictly positive response —
                # the weakest statement that adds no invented number — and
                # record that the requested criterion was not applied.
                thresh = 0.0
                unmeasurable.append((t, _tied_fraction(stats_response)))
            else:
                thresh = float(threshold_snr) * noise

        if method == "log":
            yy, xx, log_sigma = _blob_log_peaks(
                raw, sigma_px, log_max_sigma_px, log_num_sigma, min_separation_px
            )
            if yy.size:
                # blob_log is run permissively and its candidates are then cut on
                # mtrack's own response scale, so 'log' and 'dog' share one
                # threshold semantics and their outputs are directly comparable.
                keep_thr = stats_response[yy, xx] > thresh
                yy, xx, log_sigma = yy[keep_thr], xx[keep_thr], log_sigma[keep_thr]
        else:
            yy, xx = _local_maxima(stats_response, thresh, min_separation_px)
            log_sigma = None

        if yy.size:
            keep = (
                (yy >= margin) & (yy < height - margin)
                & (xx >= margin) & (xx < width - margin)
            )
            if padding is not None:
                # Same margin as the image border: a pixel next to padding is
                # one pixel inside the recorded field, as row 0 is.
                keep &= pad_distance[yy, xx] >= margin + 1.0
            yy, xx = yy[keep], xx[keep]
            if log_sigma is not None:
                log_sigma = log_sigma[keep]

        if (
            max_detections_per_frame is None
            and yy.size > MAX_UNCAPPED_CANDIDATES_PER_FRAME
        ):
            raise ValueError(
                f"frame {t} produced {yy.size} candidate peaks, above the "
                f"uncapped safety limit of {MAX_UNCAPPED_CANDIDATES_PER_FRAME}. "
                "This usually means threshold_snr/threshold_abs is admitting "
                "background. Raise the threshold, or pass "
                "max_detections_per_frame explicitly to keep the strongest N; "
                "continuing uncapped would allocate one refinement patch per "
                "candidate and can exhaust memory."
            )

        if yy.size == 0:
            continue

        strength = response[yy, xx].astype(np.float64)
        if max_detections_per_frame is not None and yy.size > max_detections_per_frame:
            capped_frames.append((int(t), int(yy.size)))
            top = np.argsort(-strength, kind="stable")[: int(max_detections_per_frame)]
            top.sort()
            yy, xx, strength = yy[top], xx[top], strength[top]
            if log_sigma is not None:
                log_sigma = log_sigma[top]

        # Sub-pixel refinement.
        if subpixel == "centroid":
            patches_resp = _gather_patches(response, yy, xx, win_radius)
            off_y, off_x = _refine_centroid(patches_resp, win_radius, weight_sigma)
        elif subpixel == "parabolic":
            off_y, off_x = _refine_parabolic(response, yy, xx)
        elif subpixel == "none":
            off_y = np.zeros(yy.size)
            off_x = np.zeros(xx.size)
        else:  # validated before frame processing
            raise AssertionError("unreachable subpixel mode")
        y_sub = yy.astype(np.float64) + off_y
        x_sub = xx.astype(np.float64) + off_x

        # Shape from the raw (background-subtracted-by-annulus) neighbourhood.
        patches_raw = _gather_patches(raw, yy, xx, win_radius).astype(np.float64)
        local_bg = np.median(patches_raw, axis=(1, 2))[:, None, None]
        sigma_est, angle_moment, elong_est = _shape_stats(
            patches_raw - local_bg, win_radius
        )
        if log_sigma is not None:
            sigma_est = log_sigma.astype(np.float64)

        intensity, snr, local_bg, noise_measurable = _photometry(
            raw, yy, xx, ann_inner, ann_outer, frame_noise=estimate_noise(raw_for_noise)
        )
        localisation_support = _circular_support_complete(
            yy, xx, win_radius, height, width
        )
        photometry_support = _circular_support_complete(
            yy, xx, ann_outer, height, width
        )
        if padding is not None:
            # A support that reaches padding is clipped like one that leaves
            # the frame.
            localisation_support &= pad_distance[yy, xx] > math.ceil(win_radius)
            photometry_support &= pad_distance[yy, xx] > math.ceil(ann_outer)
        # A clipped annulus duplicates border pixels and is not evidence for a
        # quantitative amplitude/noise claim.  Keep the detection coordinate,
        # but withhold the affected measurements and record the exact IDs.
        intensity = np.where(photometry_support, intensity, np.nan)
        snr = np.where(photometry_support, snr, np.nan)
        local_bg = np.where(photometry_support, local_bg, np.nan)

        angle = angle_moment
        if bank_angle is not None:
            angle = bank_angle[yy, xx].astype(np.float64)
        sigma_est = np.where(localisation_support, sigma_est, np.nan)
        elong_est = np.where(localisation_support, elong_est, np.nan)
        angle = np.where(localisation_support, angle, np.nan)

        survivors = _dedupe(y_sub, x_sub, strength, min_separation_px)
        if survivors.size == 0:
            continue

        det_ids = np.arange(next_id, next_id + survivors.size, dtype=np.int64)
        survivor_localisation_support = localisation_support[survivors]
        survivor_photometry_support = photometry_support[survivors]
        incomplete_localisation_support.extend(
            det_ids[~survivor_localisation_support].astype(int).tolist()
        )
        incomplete_photometry_support.extend(
            det_ids[~survivor_photometry_support].astype(int).tolist()
        )
        # Full annulus support but no positive noise estimate: the SNR is
        # withheld for a different reason, recorded separately.
        unmeasurable_noise.extend(
            det_ids[
                survivor_photometry_support & ~noise_measurable[survivors]
            ].astype(int).tolist()
        )

        columns = {
            "frame": np.full(survivors.size, t, dtype=np.int64),
            "det_id": det_ids,
            "y_px": y_sub[survivors],
            "x_px": x_sub[survivors],
            "intensity": intensity[survivors],
            "snr": snr[survivors],
            "sigma_px": sigma_est[survivors],
            "angle_rad": angle[survivors],
            "elongation": elong_est[survivors],
            "response": strength[survivors],
        }
        if want_tip:
            profile_support = _profile_support_complete(
                y_sub[survivors],
                x_sub[survivors],
                angle[survivors],
                tip_reach_px,
                height,
                width,
            ) & survivor_photometry_support
            if padding is not None:
                profile_support &= (
                    pad_distance[yy[survivors], xx[survivors]] > tip_reach_px
                )
            incomplete_tip_profile_support.extend(
                det_ids[~profile_support].astype(int).tolist()
            )
            (
                tip_y,
                tip_x,
                comet_extent,
                front_halfwidth,
                rear_halfwidth,
                direction_asymmetry,
            ) = _estimate_tip(
                raw,
                y_sub[survivors],
                x_sub[survivors],
                angle[survivors],
                sigma_px,
                elongation,
                tip_fraction=tip_fraction,
                background=local_bg[survivors],
                reach_px=tip_reach_px,
                support_complete=profile_support,
            )
            columns["tip_y_px"] = tip_y
            columns["tip_x_px"] = tip_x
            columns["comet_halfmax_extent_px"] = comet_extent
            columns["comet_front_halfwidth_px"] = front_halfwidth
            columns["comet_rear_halfwidth_px"] = rear_halfwidth
            columns["tip_direction_asymmetry"] = direction_asymmetry
            columns["comet_length_px"] = comet_extent

        chunk = pd.DataFrame(columns)
        next_id += survivors.size
        chunks.append(chunk)

    if not chunks:
        out = empty_frame(DETECTION_COLUMNS)
        out["frame"] = out["frame"].astype("int64")
        out["det_id"] = out["det_id"].astype("int64")
    else:
        out = pd.concat(chunks, ignore_index=True)
        ordered = (
            list(DETECTION_COLUMNS)
            + [c for c in out.columns if c not in DETECTION_COLUMNS]
        )
        out = out[ordered]

    _record_threshold_provenance(
        out,
        method=method,
        threshold_snr=threshold_snr,
        threshold_abs=threshold_abs,
        n_frames=int(n_t),
        unmeasurable=unmeasurable,
        max_detections_per_frame=max_detections_per_frame,
        capped_frames=capped_frames,
    )
    image_stage = str(movie.meta.__dict__.get("_image_stage", "loaded"))
    out.attrs["mtrack_detect"]["measurement_provenance"] = {
        "detection_image_stage": image_stage,
        "photometry_image_stage": image_stage,
        "profile_measurement_image_stage": image_stage if want_tip else None,
        "localisation_support_radius_px": int(win_radius),
        "photometry_support_radius_px": int(math.ceil(ann_outer)),
        "tip_profile_reach_px": float(tip_reach_px) if want_tip else None,
        "detections_with_incomplete_localisation_support": (
            incomplete_localisation_support
        ),
        "detections_with_incomplete_photometry_support": (
            incomplete_photometry_support
        ),
        "detections_with_incomplete_tip_profile_support": (
            incomplete_tip_profile_support if want_tip else []
        ),
        "photometry_support_complete_for_all_detections": (
            not incomplete_photometry_support
        ),
        # Complete annulus, but neither the annulus nor the frame gave a
        # positive robust noise estimate, so `snr` is null for these IDs.
        "detections_with_unmeasurable_background_noise": unmeasurable_noise,
        "tip_profile_support_complete_for_all_detections": (
            None if not want_tip else not incomplete_tip_profile_support
        ),
        "incomplete_support_policy": "measurement_null_detection_retained",
    }
    if padding is not None:
        out.attrs["mtrack_detect"]["padding_pixels"] = int(padding.sum())
    return out


def _record_threshold_provenance(
    out: pd.DataFrame,
    *,
    method: str,
    threshold_snr: float,
    threshold_abs: Optional[float],
    n_frames: int,
    unmeasurable: Sequence[tuple[int, float]],
    max_detections_per_frame: Optional[int],
    capped_frames: Sequence[tuple[int, int]],
) -> None:
    """Attach what the threshold actually was to ``out.attrs["mtrack_detect"]``.

    A detection count is not self-describing. When ``threshold_snr`` cannot be
    applied — see :func:`estimate_noise` — the count on those frames answers a
    different question from the one asked, and a caller who is handed only the
    number has no way to know it. So the criterion that was *actually* used is
    recorded on the result, and a run that abandoned the requested one also
    warns, because the frames that lost their threshold are exactly the frames
    whose counts must not be compared with the rest.

    Mirrors ``segments.attrs["mtrack_dynamics"]`` in :mod:`mtrack.dynamics`.
    """
    frames = [int(t) for t, _ in unmeasurable]
    tied = [float(f) for _, f in unmeasurable]
    provenance = {
        "method": str(method),
        "threshold_snr": None if threshold_abs is not None else float(threshold_snr),
        "threshold_abs": None if threshold_abs is None else float(threshold_abs),
        "noise_estimator": "mad",
        "n_frames": int(n_frames),
        "n_frames_without_measurable_noise": len(frames),
        "frames_without_measurable_noise": frames,
        "tied_response_fraction": (
            None if not tied else round(float(np.median(tied)), 6)
        ),
        "threshold_snr_applied_to_all_frames": not frames,
    }
    if max_detections_per_frame is not None:
        provenance["max_detections_per_frame"] = int(max_detections_per_frame)
        provenance["frames_capped"] = [int(t) for t, _ in capped_frames]
        provenance["candidate_counts_before_cap"] = [
            {"frame": int(t), "n_candidates": int(n)}
            for t, n in capped_frames
        ]
    out.attrs["mtrack_detect"] = provenance
    if not frames:
        return

    shown = ", ".join(str(t) for t in frames[:10])
    if len(frames) > 10:
        shown += f", ... (+{len(frames) - 10} more)"
    median_tied = float(np.median(tied))
    warnings.warn(
        f"threshold_snr={float(threshold_snr):g} could not be applied on "
        f"{len(frames)} of {n_frames} frames: the robust (MAD) noise of the "
        f"{method!r} response is exactly zero there, which means over half its "
        "pixels are bit-identical and the response noise is not measurable — "
        "not that there is none. No cut in units of it exists, so every "
        "strictly positive response was kept instead (threshold 0) rather than "
        "substituting a threshold derived from the frame's own brightness, "
        "which would make one bright artefact suppress real dim comets. "
        f"{100 * median_tied:.1f}% of response pixels were tied. On genuinely "
        "noise-free synthetic data this is the intended answer; on real data "
        "look for saturation, registration or ROI padding, or a background "
        "subtraction that clipped at zero, and crop or mask that region rather "
        "than using these counts. The tied fraction does not distinguish the "
        f"two. Frames: {shown}. Pass threshold_abs to set the cut deliberately. "
        "Recorded at result.attrs['mtrack_detect'].",
        UserWarning,
        stacklevel=3,
    )


def _blob_log_peaks(
    frame: np.ndarray,
    sigma_px: float,
    max_sigma_px: Optional[float],
    num_sigma: int,
    min_separation_px: float,
    rel_threshold: float = 0.02,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Candidate peak coordinates and per-blob sigma from ``skimage.blob_log``.

    ``blob_log`` supplies the *candidate list* and the scale at which each blob
    responded most strongly. It is run deliberately permissively — its own
    threshold is on the scale-normalised LoG of a min-max-scaled image, a
    different and not-convertible scale from mtrack's response — and the caller
    then applies mtrack's ``threshold_snr`` cut on mtrack's own response. That
    keeps one threshold semantics across all three methods, so a ``dog`` versus
    ``log`` disagreement means the *peak finders* disagree rather than that the
    two thresholds were never comparable.

    ``rel_threshold`` is the permissive LoG cut, relative to the frame's dynamic
    range. 0.02 admits essentially every real blob while keeping the candidate
    list bounded.
    """
    from skimage.feature import blob_log

    max_sigma = float(max_sigma_px) if max_sigma_px else 2.0 * float(sigma_px)
    max_sigma = max(max_sigma, float(sigma_px) * 1.01)

    img = np.asarray(frame, dtype=np.float64)
    lo, hi = float(np.nanmin(img)), float(np.nanmax(img))
    span = hi - lo
    if span <= 0:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0)
    scaled = (img - lo) / span

    blobs = blob_log(
        scaled,
        min_sigma=float(sigma_px),
        max_sigma=max_sigma,
        num_sigma=max(int(num_sigma), 1),
        threshold=float(rel_threshold),
        overlap=0.5,
        exclude_border=False,
    )
    if blobs.size == 0:
        return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0)
    yy = np.rint(blobs[:, 0]).astype(np.int64)
    xx = np.rint(blobs[:, 1]).astype(np.int64)
    sig = blobs[:, 2].astype(np.float64)
    order = np.lexsort((xx, yy))
    return yy[order], xx[order], sig[order]


# --------------------------------------------------------------------------
# parameter suggestion
# --------------------------------------------------------------------------


def null_peak_level(
    shape: tuple[int, int],
    noise_sigma: float,
    method: DetectMethod = "dog",
    sigma_px: float = 1.5,
    min_separation_px: float = 3.0,
    elongation: float = 3.0,
    n_orientations: int = 12,
    n_trials: int = 2,
    percentile: float = 100.0,
    seed: int = 0,
) -> float:
    """Height a *noise-only* response peak reaches, in response-sigmas.

    Filters pure Gaussian noise of the given amplitude with the given detector
    and reports the strongest local maximum divided by the response's own robust
    sigma. Any ``threshold_snr`` at or below this value detects nothing but
    noise, so it is the floor a calibrated threshold has to clear.

    This is measured rather than derived because the value depends on the
    detector's spatial correlation length *and*, for ``"steerable"``, on how many
    orientations are being maximised over — for a 512x512 frame it is ~4.7
    response-sigmas for ``dog`` but ~7.0 for a 12-orientation bank. Note that it
    grows slowly with frame area (more pixels, more chances), which is why it is
    computed at the caller's actual frame shape.
    """
    rng = np.random.default_rng(seed)
    bank = None
    if method == "steerable":
        bank = _SteerableBank(sigma_px, sigma_px * elongation, n_orientations)

    levels: list[float] = []
    for _ in range(max(int(n_trials), 1)):
        pure = rng.normal(0.0, max(float(noise_sigma), 1e-6), shape).astype(np.float32)
        if method == "steerable":
            resp, _ = steerable_response(pure, sigma_px, elongation, n_orientations, bank=bank)
        else:
            resp = dog_response(pure, sigma_px)
        scale = estimate_noise(resp)
        if scale <= 0:
            continue
        size = max(3, int(2 * math.ceil(max(min_separation_px, 1.0)) + 1))
        peaks = resp[resp == ndi.maximum_filter(resp, size=size, mode="nearest")]
        if peaks.size == 0:
            continue
        levels.append(float(np.percentile(peaks, percentile) / scale))
    if not levels:
        return float(DEFAULT_THRESHOLD_SNR.get(method, 5.0))
    return float(np.median(levels))


def _measure_spot_scale(
    frame: np.ndarray,
    sigmas: np.ndarray,
    z_min: float,
    min_separation_px: float,
    max_spots: int = 200,
    invalid: Optional[np.ndarray] = None,
) -> tuple[float, int]:
    """Median spot sigma of one frame, measured at the spots themselves.

    A *global* scale-selection objective (the high percentile of the response)
    fails whenever spots are sparse relative to the frame: at 3 spots in a
    512x512 frame the 99.9th percentile is 260 noise pixels and 0 signal pixels,
    so the sweep measures the noise's scale dependence and returns whatever
    sigma the noise happens to prefer (measured error up to 250%). Restricting
    the measurement to detected peaks fixes that.

    Two different normalisations are needed, and using one for both is the trap:

    * **Finding** the peaks uses the response divided by that scale's own noise,
      because peaks must be compared across scales on a common footing.
    * **Measuring** the scale uses the **raw** response profile, because the
      per-scale noise falls as sigma grows, so a noise-normalised profile is
      biased toward large sigma (measured error 56% median).

    Each peak's raw response-versus-sigma profile is interpolated parabolically
    in log-sigma and the argmax converted to a spot width by the
    ``sqrt(ratio)`` factor derived in :func:`dog_response`. The median over
    peaks is returned. Accuracy on synthetic Gaussians spanning frame sizes
    128-512 px, 3-100 spots, and true sigma 1.0-4.0 px: **1.1% median relative
    error, 5.0% at the 90th percentile**.

    Returns ``(sigma_px, n_peaks_used)``; sigma is NaN when no peak was found.
    """
    resp = np.stack([dog_response(frame, float(s)) for s in sigmas])
    if invalid is not None:
        # Padding: no noise sample, no peak (see `padding_mask`).
        resp[:, invalid] = -np.inf
    noises = np.array([max(estimate_noise(resp[i]), 1e-9) for i in range(sigmas.size)])
    z = resp / noises[:, None, None]
    zmax = z.max(axis=0)

    yy, xx = _local_maxima(zmax, float(z_min), min_separation_px)
    if yy.size == 0:
        return float("nan"), 0
    if yy.size > max_spots:
        order = np.argsort(-zmax[yy, xx])[:max_spots]
        yy, xx = yy[order], xx[order]

    profile = resp[:, yy, xx]
    argmax = np.argmax(profile, axis=0)
    log_sigmas = np.log(sigmas)
    log_step = float(log_sigmas[1] - log_sigmas[0])
    peak_sigma = np.empty(yy.size)
    for k in range(yy.size):
        j = int(argmax[k])
        if 0 < j < sigmas.size - 1:
            y0, y1, y2 = profile[j - 1, k], profile[j, k], profile[j + 1, k]
            denom = 2.0 * (2.0 * y1 - y0 - y2)
            delta = float(np.clip((y2 - y0) / denom, -0.5, 0.5)) if abs(denom) > 1e-12 else 0.0
            peak_sigma[k] = math.exp(log_sigmas[j] + delta * log_step)
        else:
            peak_sigma[k] = sigmas[j]
    return float(np.median(peak_sigma) * math.sqrt(DOG_RATIO)), int(yy.size)


def plateau_index(
    thresholds: np.ndarray,
    counts: np.ndarray,
    flat_slope: float = 0.15,
    drop_fraction: float = 0.1,
    persistence: int = 3,
) -> tuple[Optional[int], dict[str, Any]]:
    """Find where a count-vs-threshold curve stops falling, or report that it never does.

    Split out of :func:`find_threshold_knee` so that the decision can be tested
    on curves of known shape. Feeding a chosen curve through the full function
    would mean synthesising response images whose peak counts follow it, which is
    impractical; the alternative — a test that reimplements the slope arithmetic
    — passes even when the real logic is broken, which is not a test.

    Returns ``(index_or_None, diagnostics)``, indexing into ``thresholds``.
    """
    thresholds = np.asarray(thresholds, dtype=float)
    counts = np.asarray(counts, dtype=float)
    diag: dict[str, Any] = {"flat_slope": float(flat_slope), "drop_fraction": float(drop_fraction)}
    if counts.size < 3 or counts.max() <= 0:
        diag["reason"] = "no detections at any threshold"
        return None, diag

    # Local log-slope per unit threshold. +1 keeps log() finite at zero counts.
    log_counts = np.log(counts + 1.0)
    slope = -np.gradient(log_counts, thresholds)
    diag["log_slope"] = [round(float(s), 4) for s in slope]

    # A knee is a *transition*, not merely a small slope. Requiring the slope to
    # fall to a fraction of its own maximum is what distinguishes a real shelf
    # from a curve that only drifts downward.
    #
    # This matters because an absolute cutoff alone reports a knee wherever the
    # curve happens to wander below it. On a live-cell EB3 movie the slope goes
    # 0.51, 0.29, 0.20, 0.16, 0.18, 0.17, 0.14 — no shelf anywhere — yet it
    # crossed a fixed 0.15 at threshold 9 and was reported as a confident knee.
    # At that threshold 58% of the detection count survived *depolymerising the
    # microtubules*, i.e. most of it was never comets. On synthetic data, where
    # a shelf genuinely exists, the slope falls from 2.08 to 0.07 — a 29x drop
    # against the live-cell movie's 3.6x, so the two regimes separate cleanly.
    peak_slope = float(np.max(slope))
    diag["peak_log_slope"] = round(peak_slope, 4)
    low = (slope <= peak_slope * float(drop_fraction)) & (slope < float(flat_slope)) & (counts > 0)

    # A plateau means the slope *stays* low, not that it dips below a line once.
    # Without this, a smoothly-declining noisy curve is declared flat wherever it
    # happens to cross: the live-cell EB3 slope reads
    # 0.099, 0.077, 0.081, 0.087, 0.068, 0.048 — still falling, no plateau — and
    # a single-crossing test called the last of those a knee.
    run = int(max(persistence, 1))
    sustained = np.zeros(low.size, dtype=bool)
    for i in range(low.size - run + 1):
        if low[i : i + run].all():
            sustained[i] = True
    diag["persistence"] = run
    flat = np.nonzero(sustained)[0]
    if flat.size == 0:
        diag["reason"] = (
            "the detection count falls smoothly with threshold and never "
            "plateaus, so there is no knee to find. That is the signature of a "
            "structured background — bright objects at the same spatial scale as "
            "the signal — rather than of noise, and no threshold cleanly "
            "separates the two."
        )
        return None, diag
    return int(flat[0]), diag


def find_threshold_knee(
    responses: list[np.ndarray],
    noise: float,
    min_separation_px: float,
    thresholds: Optional[np.ndarray] = None,
    flat_slope: float = 0.15,
    drop_fraction: float = 0.1,
    persistence: int = 3,
) -> tuple[Optional[float], dict[str, Any]]:
    """Locate the threshold at which the detection count stops falling.

    :func:`suggest_params` does not use this: on real movies the median count
    ties in the sparse tail and the tie reads as a plateau (docs/SCIENCE.md
    §5.5). It is a diagnostic of a count curve, not a threshold rule.

    Sweeping the threshold and counting detections produces a curve with a
    characteristic shape whenever signal and noise are well separated: a cliff,
    where lowering the threshold admits exponentially more noise peaks, and then
    a **shelf**, where the count barely moves because everything left is a real
    object. Measured on ``realistic_tirf`` against 358 true comets:

    ========  =======  ===========================
    ``thr``   count    log-slope per unit
    ========  =======  ===========================
    2          11013    --
    3           1565    1.95   cliff
    4            470    1.20   cliff
    5            379    0.21   turning
    6            355    0.07   **shelf** (truth 358)
    8            337    0.03   shelf
    10           333    0.01   shelf
    ========  =======  ===========================

    The knee is the first threshold whose local slope ``|d ln N / d thr|``
    falls below ``flat_slope``. On a movie whose comets separate from the noise,
    as above, it is where the noise has been spent and the comets begin. Real
    comet brightness runs into the noise, so a real movie often has no shelf,
    and a tie between sparse counts can read as one.

    Returns ``(threshold_or_None, diagnostics)``. ``None`` when the curve never
    flattens, which means signal and noise are not separable in this movie and
    no threshold is a good one.
    """
    if thresholds is None:
        thresholds = np.arange(2.0, 30.5, 0.5)
    thresholds = np.asarray(thresholds, dtype=float)

    cutoffs = thresholds * noise
    if responses:
        per_response_counts = np.array(
            [
                values.size - np.searchsorted(values, cutoffs, side="right")
                for values in (
                    _sorted_local_maximum_values(r, min_separation_px) for r in responses
                )
            ]
        )
        counts = np.median(per_response_counts, axis=0).astype(float)
    else:
        # Empty input returns the median of an empty list for this accepted shape.
        counts = np.full(thresholds.shape, np.nan, dtype=float)

    at, diag = plateau_index(
        thresholds, counts,
        flat_slope=flat_slope, drop_fraction=drop_fraction, persistence=persistence,
    )
    diag["thresholds"] = [round(float(t), 2) for t in thresholds]
    diag["counts"] = [float(c) for c in counts]
    if at is None:
        return None, diag

    knee = float(thresholds[at])
    diag["knee"] = knee
    diag["knee_count"] = float(counts[at])
    return knee, diag


def static_background_fraction(
    detections: pd.DataFrame,
    bin_px: float = 3.0,
    recur_frac: float = 0.25,
    *,
    n_frames: Optional[int] = None,
) -> float:
    """Fraction of detections sitting at positions that fire repeatedly.

    A comet moves: it occupies a given spot for a frame or two and is gone. A
    piece of cytoplasmic structure — a vesicle, a bright punctum, an
    out-of-focus filament segment — sits still and fires in the same place all
    movie. Binning detections spatially and asking what fraction land in a bin
    that is occupied in more than ``recur_frac`` of frames therefore separates
    the two **without any reference tracker and without a noise model**, using
    time rather than intensity.

    It is a strong regime indicator. Measured on the synthetic presets, where the
    background is genuinely noise, it is **0.000 at every threshold**. On a
    live-cell EB3 movie it runs 0.09-0.14 while comets are present and
    **0.42-0.48 after nocodazole has destroyed them** — the surviving detections
    are overwhelmingly things that never moved.

    A high value means the detection threshold is admitting static structure and
    should be raised. It is a diagnostic, not a correction: nothing here can tell
    a stationary comet from a stationary vesicle, and a genuinely paused
    microtubule tip is a real thing. Pass ``n_frames`` whenever the acquisition
    length is known so blank frames count toward occupancy; otherwise the
    zero-based extent through the largest observed frame is used.
    """
    for value, name in ((bin_px, "bin_px"), (recur_frac, "recur_frac")):
        if isinstance(value, (bool, np.bool_)):
            raise ValueError(f"{name} must be a finite number; got {value!r}")
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"{name} must be a finite number; got {value!r}"
            ) from exc
        if not math.isfinite(numeric):
            raise ValueError(f"{name} must be a finite number; got {value!r}")
        if name == "bin_px" and numeric <= 0:
            raise ValueError(f"bin_px must be positive; got {value!r}")
        if name == "recur_frac" and not 0 < numeric <= 1:
            raise ValueError(f"recur_frac must be in (0, 1]; got {value!r}")
    bin_px = float(bin_px)
    recur_frac = float(recur_frac)

    missing = {"frame", "y_px", "x_px"} - set(detections.columns)
    if missing:
        raise ValueError(
            "detections is missing required columns: " + ", ".join(sorted(missing))
        )
    if detections.empty:
        return float("nan")

    frame_values = detections["frame"].to_numpy()
    frames = np.empty(len(frame_values), dtype=np.int64)
    for index, value in enumerate(frame_values):
        if isinstance(value, (bool, np.bool_)):
            raise ValueError(f"detections.frame[{index}] must be a nonnegative integer")
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"detections.frame[{index}] must be a nonnegative integer"
            ) from exc
        if (
            not math.isfinite(numeric)
            or not numeric.is_integer()
            or numeric < 0
            or numeric > np.iinfo(np.int64).max
        ):
            raise ValueError(f"detections.frame[{index}] must be a nonnegative integer")
        frames[index] = int(numeric)

    if n_frames is None:
        # A bare table cannot reveal blank frames after its last detection. Use
        # the acquisition extent implied by zero-based frame indices, while
        # callers that own the movie pass its exact length below.
        n_frames = int(frames.max()) + 1
    else:
        if isinstance(n_frames, (bool, np.bool_)):
            raise ValueError("n_frames must be a positive integer")
        try:
            numeric_n_frames = float(n_frames)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("n_frames must be a positive integer") from exc
        if (
            not math.isfinite(numeric_n_frames)
            or not numeric_n_frames.is_integer()
            or numeric_n_frames < 1
            or numeric_n_frames > np.iinfo(np.int64).max
        ):
            raise ValueError("n_frames must be a positive integer")
        n_frames = int(numeric_n_frames)
    if np.any(frames >= n_frames):
        raise ValueError("detections contain a frame outside n_frames")
    if n_frames < 4:
        return float("nan")

    coords = detections[["y_px", "x_px"]].to_numpy(dtype=float)
    if not np.isfinite(coords).all():
        raise ValueError("detections coordinates must be finite")
    spatial_bins = np.floor(coords / bin_px)
    # Give each (y-bin, x-bin) pair a collision-free integer label, then count
    # distinct (label, frame) observations. Fixed-width bit packing can alias
    # large or negative bin coordinates and falsely mark unrelated positions as
    # recurrent.
    _, labels = np.unique(spatial_bins, axis=0, return_inverse=True)
    unique_pairs = np.unique(np.column_stack((labels, frames)), axis=0)
    counts = np.bincount(unique_pairs[:, 0], minlength=int(labels.max()) + 1)
    # The documented criterion is strict for ordinary fractions (so the
    # existing ``recur_frac=0.25`` setting means *more* than one quarter of
    # frames).  The accepted upper boundary needs an explicit inclusive case:
    # no count can exceed 100%, so an exclusive comparison would make
    # ``recur_frac=1`` classify a bin seen in every frame as non-static.
    hot = counts == n_frames if recur_frac == 1.0 else counts > recur_frac * n_frames
    if not np.any(hot):
        return 0.0
    return float(hot[labels].mean())


def threshold_for_negative_control(
    movie: Movie,
    perturbation_frame: int,
    target_ratio: float = 10.0,
    thresholds: Optional[Sequence[float]] = None,
    sigma_px: float = 1.5,
    method: DetectMethod = "dog",
    settle_frames: int = 5,
    **detect_kwargs: Any,
) -> dict[str, Any]:
    """Choose a threshold using a **biological negative control**.

    Given a movie in which the objects being detected are destroyed partway
    through — nocodazole depolymerising microtubules, a photobleach, a washout —
    every detection after the perturbation is false by construction. Sweeping
    the threshold and asking for a before/after count ratio therefore calibrates
    against biology rather than against an assumption about noise, and it is the
    only threshold-selection procedure here that does not have to assume some
    other tracker was right.

    Parameters
    ----------
    perturbation_frame
        Frame at which the signal should start to vanish.
    target_ratio
        Required ratio of before-rate to after-rate. 10 means at most a tenth of
        the detection rate may survive the destruction of what is being detected.
    settle_frames
        Frames either side of the perturbation to exclude, so the transition
        itself is not counted in either window.

    Returns
    -------
    dict
        ``threshold_snr`` (``None`` when no swept value reaches the target), the
        full ``sweep`` of before/after rates and ratios, and the window bounds.
    """
    if (
        isinstance(perturbation_frame, (bool, np.bool_))
        or not isinstance(perturbation_frame, (int, float, np.integer, np.floating))
        or not math.isfinite(float(perturbation_frame))
        or not float(perturbation_frame).is_integer()
    ):
        raise ValueError("perturbation_frame must be an integer inside the movie")
    perturbation_frame = int(perturbation_frame)
    if not 0 < perturbation_frame < movie.n_frames:
        raise ValueError(
            f"perturbation_frame must be inside the movie (0, {movie.n_frames}); "
            f"got {perturbation_frame}"
        )
    if (
        isinstance(target_ratio, (bool, np.bool_))
        or not isinstance(target_ratio, (int, float, np.integer, np.floating))
        or not math.isfinite(float(target_ratio))
        or float(target_ratio) <= 1
    ):
        raise ValueError("target_ratio must be a finite number greater than 1")
    target_ratio = float(target_ratio)
    conflicting = {
        "method",
        "sigma_px",
        "threshold_snr",
        "threshold_abs",
    } & set(detect_kwargs)
    if conflicting:
        names = ", ".join(sorted(conflicting))
        raise ValueError(
            f"detect_kwargs cannot override swept controls: {names}"
        )
    if (
        isinstance(settle_frames, (bool, np.bool_))
        or not isinstance(settle_frames, (int, float, np.integer, np.floating))
        or not math.isfinite(float(settle_frames))
        or not float(settle_frames).is_integer()
        or float(settle_frames) < 0
    ):
        raise ValueError("settle_frames must be a nonnegative integer")
    settle_frames = int(settle_frames)
    if thresholds is None:
        thresholds = [4.0, 6.0, 8.0, 10.0, 12.0, 15.0, 20.0, 25.0, 30.0]
    try:
        threshold_values = list(thresholds)
    except TypeError as exc:
        raise ValueError("thresholds must be a non-empty sequence") from exc
    if not threshold_values:
        raise ValueError("thresholds must be a non-empty sequence")
    parsed_thresholds: list[float] = []
    for index, threshold in enumerate(threshold_values):
        if isinstance(threshold, (bool, np.bool_)):
            raise ValueError(f"thresholds[{index}] must be a positive finite number")
        try:
            numeric_threshold = float(threshold)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"thresholds[{index}] must be a positive finite number"
            ) from exc
        if not math.isfinite(numeric_threshold) or numeric_threshold <= 0:
            raise ValueError(f"thresholds[{index}] must be a positive finite number")
        parsed_thresholds.append(numeric_threshold)
    parsed_thresholds = sorted(set(parsed_thresholds))

    before = (0, perturbation_frame - settle_frames)
    after = (perturbation_frame + settle_frames, movie.n_frames)
    if before[1] <= before[0] or after[1] <= after[0]:
        raise ValueError(
            "settle_frames leaves no observations in the before or after window"
        )
    n_before = before[1] - before[0]
    n_after = after[1] - after[0]

    sweep: list[dict[str, Any]] = []
    chosen: Optional[float] = None
    for thr in parsed_thresholds:
        det = detect_spots(
            movie, method=method, sigma_px=sigma_px, threshold_snr=float(thr),
            **detect_kwargs,
        )
        frames = det["frame"].to_numpy() if not det.empty else np.zeros(0)
        rate_b = float(((frames >= before[0]) & (frames < before[1])).sum()) / n_before
        rate_a = float(((frames >= after[0]) & (frames < after[1])).sum()) / n_after
        ratio = rate_b / rate_a if rate_a > 0 else float("inf")
        sweep.append({
            "threshold_snr": float(thr), "before_per_frame": rate_b,
            "after_per_frame": rate_a, "ratio": ratio,
        })
        if chosen is None and ratio >= target_ratio and rate_b > 0:
            chosen = float(thr)

    return {
        "threshold_snr": chosen,
        "target_ratio": target_ratio,
        "before_frames": list(before),
        "after_frames": list(after),
        "sweep": sweep,
        "note": (
            f"No swept threshold reached a {target_ratio:g}x before/after ratio; "
            "either the perturbation did not remove the signal or the background "
            "is being detected at every threshold."
            if chosen is None else
            f"threshold_snr={chosen:g} is the lowest swept value at which the "
            f"detection rate falls by {target_ratio:g}x once the objects being "
            "detected are destroyed."
        ),
    }


def _threshold_without_a_knee(
    movie: Movie,
    method: DetectMethod,
    sigma_px: float,
    min_sep: float,
    floor: float,
    knee_diag: dict[str, Any],
    max_static: float = 0.02,
    max_frames: int = 24,
) -> tuple[float, str, list[float]]:
    """Pick a threshold when the count-vs-threshold curve has no plateau.

    :func:`suggest_params` does not call this: comets that follow one neurite
    or leave one aster recur in the same bins, and it chooses 15-30 on 10 of 12
    neuron movies (docs/SCIENCE.md §5.5). It uses the noise floor instead.

    The threshold is climbed until :func:`static_background_fraction` — the
    share of detections at positions that never move — falls below
    ``max_static``. That measures the actual interferent rather than assuming
    one. On a blank background the static fraction is 0 at every threshold, so
    this returns the floor unchanged and nothing regresses; the criterion only
    bites in the regime that needs it.

    **On the value of ``max_static``.** 0.02 — at most 2% of detections sitting
    at positions that fire in more than a quarter of frames — is a defensible
    reading of "negligible static contamination". On the one live-cell movie with
    a biological negative control it picks 20.0, and the nocodazole washout
    independently requires at least 20 (at 20 the pre/post detection ratio is
    16x; at 15 it is 5.6x, i.e. 18% of the count survives destroying the
    microtubules). So the value is *consistent with* a biological control on one
    movie. It has not been validated on a second, and should be re-examined as
    more perturbation controls become available. Where a negative control exists,
    prefer :func:`threshold_for_negative_control`, which is grounded in biology
    rather than in this proxy.
    """
    thresholds = [t for t in (floor, 8.0, 10.0, 12.0, 15.0, 20.0, 25.0, 30.0) if t >= floor]
    sub = movie
    if movie.n_frames > max_frames:
        idx = np.linspace(0, movie.n_frames - 1, max_frames).astype(int)
        sub = Movie(
            frames=movie.frames[idx],
            calib=movie.calib,
            # Movie.__post_init__ writes the sampled dimensions into SourceMeta.
            # Preserve both the public fields and private load/preprocessing
            # receipts on the caller's provenance object.
            meta=deepcopy(movie.meta),
        )

    trace: list[dict[str, Any]] = []
    chosen: Optional[float] = None
    for thr in thresholds:
        det = detect_spots(
            sub, method=method, sigma_px=sigma_px, threshold_snr=float(thr),
            min_separation_px=min_sep,
        )
        static = static_background_fraction(det, n_frames=sub.n_frames)
        trace.append({
            "threshold_snr": float(thr),
            "detections_per_frame": float(len(det)) / sub.n_frames,
            "static_fraction": None if np.isnan(static) else round(float(static), 4),
        })
        if chosen is None and np.isfinite(static) and static <= max_static and len(det):
            chosen = float(thr)
    knee_diag["static_sweep"] = trace
    knee_diag["max_static"] = float(max_static)

    if chosen is None:
        # Even the top of the sweep is dominated by static structure. Report the
        # highest swept value and let the range carry the uncertainty.
        return float(thresholds[-1]), "static_background_unresolved", [floor, float(thresholds[-1])]
    return chosen, "static_background", [floor, round(chosen * 1.5, 1)]


#: Factor above and below the chosen threshold at which the sensitivity bracket
#: sits. The existing ladder is a fixed set of absolute SNR values — 3, 4, 5, 6,
#: 8, 10 — so at a chosen threshold of 27.5 the nearest rung below is 10, and a
#: slope measured across that gap describes the whole curve rather than the
#: operating point. A multiplicative bracket puts the two measurement points the
#: same distance away in log space on every movie, which is what makes one bound
#: comparable across movies with different absolute thresholds.
_COUNT_SLOPE_BRACKET = 1.5


def _count_log_slope(
    counts: dict[str, float], chosen: float
) -> tuple[Optional[float], Optional[list[float]], Optional[list[float]]]:
    """How hard the detection count depends on the threshold that produced it.

    Returns ``(|d log N / d log T|, [T_lo, T_hi], [N_lo, N_hi])``, measured
    between the two rungs bracketing ``chosen``, or ``(None, None, None)`` when
    it cannot be computed.

    **Log-log, because it is the only scale-free form.** A raw
    ``dN/dT`` is in detections per SNR unit, so its numerical value depends on
    how many comets the field contains and on where the threshold happens to
    sit: a movie with 800 comets would need a different bound from one with 8,
    and neither bound would transfer. A log-log slope is a ratio of ratios — a
    factor-1.5 change in threshold multiplies the count by
    ``1.5 ** slope`` regardless of the absolute numbers — so a single bound
    applies to both movies, and the same bound survives a change of detector
    whose response scale is not comparable.

    A trustworthy operating point is one the answer does not depend on: a
    plateau has a slope near zero, and a count that moves faster than the
    threshold does is an artefact of the threshold.

    Zeros are the case that has to be handled explicitly, because
    ``log(0)`` is where a naive implementation returns ``-inf`` and a caller
    silently compares an infinity against a bound:

    * No detections at ``chosen`` — nothing to characterise, and the suggestion
      has a more visible problem than its slope. ``None``.
    * No detections at the upper rung, but some at ``chosen`` — the count
      collapses to zero within a factor ``_COUNT_SLOPE_BRACKET`` above the
      chosen threshold. That is the *worst* case rather than an unmeasurable
      one, so the slope is taken one-sided, over the lower half of the bracket,
      and the returned bracket says so. Reporting ``None`` here would hide
      exactly the failure this function exists to expose.
    * No detections at the lower rung — the ladder is not monotonic (counts
      cannot rise with threshold), so nothing is inferred. ``None``.
    """
    lo = round(chosen / _COUNT_SLOPE_BRACKET, 1)
    hi = round(chosen * _COUNT_SLOPE_BRACKET, 1)
    n_lo = counts.get(f"{lo:g}")
    n_hi = counts.get(f"{hi:g}")
    n_at = counts.get(f"{chosen:g}")
    if n_lo is None or n_hi is None or n_at is None:
        return None, None, None
    if n_lo <= 0.0 or n_at <= 0.0:
        return None, None, None
    if n_hi <= 0.0:
        hi, n_hi = float(chosen), float(n_at)
    if hi <= lo:
        return None, None, None
    slope = abs(
        (math.log(float(n_hi)) - math.log(float(n_lo)))
        / (math.log(float(hi)) - math.log(float(lo)))
    )
    if not math.isfinite(slope):
        return None, None, None
    return slope, [float(lo), float(hi)], [float(n_lo), float(n_hi)]


def suggest_params(
    movie: Movie,
    method: DetectMethod = "dog",
    sigma_range: tuple[float, float] = (0.7, 7.0),
    n_scales: int = 18,
    max_frames: int = 10,
    safety: float = 1.15,
    use_knee: bool = True,
) -> dict[str, Any]:
    """Measure the data and propose detection parameters.

    Two measurements, no guesses.

    **Spot size** is measured at the detections themselves by per-peak
    scale selection — see :func:`_measure_spot_scale` for the method and its
    validated accuracy (1.1% median error on synthetic data).

    **Threshold** is set by null calibration: filter pure noise matched to this
    movie's own noise level with this same detector, measure how high a
    noise-only peak reaches (:func:`null_peak_level`), and put
    ``threshold_snr`` a ``safety`` factor above it. This is what makes the
    suggestion transfer between the ``dog`` and ``steerable`` detectors, whose
    response-sigma scales are not comparable — a threshold of 5 is clean for
    ``dog`` and catastrophic for a 12-orientation bank.

    Parameters
    ----------
    method
        Detector the suggestion is for. It matters: the threshold that yields
        zero false positives is ~5 for ``dog`` and ~8 for ``steerable``.
    sigma_range
        Sigmas to consider, in pixels. The lower bound is below the
        Nyquist-limited PSF of any real objective; the upper bound covers long
        comets and small aggregates.
    n_scales
        Log-spaced sample points across ``sigma_range``; at least two are
        required to estimate a peak from the response profile.
    max_frames
        Frames to sample, evenly spaced through the movie. Spot size is a
        property of the optics, not of the frame, so 10 is plenty, and it keeps
        this function interactive on a long movie.
    safety
        Multiplier applied to the measured noise-peak level. 1.15 keeps the
        threshold close to the noise floor (so dim real comets survive) while
        leaving enough margin that frame-to-frame variation in the noise
        estimate does not let noise through.

    Returns
    -------
    dict
        ``sigma_px``, ``threshold_snr``, ``min_separation_px``,
        ``edge_margin_px`` — directly usable as ``**kwargs`` to
        :func:`detect_spots` — plus the evidence behind them:
        ``noise_response``, ``noise_response_measurable``, ``noise_raw``,
        ``null_peak_snr``,
        ``n_peaks_measured``, ``detections_per_frame_by_snr``, and a
        human-readable ``note``.

        ``detections_per_frame_at_threshold`` and
        ``detection_count_log_slope`` say how much of the answer the threshold
        decided: the median count the chosen threshold actually yields, and
        ``|d log N / d log T|`` at that threshold (see
        :func:`_count_log_slope`, and
        ``detection_count_log_slope_bracket_snr`` /
        ``..._bracket_detections_per_frame`` for the two points it was measured
        from). A near-zero slope means the count is a property of the movie; a
        large one means it is a property of the threshold, which is the silent
        failure this pair exists to expose — ``mtrack.qc`` raises
        ``detection_count_threshold_dependent`` from it. The slope is ``None``
        when it cannot be computed rather than an infinity.
    """
    if method not in ("dog", "log", "steerable"):
        raise ValueError(
            f"Unknown detect method {method!r}; expected 'dog', 'log' or 'steerable'"
        )

    def _suggest_finite(value: Any, name: str, *, positive: bool = False) -> float:
        if isinstance(value, (bool, np.bool_)) or not isinstance(
            value, (int, float, np.integer, np.floating)
        ):
            raise ValueError(f"{name} must be a finite number; got {value!r}")
        numeric = float(value)
        if not math.isfinite(numeric) or (positive and numeric <= 0):
            qualifier = "positive finite" if positive else "finite"
            raise ValueError(f"{name} must be a {qualifier} number; got {value!r}")
        return numeric

    def _suggest_integer(value: Any, name: str, *, minimum: int) -> int:
        if isinstance(value, (bool, np.bool_)) or not isinstance(
            value, (int, float, np.integer, np.floating)
        ):
            raise ValueError(f"{name} must be an integer >= {minimum}; got {value!r}")
        numeric = float(value)
        if not math.isfinite(numeric) or not numeric.is_integer() or numeric < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}; got {value!r}")
        return int(numeric)

    try:
        sigma_values = tuple(sigma_range)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "sigma_range must contain exactly two positive finite numbers"
        ) from exc
    if len(sigma_values) != 2:
        raise ValueError("sigma_range must contain exactly two positive finite numbers")
    sigma_lo = _suggest_finite(sigma_values[0], "sigma_range[0]", positive=True)
    sigma_hi = _suggest_finite(sigma_values[1], "sigma_range[1]", positive=True)
    if sigma_hi < sigma_lo:
        raise ValueError(
            "sigma_range must be ordered from a positive lower to upper bound"
        )
    # Scale selection interpolates between the two neighbouring log-sigma
    # samples around a response peak.  One sample cannot define that profile
    # (and `_measure_spot_scale` would otherwise index sigmas[1]), so reject it
    # at the public boundary instead of leaking an internal IndexError.
    n_scales = _suggest_integer(n_scales, "n_scales", minimum=2)
    max_frames = _suggest_integer(max_frames, "max_frames", minimum=1)
    safety = _suggest_finite(safety, "safety", positive=True)
    if not isinstance(use_knee, (bool, np.bool_)):
        raise ValueError(f"use_knee must be boolean; got {use_knee!r}")
    use_knee = bool(use_knee)

    frames = movie.frames
    n_t = frames.shape[0]
    idx = np.unique(np.linspace(0, n_t - 1, num=min(max_frames, n_t)).astype(int))
    sample = frames[idx]
    # Padding is outside the image here too: filled before filtering, out of
    # every noise sample, never a peak (see `padding_mask`).
    padding = movie_padding_mask(movie)
    noise_sample = sample
    if padding is not None:
        sample = fill_padding(sample, padding)
        noise_sample = sample.astype(np.float64, copy=True)
        noise_sample[:, padding] = np.nan

    sigmas = np.geomspace(sigma_lo, sigma_hi, n_scales)
    noise_raw = float(
        np.median([estimate_noise(noise_sample[k]) for k in range(sample.shape[0])])
    )

    # Peak-finding floor for the scale measurement: the DoG noise level, so the
    # scale is measured on real spots rather than on noise maxima.
    dog_null = null_peak_level(
        movie.shape_yx, noise_raw, method="dog", sigma_px=1.5, min_separation_px=3.0
    )
    per_frame: list[float] = []
    n_peaks = 0
    for k in range(sample.shape[0]):
        sig, n_used = _measure_spot_scale(
            sample[k], sigmas, z_min=dog_null * 1.2, min_separation_px=3.0,
            **({} if padding is None else {"invalid": padding}),
        )
        if np.isfinite(sig):
            per_frame.append(sig)
            n_peaks += n_used
    if per_frame:
        sigma_best = float(np.clip(np.median(per_frame), sigma_lo, sigma_hi))
    else:
        # Nothing rose above the noise floor anywhere. Report the middle of the
        # range and say so, rather than inventing a confident number.
        sigma_best = float(math.sqrt(sigma_lo * sigma_hi))

    min_sep = max(2.0, round(2.0 * sigma_best, 1))

    if method == "steerable":
        bank = _SteerableBank(sigma_best, sigma_best * 3.0, 12)
        resp = [steerable_response(sample[k], bank=bank)[0] for k in range(sample.shape[0])]
    else:
        resp = [dog_response(sample[k], sigma_best) for k in range(sample.shape[0])]
    if padding is not None:
        resp = [np.array(r, copy=True) for r in resp]
        for r in resp:
            r[padding] = -np.inf
    noise_resp = float(np.median([estimate_noise(r) for r in resp]))
    # Zero is "not measurable", not "no noise" — see `estimate_noise`. Every
    # threshold in this function is a multiple of this number, so when it is
    # zero none of them exist and each user of it below has to say so.
    noise_measurable = noise_resp > 0

    null_level = null_peak_level(
        movie.shape_yx,
        noise_raw,
        method=method,
        sigma_px=sigma_best,
        min_separation_px=min_sep,
    )
    floor = round(max(3.0, null_level * float(safety)), 1)

    # The threshold is this floor; the comment above `if swept:` says why the
    # count curve does not choose it. `knee_found` tells a reader that the
    # threshold was measured from this movie's noise, so it needs a measurable
    # response noise. Every rung of the sweep is a multiple of `noise_resp`;
    # when that is zero the ladder is one cut repeated, the count curve is flat
    # by construction, and `plateau_index` reads a flat curve as a plateau at
    # its first rung (knee 2.0 on a noise-free movie). Nothing data-driven can
    # run there, which is what use_knee=False also records.
    knee, knee_diag = (None, {})
    # The floor's white-noise model needs a measurable raw noise. When over
    # half the sampled raw pixels share one value (quantized, clipped or
    # saturated data) the raw MAD is zero, the response is spiky rather than
    # Gaussian, and the floor bounds nothing: 8-bit rounding of noise with SD
    # 0.2 gives hundreds of noise-only detections per frame at it.
    floor_model_holds = noise_raw > 0
    swept = use_knee and noise_measurable and floor_model_holds
    # Use the simulated-noise floor. The count-curve knee and background
    # proxy are diagnostics. At the floor, the empty background of the neuron
    # movies yields 0 to 0.5 detections per frame (docs/VALIDATION.md §5.9).
    if swept:
        chosen = floor
        threshold_source = "null_floor"
        plausible = [chosen, round(chosen * 1.5, 1)]
    else:
        # use_knee=False. Every data-driven path is off by request; the answer is
        # the simulated-noise floor and nothing else.
        chosen = floor
        threshold_source = "null_floor"
        plausible = [chosen, round(chosen * 1.5, 1)]

    # The two extra rungs are the sensitivity bracket: they exist so the slope
    # at `chosen` is measured locally rather than across the gap to whichever
    # fixed rung happens to be nearest. See _count_log_slope.
    ladder = sorted(
        {
            3.0, 4.0, 5.0, 6.0, 8.0, 10.0, chosen,
            round(chosen / _COUNT_SLOPE_BRACKET, 1),
            round(chosen * _COUNT_SLOPE_BRACKET, 1),
        }
    )
    # Same `MAD == 0` case as in `detect_spots`, and it has to be answered the
    # same way or the suggestion describes a run that will not happen. With
    # `np.inf` here the ladder reported ~0 detections/frame at every rung of a
    # movie the detector would in fact detect in — a confident, wrong number.
    # Threshold 0 is what `detect_spots` will actually use, so these counts are
    # what it will actually produce; the flat ladder that results is the honest
    # signal that the threshold is not deciding anything.
    counts: dict[str, float] = {}
    for snr in ladder:
        thresh = snr * noise_resp if noise_measurable else 0.0
        counts[f"{snr:g}"] = float(
            np.median([_local_maxima(r, thresh, min_sep)[0].size for r in resp])
        )
    count_at_chosen = counts[f"{chosen:g}"]
    if noise_measurable:
        count_slope, slope_bracket, slope_counts = _count_log_slope(counts, chosen)
    else:
        # The ladder is one cut repeated, so its slope is 0.0 — and a slope of
        # 0.0 is read everywhere downstream, `mtrack.qc`'s
        # `detection_count_threshold_dependent` included, as "the count is a
        # property of the movie rather than of the threshold". That is the most
        # reassuring available summary of a threshold that was never applied,
        # and it would pass the QC bound on a run nothing calibrated. The slope
        # is not zero here; it is unmeasured.
        count_slope, slope_bracket, slope_counts = None, None, None

    px_um = movie.calib.pixel_size_um
    spatial_calibrated = (
        movie.calib.source != "assumed"
        or movie.calib.pixel_size_source in {"metadata", "user"}
    )
    if swept:
        curve_phrase = (
            "was not used to choose, because on real movies its sparse tail ties "
            "and reads as a plateau; the floor keeps noise-only detections to "
            "about one per frame or fewer if the noise is white"
        )
    elif use_knee and noise_measurable and not floor_model_holds:
        curve_phrase = (
            "was not used to choose, and the floor bounds nothing here: over "
            "half the sampled raw pixels share one value (quantized, clipped or "
            "saturated data), so the white-noise model behind the floor does not "
            "hold. Set the threshold by counting comets in the overlay"
        )
    elif not noise_measurable:
        curve_phrase = (
            "COULD NOT BE SWEPT: every threshold on it is a multiple of a "
            "response noise that is not measurable, so nothing here is known "
            "about whether this movie's background is noise-like"
        )
    else:
        curve_phrase = (
            "was not swept (use_knee=False), so nothing here is known about "
            "whether this movie's background is noise-like"
        )
    # What the count does around the chosen threshold, in words. This states the
    # measurement and stops there: whether the slope is too high is a QC
    # judgement against a bound recorded in `mtrack.qc`, and putting that bound
    # in two places is how the two surfaces end up disagreeing.
    if not noise_measurable:
        # The ladder is flat by construction here, and a flat ladder normally
        # means "the count is a property of the movie, not the threshold" —
        # the one reading that must not be offered, because the threshold was
        # never applied. Say that instead of reporting a slope of zero.
        sensitivity_text = (
            f". THE THRESHOLD WAS NOT APPLIED: the robust (MAD) noise of the "
            f"{method!r} response is exactly zero, meaning over half its pixels "
            "are bit-identical and the noise is not measurable — so no cut in "
            f"units of it exists and threshold_snr={chosen:g} is a label rather "
            f"than a criterion. The ~{count_at_chosen:.0f} detections/frame is "
            "every strictly positive response, at any rung of the ladder. Check "
            "for saturation, registration or ROI padding, or a background "
            "subtraction that clipped at zero, and pass threshold_abs if the "
            "frames are genuinely noise-free"
        )
    elif count_slope is None or slope_bracket is None or slope_counts is None:
        sensitivity_text = (
            ". The threshold sensitivity of the count could not be measured "
            f"(~{count_at_chosen:.0f} detections/frame at the chosen threshold, "
            "and the bracketing thresholds do not both give a positive count)"
        )
    else:
        sensitivity_text = (
            f". Moving the threshold from {slope_bracket[0]:g} to "
            f"{slope_bracket[1]:g} takes the count from ~{slope_counts[0]:.0f} to "
            f"~{slope_counts[1]:.0f} detections/frame, a log-log slope of "
            f"{count_slope:.2f}: every factor of "
            f"{_COUNT_SLOPE_BRACKET:g} in threshold changes the detection count "
            f"by {_COUNT_SLOPE_BRACKET ** count_slope:.1f}x. A count that moves "
            "faster than the threshold does is set by the threshold rather than "
            "by the data, so check the overlay against what you can see"
        )
    if n_peaks == 0:
        note = (
            "No peak rose above the noise floor in the sampled frames, so no spot "
            f"size could be measured; sigma_px={sigma_best:.2f} is the midpoint of "
            "the search range, not a measurement. Check that the movie contains "
            "signal and that the right channel was loaded."
        )
    else:
        size_text = (
            f" (~{sigma_best * 2.355 * px_um:.3f} um FWHM at the current "
            f"pixel size of {px_um:g} um)"
            if spatial_calibrated
            else (
                f" ({sigma_best * 2.355:.2f} px FWHM; physical FWHM is "
                "unavailable because pixel size is not calibrated)"
            )
        )
        note = (
            f"Spot size measured at {n_peaks} peaks across "
            f"{len(per_frame)} frames: sigma ~= {sigma_best:.2f} px"
            f"{size_text}. A noise-only peak for method='{method}' reaches "
            f"{null_level:.1f} response-sigmas at this frame size, giving a floor of "
            f"{floor:g}; the detection-count curve {curve_phrase}"
            f". threshold_snr={chosen:g} was chosen (from the {threshold_source}); it gives "
            f"~{count_at_chosen:.0f} detections/frame"
            + sensitivity_text
            + ". Raise it if the overlay "
            "shows detections in empty background, lower it if dim comets are being "
            "missed."
        )
    return {
        "method": method,
        "sigma_px": round(sigma_best, 3),
        "threshold_snr": chosen,
        "min_separation_px": min_sep,
        "edge_margin_px": max(2.0, round(2.0 * sigma_best, 1)),
        "noise_response": noise_resp,
        "noise_response_measurable": bool(noise_measurable),
        "noise_raw": noise_raw,
        "null_peak_snr": round(null_level, 3),
        "threshold_source": threshold_source,
        "threshold_knee": knee,
        "threshold_floor": floor,
        # The knee does not choose; `knee_found` keeps the meaning its readers
        # give it: the threshold was measured from this movie's noise.
        "knee_found": bool(swept),
        "plausible_range": plausible,
        "knee_sweep": knee_diag,
        "n_peaks_measured": int(n_peaks),
        "sigma_px_per_frame": [round(float(s), 3) for s in per_frame],
        "detections_per_frame_by_snr": counts,
        "detections_per_frame_at_threshold": count_at_chosen,
        "detection_count_log_slope": (
            None if count_slope is None else round(count_slope, 3)
        ),
        "detection_count_log_slope_bracket_snr": slope_bracket,
        "detection_count_log_slope_bracket_detections_per_frame": slope_counts,
        "n_frames_sampled": int(sample.shape[0]),
        "note": note,
    }


# --------------------------------------------------------------------------
# noise share of the marks, by brightness
# --------------------------------------------------------------------------

#: Strata the marks are counted in, from the smoothed temporal median of the
#: loaded movie: background (below Otsu's threshold), then the cell split at
#: its median brightness into dim and bright.
BRIGHTNESS_STRATA = ("dark", "dim", "bright")

#: Frames the temporal median is taken over, evenly spaced.
_STRATA_MAX_FRAMES = 40

#: Gaussian smoothing of that median, in pixels: wide enough that a comet or a
#: noise grain does not move a pixel between strata.
_STRATA_SMOOTH_PX = 5.0


def _otsu(values: np.ndarray, bins: int = 256) -> float:
    """Otsu's threshold of finite ``values`` (between-class variance maximum)."""
    hist, edges = np.histogram(values, bins=bins)
    centres = (edges[:-1] + edges[1:]) / 2.0
    weight = np.cumsum(hist).astype(np.float64)
    total = weight[-1]
    if total <= 0:
        return float(np.median(values))
    mass = np.cumsum(hist * centres)
    mean_low = mass / np.maximum(weight, 1.0)
    mean_high = (mass[-1] - mass) / np.maximum(total - weight, 1.0)
    between = weight * (total - weight) * (mean_low - mean_high) ** 2
    return float(centres[int(np.argmax(between[:-1]))]) if bins > 1 else float(centres[0])


def brightness_strata(movie: Movie) -> Optional[np.ndarray]:
    """Per-pixel stratum index (0 dark, 1 dim, 2 bright; -1 padding) or None.

    Measured on the loaded movie, before background subtraction removes the
    brightness the camera noise depends on.
    """
    frames = np.asarray(movie.frames)
    if frames.ndim != 3 or frames.shape[0] < 1:
        return None
    n_t = frames.shape[0]
    idx = np.unique(np.linspace(0, n_t - 1, num=min(_STRATA_MAX_FRAMES, n_t)).astype(int))
    height = frames.shape[1]
    med = np.empty(frames.shape[1:], dtype=np.float64)
    for row in range(0, height, 64):
        # In row blocks: a whole-movie float copy is the memory a large movie lacks.
        med[row:row + 64] = np.median(
            frames[idx, row:row + 64].astype(np.float32), axis=0
        )
    padding = movie_padding_mask(movie)
    valid = np.isfinite(med)
    if padding is not None:
        valid &= ~padding
    if valid.sum() < 16:
        return None
    # Normalised smoothing: padding carries no weight, so it cannot pull the
    # brightness of the recorded pixels next to it up or down.
    weight = valid.astype(np.float64)
    numer = ndi.gaussian_filter(np.where(valid, med, 0.0), _STRATA_SMOOTH_PX, mode="nearest")
    denom = ndi.gaussian_filter(weight, _STRATA_SMOOTH_PX, mode="nearest")
    smooth = np.where(denom > 1e-6, numer / np.maximum(denom, 1e-6), 0.0)
    vals = smooth[valid]
    if not np.ptp(vals) > 0:
        return None
    cut = _otsu(vals)
    cell = (smooth > cut) & valid
    split = float(np.median(smooth[cell])) if cell.any() else cut
    strata = np.where(~cell, 0, np.where(smooth > split, 2, 1)).astype(np.int8)
    strata[~valid] = -1
    return strata


def mark_noise_by_brightness(
    movie: Movie,
    detections: pd.DataFrame,
    radius_px: float,
) -> dict[str, Any]:
    """How many marks in each brightness stratum can be noise, at most.

    The threshold is one noise floor for the whole frame (:func:`detect_spots`),
    but camera noise grows with brightness, so bright cytoplasm holds more
    noise-only marks than the background that sets the floor. This measures the
    cost on the movie itself, with no model of the camera.

    For every mark at frame ``t``, ``p`` is the share with a mark within
    ``radius_px`` at ``t + 1``, and ``p0`` the same share against the frame half
    the movie away (positions kept, time order destroyed). A moving comet can
    persist; a noise mark persists only by the chance coincidence the shuffled
    pairing measures. With comets persisting at most always, the share of marks
    that are independent from frame to frame (camera noise) is at most
    ``1 - (p - p0) / (1 - p0)``. It bounds nothing else: an object present for
    the whole movie counts as noise, but one that stays put for part of it (a
    vesicle, a slow punctum) counts as a comet. It is loose where marks are
    dense (``p0`` near 1). In bright cytoplasm of five real movies it read 28-87% where the
    negated-image null read 15-91% (docs/VALIDATION.md §5.11).
    """
    out: dict[str, Any] = {
        "method": "persistence_against_time_shuffled_pairs",
        "radius_px": None,
        "strata": {name: None for name in BRIGHTNESS_STRATA},
    }
    radius = float(radius_px) if radius_px is not None else float("nan")
    n_t = int(movie.frames.shape[0]) if np.asarray(movie.frames).ndim == 3 else 0
    if not math.isfinite(radius) or radius <= 0 or n_t < 4 or detections is None:
        return out
    if len(detections) == 0 or not {"frame", "y_px", "x_px"} <= set(detections.columns):
        return out
    strata = brightness_strata(movie)
    if strata is None:
        return out
    from scipy.spatial import cKDTree  # noqa: PLC0415

    out["radius_px"] = round(radius, 3)
    height, width = strata.shape
    frame = detections["frame"].to_numpy(dtype=np.int64)
    yy = detections["y_px"].to_numpy(dtype=np.float64)
    xx = detections["x_px"].to_numpy(dtype=np.float64)
    iy = np.clip(np.rint(yy).astype(np.int64), 0, height - 1)
    ix = np.clip(np.rint(xx).astype(np.int64), 0, width - 1)
    label = strata[iy, ix]
    by_frame = {int(t): np.flatnonzero(frame == t) for t in np.unique(frame)}
    trees = {t: cKDTree(np.c_[yy[i], xx[i]]) for t, i in by_frame.items() if i.size}
    counts = np.zeros((len(BRIGHTNESS_STRATA), 3), dtype=np.int64)  # n, persist, persist shuffled
    half = n_t // 2
    for t in range(n_t - 1):
        here = by_frame.get(t)
        if here is None or here.size == 0:
            continue
        partner = (t + half) % n_t
        if partner in (t, t + 1):
            continue
        pts = np.c_[yy[here], xx[here]]
        nxt = trees.get(t + 1)
        far = trees.get(partner)
        hit = (
            np.isfinite(nxt.query(pts, k=1, distance_upper_bound=radius)[0])
            if nxt is not None else np.zeros(here.size, bool)
        )
        hit0 = (
            np.isfinite(far.query(pts, k=1, distance_upper_bound=radius)[0])
            if far is not None else np.zeros(here.size, bool)
        )
        for k in range(len(BRIGHTNESS_STRATA)):
            m = label[here] == k
            counts[k, 0] += int(m.sum())
            counts[k, 1] += int(hit[m].sum())
            counts[k, 2] += int(hit0[m].sum())
    n_frames_used = max(n_t - 1, 1)
    for k, name in enumerate(BRIGHTNESS_STRATA):
        n, persist, chance = (int(v) for v in counts[k])
        area = int((strata == k).sum())
        entry: dict[str, Any] = {
            "area_fraction": round(area / float(strata.size), 4),
            "marks_per_frame": round(n / n_frames_used, 2),
            "n_marks": n,
            "persist_share": round(persist / n, 4) if n else None,
            "persist_share_shuffled": round(chance / n, 4) if n else None,
            "noise_share_at_most": None,
        }
        if n and n > chance:
            bound = 1.0 - (persist - chance) / float(n - chance)
            entry["noise_share_at_most"] = round(min(max(bound, 0.0), 1.0), 4)
        out["strata"][name] = entry
    return out

"""Background, bleaching, drift and noise correction.

Every function here is pure: it takes a :class:`~mtrack.types.Movie` and returns
a **new** one, float32, same shape, never mutating its input. Each also returns
a small ``record`` dict describing exactly what it did, which the caller drops
straight into ``Result.params["preprocess"]`` so a run can be reproduced from
the result document alone. The tuple return is deliberate — the alternative
(hidden state on the Movie) makes the provenance easy to lose.

Ordering
--------
:func:`preprocess` applies the steps in the order that keeps each one's
assumptions valid:

1. **drift** first, because every later estimate that pools across time (a
   temporal median background, a bleach curve) is corrupted by a translating
   field of view;
2. **bleach** next, so the background estimate is not fitted to a decaying
   signal;
3. **background** next, since detection thresholds are expressed relative to
   the residual noise;
4. **denoise** last, because smoothing before a background estimate biases the
   estimate toward the signal.
"""

from __future__ import annotations

import copy
from itertools import groupby
import math
from typing import Any, Literal, Optional

import warnings

import numpy as np
import scipy.ndimage as ndi

from .types import Calibration, Movie

__all__ = [
    "subtract_background",
    "correct_bleach",
    "estimate_drift",
    "estimate_drift_with_report",
    "apply_drift",
    "denoise",
    "preprocess",
]

BackgroundMethod = Literal["gaussian", "tophat", "rolling_ball", "temporal_median", "none"]
BleachMethod = Literal["ratio", "exponential", "none"]
DenoiseMethod = Literal["gaussian", "none"]


def _frame_pair_ranges(pairs: list[int]) -> str:
    """Keep every rejected pair, writing consecutive indices as ranges."""
    ranges = []
    for _, group in groupby(enumerate(pairs), lambda item: item[1] - item[0]):
        run = [pair for _, pair in group]
        ranges.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
    return ", ".join(ranges)


def _finite_control(
    value: Any,
    label: str,
    *,
    allow_zero: bool = False,
) -> float:
    """Return a finite positive numeric control without coercing user text."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{label} must be a finite number; got {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < 0 or (number == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(
            f"{label} must be a finite {qualifier} number; got {value!r}"
        )
    return number


def _integer_control(
    value: Any,
    label: str,
    *,
    minimum: int,
    maximum: Optional[int] = None,
) -> int:
    """Return a bounded integer control, rejecting bool and fractional values."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, np.integer)
    ):
        raise ValueError(f"{label} must be an integer >= {minimum}; got {value!r}")
    integer = int(value)
    if integer < minimum or (maximum is not None and integer > maximum):
        bound = (
            f"between {minimum} and {maximum}"
            if maximum is not None
            else f">= {minimum}"
        )
        raise ValueError(f"{label} must be an integer {bound}; got {value!r}")
    return integer


def _boolean_control(value: Any, label: str) -> bool:
    """Reject truthy strings/integers that would falsify recorded provenance."""
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{label} must be boolean; got {value!r}")
    return bool(value)


def _padding_for(movie: Movie) -> Optional[np.ndarray]:
    """The movie's padding mask (see :func:`mtrack.detect.padding_mask`)."""
    from .detect import movie_padding_mask

    return movie_padding_mask(movie)


def _with_padding(movie: Movie, padding: Optional[np.ndarray]) -> Movie:
    """Attach a padding mask, so later stages and the detector keep it."""
    if padding is not None:
        movie.meta.__dict__["_padding_mask"] = padding
    return movie


def _respawn(movie: Movie, frames: np.ndarray) -> Movie:
    """A new Movie with the same calibration and provenance but new pixels."""
    meta = copy.deepcopy(movie.meta)
    if "_padding_mask" not in meta.__dict__:
        # The first stage applied to a loaded movie measures its padding, so a
        # stage that changes pixels (bleach, denoise, drift) cannot hide it
        # from the stages and the detector after it.
        padding = _padding_for(movie)
        if padding is not None:
            meta.__dict__["_padding_mask"] = padding
    meta.__dict__["_image_stage"] = "analysis_preprocessed"
    return Movie(
        frames=np.ascontiguousarray(frames, dtype=np.float32),
        calib=Calibration(
            pixel_size_um=movie.calib.pixel_size_um,
            frame_interval_s=movie.calib.frame_interval_s,
            source=movie.calib.source,
            pixel_size_source=movie.calib.pixel_size_source,
            frame_interval_source=movie.calib.frame_interval_source,
        ),
        meta=meta,
    )


# --------------------------------------------------------------------------
# background
# --------------------------------------------------------------------------


def subtract_background(
    movie: Movie,
    method: BackgroundMethod = "gaussian",
    radius_px: float = 15.0,
    clip_negative: bool = False,
) -> tuple[Movie, dict[str, Any]]:
    """Remove slowly-varying background from every frame.

    Parameters
    ----------
    method
        ``"gaussian"`` (default)
            Subtract a heavily blurred copy of the frame — a linear high-pass
            with cutoff ``radius_px``. This is the default for three reasons.
            It is *linear*, so the residual noise stays Gaussian and the
            ``threshold_snr`` used by :mod:`mtrack.detect` keeps its meaning;
            it is *fast* (~8 ms per 512x512 frame, i.e. 2.3 s for a 300-frame
            movie); and for TIRF — where the background is out-of-focus haze and
            uneven illumination, both smooth — it is as good as anything more
            elaborate.
        ``"tophat"``
            White top-hat: subtract a morphological opening. Non-linear but
            shape-preserving and strictly non-negative, and better than the
            Gaussian when the background has *sharp* structure (debris, a bright
            cell edge) that a Gaussian smears into a halo. Uses a square
            structuring element because it is separable and therefore ~45x
            faster than the disk (8 ms versus 365 ms per 512x512 frame); the
            slight corner-versus-edge anisotropy is irrelevant for a background
            estimate.
        ``"rolling_ball"``
            The classic ImageJ algorithm, for parity with existing Fiji
            workflows. Measured at 314 ms per 512x512 frame — 94 s for a
            300-frame movie, ~40x the Gaussian — so it is offered but not
            recommended.
        ``"temporal_median"``
            Subtract the per-pixel median over time. This is the right choice
            for a *static* background with moving particles (it removes fixed
            debris and hot pixels outright), and the wrong one when particles
            dwell: a comet that pauses for more than half the movie becomes part
            of its own background. Requires the whole stack in memory.
        ``"none"``
            Pass through.
    radius_px
        The background length scale, in pixels: features *larger* than this
        survive into the background estimate and are removed. Set it to roughly
        3-5x the spot radius. For ``"gaussian"`` it is used as the blur sigma;
        for ``"tophat"`` and ``"rolling_ball"`` as the structuring element
        radius. Ignored by ``"temporal_median"``.
    clip_negative
        Clamp the result at zero. Off by default: negative excursions are real
        noise, and clipping them biases the noise estimate that sets the
        detection threshold, making SNR look better than it is.

    Returns
    -------
    (Movie, dict)
        The corrected movie and a record of the parameters used.
    """
    if method not in ("gaussian", "tophat", "rolling_ball", "temporal_median", "none"):
        raise ValueError(
            f"Unknown background method {method!r}; expected one of "
            "'gaussian', 'tophat', 'rolling_ball', 'temporal_median', 'none'"
        )
    radius_px = _finite_control(
        radius_px,
        "radius_px",
        allow_zero=method in ("temporal_median", "none"),
    )
    clip_negative = _boolean_control(clip_negative, "clip_negative")
    record: dict[str, Any] = {
        "method": method,
        "radius_px": radius_px,
        "clip_negative": clip_negative,
    }
    padding = _padding_for(movie)
    if method == "none":
        return _with_padding(_respawn(movie, movie.frames.copy()), padding), record

    frames = movie.frames
    if padding is not None:
        # A blur across the fill would pull the background down beside it and
        # leave a bright ridge on the data side; fill from the data first.
        from .detect import fill_padding

        frames = fill_padding(frames, padding)
    out = np.empty_like(frames)

    if method == "gaussian":
        for t in range(frames.shape[0]):
            out[t] = frames[t] - ndi.gaussian_filter(frames[t], sigma=float(radius_px))
    elif method == "tophat":
        size = max(3, int(round(2 * radius_px + 1)))
        record["footprint"] = f"square({size})"
        for t in range(frames.shape[0]):
            out[t] = ndi.white_tophat(frames[t], size=size)
    elif method == "rolling_ball":
        try:
            from skimage.restoration import rolling_ball
        except ImportError as exc:  # pragma: no cover - scikit-image is required
            raise ImportError(
                "method='rolling_ball' needs scikit-image >= 0.21"
            ) from exc
        for t in range(frames.shape[0]):
            out[t] = frames[t] - rolling_ball(frames[t], radius=float(radius_px))
    elif method == "temporal_median":
        if frames.shape[0] < 3:
            raise ValueError(
                "method='temporal_median' needs at least 3 frames; "
                f"this movie has {frames.shape[0]}"
            )
        background = np.median(frames, axis=0)
        np.subtract(frames, background[None, ...], out=out)
        record["background_percentile"] = 50.0
    else:  # pragma: no cover - vocabulary is preflighted above
        raise AssertionError(method)

    if clip_negative:
        np.maximum(out, 0.0, out=out)
    return _with_padding(_respawn(movie, out), padding), record


# --------------------------------------------------------------------------
# photobleaching
# --------------------------------------------------------------------------


def correct_bleach(
    movie: Movie,
    method: BleachMethod = "ratio",
    reference: Literal["first", "mean"] = "first",
) -> tuple[Movie, dict[str, Any]]:
    """Compensate photobleaching by normalising per-frame mean intensity.

    Parameters
    ----------
    method
        ``"ratio"`` (default)
            Scale each frame so its mean matches the reference frame's mean.
            Makes no assumption about the decay's functional form, which matters
            because real bleaching is rarely a single exponential (it is usually
            a sum of two, plus a non-bleaching background pedestal).
        ``"exponential"``
            Fit ``I(t) = A exp(-t / tau) + C`` to the per-frame means and divide
            by the fit, normalised to ``t = 0``. Smoother — it does not
            propagate frame-to-frame fluctuation in the mean into the pixels —
            but it is wrong whenever the true decay is not single-exponential.
            Falls back to ``"ratio"`` if the fit does not converge or returns a
            non-physical time constant.
        ``"none"``
            Pass through.
    reference
        Normalise to the first frame (default, so absolute intensities stay
        comparable to the raw data) or to the movie-wide mean.

    Notes
    -----
    A per-frame *mean* is only a bleaching proxy when the field of view is
    mostly background, which is the usual TIRF case. If a large object enters
    or leaves the field the mean jumps for reasons that have nothing to do with
    bleaching; the fitted ``"exponential"`` is more robust to that than
    ``"ratio"``. The correction is multiplicative and therefore also scales the
    noise, which is correct — it keeps SNR unchanged.
    """
    if method not in ("ratio", "exponential", "none"):
        raise ValueError(
            f"Unknown bleach method {method!r}; expected 'ratio', 'exponential' or 'none'"
        )
    if reference not in ("first", "mean"):
        raise ValueError(
            f"Unknown bleach reference {reference!r}; expected 'first' or 'mean'"
        )
    record: dict[str, Any] = {"method": method, "reference": reference}
    if method == "none":
        return _respawn(movie, movie.frames.copy()), record

    frames = movie.frames
    n = frames.shape[0]
    means = frames.reshape(n, -1).mean(axis=1).astype(np.float64)
    padding = _padding_for(movie)
    if padding is not None:
        # Padding is outside the image: the bleach curve is the recorded pixels'.
        means = frames[:, ~padding].mean(axis=1).astype(np.float64)
    ref = float(means[0]) if reference == "first" else float(means.mean())
    record["frame_mean_first"] = float(means[0])
    record["frame_mean_last"] = float(means[-1])

    if not np.isfinite(ref) or ref == 0.0 or np.allclose(means, 0.0):
        record["applied"] = False
        record["reason"] = "reference intensity is zero or non-finite"
        return _respawn(movie, frames.copy()), record

    if method == "ratio":
        curve = means
        record["method_used"] = "ratio"
    elif method == "exponential":
        fitted = _fit_exponential(means)
        if fitted is None:
            record["method_used"] = "ratio"
            record["reason"] = "exponential fit failed or gave tau <= 0"
            curve = means
        else:
            curve, tau = fitted
            record["method_used"] = "exponential"
            record["tau_frames"] = float(tau)
    else:  # pragma: no cover - vocabulary is preflighted above
        raise AssertionError(method)

    with np.errstate(divide="ignore", invalid="ignore"):
        scale = ref / curve
    scale = np.where(np.isfinite(scale) & (scale > 0), scale, 1.0)
    record["applied"] = True
    record["scale_first"] = float(scale[0])
    record["scale_last"] = float(scale[-1])

    out = frames * scale[:, None, None].astype(np.float32)
    return _respawn(movie, out), record


def _fit_exponential(means: np.ndarray) -> Optional[tuple[np.ndarray, float]]:
    """Least-squares fit of ``A exp(-t/tau) + C``.

    Returns ``(fitted_curve, tau_in_frames)``, or ``None`` when the fit fails or
    lands on a non-physical time constant.
    """
    from scipy.optimize import curve_fit

    t = np.arange(means.size, dtype=np.float64)
    span = float(means.max() - means.min())
    if span <= 0:
        return None
    p0 = (span, max(means.size / 3.0, 1.0), float(means.min()))

    def model(x, amp, tau, offset):
        return amp * np.exp(-x / tau) + offset

    # A non-converging fit is an expected outcome on real data, not an error:
    # returning None makes the caller fall back to method="ratio" and record
    # ``reason`` in the params, so the substitution is always visible in the
    # output rather than silently absorbed here.
    try:
        popt, _ = curve_fit(model, t, means, p0=p0, maxfev=10000)
    except (RuntimeError, ValueError, TypeError, np.linalg.LinAlgError):
        return None
    amp, tau, offset = popt
    if not np.isfinite(tau) or tau <= 0:
        return None
    fit = model(t, amp, tau, offset)
    if not np.all(np.isfinite(fit)) or np.any(fit <= 0):
        return None
    return fit, float(tau)


# --------------------------------------------------------------------------
# stage drift
# --------------------------------------------------------------------------


#: Maximum ``|phasediff|`` (radians) from :func:`phase_cross_correlation` for a
#: frame pair's shift to be believed.
#:
#: ``phasediff`` is the phase angle of the cross-correlation peak; for a genuine
#: rigid translation it is essentially zero. It is a *partial* test and is
#: deliberately not relied on alone. On the ``low_snr`` preset it does flag some
#: pairs at +-pi, but it reports 0.000 for others whose measured shift is a
#: manifestly bogus 30-118 px — a noise peak can be perfectly phase-coherent and
#: still be in the wrong place. Measured over 19 frame pairs of that preset, the
#: phase test rejected 8 and the magnitude bound rejected 11.
#:
#: Note that the ``error`` return value is useless for this: with the default
#: ``normalization="phase"`` scikit-image returns exactly 1.0 for it in every
#: case, good or garbage.
MAX_PHASEDIFF_RAD = 0.5

#: Largest believable per-frame stage drift, in pixels. Stage drift is a slow
#: mechanical/thermal process; at typical 0.5-5 s frame intervals it is a small
#: fraction of a pixel per frame, and 2 px/frame is already generous. Anything
#: larger is a failed registration, not a moving stage.
#:
#: This bound, not the phase test, does most of the rejecting in practice, and
#: it is the one guard that cannot be fooled by a confident-looking noise peak.
MAX_DRIFT_PX_PER_FRAME = 2.0

#: Cumulative drift beyond this fraction of the smaller image dimension is
#: treated as not estimable: a field of view that has translated by a quarter of
#: its own width shares little content with where it started, so the estimate
#: cannot be trusted even if each individual step looked plausible.
MAX_CUMULATIVE_DRIFT_FRACTION = 0.25

#: Resolve each pairwise shift to 1/100 px. Consecutive-frame registration accumulates
#: these shifts, so rounding a constant subpixel motion to the same grid point introduces a
#: bias that grows with movie length.
#:
#: On 49 simulated static-spot movies (40 frames, 128×128, 40 spots, seven off-grid drifts,
#: noiseless and Poisson at two brightnesses), the median drift error at U=100 is 0.0037 px
#: per frame. The median worst cumulative error over 40 frames is 0.20 px. At 0.7 px/frame
#: the remaining error is about 0.02 px/frame, similar across U≥20.
#:
#: The fastest of 25 interleaved runs at U=100 takes 8.0, 24.6 and 88.4 ms per pair at
#: 256×256, 512×512 and 1024×1024. On the ``drifting`` and ``realistic_tirf`` comet
#: presets, one frame pair exceeds the 2 px magnitude bound. Rejecting that pair makes the
#: cumulative drift unestimable.
DRIFT_UPSAMPLE = 100


def estimate_drift(
    movie: Movie,
    upsample: int = DRIFT_UPSAMPLE,
    reference: Literal["previous", "first"] = "previous",
    max_drift_px_per_frame: float = MAX_DRIFT_PX_PER_FRAME,
    max_phasediff_rad: float = MAX_PHASEDIFF_RAD,
    reference_movie: Optional[Movie] = None,
    normalization: Optional[str] = None,
) -> np.ndarray:
    """Estimate stage drift by cross-correlation.

    See :func:`estimate_drift_with_report` for the same computation plus the
    confidence information; this wrapper returns only the shifts, for callers
    that just want to correct them.

    Returns
    -------
    np.ndarray
        ``(T, 2)`` float64 of cumulative ``[dy, dx]`` **in pixels**, the
        displacement of frame ``t`` relative to frame 0. Row 0 is always
        ``[0, 0]``. Positive ``dy`` means the content moved *down* the array.
        **All zeros when drift was not estimable** — an honest "no measurable
        drift" rather than a fabricated number.
    """
    shifts, _ = estimate_drift_with_report(
        movie,
        upsample=upsample,
        reference=reference,
        max_drift_px_per_frame=max_drift_px_per_frame,
        max_phasediff_rad=max_phasediff_rad,
        reference_movie=reference_movie,
        normalization=normalization,
    )
    return shifts


def estimate_drift_with_report(
    movie: Movie,
    upsample: int = DRIFT_UPSAMPLE,
    reference: Literal["previous", "first"] = "previous",
    max_drift_px_per_frame: float = MAX_DRIFT_PX_PER_FRAME,
    max_phasediff_rad: float = MAX_PHASEDIFF_RAD,
    reference_movie: Optional[Movie] = None,
    normalization: Optional[str] = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Estimate stage drift, and say how much to trust the answer.

    .. warning::
       **Drift is usually not estimable from an EB-comet channel, and this
       function will tell you so rather than guess.** Phase cross-correlation
       needs extended, textured structure that persists between frames. A comet
       channel is a few dozen near-PSF-sized spots on noise, each of which lives
       only a few seconds — there is very little to correlate and it turns over
       constantly. Estimate drift from a **structural channel** (tubulin or
       lattice), from **fiducial markers**, or from the **coherent component of
       the tracks themselves**. For a two-channel movie, pass the structural
       channel as ``reference_movie``:

       .. code-block:: python

           structure = load_movie(path, channel=1)     # tubulin
           comets    = load_movie(path, channel=0)     # EB3
           shifts = estimate_drift(comets, reference_movie=structure)

       Without that, an unguarded estimator returns confident nonsense: on the
       ``low_snr`` preset it reported 54-61 px per frame and a cumulative
       shift of 415 px on a 256x256 image — a field of view that had left the
       frame twice over. Three independent guards below now reject that.

    Parameters
    ----------
    upsample
        Sub-pixel upsampling factor; each frame-pair shift is resolved to
        ``1/upsample`` pixel. The default, :data:`DRIFT_UPSAMPLE` (100), exists
        because the ``"previous"`` reference sums the per-pair shifts, so a
        coarse grid's rounding becomes a bias that grows with every frame
        rather than noise that averages out. Comparing the grid step with the
        localisation error of one comet is the wrong comparison.
    reference
        ``"previous"`` (default) registers each frame against its predecessor and
        cumulative-sums. It is the only option that works when the *content*
        turns over, which is exactly the comet case, but its errors accumulate as
        a random walk. ``"first"`` registers every frame against frame 0: no
        accumulation, but it degrades as overlap is lost, so it suits a
        structural channel and long slow drift.
    max_drift_px_per_frame
        Reject any single frame pair whose measured shift exceeds this. See
        :data:`MAX_DRIFT_PX_PER_FRAME`.
    max_phasediff_rad
        Reject any frame pair whose correlation-peak phase angle exceeds this.
        This is the root guard. See :data:`MAX_PHASEDIFF_RAD`.
    reference_movie
        Estimate the drift on *these* frames instead, and return it for
        application to ``movie``. Must have the same shape. This is the
        recommended path for multi-channel data.
    normalization
        Passed to :func:`phase_cross_correlation`. ``None`` — plain normalised
        cross-correlation — is the default here, **deliberately overriding
        scikit-image's own default of** ``"phase"``.

        Phase normalisation whitens the cross-power spectrum, weighting every
        spatial frequency equally. That is excellent for broadband, textured
        scenes and actively harmful for fluorescence microscopy, where the image
        is a few smooth spots on a flat pedestal: whitening amplifies the
        high-frequency bins, which contain almost nothing but noise, until they
        swamp the real correlation peak. Measured on a 128x128 field of 60
        Gaussian spots, recovering known shifts:

        =========  ==================  =========================
        true (px)  ``"phase"``         ``None``
        =========  ==================  =========================
        0.8        0.125               0.75
        1.6        0.0                 1.625
        2.4        0.0                 2.375
        4.0        -2.625              4.0
        =========  ==================  =========================

        ``"phase"`` gets *every* one of them wrong, including the sign at 4 px.
        Plain cross-correlation is exact to the upsampling step. On the
        synthetic presets it is better or equal everywhere, and unrelated noise
        frames still produce the 70-120 px nonsense that the magnitude guard
        rejects, so nothing is lost on the rejection side.

    Returns
    -------
    (np.ndarray, dict)
        ``shifts`` is ``(T, 2)`` cumulative ``[dy, dx]`` in pixels, all zeros
        when not estimable. The report carries:

        ``estimable``
            ``False`` when too many frame pairs failed the confidence test, or
            the cumulative result is physically impossible. **Consumers should
            report "drift not estimable from this data" rather than quoting the
            numbers when this is False** — that is what it is for.
        ``confidence``
            Fraction of frame pairs whose shift was believed, in ``[0, 1]``.
        ``n_rejected_featureless``, ``n_rejected_phasediff``, ``n_rejected_magnitude``
            How many pairs each guard threw out. A featureless pair includes a
            frame that is constant along y or x and is never correlated.
        ``median_phasediff_rad``, ``reason``, ``source``
            Diagnostics; ``reason`` is a sentence naming the failure.
    """
    upsample = _integer_control(upsample, "upsample", minimum=1)
    max_drift_px_per_frame = _finite_control(
        max_drift_px_per_frame, "max_drift_px_per_frame"
    )
    max_phasediff_rad = _finite_control(
        max_phasediff_rad, "max_phasediff_rad", allow_zero=True
    )
    if normalization not in (None, "phase"):
        raise ValueError(
            f"normalization must be None or 'phase'; got {normalization!r}"
        )

    from skimage.registration import phase_cross_correlation

    source_movie = reference_movie if reference_movie is not None else movie
    frames = source_movie.frames
    n = movie.frames.shape[0]
    shifts = np.zeros((n, 2), dtype=np.float64)

    report: dict[str, Any] = {
        "estimable": False,
        "confidence": 0.0,
        "n_pairs": max(n - 1, 0),
        "n_rejected_phasediff": 0,
        "n_rejected_magnitude": 0,
        "median_phasediff_rad": None,
        "rejected_pair_indices": [],
        "cumulative_shift_yx_px": None,
        "reference": reference,
        "source": "reference_movie" if reference_movie is not None else "movie",
        "max_drift_px_per_frame": max_drift_px_per_frame,
        "max_phasediff_rad": max_phasediff_rad,
        "reason": "",
    }

    if reference_movie is not None and frames.shape != movie.frames.shape:
        raise ValueError(
            f"reference_movie shape {frames.shape} does not match movie "
            f"{movie.frames.shape}; drift measured on one cannot be applied to "
            "the other."
        )
    if reference not in ("previous", "first"):
        raise ValueError(
            f"Unknown drift reference {reference!r}; expected 'previous' or 'first'"
        )
    if n < 2:
        report["reason"] = "a single frame cannot drift"
        report["estimable"] = True
        report["confidence"] = 1.0
        return shifts, report

    height, width = frames.shape[1], frames.shape[2]
    step = np.zeros((n, 2), dtype=np.float64)
    accepted = np.zeros(n, dtype=bool)
    phasediffs: list[float] = []
    report["n_rejected_featureless"] = 0

    # Guard 0: a frame that is constant along an axis carries no information
    # about a shift along it. Its cross-correlation is exactly flat in that
    # direction, and the upsampled argmax then returns the first sample of its
    # +/-0.75 px search window rather than failing: eight identical constant
    # frames measured -0.75 px per pair, and the chain reported 5.25 px of drift
    # with confidence 1.0. The test is exact (peak-to-peak range per column and
    # per row), so it rejects only frames with no structure at all along an
    # axis; noise-only frames are left to the guards below.
    registrable = [
        bool(np.ptp(frame, axis=0).max() > 0 and np.ptp(frame, axis=1).max() > 0)
        for frame in frames
    ]

    for t in range(1, n):
        ref_index = 0 if reference == "first" else t - 1
        if not (registrable[ref_index] and registrable[t]):
            report["n_rejected_featureless"] += 1
            continue
        # Register in float64, casting only this pair (never the whole movie).
        # phase_cross_correlation keeps the input precision, so float32 frames
        # ran the FFT and the upsampled DFT in complex64. At DRIFT_UPSAMPLE=100
        # the sub-pixel argmax of a broad correlation peak (comet movies,
        # normalization=None) is then limited by complex64 rounding, not by the
        # data. On the 60-frame realistic_tirf e2e movie the float32 pair shifts
        # were up to 0.90 px from the float64 ones, and 47 of 59 pairs differed
        # between numpy 2.4/scipy 1.18 and numpy 1.24/scipy 1.10, by up to
        # 0.91 px, so the reported drift and every identity that digests it
        # depended on the dependency stack. In float64 all 59 pairs agreed
        # exactly on both stacks. test_preprocess pins this.
        ref = np.asarray(frames[ref_index], dtype=np.float64)
        moving = np.asarray(frames[t], dtype=np.float64)
        raw_shift, _err, phasediff = phase_cross_correlation(
            ref, moving, upsample_factor=upsample, normalization=normalization
        )
        measured = np.asarray(raw_shift, dtype=np.float64)
        phasediffs.append(abs(float(phasediff)))

        # Guard 1: an incoherent correlation peak means the frames share no
        # registrable structure, so its location is noise. Catches part of the
        # problem only -- see MAX_PHASEDIFF_RAD.
        if abs(float(phasediff)) > float(max_phasediff_rad):
            report["n_rejected_phasediff"] += 1
            continue

        # Guard 2: a physically impossible jump. This is the guard that does most
        # of the work, because a noise peak can be phase-coherent and still land
        # tens of pixels away. For reference='first' the bound scales with
        # elapsed frames, since the shift there is cumulative.
        budget = float(max_drift_px_per_frame) * (t if reference == "first" else 1)
        if float(np.max(np.abs(measured))) > budget:
            report["n_rejected_magnitude"] += 1
            continue

        step[t] = measured
        accepted[t] = True

    report["median_phasediff_rad"] = float(np.median(phasediffs)) if phasediffs else None
    report["rejected_pair_indices"] = [
        int(index) for index in np.flatnonzero(~accepted[1:]) + 1
    ]
    n_pairs = n - 1
    confidence = float(accepted[1:].sum()) / n_pairs if n_pairs else 0.0
    report["confidence"] = confidence
    featureless_note = (
        f" {report['n_rejected_featureless']}/{n_pairs} pairs have frames constant "
        "along y or x."
        if report["n_rejected_featureless"]
        else ""
    )

    # Consecutive-pair registration forms a transform chain. A rejected pair makes every
    # later cumulative transform unknown.
    if reference == "previous" and report["rejected_pair_indices"]:
        rejected = report["rejected_pair_indices"]
        report["reason"] = (
            f"Unresolved frame pairs: {_frame_pair_ranges(rejected)}; "
            "later cumulative shifts are unknown."
            + featureless_note
        )
        return np.zeros((n, 2), dtype=np.float64), report

    cumulative = np.cumsum(step, axis=0) if reference == "previous" else step

    # Guard 3: the whole track has to be geometrically possible.
    limit = MAX_CUMULATIVE_DRIFT_FRACTION * min(height, width)
    worst = float(np.max(np.abs(cumulative))) if cumulative.size else 0.0
    if worst > limit:
        report["reason"] = (
            f"Discarded impossible cumulative drift: {worst:.0f} px exceeds "
            f"{MAX_CUMULATIVE_DRIFT_FRACTION:.0%} of the {height}x{width} field."
        )
        return np.zeros((n, 2), dtype=np.float64), report

    if confidence < 0.5:
        median_phase = report["median_phasediff_rad"]
        phase_text = (
            f"; median |phasediff| {median_phase:.2f} rad"
            if median_phase is not None
            else ""
        )
        report["reason"] = (
            f"Coherent frame pairs: {confidence:.0%}{phase_text}; insufficient "
            "persistent structure."
            + featureless_note
        )
        return np.zeros((n, 2), dtype=np.float64), report

    report["estimable"] = True
    if confidence < 1.0:
        report["reason"] = (
            f"{confidence:.0%} of frame pairs were usable; the rest were treated "
            "as zero shift." + featureless_note
        )
    # phase_cross_correlation returns the shift that must be applied to the
    # moving image to register it onto the reference; negate so the array holds
    # where the content actually went.
    displacement = -cumulative
    # Persist the entire transform so coordinates can be checked or inverted at any source
    # frame.
    report["cumulative_shift_yx_px"] = displacement.tolist()
    return displacement, report


def apply_drift(
    movie: Movie,
    shifts: np.ndarray,
    order: int = 1,
    mode: str = "nearest",
) -> tuple[Movie, dict[str, Any]]:
    """Undo estimated drift by shifting each frame back onto frame 0.

    Parameters
    ----------
    shifts
        ``(T, 2)`` of cumulative ``[dy, dx]`` as returned by
        :func:`estimate_drift`.
    order
        Spline order for the sub-pixel shift. 1 (bilinear) by default:
        higher orders ring around bright spots, and ringing next to a comet is
        exactly the kind of artefact that turns into a spurious detection.
    mode
        Edge handling for :func:`scipy.ndimage.shift`. ``"nearest"`` replicates
        the border rather than filling with zeros, which would create a bright
        step at the frame edge; detections are rejected near the border anyway.

    Returns
    -------
    (Movie, dict)
    """
    try:
        shifts = np.asarray(shifts, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError("shifts must be a finite numeric (T, 2) array") from exc
    frames = movie.frames
    if shifts.shape != (frames.shape[0], 2):
        raise ValueError(
            f"shifts must have shape ({frames.shape[0]}, 2); got {shifts.shape}"
        )
    if not np.all(np.isfinite(shifts)):
        raise ValueError("shifts must contain only finite pixel displacements")
    order = _integer_control(order, "order", minimum=0, maximum=5)
    modes = (
        "reflect",
        "grid-mirror",
        "constant",
        "grid-constant",
        "nearest",
        "mirror",
        "grid-wrap",
        "wrap",
    )
    if mode not in modes:
        raise ValueError(f"mode must be one of {modes}; got {mode!r}")
    out = np.empty_like(frames)
    for t in range(frames.shape[0]):
        dy, dx = shifts[t]
        if abs(dy) < 1e-6 and abs(dx) < 1e-6:
            out[t] = frames[t]
        else:
            out[t] = ndi.shift(frames[t], shift=(-dy, -dx), order=order, mode=mode)

    per_frame = np.abs(np.diff(shifts, axis=0)).mean(axis=0) if len(shifts) > 1 else np.zeros(2)
    record = {
        "applied": True,
        "order": order,
        "mode": mode,
        "total_drift_px": [float(shifts[-1, 0]), float(shifts[-1, 1])],
        "mean_abs_drift_px_per_frame": [float(per_frame[0]), float(per_frame[1])],
        "cumulative_shift_yx_px": shifts.tolist(),
    }
    return _respawn(movie, out), record


# --------------------------------------------------------------------------
# denoising
# --------------------------------------------------------------------------


def denoise(
    movie: Movie, method: DenoiseMethod = "none", sigma: float = 1.0
) -> tuple[Movie, dict[str, Any]]:
    """Smooth each frame.

    Parameters
    ----------
    method
        ``"none"`` is the default, on purpose. The DoG and steerable detectors
        in :mod:`mtrack.detect` already low-pass the image at the spot scale, so
        pre-smoothing mostly widens the effective PSF, degrades localisation
        precision, and makes closely-spaced comets merge. Turn it on only for
        genuinely photon-starved data where the detector's own smoothing is not
        enough.
    sigma
        Gaussian sigma in pixels. Keep it below the spot sigma.

    Returns
    -------
    (Movie, dict)
    """
    if method not in ("gaussian", "none"):
        raise ValueError(f"Unknown denoise method {method!r}; expected 'gaussian' or 'none'")
    sigma = _finite_control(sigma, "sigma", allow_zero=method == "none")
    record: dict[str, Any] = {"method": method, "sigma_px": sigma}
    if method == "none":
        return _respawn(movie, movie.frames.copy()), record
    frames = movie.frames
    out = np.empty_like(frames)
    for t in range(frames.shape[0]):
        out[t] = ndi.gaussian_filter(frames[t], sigma=sigma)
    return _respawn(movie, out), record


# --------------------------------------------------------------------------
# the whole chain
# --------------------------------------------------------------------------


def preprocess(
    movie: Movie,
    background: BackgroundMethod = "gaussian",
    background_radius_px: float = 15.0,
    bleach: BleachMethod = "none",
    correct_drift: bool = False,
    estimate_drift_always: bool = True,
    drift_upsample: int = DRIFT_UPSAMPLE,
    drift_reference_movie: Optional[Movie] = None,
    denoise_method: DenoiseMethod = "none",
    denoise_sigma: float = 1.0,
) -> tuple[Movie, dict[str, Any]]:
    """Run the standard correction chain, in the order justified at module top.

    Parameters
    ----------
    correct_drift
        Actually resample the frames to remove drift. Off by default because
        resampling costs a spline interpolation per frame and, for most TIRF
        movies, drift is well below the linking distance and harmless.
    estimate_drift_always
        Estimate drift even when not correcting it, so QC can raise
        ``drift_uncorrected`` on a movie that needed it. On by default; the
        estimate costs one FFT pair per frame.
    drift_reference_movie
        Structural channel to measure drift on. Strongly recommended for
        multi-channel data — see the warning on
        :func:`estimate_drift_with_report` for why a comet channel usually
        cannot be registered at all.

    Returns
    -------
    (Movie, dict)
        The record is shaped for ``Result.params["preprocess"]``. It always
        contains ``drift_px_per_frame`` (``[dy, dx]``, or ``None`` when drift was
        not estimated **or not estimable**) plus ``drift_estimable`` and
        ``drift_confidence``, so the QC layer can distinguish "no drift" from
        "cannot tell" and report the latter honestly rather than quoting a figure
        derived from noise.
    """
    # Validate the complete request before the FFT-based drift estimate. A typo
    # in a later stage must not spend seconds doing work and then fail, and an
    # ignored truthy string such as correct_drift="false" must not resample the
    # movie while the provenance claims the caller supplied a boolean.
    if background not in ("gaussian", "tophat", "rolling_ball", "temporal_median", "none"):
        raise ValueError(
            f"Unknown background method {background!r}; expected one of "
            "'gaussian', 'tophat', 'rolling_ball', 'temporal_median', 'none'"
        )
    if bleach not in ("ratio", "exponential", "none"):
        raise ValueError(
            f"Unknown bleach method {bleach!r}; expected 'ratio', 'exponential' or 'none'"
        )
    if denoise_method not in ("gaussian", "none"):
        raise ValueError(
            f"Unknown denoise method {denoise_method!r}; expected 'gaussian' or 'none'"
        )
    background_radius_px = _finite_control(
        background_radius_px,
        "background_radius_px",
        allow_zero=background in ("temporal_median", "none"),
    )
    denoise_sigma = _finite_control(
        denoise_sigma, "denoise_sigma", allow_zero=denoise_method == "none"
    )
    correct_drift = _boolean_control(correct_drift, "correct_drift")
    estimate_drift_always = _boolean_control(
        estimate_drift_always, "estimate_drift_always"
    )
    drift_upsample = _integer_control(drift_upsample, "drift_upsample", minimum=1)

    record: dict[str, Any] = {}
    current = movie
    # Padding is measured on the loaded movie, before any stage smears it, and
    # filled from the data so drift, bleach and background never see the step.
    padding = _padding_for(movie)
    if padding is not None:
        from .detect import fill_padding

        current = _with_padding(
            _respawn(movie, fill_padding(movie.frames, padding)), padding
        )

    drift = None
    if correct_drift or estimate_drift_always:
        drift, drift_report = estimate_drift_with_report(
            current, upsample=drift_upsample, reference_movie=drift_reference_movie
        )
        record["drift_report"] = drift_report
        record["drift_estimable"] = bool(drift_report["estimable"])
        record["drift_confidence"] = float(drift_report["confidence"])
        if drift_report["estimable"]:
            n = max(len(drift) - 1, 1)
            record["drift_px_per_frame"] = [
                float(drift[-1, 0] / n),
                float(drift[-1, 1] / n),
            ]
            record["drift_total_px"] = [float(drift[-1, 0]), float(drift[-1, 1])]
        else:
            # Not measurable. Publishing None rather than the raw numbers is the
            # whole point: QC must say "drift not estimable from this data"
            # instead of quoting a figure that came out of noise, and must not
            # advise the user to "correct" it.
            record["drift_px_per_frame"] = None
            record["drift_total_px"] = None
            record["drift_reject_reason"] = drift_report["reason"]
            drift = None
    else:
        record["drift_px_per_frame"] = None
        record["drift_estimable"] = None

    if correct_drift and drift is not None:
        current, rec = apply_drift(current, drift)
        rec["estimable"] = record.get("drift_estimable")
        record["drift"] = rec
    elif correct_drift:
        record["drift"] = {
            "applied": False,
            "estimable": record.get("drift_estimable"),
            "reason": "drift was not estimable from this data; "
            "correcting with a fabricated shift would corrupt the movie",
        }
        warnings.warn(
            "correct_drift=True was requested but drift is not estimable from "
            f"this data ({record['drift_report']['reason']}). The frames were "
            "left untouched, which is the safe outcome — resampling by an "
            "unmeasurable shift would destroy the movie.",
            UserWarning,
            stacklevel=2,
        )
    else:
        record["drift"] = {"applied": False, "estimable": record.get("drift_estimable")}

    current, rec = correct_bleach(current, method=bleach)
    record["bleach"] = rec

    current, rec = subtract_background(
        current, method=background, radius_px=background_radius_px
    )
    record["background"] = rec

    current, rec = denoise(current, method=denoise_method, sigma=denoise_sigma)
    record["denoise"] = rec
    if padding is not None:
        record["padding"] = {
            "n_pixels": int(padding.sum()),
            "fraction": round(float(padding.mean()), 4),
            "rule": "same value in every frame, touching the border, "
            "below the data beside it",
        }

    return current, record

"""Synthetic EB-comet microscopy movies with exact ground truth.

Why this module exists
----------------------
``docs/ARCHITECTURE.md`` design rule 1: *ground truth first*. Every detection
threshold, linking distance and segmentation heuristic in this package is a
choice, and a choice that cannot be scored is a taste. This module manufactures
movies whose answer is known exactly, so ``mtrack.validate`` can turn "looks
about right" into a number.

The physics that is modelled, in the order the photons see it
------------------------------------------------------------
1. **Geometry.** Each microtubule is nucleated at a fixed seed point and grows
   along a fixed spatial path — a straight line, or a circular arc when
   ``curvature_rad_per_um != 0``. The path never moves; only the position of the
   plus end along it changes. That is what a seeded in-vitro or centrosomal
   microtubule actually does.
2. **Dynamic instability.** A continuous-time state machine over
   growth / pause / shrink. Growth rate is drawn per episode from
   ``N(growth_rate_um_min, growth_rate_sd_um_min)``; shrinkage is 2-4x faster.
   Catastrophe and rescue are Poisson processes with frequencies in per-minute
   units. Setting ``gamma_catastrophe=True`` replaces the exponential
   time-to-catastrophe with a Gamma of shape ``gamma_catastrophe_shape``
   (same mean), which is what the literature actually reports — catastrophe is
   multi-step, not memoryless — and makes this simulator a fair test of a
   downstream catastrophe-frequency estimator rather than a rigged one.
   Transitions happen in **continuous time**, so the ground-truth position at a
   frame time is exact rather than snapped to the frame grid.
3. **The EB comet.** Rendered **during growth only**. The pre-optics profile is
   a step at the plus end decaying exponentially rearward along the lattice with
   decay constant ``comet_length_um``. There is **no comet during pause or
   shrinkage** — end-binding proteins recognise the GTP cap, and the cap only
   exists while the tip is polymerising. This single fact is the reason a comet
   tracker cannot see depolymerisation, and a validation suite that renders a
   blob during shrinkage would hide the most important limitation of the whole
   method.
4. **Optics.** The line source is convolved with a Gaussian PSF whose width
   follows from NA and wavelength (:func:`psf_sigma_from_optics`), or is set
   directly with ``psf_sigma_px``.
5. **Noise, in physical order.** photons -> **Poisson** (shot) -> **Gaussian**
   (read) -> **offset** (camera baseline). Doing it in this order is what makes
   the ``snr`` parameter mean something: the shot noise scales with the signal
   the way a real camera's does, so a 2x brighter comet is only sqrt(2)x better
   resolved, not 2x.

Nuisances that can be switched on: uniform or uneven illumination,
photobleaching, stage drift (linear and/or random walk), a dim lattice/seed
channel, and arbitrary comet density for crowding tests.

Determinism
-----------
Everything is driven by ``numpy.random.default_rng(seed)`` in a fixed order.
Same parameters plus same seed gives byte-identical pixels; ``test_synth.py``
asserts it with ``np.array_equal``.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
import pandas as pd
from scipy import ndimage

from .types import (
    POINT_COLUMNS,
    SCHEMA_GROUNDTRUTH,
    SEGMENT_COLUMNS,
    Calibration,
    GroundTruth,
    Movie,
    SourceMeta,
    _safe_whole_number,
)

__all__ = [
    "SimParams",
    "PRESETS",
    "psf_sigma_from_optics",
    "simulate",
    "simulate_with_clean",
    "simulate_tracks_only",
    "simulate_preset",
    "write_movie",
    "write_groundtruth",
    "read_groundtruth",
    "kymograph",
    "comet_profile_widths",
    "measured_snr",
]

#: Growth/shrink rates are clipped here so a pathological draw from the normal
#: distribution can never produce a zero-or-negative rate and hang the state
#: machine.
_MIN_RATE_UM_MIN = 0.1

#: Arclength sampling step for rendering, in pixels. The line source is drawn as
#: bilinearly-splatted point samples; 0.25 px is ~3x finer than the narrowest
#: PSF we support, so the discretisation is invisible after convolution.
_ARC_STEP_PX = 0.25

#: A comet is rendered out to this many decay constants behind the tip.
_COMET_TAILS = 5.0

_STATES = ("growth", "pause", "shrink")


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #


@dataclass
class SimParams:
    """Every knob of the simulator, in physical units.

    Defaults describe a plausible EB3-GFP TIRF/spinning-disk movie of an
    interphase mammalian cell: 107 nm pixels, 2 s frames, ~15 µm/min growth.
    Those numbers are the same regime the worked example in ``docs/CONTRACT.md``
    uses (``expected_step_px_at_20um_min = 6.2`` px at this calibration).
    """

    # --- acquisition -------------------------------------------------------
    n_frames: int = 100
    height_px: int = 256
    width_px: int = 256
    pixel_size_um: float = 0.107
    frame_interval_s: float = 2.0

    # --- microtubule population -------------------------------------------
    n_microtubules: int = 12
    seed_margin_px: float = 16.0
    #: Magnitude of the per-MT curvature, drawn uniformly from [-k, +k].
    #: 0 gives dead-straight microtubules; 0.05 rad/µm bends ~3 deg per µm.
    curvature_rad_per_um: float = 0.0
    #: Plus-end length at t=0 is drawn uniformly from this range (µm).
    initial_length_um: tuple[float, float] = (0.5, 4.0)
    #: Hard cap on polymer length. Acts like a cell boundary.
    max_length_um: float = 20.0
    #: When True, a plus end that reaches the edge of the field undergoes
    #: catastrophe (tagged ``end_cause="boundary"`` so validation can exclude
    #: these from a spontaneous-catastrophe-frequency estimate).
    boundary_catastrophe: bool = True
    #: Seconds of state machine discarded before frame 0, so the population
    #: starts in its stationary mix of states rather than all-growing.
    burn_in_s: float = 60.0

    # --- dynamic instability ----------------------------------------------
    growth_rate_um_min: float = 15.0
    growth_rate_sd_um_min: float = 4.0
    shrink_rate_um_min: float = 30.0
    shrink_rate_sd_um_min: float = 8.0
    catastrophe_freq_per_min: float = 1.2
    rescue_freq_per_min: float = 0.5
    #: growth -> pause. 0 disables pausing entirely (the in-vitro case).
    pause_freq_per_min: float = 0.0
    #: pause -> growth.
    resume_freq_per_min: float = 2.0
    #: pause -> shrink.
    pause_catastrophe_freq_per_min: float = 0.0
    #: Use a Gamma(shape, mean/shape) time-to-catastrophe instead of exponential.
    gamma_catastrophe: bool = False
    gamma_catastrophe_shape: float = 3.0

    # --- the comet and the optics -----------------------------------------
    #: Exponential decay constant of the EB profile rearward from the tip.
    comet_length_um: float = 0.8
    #: Explicit PSF sigma in px. None -> computed from na/wavelength/pixel size.
    psf_sigma_px: Optional[float] = None
    na: float = 1.45
    wavelength_nm: float = 520.0
    #: Dim signal along the whole polymer, as a fraction of the comet's peak
    #: line density. 0 = pure EB channel; ~0.05 mimics leaky tubulin signal.
    lattice_frac: float = 0.0
    #: Bright stabilised seed at the minus end (in-vitro GMPCPP seed).
    seed_len_um: float = 0.0
    seed_frac: float = 0.0
    #: Which point along the comet ``groundtruth.points.y_px/x_px`` reports.
    #: ``"peak"`` (default) is the maximum of the PSF-convolved intensity
    #: profile — the thing a detector's local maximum plus small-window centroid
    #: actually converges to, and therefore the only convention under which a
    #: 3 px match radius means what it looks like it means. ``"tip"`` is the
    #: true plus end (further forward by ~0.2 µm). ``"centroid"`` is the
    #: intensity-weighted centre of the whole comet, which lies ~one
    #: ``comet_length_um`` behind the tip and is *not* where a local detector
    #: puts its estimate. All three are always stored in the points table.
    gt_position: str = "peak"

    # --- camera and noise ---------------------------------------------------
    #: Target peak SNR at the centre of the field, defined as
    #: ``S / sqrt(S + B + sigma_read^2)`` in photoelectrons. The photon scale is
    #: solved from this, so sweeping ``snr`` sweeps a physically meaningful axis.
    snr: float = 8.0
    background_photons: float = 120.0
    read_noise_e: float = 2.0
    offset_adu: float = 100.0
    gain_adu_per_e: float = 1.0
    dtype: str = "uint16"
    #: 0 = flat field; 0.3 = corners are 30% dimmer than the centre. Applied to
    #: signal and background alike, because it is the excitation that is uneven.
    illumination_unevenness: float = 0.0
    #: Exponential photobleaching time constant, in frames. None = no bleaching.
    bleach_tau_frames: Optional[float] = None
    bleach_background: bool = False
    #: Constant stage drift (dy, dx) in px per frame.
    drift_px_per_frame: tuple[float, float] = (0.0, 0.0)
    #: Per-frame random-walk step sigma in px, added to the constant drift.
    drift_random_walk_px: float = 0.0

    #: Number of immobile, comet-sized bright puncta — the interferent that
    #: dominates live-cell movies and that no other parameter here produces.
    #:
    #: This exists because of a measured failure. Threshold selection assumed the
    #: background was noise-like, which is true of every other setting in this
    #: class; on a live-cell EB3 movie it is false, and the threshold came out
    #: 2x too permissive — 58% of the detection count survived depolymerising the
    #: microtubules being detected. That regime was only reproducible with
    #: non-redistributable files, so the code path that handles it had no test
    #: that runs on a fresh clone. These puncta make it reproducible from a seed.
    #:
    #: They are deliberately indistinguishable from comets by intensity and size.
    #: Only time separates them, which is the point: any detector that could
    #: reject them frame-by-frame would make this too easy a test.
    n_static_puncta: int = 0
    #: Median punctum brightness as a multiple of the reference comet peak.
    static_punctum_brightness: float = 1.0
    #: Log-normal sigma of the brightness spread. This is not decoration: with a
    #: single brightness, every punctum crosses out at the same threshold and the
    #: count-vs-threshold curve keeps a clean plateau, so the movie reproduces the
    #: *symptom* of a structured background (measured: 89% of detections immobile)
    #: without its *signature* (no plateau). Real clutter is a continuum from dim
    #: to bright, which is exactly why no threshold removes it. 0.8 spans roughly
    #: 0.2x-5x the median.
    static_punctum_brightness_spread: float = 0.8
    #: Amplitude of a static, multi-scale, heavy-tailed background texture, as a
    #: fraction of the reference comet peak. This is out-of-focus fluorescence:
    #: many structures at many depths, so power at many spatial scales and a
    #: log-normal rather than Gaussian intensity distribution.
    #:
    #: It is the ingredient that removes the plateau from the count-vs-threshold
    #: curve. Discrete puncta alone do not: they form a population with an upper
    #: edge, so a high enough threshold clears them and the curve flattens again.
    #: A heavy-tailed continuum has no upper edge, so every threshold peels off
    #: more maxima — which is why real cytoplasm has no knee to find.
    background_texture: float = 0.0
    #: Correlation length of the coarsest texture component, in px. The finer
    #: octaves are generated at sigma/2, sigma/4 ... down to the PSF scale.
    background_texture_sigma_px: float = 8.0

    seed: int = 0

    # --- bookkeeping -------------------------------------------------------
    def calibration(self) -> Calibration:
        return Calibration(
            pixel_size_um=self.pixel_size_um,
            frame_interval_s=self.frame_interval_s,
            source="metadata",
        )

    def resolved_psf_sigma_px(self) -> float:
        if self.psf_sigma_px is not None:
            return float(self.psf_sigma_px)
        return psf_sigma_from_optics(self.na, self.wavelength_nm, self.pixel_size_um)

    def total_duration_s(self) -> float:
        """Elapsed observation time from the first sample to the last.

        A movie sampled at ``0, dt, ..., (n_frames - 1) * dt`` contains
        ``n_frames - 1`` elapsed intervals. The state machine is simulated one
        additional interval internally so the final sample always has a state,
        but truth exposure and events are censored at this time.
        """
        return float(max(int(self.n_frames) - 1, 0)) * float(self.frame_interval_s)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable copy (tuples become lists)."""
        out = asdict(self)
        out["drift_px_per_frame"] = list(self.drift_px_per_frame)
        out["initial_length_um"] = list(self.initial_length_um)
        out["psf_sigma_px_resolved"] = self.resolved_psf_sigma_px()
        return out


def psf_sigma_from_optics(
    na: float, wavelength_nm: float, pixel_size_um: float
) -> float:
    """Gaussian PSF sigma in pixels for a widefield/TIRF emission PSF.

    Uses the standard Gaussian approximation to the Airy disk:
    ``FWHM = 0.51 * lambda / NA`` and ``sigma = FWHM / (2 * sqrt(2 ln 2))``,
    i.e. ``sigma = 0.216577... * lambda / NA``.

    The implementation retains the legacy coefficient 0.21664. It is 0.029%
    above, but is not the rounding of, the direct conversion; its original
    provenance has not been independently established. Preserving it keeps
    seeded synthetic movies and their empirical benchmark snapshots stable
    without a scientifically meaningful change to this approximate model.

    Note this is the *optical* sigma only. The renderer additionally splats
    samples bilinearly, which contributes roughly another 0.4 px of apparent
    width — the same thing a real camera's finite pixel does — so the width you
    would measure by fitting a Gaussian to the output is slightly larger than
    the value returned here.
    """
    if na <= 0 or wavelength_nm <= 0 or pixel_size_um <= 0:
        raise ValueError("na, wavelength_nm and pixel_size_um must be positive")
    sigma_um = 0.21664 * (wavelength_nm / 1000.0) / na
    return float(sigma_um / pixel_size_um)


# --------------------------------------------------------------------------- #
# Dynamic instability: a continuous-time state machine
# --------------------------------------------------------------------------- #


@dataclass
class _Episode:
    """One uninterrupted growth / pause / shrink stretch, in continuous time."""

    kind: str
    t0_s: float
    t1_s: float
    l0_um: float
    l1_um: float
    rate_um_min: float  # magnitude; 0 for pause
    end_cause: str

    def length_at(self, t_s: float) -> float:
        if self.t1_s <= self.t0_s:
            return self.l1_um
        f = (t_s - self.t0_s) / (self.t1_s - self.t0_s)
        f = min(max(f, 0.0), 1.0)
        return self.l0_um + f * (self.l1_um - self.l0_um)


def _draw_exponential_s(rng: np.random.Generator, freq_per_min: float) -> float:
    """Waiting time in seconds for a Poisson process of the given frequency."""
    if freq_per_min <= 0:
        return math.inf
    return float(rng.exponential(60.0 / freq_per_min))


def _draw_catastrophe_s(p: SimParams, rng: np.random.Generator) -> float:
    """Time-to-catastrophe in seconds.

    Exponential by default. With ``gamma_catastrophe`` the waiting time is
    ``Gamma(k, mean/k)`` — same mean, but a peaked rather than monotone density.
    This is the multi-step-catastrophe picture (Odde, Cassimeris & Buettner,
    *Biophys. J.* **69**, 796 (1995); Gardner et al., *Cell* **147**, 1092
    (2011)) and it matters here because an estimator that assumes memoryless
    catastrophe still recovers the correct *frequency* (events per unit growth
    time) but not the correct *distribution*.
    """
    if p.catastrophe_freq_per_min <= 0:
        return math.inf
    mean_s = 60.0 / p.catastrophe_freq_per_min
    if not p.gamma_catastrophe:
        return float(rng.exponential(mean_s))
    k = max(float(p.gamma_catastrophe_shape), 1e-3)
    return float(rng.gamma(k, mean_s / k))


def _simulate_episodes(
    p: SimParams,
    rng: np.random.Generator,
    duration_s: float,
    cap_um: float,
    cap_cause: str,
    initial_length_um: float,
    initial_state: str,
) -> list[_Episode]:
    """Run the state machine for ``duration_s`` seconds.

    Competing risks are handled by drawing one waiting time per possible
    transition and taking the minimum, which is exact for independent
    exponential clocks and is the standard construction for a semi-Markov
    process when one clock (the Gamma catastrophe) is non-exponential.
    """
    episodes: list[_Episode] = []
    t = 0.0
    length = float(min(initial_length_um, cap_um))
    state = initial_state
    guard = 0
    max_episodes = 200_000

    while t < duration_s - 1e-9 and guard < max_episodes:
        guard += 1
        remaining = duration_s - t

        if state == "growth":
            rate = max(
                _MIN_RATE_UM_MIN,
                float(rng.normal(p.growth_rate_um_min, p.growth_rate_sd_um_min)),
            )
            dt_cat = _draw_catastrophe_s(p, rng)
            dt_pause = _draw_exponential_s(rng, p.pause_freq_per_min)
            # Already at the cap: catastrophe immediately rather than rendering
            # a stationary "growing" comet parked against the field edge.
            dt_cap = 0.0 if length >= cap_um else (cap_um - length) / rate * 60.0
            options = (
                (dt_cat, "catastrophe", "shrink"),
                (dt_pause, "pause", "pause"),
                (dt_cap, cap_cause, "shrink"),
                (remaining, "truncated", "growth"),
            )
            dt, cause, nxt = min(options, key=lambda o: o[0])
            new_length = min(cap_um, length + rate * dt / 60.0)
            episodes.append(
                _Episode("growth", t, t + dt, length, new_length, rate, cause)
            )

        elif state == "shrink":
            rate = max(
                _MIN_RATE_UM_MIN,
                float(rng.normal(p.shrink_rate_um_min, p.shrink_rate_sd_um_min)),
            )
            dt_res = _draw_exponential_s(rng, p.rescue_freq_per_min)
            dt_zero = length / rate * 60.0
            options = (
                (dt_res, "rescue", "growth"),
                (dt_zero, "depolymerised", "growth"),
                (remaining, "truncated", "shrink"),
            )
            dt, cause, nxt = min(options, key=lambda o: o[0])
            new_length = max(0.0, length - rate * dt / 60.0)
            episodes.append(
                _Episode("shrink", t, t + dt, length, new_length, rate, cause)
            )

        else:  # pause
            dt_res = _draw_exponential_s(rng, p.resume_freq_per_min)
            dt_cat = _draw_exponential_s(rng, p.pause_catastrophe_freq_per_min)
            options = (
                (dt_res, "resume", "growth"),
                (dt_cat, "catastrophe", "shrink"),
                (remaining, "truncated", "pause"),
            )
            dt, cause, nxt = min(options, key=lambda o: o[0])
            episodes.append(_Episode("pause", t, t + dt, length, length, 0.0, cause))
            new_length = length

        t += dt
        length = new_length
        state = nxt

    return episodes


def _clip_burn_in(episodes: list[_Episode], burn_in_s: float) -> list[_Episode]:
    """Shift time so frame 0 is at t=0, dropping everything before it.

    The episode straddling t=0 is kept but truncated, with its starting length
    interpolated. It is a left-censored observation: we never count its *start*
    as an event, only its end, which keeps ``n_events / exposure_time`` an
    unbiased rate estimator.
    """
    if burn_in_s <= 0:
        return episodes
    out: list[_Episode] = []
    for ep in episodes:
        if ep.t1_s <= burn_in_s:
            continue
        if ep.t0_s < burn_in_s:
            l0 = ep.length_at(burn_in_s)
            out.append(
                _Episode(ep.kind, 0.0, ep.t1_s - burn_in_s, l0, ep.l1_um,
                         ep.rate_um_min, ep.end_cause)
            )
        else:
            out.append(
                _Episode(ep.kind, ep.t0_s - burn_in_s, ep.t1_s - burn_in_s,
                         ep.l0_um, ep.l1_um, ep.rate_um_min, ep.end_cause)
            )
    return out


def _clip_episode_to_observation(
    ep: _Episode, observation_end_s: float
) -> Optional[_Episode]:
    """Return the portion of an episode inside ``[0, observation_end_s]``.

    The episode containing the final sample is right-censored: its exposure up
    to that sample counts, but an event after the sample does not. A zero-length
    episode at the final sample is retained for state bookkeeping while adding
    no exposure.
    """
    end = max(float(observation_end_s), 0.0)
    eps = 1e-9
    if ep.t1_s < -eps or ep.t0_s > end + eps:
        return None
    t0 = max(float(ep.t0_s), 0.0)
    t1 = min(float(ep.t1_s), end)
    if t1 < t0 - eps:
        return None
    t1 = max(t1, t0)
    ended_in_window = ep.t1_s <= end + eps
    return _Episode(
        kind=ep.kind,
        t0_s=t0,
        t1_s=t1,
        l0_um=ep.length_at(t0),
        l1_um=ep.length_at(t1),
        rate_um_min=ep.rate_um_min,
        end_cause=ep.end_cause if ended_in_window else "truncated",
    )


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #


def _arc_positions(
    y0_px: float,
    x0_px: float,
    theta0: float,
    kappa_rad_per_um: float,
    s_um: np.ndarray,
    pixel_size_um: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Position in pixels at arclength ``s_um`` along a constant-curvature arc.

    The tangent turns at a constant rate: ``theta(s) = theta0 + kappa * s``.
    Integrating gives a circular arc; ``kappa -> 0`` degenerates to a straight
    line, which is handled separately to avoid 0/0.
    """
    s_um = np.asarray(s_um, dtype=np.float64)
    if abs(kappa_rad_per_um) < 1e-9:
        dy_um = np.sin(theta0) * s_um
        dx_um = np.cos(theta0) * s_um
    else:
        th = theta0 + kappa_rad_per_um * s_um
        dx_um = (np.sin(th) - np.sin(theta0)) / kappa_rad_per_um
        dy_um = (np.cos(theta0) - np.cos(th)) / kappa_rad_per_um
    return y0_px + dy_um / pixel_size_um, x0_px + dx_um / pixel_size_um


@dataclass
class _MT:
    """Static description of one microtubule: its seed and its fixed path."""

    track_id: int
    y0_px: float
    x0_px: float
    theta0: float
    kappa_rad_per_um: float
    cap_um: float
    cap_cause: str
    episodes: list[_Episode] = field(default_factory=list)
    #: Cached episode start times, so the per-frame lookup is a binary search
    #: rather than a list rebuild.
    starts_s: np.ndarray = field(default_factory=lambda: np.zeros(0))

    def positions(self, s_um: np.ndarray, pixel_size_um: float):
        return _arc_positions(
            self.y0_px, self.x0_px, self.theta0, self.kappa_rad_per_um,
            s_um, pixel_size_um,
        )

    def episode_at(self, t_s: float) -> Optional[_Episode]:
        """The episode containing time ``t_s`` (half-open, last one inclusive)."""
        if not self.episodes:
            return None
        i = int(np.searchsorted(self.starts_s, t_s, side="right")) - 1
        return self.episodes[min(max(i, 0), len(self.episodes) - 1)]


def _exit_arclength_um(
    y0_px: float,
    x0_px: float,
    theta0: float,
    kappa: float,
    p: SimParams,
    margin_px: float = 3.0,
) -> float:
    """First arclength at which the path leaves the field of view.

    The path is fixed in space, so this is a property of the microtubule and is
    computed once rather than per frame.
    """
    step_um = _ARC_STEP_PX * p.pixel_size_um * 4.0
    s = np.arange(0.0, p.max_length_um + step_um, step_um)
    ys, xs = _arc_positions(y0_px, x0_px, theta0, kappa, s, p.pixel_size_um)
    inside = (
        (ys >= -margin_px)
        & (ys <= p.height_px - 1 + margin_px)
        & (xs >= -margin_px)
        & (xs <= p.width_px - 1 + margin_px)
    )
    if inside.all():
        return float(p.max_length_um)
    first_out = int(np.argmin(inside))
    return float(s[max(first_out - 1, 0)])


def _build_microtubules(p: SimParams, rng: np.random.Generator) -> list[_MT]:
    """Seed positions, orientations, curvature and the full episode list."""
    mts: list[_MT] = []
    m = float(p.seed_margin_px)
    for i in range(int(p.n_microtubules)):
        y0 = float(rng.uniform(m, max(m + 1.0, p.height_px - 1 - m)))
        x0 = float(rng.uniform(m, max(m + 1.0, p.width_px - 1 - m)))
        theta0 = float(rng.uniform(0.0, 2.0 * math.pi))
        kappa = (
            float(rng.uniform(-p.curvature_rad_per_um, p.curvature_rad_per_um))
            if p.curvature_rad_per_um > 0
            else 0.0
        )

        cap_um, cap_cause = float(p.max_length_um), "max_length"
        if p.boundary_catastrophe:
            s_exit = _exit_arclength_um(y0, x0, theta0, kappa, p)
            if s_exit < cap_um:
                cap_um, cap_cause = s_exit, "boundary"
        cap_um = max(cap_um, 0.25)

        lo, hi = p.initial_length_um
        init_len = float(rng.uniform(lo, hi))
        init_state = _STATES[int(rng.integers(0, 3))] if p.pause_freq_per_min > 0 \
            else ("growth" if rng.random() < 0.5 else "shrink")

        episodes = _simulate_episodes(
            p, rng,
            # Simulate beyond the last sample so ``episode_at(last_t)`` is
            # always defined. Scientific truth is clipped back to
            # ``p.total_duration_s()`` by the table/summary builders.
            duration_s=(
                p.total_duration_s()
                + max(float(p.frame_interval_s), 1e-9)
                + max(p.burn_in_s, 0.0)
            ),
            cap_um=cap_um, cap_cause=cap_cause,
            initial_length_um=init_len, initial_state=init_state,
        )
        episodes = _clip_burn_in(episodes, max(p.burn_in_s, 0.0))
        starts = np.array([ep.t0_s for ep in episodes], dtype=np.float64)
        mts.append(_MT(i, y0, x0, theta0, kappa, cap_um, cap_cause, episodes, starts))
    return mts


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #


def _comet_samples(
    mt: _MT, s_tip_um: float, p: SimParams
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Point samples of the EB profile: (y_px, x_px, weight).

    The pre-optics line density is ``exp(-d / comet_length_um)`` for distance
    ``d >= 0`` behind the plus end and 0 ahead of it. Truncated at the minus end
    when the polymer is shorter than the comet, which is exactly what a short
    microtubule looks like.
    """
    step_um = _ARC_STEP_PX * p.pixel_size_um
    d_max = min(_COMET_TAILS * p.comet_length_um, max(s_tip_um, step_um))
    d = np.arange(0.0, d_max + step_um, step_um)
    d = d[d <= s_tip_um + 1e-12]
    if d.size == 0:
        d = np.zeros(1)
    w = np.exp(-d / max(p.comet_length_um, 1e-6)) * step_um / p.pixel_size_um
    ys, xs = mt.positions(s_tip_um - d, p.pixel_size_um)
    return ys, xs, w


def _axis_peak_offset_um(s_tip_um: float, p: SimParams) -> float:
    """Distance behind the plus end at which the imaged comet peaks, in µm.

    The pre-optics profile is ``exp(-d/lambda)`` for ``0 <= d <= min(5 lambda,
    s_tip)`` behind the tip and zero ahead of it. Convolving that step with the
    PSF moves the maximum a short way *behind* the tip — this function finds
    where, by evaluating the 1-D convolution on the same grid the renderer uses
    and refining the argmax with a parabola. For a fully-developed comet the
    answer is a constant; for a comet shorter than the PSF is wide it is not,
    which is why it is recomputed rather than hard-coded.
    """
    lam = max(p.comet_length_um, 1e-6)
    sigma_um = max(p.resolved_psf_sigma_px() * p.pixel_size_um, 1e-9)
    step = _ARC_STEP_PX * p.pixel_size_um
    d_max = min(_COMET_TAILS * lam, max(s_tip_um, step))

    reach = 4.0 * sigma_um
    u = np.arange(-d_max - reach, reach + step, step)  # u > 0 is ahead of the tip
    src = np.where((u <= 0.0) & (u >= -d_max), np.exp(u / lam), 0.0)
    k_half = max(int(math.ceil(reach / step)), 1)
    ku = np.arange(-k_half, k_half + 1) * step
    kern = np.exp(-0.5 * (ku / sigma_um) ** 2)
    kern /= kern.sum()
    prof = np.convolve(src, kern, mode="same")

    i = int(np.argmax(prof))
    delta = 0.0
    if 0 < i < prof.size - 1:
        y0, y1, y2 = prof[i - 1], prof[i], prof[i + 1]
        denom = y0 - 2.0 * y1 + y2
        if denom != 0:
            delta = 0.5 * (y0 - y2) / denom
    return float(max(0.0, -(u[i] + delta * step)))


def _line_samples(
    mt: _MT, s_from_um: float, s_to_um: float, weight: float, p: SimParams
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Uniform-density samples along a stretch of lattice."""
    step_um = _ARC_STEP_PX * p.pixel_size_um
    if s_to_um <= s_from_um:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    s = np.arange(s_from_um, s_to_um + step_um, step_um)
    s = s[s <= s_to_um + 1e-12]
    ys, xs = mt.positions(s, p.pixel_size_um)
    w = np.full(s.shape, weight * step_um / p.pixel_size_um)
    return ys, xs, w


def _splat(img: np.ndarray, ys: np.ndarray, xs: np.ndarray, ws: np.ndarray) -> None:
    """Bilinear accumulation of weighted point samples into ``img`` (in place)."""
    if ys.size == 0:
        return
    h, w = img.shape
    y0 = np.floor(ys).astype(np.int64)
    x0 = np.floor(xs).astype(np.int64)
    fy = ys - y0
    fx = xs - x0
    acc = np.zeros(h * w, dtype=np.float64)
    for dy, wy in ((0, 1.0 - fy), (1, fy)):
        yy = y0 + dy
        for dx, wx in ((0, 1.0 - fx), (1, fx)):
            xx = x0 + dx
            m = (yy >= 0) & (yy < h) & (xx >= 0) & (xx < w)
            if not m.any():
                continue
            acc += np.bincount(
                (yy[m] * w + xx[m]), weights=(ws * wy * wx)[m], minlength=h * w
            )
    img += acc.reshape(h, w)


def _unit_delta_peak(sigma: float) -> float:
    """Peak value of a unit point source after the PSF filter, on the pixel grid.

    Averaged over sub-pixel phases for the same reason
    :func:`_reference_comet_peak` is: a source centred on a pixel samples its own
    maximum, one centred between pixels does not.
    """
    pad = int(math.ceil(6.0 * sigma)) + 4
    side = 2 * pad + 2
    peaks: list[float] = []
    for oy in (0.0, 0.5):
        for ox in (0.0, 0.5):
            patch = np.zeros((side, side), dtype=np.float64)
            _splat(patch, np.array([pad + oy]), np.array([pad + ox]), np.array([1.0]))
            peaks.append(float(ndimage.gaussian_filter(patch, sigma, mode="constant").max()))
    return float(np.mean(peaks))


def _reference_comet_peak(p: SimParams) -> float:
    """Peak pixel value of a canonical, isolated, fully-grown comet.

    Used to convert the abstract render units into photons for a requested SNR.
    Rendered with the *same* sampling and PSF as the real movie, so the
    calibration does not depend on which microtubules the random draw produced.

    Averaged over four sub-pixel phases and three orientations, because a line
    that happens to lie along a pixel row peaks a few percent higher than one
    lying between rows. Averaging makes the realised SNR of a randomly-oriented
    comet centre on the requested value instead of sitting at the optimistic end.
    """
    sigma = p.resolved_psf_sigma_px()
    pad = int(math.ceil(6.0 * sigma)) + 6
    s_tip = _COMET_TAILS * p.comet_length_um
    length_px = s_tip / p.pixel_size_um
    side = int(math.ceil(length_px)) + 2 * pad
    peaks: list[float] = []
    for theta in (0.0, math.pi / 8.0, math.pi / 4.0):
        for off in (0.0, 0.25, 0.5, 0.75):
            patch = np.zeros((side, side), dtype=np.float64)
            ref = _MT(-1, pad + off, float(pad), theta, 0.0, 1e6, "max_length", [])
            ys, xs, ws = _comet_samples(ref, s_tip, p)
            _splat(patch, ys, xs, ws)
            patch = ndimage.gaussian_filter(patch, sigma, mode="constant")
            peaks.append(float(patch.max()))
    return float(np.mean(peaks))


def _photon_scale(p: SimParams, ref_peak: Optional[float] = None) -> float:
    """Render-units-to-photoelectrons factor that realises ``p.snr``.

    SNR is the peak signal-to-noise ratio in photoelectrons,

        SNR = S / sqrt(S + B + sigma_read^2)

    with ``S`` the peak signal above background, ``B`` the background level and
    ``sigma_read`` the read noise. Solving the quadratic for ``S``:

        S = [ SNR^2 + sqrt(SNR^4 + 4 SNR^2 (B + sigma_read^2)) ] / 2

    This is the definition used throughout the single-particle-tracking
    benchmarking literature (e.g. Chenouard et al., *Nat. Methods* **11**, 281
    (2014), supplementary "SNR" definition), and is why sweeping ``snr`` sweeps
    something a reader can compare against their own microscope.
    """
    if p.snr <= 0:
        return 0.0
    b = float(p.background_photons) + float(p.read_noise_e) ** 2
    snr2 = float(p.snr) ** 2
    s_peak = 0.5 * (snr2 + math.sqrt(snr2 * snr2 + 4.0 * snr2 * b))
    ref = _reference_comet_peak(p) if ref_peak is None else float(ref_peak)
    if ref <= 0:
        return 0.0
    return s_peak / ref


def _illumination_field(p: SimParams) -> np.ndarray:
    """Multiplicative excitation profile, 1.0 at the centre."""
    if p.illumination_unevenness <= 0:
        return np.ones((p.height_px, p.width_px), dtype=np.float64)
    yy, xx = np.mgrid[0 : p.height_px, 0 : p.width_px].astype(np.float64)
    cy, cx = (p.height_px - 1) / 2.0, (p.width_px - 1) / 2.0
    r2 = (yy - cy) ** 2 + (xx - cx) ** 2
    sigma = 0.6 * max(p.height_px, p.width_px)
    prof = np.exp(-r2 / (2.0 * sigma**2))
    prof = (prof - prof.min()) / max(prof.max() - prof.min(), 1e-12)
    return 1.0 - float(p.illumination_unevenness) * (1.0 - prof)


def _drift_trajectory(p: SimParams, rng: np.random.Generator) -> np.ndarray:
    """(T, 2) cumulative stage offset in px, as [dy, dx] per frame."""
    t = np.arange(p.n_frames, dtype=np.float64)[:, None]
    drift = t * np.asarray(p.drift_px_per_frame, dtype=np.float64)[None, :]
    if p.drift_random_walk_px > 0:
        steps = rng.normal(0.0, p.drift_random_walk_px, size=(p.n_frames, 2))
        steps[0] = 0.0
        drift = drift + np.cumsum(steps, axis=0)
    return drift


# --------------------------------------------------------------------------- #
# Ground-truth tables
# --------------------------------------------------------------------------- #


#: Extra columns ``mtrack.synth`` adds to the standard segment table.
#: ``start_length_um``/``end_length_um`` are absolute polymer lengths, so the
#: complete length-versus-time trajectory — shrinkage included — can be
#: reconstructed from this table alone. ``length_um`` (the contract column) is
#: the unsigned *change* in length, which cannot do that on its own.
_SEGMENT_EXTRAS = (
    "end_cause", "episode_index", "comet_track_id",
    "start_length_um", "end_length_um", "t0_s", "t1_s",
)


def _episode_frames(ep: _Episode, p: SimParams) -> tuple[int, int]:
    """Frame range covered by an episode, on the half-open interval [t0, t1).

    Half-open matters: an episode boundary that lands exactly on a frame time
    must belong to exactly one of the two episodes, or a frame gets two states
    and two ground-truth points.
    """
    dt = p.frame_interval_s
    f0 = max(int(math.ceil(ep.t0_s / dt - 1e-9)), 0)
    f1 = min(int(math.ceil(ep.t1_s / dt - 1e-9)) - 1, p.n_frames - 1)
    return f0, f1


def _segments_table(
    mts: Sequence[_MT],
    p: SimParams,
    comet_ids: Optional[dict[tuple[int, int], int]] = None,
) -> pd.DataFrame:
    """The true dynamic-instability table.

    ``track_id`` here is the **microtubule** id, because a growth/pause/shrink
    trace is a property of a polymer and a depolymerising microtubule has no
    comet to belong to. ``comet_track_id`` cross-references the comet track in
    ``GroundTruth.points`` for growth episodes, and is -1 otherwise. See the
    module docstring of ``mtrack.validate`` and ``docs/VALIDATION.md`` for why
    the two identities differ.

    ``end_cause`` records *why* the episode ended, which is what lets validation
    separate spontaneous catastrophes from ones forced by the edge of the field
    or by the end of the movie. ``r2`` is exactly 1.0 because the truth really
    is piecewise linear.

    Episodes that cover no sample are omitted: nothing could see them, so
    demanding that a tracker find them would be dishonest. The right-censored
    state at the final sample is retained even when its observed duration is
    zero. Continuous-time totals within the first-to-last-sample interval live
    in ``GroundTruth.params["truth_dynamics"]``.
    """
    comet_ids = comet_ids or {}
    rows: list[dict[str, Any]] = []
    observation_end_s = p.total_duration_s()
    for mt in mts:
        idx = 0
        for ei, ep in enumerate(mt.episodes):
            observed = _clip_episode_to_observation(ep, observation_end_s)
            if observed is None:
                continue
            f0, f1 = _episode_frames(observed, p)
            # Episode frame ranges are normally half-open, but the
            # right-censored episode contains the final observed sample.  A
            # clipped zero-duration episode is also meaningful when a state
            # transition lands exactly on that sample.
            if (
                observed.end_cause == "truncated"
                and math.isclose(observed.t1_s, observation_end_s, abs_tol=1e-9)
            ):
                f1 = p.n_frames - 1
            if f1 < f0:
                continue  # sub-frame episode: invisible at this sampling rate
            rows.append(
                {
                    "track_id": mt.track_id,
                    "segment_index": idx,
                    "kind": observed.kind,
                    "start_frame": f0,
                    "end_frame": f1,
                    "duration_s": observed.t1_s - observed.t0_s,
                    "length_um": abs(observed.l1_um - observed.l0_um),
                    "speed_um_min": observed.rate_um_min,
                    "r2": 1.0,
                    "end_cause": observed.end_cause,
                    "episode_index": ei,
                    "comet_track_id": comet_ids.get((mt.track_id, ei), -1),
                    "start_length_um": observed.l0_um,
                    "end_length_um": observed.l1_um,
                    "t0_s": observed.t0_s,
                    "t1_s": observed.t1_s,
                }
            )
            idx += 1
    cols = list(SEGMENT_COLUMNS) + list(_SEGMENT_EXTRAS)
    if not rows:
        return pd.DataFrame(
            {
                c: pd.Series(dtype="object" if c in ("kind", "end_cause") else "float64")
                for c in cols
            }
        )
    return pd.DataFrame(rows)[cols]


def _dynamics_truth(mts: Sequence[_MT], p: SimParams) -> dict[str, Any]:
    """Exact continuous-time dynamics truth, computed from every episode.

    This exists because ``GroundTruth.segments`` deliberately contains only
    episodes that cover at least one sampled frame — a between-frame episode is
    invisible to any tracker and it would be dishonest to demand one be found.
    But dropping those rows removes an *event* while removing almost no
    *exposure time*, which biases a frequency computed from the table low by a
    few percent. So continuous-time truth within the observed first-to-last
    sample interval lives here, and
    ``mtrack.validate`` compares a tracker's biology against these numbers.

    Frequencies are maximum-likelihood rates, ``events / exposure time``, with
    episodes running past the end of the movie treated as right-censored: their
    time counts, their (unobserved) terminating event does not.
    """
    rates = {"growth": [], "shrink": []}
    times = {"growth": 0.0, "shrink": 0.0, "pause": 0.0}
    lengths = {"growth": 0.0, "shrink": 0.0}
    durations = {"growth": [], "shrink": [], "pause": []}
    causes: dict[str, int] = {}
    n_growth_terminated = 0
    n_border_terminated = 0
    # Full 3x3 transition counts, rows = FROM state, per docs/CONTRACT.md.
    transitions = {a: {b: 0 for b in _STATES} for a in _STATES}

    observation_end_s = p.total_duration_s()
    for mt in mts:
        for ep, nxt in zip(mt.episodes, mt.episodes[1:]):
            # An event at the left boundary is already present when observation
            # starts and is therefore left-censored, not observed.
            if 1e-9 < ep.t1_s <= observation_end_s + 1e-9:
                transitions[ep.kind][nxt.kind] += 1
        for raw_ep in mt.episodes:
            ep = _clip_episode_to_observation(raw_ep, observation_end_s)
            if ep is None:
                continue
            dur = max(ep.t1_s - ep.t0_s, 0.0)
            if dur <= 1e-12:
                # The state at a lone/final sample belongs in the segment table
                # for point bookkeeping, but contributes neither an observed
                # episode nor a rate sample without positive exposure.
                continue
            times[ep.kind] += dur
            durations[ep.kind].append(dur)
            causes[f"{ep.kind}:{ep.end_cause}"] = (
                causes.get(f"{ep.kind}:{ep.end_cause}", 0) + 1
            )
            if ep.kind in rates:
                rates[ep.kind].append(ep.rate_um_min)
                lengths[ep.kind] += abs(ep.l1_um - ep.l0_um)
            if ep.kind == "growth" and ep.end_cause != "truncated":
                n_growth_terminated += 1
                if ep.end_cause in ("boundary", "max_length"):
                    n_border_terminated += 1

    def _stats(vals: list[float]) -> dict[str, float]:
        # `sd` is the sample sd of the episodes this movie realised, the same
        # estimator the pipeline reports. One episode has no measured spread,
        # so it is NaN there rather than 0.
        a = np.asarray(vals, dtype=np.float64)
        if a.size == 0:
            return {"mean": float("nan"), "sd": float("nan"),
                    "median": float("nan"), "n": 0}
        return {
            "mean": float(a.mean()),
            "sd": float(a.std(ddof=1)) if a.size > 1 else float("nan"),
            "median": float(np.median(a)),
            "n": int(a.size),
        }

    g_min = times["growth"] / 60.0
    s_min = times["shrink"] / 60.0
    total_min = sum(times.values()) / 60.0
    n_cat = causes.get("growth:catastrophe", 0)
    n_res = causes.get("shrink:rescue", 0)

    def _rate(n: int, exposure_min: float) -> Optional[float]:
        return float(n / exposure_min) if exposure_min > 0 else None

    return {
        "growth_rate_um_min": _stats(rates["growth"]),
        "shrink_rate_um_min": _stats(rates["shrink"]),
        "growth_duration_s": _stats(durations["growth"]),
        "shrink_duration_s": _stats(durations["shrink"]),
        "growth_time_min": g_min,
        "shrink_time_min": s_min,
        "pause_time_min": times["pause"] / 60.0,
        "growth_length_um": lengths["growth"],
        "shrink_length_um": lengths["shrink"],
        # Spontaneous catastrophe only: excludes ends forced by the edge of the
        # field or by the length cap. This is the parameter that went in.
        "catastrophe_freq_per_min": _rate(n_cat, g_min),
        "catastrophe_freq_per_um": (
            float(n_cat / lengths["growth"]) if lengths["growth"] > 0 else None
        ),
        "rescue_freq_per_min": _rate(n_res, s_min),
        # What a comet tracker can actually measure: the rate at which comets
        # vanish, for any reason at all. Always >= the true catastrophe
        # frequency. See docs/VALIDATION.md.
        "growth_termination_freq_per_min": _rate(n_growth_terminated, g_min),
        # Growth terminations excluding those forced by the edge of the field
        # or the length cap — the truth behind the contract's
        # `excluding_border_terminations`. That population is
        # catastrophe-enriched, so dropping it biases f_cat down; here the exact
        # size of that bias is known.
        "growth_termination_freq_excluding_border_per_min": _rate(
            n_growth_terminated - n_border_terminated, g_min
        ),
        "n_border_terminations": int(n_border_terminated),
        # Ratio the contract's `calibration_ratio` field is meant to carry: how
        # much a comet-disappearance count overstates true catastrophe. Valid
        # only for THIS acquisition's optics, density and tracker — see the note
        # in docs/CONTRACT.md against publishing it as a universal factor.
        "termination_over_catastrophe_ratio": (
            float(n_growth_terminated / n_cat) if n_cat > 0 else None
        ),
        # Rows are the FROM state, matching docs/CONTRACT.md `transition_counts`.
        "transition_counts": transitions,
        "percent_time": (
            {k: 100.0 * v / sum(times.values()) for k, v in times.items()}
            if sum(times.values()) > 0
            else {k: float("nan") for k in times}
        ),
        "dynamicity_um_min": (
            float((lengths["growth"] + lengths["shrink"]) / total_min)
            if total_min > 0
            else None
        ),
        "n_episodes": {k: len(v) for k, v in durations.items()},
        "end_causes": causes,
        # Full samples, so a KS test against the estimated distribution is
        # possible rather than just a comparison of moments.
        "growth_rates_um_min": [float(v) for v in rates["growth"]],
        "growth_durations_s": [float(v) for v in durations["growth"]],
    }


#: Extra columns ``mtrack.synth`` adds to the standard point table.
_POINT_EXTRAS = (
    "mt_id", "episode_index", "peak_y_px", "peak_x_px", "centroid_y_px",
    "centroid_x_px", "tip_y_px", "tip_x_px", "length_um", "speed_um_min", "state",
)


def _empty_points() -> pd.DataFrame:
    int_cols = ("track_id", "frame", "det_id", "mt_id", "episode_index")
    cols: dict[str, pd.Series] = {}
    for c in list(POINT_COLUMNS) + list(_POINT_EXTRAS):
        if c in int_cols:
            cols[c] = pd.Series(dtype="int64")
        elif c == "gap":
            cols[c] = pd.Series(dtype="bool")
        elif c == "state":
            cols[c] = pd.Series(dtype="object")
        else:
            cols[c] = pd.Series(dtype="float64")
    return pd.DataFrame(cols)


# --------------------------------------------------------------------------- #
# The simulator
# --------------------------------------------------------------------------- #


def _sim_finite_number(value: Any, field: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{field} must be a finite number; got {value!r}")
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite number; got {value!r}") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{field} must be a finite number; got {value!r}")
    return numeric


def _validate_sim_params(params: SimParams) -> None:
    """Reject malformed physical controls before simulation or allocation."""
    integer_minima = {
        "n_frames": 1,
        "height_px": 4,
        "width_px": 4,
        "n_microtubules": 0,
        "n_static_puncta": 0,
        "seed": 0,
    }
    for parameter_name, minimum in integer_minima.items():
        value = _safe_whole_number(
            getattr(params, parameter_name), parameter_name
        )
        if value < minimum:
            if parameter_name in {"n_frames", "height_px", "width_px"}:
                raise ValueError("movie must be at least 1 frame of 4x4 px")
            raise ValueError(f"{parameter_name} must be at least {minimum}")

    positive = (
        "pixel_size_um",
        "frame_interval_s",
        "max_length_um",
        "growth_rate_um_min",
        "shrink_rate_um_min",
        "gamma_catastrophe_shape",
        "comet_length_um",
        "na",
        "wavelength_nm",
        "snr",
        "gain_adu_per_e",
        "static_punctum_brightness",
        "background_texture_sigma_px",
    )
    for parameter_name in positive:
        value = _sim_finite_number(
            getattr(params, parameter_name), parameter_name
        )
        if value <= 0:
            raise ValueError(
                f"{parameter_name} must be a positive finite number"
            )

    nonnegative = (
        "seed_margin_px",
        "burn_in_s",
        "growth_rate_sd_um_min",
        "shrink_rate_sd_um_min",
        "catastrophe_freq_per_min",
        "rescue_freq_per_min",
        "pause_freq_per_min",
        "resume_freq_per_min",
        "pause_catastrophe_freq_per_min",
        "lattice_frac",
        "seed_len_um",
        "seed_frac",
        "background_photons",
        "read_noise_e",
        "illumination_unevenness",
        "drift_random_walk_px",
        "static_punctum_brightness_spread",
        "background_texture",
    )
    for parameter_name in nonnegative:
        value = _sim_finite_number(
            getattr(params, parameter_name), parameter_name
        )
        if value < 0:
            raise ValueError(
                f"{parameter_name} must be a nonnegative finite number"
            )

    for parameter_name in ("curvature_rad_per_um", "offset_adu"):
        _sim_finite_number(
            getattr(params, parameter_name), parameter_name
        )
    if params.psf_sigma_px is not None and _sim_finite_number(
        params.psf_sigma_px, "psf_sigma_px"
    ) <= 0:
        raise ValueError("psf_sigma_px must be a positive finite number or None")
    if params.bleach_tau_frames is not None and _sim_finite_number(
        params.bleach_tau_frames, "bleach_tau_frames"
    ) <= 0:
        raise ValueError("bleach_tau_frames must be a positive finite number or None")

    initial = params.initial_length_um
    if not isinstance(initial, (tuple, list)) or len(initial) != 2:
        raise ValueError("initial_length_um must be a two-item numeric range")
    initial_low = _sim_finite_number(initial[0], "initial_length_um[0]")
    initial_high = _sim_finite_number(initial[1], "initial_length_um[1]")
    if initial_low < 0 or initial_high < initial_low:
        raise ValueError(
            "initial_length_um must be an ordered nonnegative numeric range"
        )

    drift = params.drift_px_per_frame
    if not isinstance(drift, (tuple, list)) or len(drift) != 2:
        raise ValueError("drift_px_per_frame must contain exactly (dy, dx)")
    _sim_finite_number(drift[0], "drift_px_per_frame[0]")
    _sim_finite_number(drift[1], "drift_px_per_frame[1]")

    for parameter_name in (
        "boundary_catastrophe",
        "gamma_catastrophe",
        "bleach_background",
    ):
        if not isinstance(getattr(params, parameter_name), (bool, np.bool_)):
            raise ValueError(f"{parameter_name} must be boolean")
    if params.gt_position not in {"peak", "centroid", "tip"}:
        raise ValueError(
            "gt_position must be 'peak', 'centroid' or 'tip'; "
            f"got {params.gt_position!r}"
        )
    try:
        dtype = np.dtype(params.dtype)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"dtype must be a real numeric numpy dtype; got {params.dtype!r}") from exc
    if not (
        np.issubdtype(dtype, np.integer) or np.issubdtype(dtype, np.floating)
    ):
        raise ValueError(f"dtype must be a real numeric numpy dtype; got {params.dtype!r}")


def _resolve_params(params: Optional[SimParams], overrides: dict[str, Any]) -> SimParams:
    base = params if params is not None else SimParams()
    if overrides:
        unknown = set(overrides) - {f.name for f in _dataclass_fields(SimParams)}
        if unknown:
            raise TypeError(f"unknown simulate() parameters: {sorted(unknown)}")
        base = replace(base, **overrides)
    _validate_sim_params(base)
    return base


def _dataclass_fields(cls):
    import dataclasses as _dc

    return _dc.fields(cls)


def simulate_tracks_only(
    params: Optional[SimParams] = None, **overrides: Any
) -> GroundTruth:
    """Run the dynamics and geometry, skip the optics.

    Same ground truth as :func:`simulate` but no pixels, so a statistical test
    can afford hundreds of microtubules over thousands of frames. Used by
    ``test_synth.py`` to check that the growth rate, catastrophe frequency and
    rescue frequency that come *out* of the simulator are the ones that went in.
    """
    p = _resolve_params(params, overrides)
    rng = np.random.default_rng(p.seed)
    mts = _build_microtubules(p, rng)
    drift = _drift_trajectory(p, rng)
    points, comet_ids = _ground_truth_points(mts, p, drift, clip_to_field=False)
    segs = _segments_table(mts, p, comet_ids)
    return _make_groundtruth(p, points, segs, drift, mts)


def _ground_truth_points(
    mts: Sequence[_MT],
    p: SimParams,
    drift: np.ndarray,
    clip_to_field: bool = True,
) -> tuple[pd.DataFrame, dict[tuple[int, int], int]]:
    """One row per visible comet per frame, plus the comet-track id mapping.

    **A ground-truth track is one growth episode, not one microtubule.** A comet
    appears when the plus end starts polymerising and vanishes at catastrophe;
    when the same microtubule is rescued minutes later and grows again, that is
    a *new* comet, in a different place, with no observable continuity to the
    first. No tracker can or should link across the gap, so scoring against
    per-microtubule identities would invent a fragmentation penalty out of
    nothing. The microtubule is still recorded, in ``mt_id``.

    Three position conventions are stored for every point:

    ``peak_y/x_px``
        Maximum of the PSF-convolved intensity profile: ~0.2 µm behind the tip,
        and where a detector's local maximum lands.
    ``centroid_y/x_px``
        Intensity-weighted centre of the entire comet: ~one ``comet_length_um``
        behind the tip. Correct as a centre of mass, but 3+ px away from
        anything a local detector reports.
    ``tip_y/x_px``
        The true plus end — the biophysically meaningful position, which no
        diffraction-limited measurement can reach directly.

    ``y_px``/``x_px`` is a copy of whichever ``p.gt_position`` selects.
    """
    dt = p.frame_interval_s
    rows: list[dict[str, Any]] = []
    comet_ids: dict[tuple[int, int], int] = {}
    next_id = 0
    peak_cache: dict[float, float] = {}

    if p.gt_position not in ("peak", "centroid", "tip"):
        raise ValueError(
            f"gt_position must be 'peak', 'centroid' or 'tip'; got {p.gt_position!r}"
        )

    for mt in mts:
        for ei, ep in enumerate(mt.episodes):
            if ep.kind != "growth":
                continue
            f0, f1 = _episode_frames(ep, p)
            if f1 < f0:
                continue
            episode_rows: list[dict[str, Any]] = []
            for f in range(f0, f1 + 1):
                t = f * dt
                s_tip = ep.length_at(t)
                if s_tip <= 1e-9:
                    continue
                ys, xs, ws = _comet_samples(mt, s_tip, p)
                wsum = ws.sum()
                if wsum <= 0:
                    continue
                cy = float((ys * ws).sum() / wsum) + drift[f, 0]
                cx = float((xs * ws).sum() / wsum) + drift[f, 1]

                key = round(min(_COMET_TAILS * p.comet_length_um, s_tip), 3)
                if key not in peak_cache:
                    peak_cache[key] = _axis_peak_offset_um(s_tip, p)
                s_peak = max(s_tip - peak_cache[key], 0.0)

                pos = mt.positions(np.array([s_tip, s_peak]), p.pixel_size_um)
                ty, py_ = float(pos[0][0]) + drift[f, 0], float(pos[0][1]) + drift[f, 0]
                tx, px_ = float(pos[1][0]) + drift[f, 1], float(pos[1][1]) + drift[f, 1]

                primary = {
                    "peak": (py_, px_),
                    "centroid": (cy, cx),
                    "tip": (ty, tx),
                }[p.gt_position]
                if clip_to_field and not (
                    0.0 <= primary[0] <= p.height_px - 1
                    and 0.0 <= primary[1] <= p.width_px - 1
                ):
                    continue
                episode_rows.append(
                    {
                        "frame": f,
                        "y_px": primary[0], "x_px": primary[1],
                        "det_id": -1, "gap": False,
                        "mt_id": mt.track_id, "episode_index": ei,
                        "peak_y_px": py_, "peak_x_px": px_,
                        "centroid_y_px": cy, "centroid_x_px": cx,
                        "tip_y_px": ty, "tip_x_px": tx,
                        "length_um": s_tip,
                        "speed_um_min": ep.rate_um_min,
                        "state": "growth",
                    }
                )
            if not episode_rows:
                continue
            tid = next_id
            next_id += 1
            comet_ids[(mt.track_id, ei)] = tid
            for r in episode_rows:
                r["track_id"] = tid
            rows.extend(episode_rows)

    if not rows:
        return _empty_points(), comet_ids
    df = pd.DataFrame(rows)[list(POINT_COLUMNS) + list(_POINT_EXTRAS)]
    for c in ("track_id", "frame", "det_id", "mt_id", "episode_index"):
        df[c] = df[c].astype("int64")
    df["gap"] = df["gap"].astype(bool)
    return df.sort_values(["track_id", "frame"]).reset_index(drop=True), comet_ids


def _make_groundtruth(
    p: SimParams,
    points: pd.DataFrame,
    segs: pd.DataFrame,
    drift: np.ndarray,
    mts: Sequence[_MT],
) -> GroundTruth:
    meta = SourceMeta(
        filename=None,
        path=None,
        sha256=None,
        n_frames=p.n_frames,
        height_px=p.height_px,
        width_px=p.width_px,
        dtype=p.dtype,
        channel=0,
    )
    gt_params = p.to_dict()
    gt_params["drift_yx_px"] = [[float(a), float(b)] for a, b in drift]
    gt_params["photon_scale"] = None
    gt_params["truth_dynamics"] = _dynamics_truth(mts, p)
    return GroundTruth(
        source=meta,
        calib=p.calibration(),
        seed=int(p.seed),
        points=points,
        segments=segs,
        params=gt_params,
    )


def simulate_with_clean(
    params: Optional[SimParams] = None, **overrides: Any
) -> tuple[Movie, GroundTruth, np.ndarray]:
    """:func:`simulate`, plus the noise-free photon image.

    The clean stack is what makes the noise model testable: a test can measure
    the realised SNR as ``clean_peak / std(noisy - clean)`` instead of trying to
    estimate both quantities from the noisy data.
    """
    p = _resolve_params(params, overrides)
    rng = np.random.default_rng(p.seed)
    mts = _build_microtubules(p, rng)
    drift = _drift_trajectory(p, rng)

    sigma = p.resolved_psf_sigma_px()
    ref_peak = _reference_comet_peak(p)
    scale = _photon_scale(p, ref_peak)
    illum = _illumination_field(p)
    dt = p.frame_interval_s

    # Immobile puncta and static texture. Drawn from an independent generator
    # keyed off the same seed, so switching them on does not shift the
    # microtubule random stream and invalidate every other seeded expectation in
    # the test suite.
    prng = np.random.default_rng(int(p.seed) + 991)

    texture = None
    if p.background_texture > 0:
        # Octaves from the coarsest correlation length down to the PSF scale,
        # amplitude falling as sqrt(sigma) so no single scale dominates.
        field = np.zeros((p.height_px, p.width_px), dtype=np.float64)
        s = float(p.background_texture_sigma_px)
        while s >= max(sigma, 0.8):
            octave = ndimage.gaussian_filter(
                prng.normal(0.0, 1.0, (p.height_px, p.width_px)), s, mode="reflect"
            )
            sd = float(octave.std())
            if sd > 0:
                field += (octave / sd) * math.sqrt(s)
            s /= 2.0
        sd = float(field.std())
        if sd > 0:
            # Exponentiate for a log-normal (heavy-tailed) intensity field. The
            # median is subtracted so the texture adds structure, not a pedestal.
            lognorm = np.exp(field / sd)
            texture = float(p.background_texture) * ref_peak * (lognorm - np.median(lognorm))

    punct_y = punct_x = punct_w = None
    if p.n_static_puncta > 0:
        margin = 3.0 * sigma + 1.0
        n = int(p.n_static_puncta)
        punct_y = prng.uniform(margin, p.height_px - 1 - margin, n)
        punct_x = prng.uniform(margin, p.width_px - 1 - margin, n)
        # Weight needed for a punctum whose filtered peak equals the reference
        # comet peak. Measured on the discrete kernel rather than taken from the
        # continuum 1/(2*pi*sigma^2), which overstates the peak: with the same
        # sub-pixel splatting the real movie uses, the theoretical figure came
        # out 0.66x the intended brightness. Calibrating on the actual kernel
        # makes "brightness 1.0 means comet-bright" true by construction.
        unit = ref_peak / _unit_delta_peak(sigma)
        bright = float(p.static_punctum_brightness) * np.ones(n)
        spread = float(p.static_punctum_brightness_spread)
        if spread > 0:
            bright *= prng.lognormal(0.0, spread, n)
        punct_w = bright * unit

    clean = np.zeros((p.n_frames, p.height_px, p.width_px), dtype=np.float64)
    for f in range(p.n_frames):
        t = f * dt
        img = np.zeros((p.height_px, p.width_px), dtype=np.float64)
        dy, dx = drift[f]
        ys_all: list[np.ndarray] = []
        xs_all: list[np.ndarray] = []
        ws_all: list[np.ndarray] = []
        for mt in mts:
            ep = mt.episode_at(t)
            if ep is None:
                continue
            s_tip = ep.length_at(t)

            if p.seed_frac > 0 and p.seed_len_um > 0:
                parts = _line_samples(mt, 0.0, p.seed_len_um, p.seed_frac, p)
                ys_all.append(parts[0])
                xs_all.append(parts[1])
                ws_all.append(parts[2])
            if p.lattice_frac > 0 and s_tip > 0:
                parts = _line_samples(mt, 0.0, s_tip, p.lattice_frac, p)
                ys_all.append(parts[0])
                xs_all.append(parts[1])
                ws_all.append(parts[2])
            # The comet exists during growth and only during growth.
            if ep.kind == "growth" and s_tip > 1e-9:
                parts = _comet_samples(mt, s_tip, p)
                ys_all.append(parts[0])
                xs_all.append(parts[1])
                ws_all.append(parts[2])

        if punct_y is not None:
            # Same drift as everything else: the stage moves, not the punctum.
            ys_all.append(punct_y)
            xs_all.append(punct_x)
            ws_all.append(punct_w)

        if ys_all:
            _splat(
                img,
                np.concatenate(ys_all) + dy,
                np.concatenate(xs_all) + dx,
                np.concatenate(ws_all),
            )
        img = ndimage.gaussian_filter(img, sigma, mode="constant")
        bleach = (
            math.exp(-f / p.bleach_tau_frames)
            if p.bleach_tau_frames and p.bleach_tau_frames > 0
            else 1.0
        )
        signal = img * scale * bleach
        if texture is not None:
            # Added after the PSF filter: out-of-focus fluorescence is already
            # blurred, and filtering it again would band-limit it twice. It
            # bleaches with everything else, and it rides the stage drift, so
            # a drift-correction test sees it move exactly like real structure.
            tex = texture
            if dy or dx:
                tex = ndimage.shift(texture, (dy, dx), order=1, mode="nearest")
            signal = signal + tex * scale * bleach
        bg = float(p.background_photons) * (bleach if p.bleach_background else 1.0)
        clean[f] = (signal + bg) * illum

    noisy = rng.poisson(np.clip(clean, 0.0, None)).astype(np.float64)
    if p.read_noise_e > 0:
        noisy += rng.normal(0.0, float(p.read_noise_e), size=noisy.shape)
    adu = noisy * float(p.gain_adu_per_e) + float(p.offset_adu)

    dtype = np.dtype(p.dtype)
    if np.issubdtype(dtype, np.integer):
        info = np.iinfo(dtype)
        adu = np.clip(np.rint(adu), info.min, info.max)
    frames = adu.astype(np.float32)

    points, comet_ids = _ground_truth_points(mts, p, drift, clip_to_field=True)
    segs = _segments_table(mts, p, comet_ids)
    gt = _make_groundtruth(p, points, segs, drift, mts)
    gt.params["photon_scale"] = float(scale)
    gt.params["reference_comet_peak"] = float(ref_peak)
    if punct_y is not None:
        # Where the clutter is. Not part of the ground-truth schema — these are
        # not tracks — but a benchmark that wants to say "this detection is
        # clutter, that one is a comet" needs them, and guessing from the
        # detections is exactly the thing being measured.
        gt.params["static_puncta_yx"] = [
            [round(float(y), 3), round(float(x), 3)] for y, x in zip(punct_y, punct_x)
        ]

    meta = SourceMeta(
        filename=None, path=None, sha256=None,
        n_frames=p.n_frames, height_px=p.height_px, width_px=p.width_px,
        dtype=str(dtype), channel=0,
    )
    movie = Movie(frames=frames, calib=p.calibration(), meta=meta)
    return movie, gt, clean


def simulate(
    params: Optional[SimParams] = None, **overrides: Any
) -> tuple[Movie, GroundTruth]:
    """Render a synthetic EB-comet movie and its exact ground truth.

    Parameters
    ----------
    params
        A :class:`SimParams`. Defaults are used when omitted.
    **overrides
        Any :class:`SimParams` field, e.g. ``simulate(snr=3.0, seed=7)``.

    Returns
    -------
    (movie, groundtruth)
        ``movie.frames`` is ``(T, Y, X)`` float32 in camera ADU (offset
        included, exactly as a file off the camera would be).
        ``groundtruth.points`` has one row per **growing** microtubule per
        frame — nothing is emitted while a microtubule pauses or shrinks,
        because nothing is visible.
    """
    movie, gt, _ = simulate_with_clean(params, **overrides)
    return movie, gt


# --------------------------------------------------------------------------- #
# Named scenarios
# --------------------------------------------------------------------------- #

PRESETS: dict[str, SimParams] = {
    # Sanity floor. If a tracker cannot do well here it is broken, not tuned.
    "easy": SimParams(
        n_frames=60, height_px=160, width_px=160, n_microtubules=6,
        snr=15.0, background_photons=80.0, catastrophe_freq_per_min=0.8,
        rescue_freq_per_min=0.6, max_length_um=10.0, comet_length_um=0.9,
        seed=1,
    ),
    # The working reference: everything on, at levels a real spinning-disk /
    # TIRF EB3 movie of an interphase cell actually shows.
    "realistic_tirf": SimParams(
        n_frames=120, height_px=256, width_px=256, n_microtubules=20,
        snr=6.0, background_photons=120.0, curvature_rad_per_um=0.03,
        gamma_catastrophe=True, gamma_catastrophe_shape=3.0,
        catastrophe_freq_per_min=1.2, rescue_freq_per_min=0.5,
        pause_freq_per_min=0.3, resume_freq_per_min=2.0,
        lattice_frac=0.04, illumination_unevenness=0.15,
        bleach_tau_frames=400.0, drift_px_per_frame=(0.01, -0.02),
        max_length_um=15.0, seed=2,
    ),
    # Density stress test: comets closer together than the linking distance.
    "crowded": SimParams(
        n_frames=120, height_px=256, width_px=256, n_microtubules=90,
        snr=6.0, background_photons=120.0, curvature_rad_per_um=0.03,
        gamma_catastrophe=True, catastrophe_freq_per_min=1.2,
        rescue_freq_per_min=0.5, lattice_frac=0.02, max_length_um=12.0,
        seed=3,
    ),
    # Photon-starved: where detection thresholds start costing recall.
    "low_snr": SimParams(
        n_frames=120, height_px=256, width_px=256, n_microtubules=20,
        snr=2.5, background_photons=150.0, curvature_rad_per_um=0.03,
        gamma_catastrophe=True, catastrophe_freq_per_min=1.2,
        rescue_freq_per_min=0.5, max_length_um=15.0, seed=4,
    ),
    # Stage drift big enough to matter: 0.25 px/frame is 30 px over the movie.
    "drifting": SimParams(
        n_frames=120, height_px=256, width_px=256, n_microtubules=20,
        snr=6.0, background_photons=120.0, curvature_rad_per_um=0.03,
        gamma_catastrophe=True, catastrophe_freq_per_min=1.2,
        rescue_freq_per_min=0.5, drift_px_per_frame=(0.18, 0.25),
        drift_random_walk_px=0.05, max_length_um=15.0, seed=5,
    ),
    # Signal decays through the movie: recall should fall off with time, and a
    # fixed absolute detection threshold will show it dramatically.
    "bleaching": SimParams(
        n_frames=120, height_px=256, width_px=256, n_microtubules=20,
        snr=9.0, background_photons=120.0, curvature_rad_per_um=0.03,
        gamma_catastrophe=True, catastrophe_freq_per_min=1.2,
        rescue_freq_per_min=0.5, bleach_tau_frames=45.0,
        max_length_um=15.0, seed=6,
    ),
}

#: One-line description of each preset, for docs and the benchmark table.
PRESET_NOTES: dict[str, str] = {
    "easy": "High SNR (15), sparse (6 MTs), straight, flat field, no drift or bleaching.",
    "realistic_tirf": "SNR 6, 20 MTs, curved, gamma catastrophe, pauses, lattice signal, uneven illumination, slow bleach, sub-pixel drift.",
    "crowded": "90 MTs in 256x256 — comet spacing comparable to the linking distance.",
    "low_snr": "SNR 2.5 — photon-limited; tests the detector's threshold behaviour.",
    "drifting": "0.31 px/frame net stage drift plus a random walk; ~37 px total excursion.",
    "bleaching": "Starts at SNR 9 and decays with tau = 45 frames; ends near SNR 1.",
}


def simulate_preset(
    name: str, **overrides: Any
) -> tuple[Movie, GroundTruth]:
    """Simulate one of the named scenarios in :data:`PRESETS`."""
    return simulate(preset_params(name), **overrides)


def preset_params(name: str) -> SimParams:
    if name not in PRESETS:
        raise KeyError(f"unknown preset {name!r}; choose from {sorted(PRESETS)}")
    return replace(PRESETS[name])


# --------------------------------------------------------------------------- #
# I/O
# --------------------------------------------------------------------------- #


def write_movie(movie: Movie, path: str | Path, dtype: str = "uint16") -> Path:
    """Save as an ImageJ-compatible TIFF **with the calibration in it**.

    Writes ``resolution`` (pixels per µm) and an ImageJ metadata block carrying
    ``unit`` and ``finterval``, which is exactly what ``mtrack.io`` has to parse
    to recover ``pixel_size_um`` and ``frame_interval_s``. That makes every
    synthetic movie a fixture for the metadata reader as well as for the
    tracker.
    """
    import tifffile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = movie.frames
    np_dtype = np.dtype(dtype)
    if np.issubdtype(np_dtype, np.integer):
        info = np.iinfo(np_dtype)
        arr = np.clip(np.rint(arr), info.min, info.max)
    arr = arr.astype(np_dtype)

    px = float(movie.calib.pixel_size_um)
    dt = float(movie.calib.frame_interval_s)
    fd, raw_temp = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tif",
    )
    os.close(fd)
    temp = Path(raw_temp)
    try:
        tifffile.imwrite(
            str(temp),
            arr,
            imagej=True,
            resolution=(1.0 / px, 1.0 / px),
            metadata={
                "axes": "TYX",
                "unit": "um",
                "finterval": dt,
                "fps": (1.0 / dt) if dt > 0 else 0.0,
                "Info": "mtrack.synth synthetic EB-comet movie",
            },
        )
        with temp.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temp, path)
        from .io import _apply_output_mode  # noqa: PLC0415

        _apply_output_mode(path, temp)
    finally:
        temp.unlink(missing_ok=True)
    return path


def write_groundtruth(gt: GroundTruth, path: str | Path) -> Path:
    """Serialise as ``mtrack.groundtruth.v1`` (``docs/CONTRACT.md`` section 4).

    ``tracks`` holds the **comet tracks** — one per growth episode, with its
    points and its single growth segment — which is the documented shape. The
    per-microtubule dynamic-instability trace, including the pause and shrink
    episodes that no comet track can cover, is written alongside under
    ``microtubules``. That key is an addition to the documented schema; readers
    that only know ``tracks`` are unaffected.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pts_all, segs_all = gt.points, gt.segments
    from .curation import (
        _groundtruth_integer,
        _groundtruth_number,
        _validate_groundtruth_document,
    )

    def _seg_dict(r: Any) -> dict[str, Any]:
        return {
            "kind": str(r.kind),
            "start_frame": _groundtruth_integer(
                r.start_frame, "segments.start_frame"
            ),
            "end_frame": _groundtruth_integer(r.end_frame, "segments.end_frame"),
            "duration_s": _groundtruth_number(r.duration_s, "segments.duration_s"),
            "length_um": _groundtruth_number(r.length_um, "segments.length_um"),
            "speed_um_min": _groundtruth_number(
                r.speed_um_min, "segments.speed_um_min"
            ),
            "r2": _groundtruth_number(r.r2, "segments.r2"),
            "end_cause": str(r.end_cause),
            "episode_index": _groundtruth_integer(
                r.episode_index, "segments.episode_index"
            ),
            "comet_track_id": _groundtruth_integer(
                r.comet_track_id, "segments.comet_track_id"
            ),
            "start_length_um": _groundtruth_number(
                r.start_length_um, "segments.start_length_um"
            ),
            "end_length_um": _groundtruth_number(
                r.end_length_um, "segments.end_length_um"
            ),
        }

    tracks: list[dict[str, Any]] = []
    if not pts_all.empty:
        seg_by_comet = (
            {int(r.comet_track_id): _seg_dict(r) for r in segs_all.itertuples()
             if int(r.comet_track_id) >= 0}
            if not segs_all.empty else {}
        )
        for tid, pts in pts_all.groupby("track_id", sort=True):
            track_id = _groundtruth_integer(tid, "points.track_id")
            pts = pts.sort_values("frame")
            seg = seg_by_comet.get(track_id)
            tracks.append(
                {
                    "id": track_id,
                    "mt_id": _groundtruth_integer(
                        pts["mt_id"].iloc[0], "points.mt_id"
                    ),
                    "points": [
                        {
                            "frame": _groundtruth_integer(r.frame, "points.frame"),
                            "y_px": _groundtruth_number(r.y_px, "points.y_px"),
                            "x_px": _groundtruth_number(r.x_px, "points.x_px"),
                            "peak_y_px": _groundtruth_number(
                                r.peak_y_px, "points.peak_y_px"
                            ),
                            "peak_x_px": _groundtruth_number(
                                r.peak_x_px, "points.peak_x_px"
                            ),
                            "centroid_y_px": _groundtruth_number(
                                r.centroid_y_px, "points.centroid_y_px"
                            ),
                            "centroid_x_px": _groundtruth_number(
                                r.centroid_x_px, "points.centroid_x_px"
                            ),
                            "tip_y_px": _groundtruth_number(
                                r.tip_y_px, "points.tip_y_px"
                            ),
                            "tip_x_px": _groundtruth_number(
                                r.tip_x_px, "points.tip_x_px"
                            ),
                            "length_um": _groundtruth_number(
                                r.length_um, "points.length_um"
                            ),
                            "speed_um_min": _groundtruth_number(
                                r.speed_um_min, "points.speed_um_min"
                            ),
                        }
                        for r in pts.itertuples()
                    ],
                    "segments": [seg] if seg else [],
                }
            )

    microtubules: list[dict[str, Any]] = []
    if not segs_all.empty:
        for mt_id, segs in segs_all.groupby("track_id", sort=True):
            microtubules.append(
                {
                    "id": _groundtruth_integer(mt_id, "microtubules.id"),
                    "segments": [
                        _seg_dict(r) for r in segs.sort_values("segment_index").itertuples()
                    ],
                }
            )

    doc = {
        "schema": SCHEMA_GROUNDTRUTH,
        "source": gt.source.to_dict(gt.calib),
        "seed": _groundtruth_integer(gt.seed, "seed"),
        "gt_position": gt.params.get("gt_position", "peak"),
        # Empty event populations are legitimate in short/sparse simulations.
        # Their descriptive summaries use NaN in memory (no mean/median exists),
        # but strict JSON has no NaN token and ``json.dumps(default=...)`` never
        # calls its default hook for an ordinary Python float.  Normalise the
        # complete parameter tree before serialisation so those unknown values
        # become JSON null instead of making a valid ground truth unwritable.
        "params": _groundtruth_json_value(gt.params),
        "tracks": tracks,
        "microtubules": microtubules,
    }
    _validate_groundtruth_document(doc)
    text = json.dumps(
        doc,
        indent=2,
        sort_keys=False,
        allow_nan=False,
        default=_json_default,
    )
    # Import lazily to keep the simulator's import surface light, while sharing
    # the result writer's same-directory, symlink-safe atomic replacement.
    from .io import _atomic_write_bytes

    return _atomic_write_bytes(path, (text + "\n").encode("utf-8"))


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    raise TypeError(f"not JSON-serialisable: {type(obj).__name__}")


def _groundtruth_json_value(obj: Any) -> Any:
    """Recursively convert simulator metadata to strict-JSON values.

    ``default=`` handles numpy scalars only after the encoder declines an
    object; builtin ``float('nan')`` is handled internally and therefore must
    be replaced before encoding.  Keep this local to the ground-truth writer so
    scientific arrays/tables retain their in-memory NaN semantics.
    """
    if isinstance(obj, dict):
        return {str(key): _groundtruth_json_value(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_groundtruth_json_value(value) for value in obj]
    if isinstance(obj, np.ndarray):
        return _groundtruth_json_value(obj.tolist())
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        value = float(obj)
        return value if math.isfinite(value) else None
    return obj


#: Per-point keys that identify simulated truth. ``mt_id`` is a track attribute,
#: ``episode_index`` comes from the segments and the reader assigns ``state``.
_SIMULATED_POINT_KEYS = tuple(
    k for k in _POINT_EXTRAS if k not in ("mt_id", "episode_index", "state")
)


def _has_simulator_point_columns(doc: dict[str, Any]) -> bool:
    """Does this document carry the per-point extras only a simulator can know?

    Decided from the first point found. A document that mixed the two shapes
    would be malformed either way, and guessing per point would turn one
    malformed file into a silently half-populated frame.
    """
    if "params" in doc or "microtubules" in doc:
        return True
    for tr in doc.get("tracks") or []:
        for pt in tr.get("points") or []:
            # One simulator-only key is enough to identify the intended shape.
            # Completeness is validated separately; dispatching a partial row as
            # curated would silently drop the remaining simulator measurements.
            return any(key in pt for key in _SIMULATED_POINT_KEYS)
    # Without points to inspect, identify simulated truth by its two top-level blocks.
    # Preserve the ``coverage`` and ``provenance`` of empty curated truth.
    return "params" in doc and "microtubules" in doc


def _validate_simulator_groundtruth_document(
    doc: dict[str, Any],
    curation_module: Any,
) -> None:
    """Validate fields unique to simulator-shaped ground truth."""
    if not isinstance(doc.get("params"), dict):
        raise ValueError("ground truth params must be an object")
    microtubules = doc.get("microtubules")
    if not isinstance(microtubules, list):
        raise ValueError("ground truth microtubules must be a list")

    integer = curation_module._groundtruth_integer
    number = curation_module._groundtruth_number
    for track_index, track in enumerate(doc["tracks"]):
        field = f"tracks[{track_index}]"
        if "mt_id" in track:
            mt_id = integer(track["mt_id"], f"{field}.mt_id")
            if mt_id < 0:
                raise ValueError(f"ground truth {field}.mt_id must be nonnegative")
        for point_index, point in enumerate(track["points"]):
            point_field = f"{field}.points[{point_index}]"
            missing = [key for key in _SIMULATED_POINT_KEYS if key not in point]
            if missing:
                raise ValueError(
                    f"ground truth {point_field} is missing simulator field "
                    f"{missing[0]!r}"
                )
            for key in _SIMULATED_POINT_KEYS:
                value = number(point[key], f"{point_field}.{key}")
                if key == "length_um" and value is not None and value < 0:
                    raise ValueError(
                        f"ground truth {point_field}.length_um must be nonnegative"
                    )
        for segment_index, segment in enumerate(track["segments"]):
            segment_field = f"{field}.segments[{segment_index}]"
            for key in (
                "duration_s",
                "length_um",
                "r2",
                "end_cause",
                "episode_index",
                "comet_track_id",
                "start_length_um",
                "end_length_um",
            ):
                if key not in segment:
                    raise ValueError(
                        f"ground truth {segment_field} is missing simulator field "
                        f"{key!r}"
                    )
            for key in (
                "duration_s",
                "length_um",
                "r2",
                "start_length_um",
                "end_length_um",
            ):
                number(segment[key], f"{segment_field}.{key}")
            for key in ("episode_index", "comet_track_id"):
                integer(segment[key], f"{segment_field}.{key}")
            if not isinstance(segment["end_cause"], str) or not segment["end_cause"]:
                raise ValueError(
                    f"ground truth {segment_field}.end_cause must be a non-empty string"
                )

    seen_mt_ids: set[int] = set()
    for mt_index, microtubule in enumerate(microtubules):
        field = f"microtubules[{mt_index}]"
        if not isinstance(microtubule, dict):
            raise ValueError(f"ground truth {field} must be an object")
        if "id" not in microtubule or "segments" not in microtubule:
            raise ValueError(f"ground truth {field} is incomplete")
        mt_id = integer(microtubule["id"], f"{field}.id")
        if mt_id < 0 or mt_id in seen_mt_ids:
            raise ValueError(f"ground truth {field}.id is invalid or duplicated")
        seen_mt_ids.add(mt_id)
        if not isinstance(microtubule["segments"], list):
            raise ValueError(f"ground truth {field}.segments must be a list")
        # The same segment shape is also embedded under comet tracks. Validate
        # the identifiers here before pandas can truncate them with astype.
        for segment_index, segment in enumerate(microtubule["segments"]):
            segment_field = f"{field}.segments[{segment_index}]"
            if not isinstance(segment, dict):
                raise ValueError(f"ground truth {segment_field} must be an object")
            for key in ("episode_index", "comet_track_id"):
                if key not in segment:
                    raise ValueError(
                        f"ground truth {segment_field} is missing {key!r}"
                    )
                integer(segment[key], f"{segment_field}.{key}")


def read_groundtruth(path: str | Path) -> GroundTruth:
    """Read any ``mtrack.groundtruth.v1`` document, simulated or curated.

    Inverse of :func:`write_groundtruth` for the documents this module writes,
    and a reader for curated ones too. One schema name covers two shapes: a
    simulated truth carries per-point ``peak_*``/``centroid_*``/``tip_*``,
    ``length_um`` and ``speed_um_min``, plus a top-level ``microtubules`` block,
    because the simulator knows the whole filament. A human curator marks one
    position per frame and knows none of that, so a curated document
    legitimately has none of it.

    Curated documents are read by :func:`mtrack.curation.read_groundtruth`.
    """
    from .io import _load_json_file

    doc = _load_json_file(path, label="ground truth", reject_nonfinite=False)
    from . import curation as _curation

    _curation._validate_groundtruth_document(doc)
    # Dispatch on the pixels, not on `provenance`: a document is simulator-shaped
    # if it actually carries the simulator's columns. A provenance string is a
    # claim about origin, which is not the same claim as "these keys are here".
    if not _has_simulator_point_columns(doc):
        return _curation.read_groundtruth(doc)
    _validate_simulator_groundtruth_document(doc, _curation)
    src = doc["source"]
    calib = Calibration(
        pixel_size_um=src["pixel_size_um"],
        frame_interval_s=src["frame_interval_s"],
        source=src.get("calibration_source", "metadata"),
        pixel_size_source=src.get("pixel_size_calibration_source"),
        frame_interval_source=src.get("frame_interval_calibration_source"),
    )
    meta = SourceMeta(
        filename=src.get("filename"), path=src.get("path"), sha256=src.get("sha256"),
        n_frames=int(src["n_frames"]), height_px=int(src["height_px"]),
        width_px=int(src["width_px"]), dtype=src.get("dtype", "float32"),
        channel=int(src.get("channel", 0)),
        z_reduction=src.get("z_reduction"), axes_override=src.get("axes_override"),
        raw_axes=src.get("raw_axes"), effective_axes=src.get("effective_axes"),
        axis_interpretation_source=src.get("axis_interpretation_source"),
    )
    prows: list[dict[str, Any]] = []
    for tr in doc.get("tracks", []):
        tid = _curation._groundtruth_integer(tr["id"], "tracks.id")
        mt_id = _curation._groundtruth_integer(
            tr.get("mt_id", tr["id"]), "tracks.mt_id"
        )
        ei = (
            tr["segments"][0].get("episode_index", -1)
            if tr.get("segments")
            else -1
        )
        ei = _curation._groundtruth_integer(ei, "tracks.segments.episode_index")
        for pt in tr["points"]:
            prows.append({"track_id": tid, "det_id": -1, "gap": False,
                          "mt_id": mt_id, "episode_index": ei,
                          "state": "growth", **pt})
    srows: list[dict[str, Any]] = []
    for mt in doc.get("microtubules", []):
        for i, sg in enumerate(mt["segments"]):
            srows.append({"track_id": _curation._groundtruth_integer(
                              mt["id"], "microtubules.id"
                          ), "segment_index": i,
                          "t0_s": float("nan"), "t1_s": float("nan"), **sg})

    points = _empty_points()
    if prows:
        points = pd.DataFrame(prows)[list(POINT_COLUMNS) + list(_POINT_EXTRAS)]
        for c in ("track_id", "frame", "det_id", "mt_id", "episode_index"):
            points[c] = points[c].astype("int64")
        points["gap"] = points["gap"].astype(bool)
    segments = _segments_table([], SimParams())
    if srows:
        segments = pd.DataFrame(srows)[list(SEGMENT_COLUMNS) + list(_SEGMENT_EXTRAS)]
    return GroundTruth(
        source=meta,
        calib=calib,
        seed=_curation._groundtruth_integer(doc.get("seed", 0), "seed"),
        points=points, segments=segments, params=doc.get("params", {}),
    )


# --------------------------------------------------------------------------- #
# Inspection helpers
# --------------------------------------------------------------------------- #


def kymograph(
    movie: Movie,
    gt: GroundTruth,
    mt_id: int,
    n_samples: int = 256,
    max_length_um: Optional[float] = None,
) -> tuple[np.ndarray, float]:
    """Intensity along one microtubule's path versus time: a real kymograph.

    Returns ``((n_frames, n_samples) array, distance_span_um)``, sampled along
    the *fixed spatial path* of microtubule ``mt_id``. Growth appears as a
    sloping streak whose slope is the growth rate, catastrophe as its abrupt
    end, and pause/shrink as blank space — which is the whole point: you can see
    with your own eyes that the comet vanishes when the polymer is not growing,
    and that no amount of cleverness in ``link.py`` will recover a shrinkage
    rate from these pixels.

    The path is reconstructed from the ground-truth tip positions, so this only
    works on output from this module. Straight-line approximation: for curved
    microtubules the sampling line is the chord, so a strongly curved
    microtubule will show a fainter streak.
    """
    pts = gt.points[gt.points["mt_id"] == mt_id]
    if pts.empty:
        raise ValueError(f"microtubule {mt_id} has no ground-truth points")
    near = pts.loc[pts["length_um"].idxmin()]
    far = pts.loc[pts["length_um"].idxmax()]
    l0, l1 = float(near["length_um"]), float(far["length_um"])
    y0, x0 = float(near["tip_y_px"]), float(near["tip_x_px"])
    y1, x1 = float(far["tip_y_px"]), float(far["tip_x_px"])
    chord = math.hypot(y1 - y0, x1 - x0)
    if chord < 1e-9 or l1 <= l0:
        raise ValueError(f"microtubule {mt_id} never grew measurably; no kymograph")
    uy, ux = (y1 - y0) / chord, (x1 - x0) / chord
    px = gt.calib.pixel_size_um
    seed_y, seed_x = y0 - uy * l0 / px, x0 - ux * l0 / px

    span = float(max_length_um if max_length_um is not None else l1 * 1.15)
    s = np.linspace(0.0, span, n_samples)
    ys = seed_y + uy * s / px
    xs = seed_x + ux * s / px

    out = np.empty((movie.n_frames, n_samples), dtype=np.float32)
    coords = np.vstack([ys, xs])
    for f in range(movie.n_frames):
        out[f] = ndimage.map_coordinates(
            movie.frames[f], coords, order=1, mode="nearest"
        )
    return out, span


def comet_profile_widths(
    params: Optional[SimParams] = None,
    extra_smoothing_px: float = 0.0,
    **overrides: Any,
) -> dict[str, float]:
    """Every width of the rendered comet profile, in px, for one parameter set.

    A detector that reports a "comet length" has to pick a definition, and the
    candidates differ by nearly a factor of two. This computes all of them from
    the same 1-D PSF-convolved profile the renderer produces, so a reported
    figure can be checked against the *right* quantity instead of against
    ``comet_length_um`` by default:

    ``decay_constant_px``
        ``comet_length_um`` itself — the exponential decay constant, and the
        parameter that went in. Not directly measurable.
    ``hwhm_rear_px``
        Peak to the rearward half-maximum. The natural "length" of an
        asymmetric comet, and in practice what a detector measures, because the
        forward side is PSF-limited and carries no comet information.
    ``hwhm_front_px``
        Peak to the forward half-maximum — essentially the PSF, not the comet.
    ``fwhm_px``
        The two summed. Reads longer than the comet looks.
    ``ln2_lambda_px``
        ``ln(2) * lambda``, the rearward half-max of a *bare* exponential with
        no optics. Useful as the PSF-free limit of ``hwhm_rear_px``.

    ``extra_smoothing_px`` adds a detector's own filter kernel in quadrature
    with the optical PSF, ``sqrt(psf^2 + extra^2)``. A detector measures the
    profile *after* its own smoothing, so a width it reports is broadened by
    both. Supplying its ``sigma_px`` here is what makes the comparison
    filter-independent: measured against the bare optical PSF, the ratio for
    ``mtrack.detect``'s steerable method drifts 0.96 -> 1.04 as its
    ``sigma_px`` goes 1.2 -> 1.8; measured against the effective width it is
    0.898 -> 0.911, i.e. flat to under a percent.

    The ratios between these widths depend on ``psf_sigma / comet_length``, so
    no universal conversion factor exists — which is exactly why this is
    computed per parameter set rather than tabulated.
    """
    p = _resolve_params(params, overrides)
    lam = max(p.comet_length_um, 1e-9)
    sigma_px_total = math.hypot(
        p.resolved_psf_sigma_px(), max(float(extra_smoothing_px), 0.0)
    )
    sigma = max(sigma_px_total * p.pixel_size_um, 1e-9)
    step = min(sigma, lam) / 200.0

    u = np.arange(-(_COMET_TAILS + 1.0) * lam, 4.0 * sigma + step, step)
    src = np.where((u <= 0.0) & (u >= -_COMET_TAILS * lam), np.exp(u / lam), 0.0)
    k_half = max(int(math.ceil(4.0 * sigma / step)), 1)
    ku = np.arange(-k_half, k_half + 1) * step
    kern = np.exp(-0.5 * (ku / sigma) ** 2)
    kern /= kern.sum()
    prof = np.convolve(src, kern, mode="same")

    i = int(np.argmax(prof))
    half = prof[i] / 2.0

    def _crossing(lo: int, hi: int) -> float:
        for j in range(lo, hi):
            a, b = prof[j] - half, prof[j + 1] - half
            if a == 0.0:
                return float(u[j])
            if a * b < 0:
                return float(u[j] + step * (half - prof[j]) / (prof[j + 1] - prof[j]))
        return float("nan")

    rear = _crossing(0, i)
    front = _crossing(i, prof.size - 1)
    peak = float(u[i])
    px = p.pixel_size_um
    return {
        "decay_constant_px": lam / px,
        "hwhm_rear_px": (peak - rear) / px,
        "hwhm_front_px": (front - peak) / px,
        "fwhm_px": (front - rear) / px,
        "ln2_lambda_px": math.log(2.0) * lam / px,
        "peak_offset_behind_tip_px": _axis_peak_offset_um(_COMET_TAILS * lam, p) / px,
        "psf_sigma_px": p.resolved_psf_sigma_px(),
        "effective_sigma_px": sigma_px_total,
    }


def measured_snr(
    movie: Movie,
    clean: np.ndarray,
    gt: GroundTruth,
    window_px: int = 4,
    max_points: int = 400,
) -> dict[str, float]:
    """Empirical peak SNR of the rendered comets.

    Uses the noise-free stack so the numerator and denominator are both exact:
    the peak signal is ``max(clean) - background`` in a window around each
    ground-truth comet, and the noise is the standard deviation predicted by the
    physical model at that pixel, ``sqrt(clean + read_noise^2)``. Returns the
    mean and median over up to ``max_points`` comets.
    """
    p = gt.params
    read = float(p.get("read_noise_e", 0.0))
    bg = float(p.get("background_photons", 0.0))
    pts = gt.points
    if pts.empty:
        return {"mean": float("nan"), "median": float("nan"), "n": 0}
    if len(pts) > max_points:
        pts = pts.iloc[:: max(1, len(pts) // max_points)]
    h, w = movie.shape_yx
    vals: list[float] = []
    for r in pts.itertuples():
        y, x = int(round(r.y_px)), int(round(r.x_px))
        y0, y1 = max(0, y - window_px), min(h, y + window_px + 1)
        x0, x1 = max(0, x - window_px), min(w, x + window_px + 1)
        patch = clean[int(r.frame), y0:y1, x0:x1]
        if patch.size == 0:
            continue
        peak_total = float(patch.max())
        local_bg = float(np.percentile(clean[int(r.frame)], 20.0))
        signal = peak_total - local_bg
        noise = math.sqrt(max(peak_total, 1e-9) + read**2)
        if noise > 0:
            vals.append(signal / noise)
    if not vals:
        return {"mean": float("nan"), "median": float("nan"), "n": 0}
    arr = np.asarray(vals)
    return {
        "mean": float(arr.mean()),
        "median": float(np.median(arr)),
        "p10": float(np.percentile(arr, 10)),
        "p90": float(np.percentile(arr, 90)),
        "n": int(arr.size),
        "background_photons": bg,
    }

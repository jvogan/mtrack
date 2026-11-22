"""Guess what a movie labels, comets or filaments, from two image statistics.

EB1 and EB3 comets are small round spots that move every frame. Tubulin along
filaments draws long lines that stay put. Two numbers separate them without
tracking:

persistence
    Of the brightest 2% of band-pass pixels in frame t, the fraction still in
    that set 3 frames later, averaged over the first 20 frames, after removing
    whole-frame drift between the two frames. Moving comets leave their
    pixels, so the fraction is low; a static lattice keeps them.
elongation
    The median ratio of major to minor axis over the bright connected objects
    (6 px or more) in the first frame. Comets are round, filaments long.

The guess is confident only inside a bound: comets need persistence from
0.035 (pure noise sits at the 0.02 chance level) to 0.55;
filaments need persistence >= 0.68 and elongation >= 2.10. Anything else is
undecided, and the caller asks the person. Elongation does not guard the comet
call because simulated comets with long tails reach 4.4 at high SNR.
``scripts/marker_guess_validation.py`` measures the statistics on every demo
movie, the repository's other comet and filament movies, and simulated comets
and filaments across noise levels and frame rates.
"""

from __future__ import annotations

from typing import Any

import numpy as np

__all__ = ["guess_marker", "COMET_PERSISTENCE_MAX", "COMET_PERSISTENCE_MIN", "LATTICE_BOUNDS", "N_FRAMES", "LAG_FRAMES"]

N_FRAMES = 20
LAG_FRAMES = 3
#: Upper bound on persistence for a confident comet call.
COMET_PERSISTENCE_MAX = 0.55
#: Lower bound: pure noise keeps 2% of its brightest pixels by chance, so a
#: value near that says nothing persists, not that comets move.
COMET_PERSISTENCE_MIN = 0.035
#: Lower bounds for a confident filament call: (persistence, elongation).
LATTICE_BOUNDS = (0.68, 2.10)


def _undrift(mask: np.ndarray, ref: np.ndarray, moved: np.ndarray) -> np.ndarray:
    """``mask`` shifted back by the whole-frame drift from ``ref`` to ``moved``.

    Stage drift moves a static lattice too; without this, a filament movie
    drifting 1 px per frame would read as moving comets. The shift is the
    peak of the frames' cross-correlation, in whole pixels, at most 8 px.
    """
    cross = np.fft.irfft2(np.fft.rfft2(ref) * np.conj(np.fft.rfft2(moved)), s=ref.shape)
    dy, dx = np.unravel_index(int(np.argmax(cross)), cross.shape)
    dy = dy - ref.shape[0] if dy > ref.shape[0] // 2 else dy
    dx = dx - ref.shape[1] if dx > ref.shape[1] // 2 else dx
    if abs(dy) > 8 or abs(dx) > 8:
        return mask
    return np.roll(mask, (int(dy), int(dx)), axis=(0, 1))


def _statistics(frames: np.ndarray) -> tuple[float, float, int]:
    from scipy import ndimage as ndi  # noqa: PLC0415

    a = np.asarray(frames[:N_FRAMES], dtype=np.float32)
    hp = np.stack(
        [ndi.gaussian_filter(f, 1.0) - ndi.gaussian_filter(f, 4.0) for f in a]
    )
    fg = hp > np.percentile(hp, 98)
    pers = float(
        np.mean(
            [
                (fg[t] & _undrift(fg[t + LAG_FRAMES], hp[t], hp[t + LAG_FRAMES])).sum()
                / max(int(fg[t].sum()), 1)
                for t in range(len(fg) - LAG_FRAMES)
            ]
        )
    )
    lab, n = ndi.label(fg[0])
    ratios = []
    for i, sl in enumerate(ndi.find_objects(lab), start=1):
        if sl is None:
            continue
        yy, xx = np.nonzero(lab[sl] == i)
        if len(yy) < 6:
            continue
        ev = np.linalg.eigvalsh(np.cov(np.vstack([yy, xx])) + 1e-6 * np.eye(2))
        ratios.append(float(np.sqrt(ev[1] / max(ev[0], 1e-12))))
    elong = float(np.median(ratios)) if ratios else float("nan")
    return pers, elong, len(ratios)


def guess_marker(frames: np.ndarray) -> dict[str, Any]:
    """Return the guess, its two statistics and the bounds it was judged by.

    ``guess`` is ``"comet"``, ``"lattice"`` or ``None`` (undecided). ``frames``
    is a T x Y x X array; fewer than 4 frames or fewer than 5 bright objects
    leave the guess undecided.
    """
    out: dict[str, Any] = {
        "guess": None,
        "persistence": None,
        "elongation": None,
        "n_objects": 0,
        "n_frames_used": int(min(len(frames), N_FRAMES)),
        "lag_frames": LAG_FRAMES,
        "comet_bounds": {"persistence_min": COMET_PERSISTENCE_MIN, "persistence_max": COMET_PERSISTENCE_MAX},
        "lattice_bounds": {"persistence_min": LATTICE_BOUNDS[0], "elongation_min": LATTICE_BOUNDS[1]},
        "basis": None,
    }
    if frames.ndim != 3 or len(frames) < LAG_FRAMES + 1:
        out["basis"] = f"needs {LAG_FRAMES + 1} or more frames"
        return out
    pers, elong, n = _statistics(frames)
    out.update(persistence=round(pers, 3), elongation=round(elong, 3) if np.isfinite(elong) else None, n_objects=n)
    if n < 5 or not np.isfinite(elong):
        out["basis"] = "too few bright objects to judge"
        return out
    if pers < COMET_PERSISTENCE_MIN:
        # Spots that move farther than their width in 3 frames read the same.
        out["basis"] = "no spot stays put for 3 frames: noise or fast spots"
    elif pers <= COMET_PERSISTENCE_MAX:
        out["guess"] = "comet"
        out["basis"] = "spots that move between frames"
    elif pers >= LATTICE_BOUNDS[0] and elong >= LATTICE_BOUNDS[1]:
        out["guess"] = "lattice"
        out["basis"] = "long lines that stay put"
    else:
        out["basis"] = "between the comet and filament bounds"
    return out

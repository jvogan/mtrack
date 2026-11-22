"""Inline synthetic movies for the io/detect/link/preprocess tests.

Deliberately independent of ``mtrack.synth``: these tests exercise the detection
and linking code, and sharing a generator with the module under test in the same
package would let one bug hide another. Everything here is a few lines of numpy
with an explicitly known ground truth.
"""

from __future__ import annotations

import numpy as np


def gaussian_spot(
    shape: tuple[int, int],
    y0: float,
    x0: float,
    sigma_y: float = 1.5,
    sigma_x: float = 1.5,
    theta: float = 0.0,
    amplitude: float = 400.0,
) -> np.ndarray:
    """One (optionally elongated, optionally rotated) Gaussian spot.

    ``theta`` rotates the *long* axis; with ``sigma_x > sigma_y`` the spot is
    elongated along ``theta`` measured from the +x axis toward +y, matching the
    ``angle_rad`` convention in ``docs/CONTRACT.md``.
    """
    yy, xx = np.mgrid[0 : shape[0], 0 : shape[1]]
    dy, dx = yy - y0, xx - x0
    along = dx * np.cos(theta) + dy * np.sin(theta)
    across = -dx * np.sin(theta) + dy * np.cos(theta)
    return amplitude * np.exp(-0.5 * (along ** 2 / sigma_x ** 2 + across ** 2 / sigma_y ** 2))


def moving_spots_movie(
    n_frames: int = 20,
    shape: tuple[int, int] = (128, 128),
    starts: tuple[tuple[float, float], ...] = (
        (20.0, 18.0), (45.0, 25.0), (72.0, 15.0), (98.0, 30.0), (110.0, 20.0),
    ),
    velocity: tuple[float, float] = (0.7, 1.4),
    sigma_px: float = 1.5,
    amplitude: float = 500.0,
    background: float = 100.0,
    noise_sigma: float = 10.0,
    seed: int = 0,
) -> tuple[np.ndarray, dict[int, list[tuple[float, float]]]]:
    """A movie of spots translating at a known constant velocity.

    Returns ``(frames, truth)`` where ``frames`` is float32 ``(T, Y, X)`` and
    ``truth[frame]`` is the list of exact ``(y, x)`` centres in that frame, in
    the same order as ``starts``.
    """
    rng = np.random.default_rng(seed)
    vy, vx = velocity
    frames = np.empty((n_frames, *shape), dtype=np.float32)
    truth: dict[int, list[tuple[float, float]]] = {}
    for t in range(n_frames):
        image = np.full(shape, float(background))
        centres: list[tuple[float, float]] = []
        for y0, x0 in starts:
            y, x = y0 + vy * t, x0 + vx * t
            image += gaussian_spot(shape, y, x, sigma_px, sigma_px, 0.0, amplitude)
            centres.append((y, x))
        truth[t] = centres
        frames[t] = image + rng.normal(0.0, noise_sigma, shape)
    return frames, truth


def crossing_pair(
    n_frames: int = 10,
    shape: tuple[int, int] = (80, 90),
    speed_px: float = 9.0,
    separation_px: float = 4.0,
    centre: tuple[float, float] = (40.0, 40.0),
) -> tuple[np.ndarray, dict[int, tuple[tuple[float, float], tuple[float, float]]]]:
    """Two spots crossing in opposite directions — the case that separates
    a motion-model tracker from a Brownian one.

    The two particles travel along parallel lines ``separation_px`` apart, in
    opposite directions at ``speed_px`` per frame, and swap sides midway. At the
    crossing frame the *swapped* pairing costs ``2 * separation_px**2`` while the
    correct one costs ``2 * speed_px**2``, so whenever
    ``separation_px < speed_px`` a nearest-neighbour or Brownian-LAP cost
    provably prefers the wrong answer, while a constant-velocity prediction
    prefers the right one. With the defaults the costs are 32 versus 162.

    Returns ``(coords, truth)`` where ``coords`` is only the geometry — build
    pixels from it with :func:`gaussian_spot` if an end-to-end test is wanted —
    and ``truth[frame] = ((y_a, x_a), (y_b, x_b))``.
    """
    cy, cx = centre
    half = (n_frames - 1) / 2.0
    truth: dict[int, tuple[tuple[float, float], tuple[float, float]]] = {}
    for t in range(n_frames):
        offset = speed_px * (t - half)
        truth[t] = ((cy, cx + offset), (cy + separation_px, cx - offset))
    coords = np.array(
        [[t, *truth[t][0], *truth[t][1]] for t in range(n_frames)], dtype=float
    )
    return coords, truth


def detections_from_truth(truth: dict[int, list[tuple[float, float]]]):
    """A detections table straight from ground truth, bypassing the detector.

    Used by the linking tests so that a linking failure cannot be blamed on
    detection, and vice versa.
    """
    import pandas as pd

    rows = []
    det_id = 0
    for frame in sorted(truth):
        for y, x in truth[frame]:
            rows.append(
                {
                    "frame": int(frame),
                    "det_id": det_id,
                    "y_px": float(y),
                    "x_px": float(x),
                    "intensity": 100.0,
                    "snr": 10.0,
                    "sigma_px": 1.5,
                    "angle_rad": np.nan,
                    "elongation": np.nan,
                }
            )
            det_id += 1
    return pd.DataFrame(rows)


def match_to_truth(
    found_y: np.ndarray, found_x: np.ndarray, truth_yx: list[tuple[float, float]]
) -> np.ndarray:
    """Distance from each true centre to the nearest detection, in pixels."""
    out = np.empty(len(truth_yx))
    for i, (y, x) in enumerate(truth_yx):
        out[i] = np.min(np.hypot(found_y - y, found_x - x)) if found_y.size else np.inf
    return out

"""A track-mode kymograph path stays on the tracked comet.

A comet moving along a bend reads slow on a straight path (it crosses the line
at an angle and leaves the band); a track that zigzags between structures has
no single path at all. ``track_path_shape`` keeps today's straight path for a
straight track, follows a fitted bend, and refuses the rest.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mtrack.filaments import (
    TrackPathRefused,
    track_kymograph,
    track_path_shape,
)
from mtrack.kymo_auto import measure_streaks


def _arc_movie(radius, speed, snr, *, n_frames=40, size=180, seed=0):
    """A Gaussian comet moving at ``speed`` px/frame of arc on a circle."""
    rng = np.random.default_rng(seed)
    cy, cx = size / 2 + radius / 2, size / 2
    theta0 = -np.pi / 2 - (speed * n_frames / radius) / 2
    t = np.arange(n_frames)
    theta = theta0 + speed * t / radius
    ys, xs = cy + radius * np.sin(theta), cx + radius * np.cos(theta)
    yy, xx = np.mgrid[0:size, 0:size]
    amp, noise = 100.0, 100.0 / snr
    frames = np.empty((n_frames, size, size), dtype=np.float32)
    for i in range(n_frames):
        spot = amp * np.exp(-((yy - ys[i]) ** 2 + (xx - xs[i]) ** 2) / (2 * 1.5**2))
        frames[i] = 200.0 + spot + rng.normal(0.0, noise, (size, size))
    pts = pd.DataFrame(
        {
            "track_id": 1,
            "frame": t,
            "y_px": ys + rng.normal(0.0, 0.4, n_frames),
            "x_px": xs + rng.normal(0.0, 0.4, n_frames),
        }
    )
    return frames, pts


def _streak_speed(kymo) -> float:
    streaks, _ = measure_streaks(kymo.image, step_px=kymo.step_px)
    good = [s for s in streaks if s.passes]
    assert good, "no streak passed on the kymograph"
    best = max(good, key=lambda s: s.n_rows)
    return abs(best.slope) * kymo.step_px


ARC_CASES = [
    (radius, speed, snr)
    for radius in (40.0, 55.0)
    for speed in (1.25, 1.75)
    for snr in (6.0, 25.0)
]


@pytest.mark.parametrize("radius,speed,snr", ARC_CASES)
def test_comet_on_an_arc_reads_its_true_speed(radius, speed, snr):
    frames, pts = _arc_movie(radius, speed, snr)
    shape = track_path_shape(pts.y_px, pts.x_px, 3.0)
    kymo = track_kymograph(frames, pts, track_id=1, follow_shape=True)
    # A bend whose straight reading would be more than 5 % slow is followed.
    assert (len(kymo.vertices_yx) > 2) == (shape.kind == "bend")
    assert shape.kind == "bend" or shape.straight_shortfall <= 0.05
    measured = _streak_speed(kymo)
    assert abs(measured - speed) / speed < 0.05, (measured, speed)


def test_tight_arc_reads_slow_on_the_straight_path():
    # The defect: R = 40 px, 1.75 px/frame reads about 10 % slow straight.
    frames, pts = _arc_movie(40.0, 1.75, 25.0)
    straight = _streak_speed(track_kymograph(frames, pts, track_id=1))
    followed = _streak_speed(
        track_kymograph(frames, pts, track_id=1, follow_shape=True)
    )
    assert straight < 0.95 * 1.75
    assert abs(followed - 1.75) < 0.02 * 1.75


def test_zigzag_track_gives_no_path():
    rng = np.random.default_rng(3)
    n = 40
    # Clumps of points with jumps between them, as on track 238.
    centres = np.array([[60.0, 30.0], [40.0, 55.0], [72.0, 80.0], [42.0, 105.0]])
    which = np.repeat([0, 1, 2, 3, 2, 1], [7, 7, 7, 7, 6, 6])
    yx = centres[which] + rng.normal(0.0, 2.0, (n, 2))
    pts = pd.DataFrame(
        {"track_id": 7, "frame": np.arange(n), "y_px": yx[:, 0], "x_px": yx[:, 1]}
    )
    frames = np.full((n, 140, 140), 100.0, dtype=np.float32)
    assert track_path_shape(pts.y_px, pts.x_px, 3.0).kind == "refused"
    with pytest.raises(TrackPathRefused, match="Track 7 has no kymograph"):
        track_kymograph(frames, pts, track_id=7, follow_shape=True)


def test_straight_track_path_is_unchanged_to_the_byte():
    rng = np.random.default_rng(1)
    n = 36
    t = np.arange(n)
    pts = pd.DataFrame(
        {
            "track_id": 4,
            "frame": t,
            "y_px": 30.0 + 1.6 * t + rng.normal(0.0, 0.8, n),
            "x_px": 25.0 + 1.1 * t + rng.normal(0.0, 0.8, n),
        }
    )
    frames = rng.normal(100.0, 5.0, (n, 128, 128)).astype(np.float32)
    assert track_path_shape(pts.y_px, pts.x_px, 3.0).kind == "straight"
    before = track_kymograph(frames, pts, track_id=4)
    after = track_kymograph(
        frames, pts, track_id=4, follow_shape=True, padding=None
    )
    assert before.vertices_yx.tobytes() == after.vertices_yx.tobytes()
    assert before.image.tobytes() == after.image.tobytes()


def test_extension_stops_before_padded_area():
    rng = np.random.default_rng(2)
    n = 30
    t = np.arange(n)
    pts = pd.DataFrame(
        {"track_id": 2, "frame": t, "y_px": 60.0 + 0 * t, "x_px": 40.0 + 2.0 * t}
    )
    frames = rng.normal(100.0, 5.0, (n, 120, 120)).astype(np.float32)
    padding = np.zeros((120, 120), dtype=bool)
    padding[:, 108:] = True
    plain = track_kymograph(frames, pts, track_id=2)
    # Without the mask the extension runs to x = 112.5, inside the padding.
    assert plain.vertices_yx[-1, 1] > 108
    kymo = track_kymograph(frames, pts, track_id=2, padding=padding)
    end_x = kymo.vertices_yx[-1, 1]
    assert 98.0 <= end_x < 108 - 1.5
    # The start is untouched and the path keeps its direction.
    assert kymo.vertices_yx[0].tobytes() == plain.vertices_yx[0].tobytes()
    assert abs(kymo.vertices_yx[-1, 0] - plain.vertices_yx[-1, 0]) < 1e-9


def _padded_movie(n, shape, padded):
    """Varying data with zero fill where ``padded`` is true, as a deskew leaves."""
    frames = np.stack(
        [np.where(padded, 0.0, 100.0 + t) for t in range(n)]
    ).astype(np.float32)
    from mtrack.detect import padding_mask

    mask = padding_mask(frames)
    assert mask is not None and mask.any()
    return frames, mask


def test_extension_alongside_padding_is_left_alone():
    yy, xx = np.mgrid[0:120, 0:120]
    frames, mask = _padded_movie(6, (120, 120), xx >= 108)
    pts = pd.DataFrame(
        {"track_id": 3, "frame": np.arange(6), "y_px": np.linspace(20, 60, 6), "x_px": 105.0}
    )
    plain = track_kymograph(frames, pts, track_id=3)
    clipped = track_kymograph(frames, pts, track_id=3, padding=mask)
    assert clipped.vertices_yx.tobytes() == plain.vertices_yx.tobytes()
    still = pts.assign(y_px=60.0)
    kymo = track_kymograph(frames, still, track_id=3, padding=mask)
    assert kymo.image.shape[1] >= 2


def test_diagonal_padding_never_enters_the_band():
    yy, xx = np.mgrid[0:140, 0:140]
    frames, mask = _padded_movie(20, (140, 140), yy + xx >= 125)
    x = np.linspace(40, 80, 20)
    pts = pd.DataFrame(
        {"track_id": 5, "frame": np.arange(20), "y_px": 100 - 0.8 * x, "x_px": x}
    )
    kymo = track_kymograph(
        frames, pts, track_id=5, follow_shape=True, width_px=9, padding=mask
    )
    # Every sample reads recorded data: 100 + t exactly, never mixed with fill.
    expected = 100.0 + np.arange(20, dtype=np.float32)[:, None]
    assert np.allclose(kymo.image, expected, atol=1e-3)


def test_short_zigzag_track_gives_no_path():
    pts = pd.DataFrame(
        {"track_id": 9, "frame": np.arange(4), "y_px": [20.0, 40, 20, 40], "x_px": [20.0, 40, 60, 80]}
    )
    frames = np.full((4, 100, 100), 100.0, dtype=np.float32)
    with pytest.raises(TrackPathRefused):
        track_kymograph(frames, pts, track_id=9, follow_shape=True)

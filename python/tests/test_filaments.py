"""Validation of mtrack.filaments.

Synthetic movies with exactly known filament geometry and exactly known tip
velocities, so a kymograph slope can be compared with the velocity that was put
in. Unit conversions are checked against hand arithmetic.

pytest is not installed in the analysis env, so each test is a plain function
and ``python test_filaments.py`` runs them all.
"""

from __future__ import annotations

import math
import sys

import numpy as np

from mtrack import filaments as fil
from mtrack import types as mtypes

Calibration = mtypes.Calibration
Movie = mtypes.Movie

CAL = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")

REPORT: list[str] = []


def note(msg: str) -> None:
    REPORT.append(msg)
    print("    " + msg)


# --------------------------------------------------------------------------- #
# synthesis
# --------------------------------------------------------------------------- #


def gaussian_spot(shape, y, x, amp=1000.0, sigma=1.5):
    h, w = shape
    yy = np.arange(h)[:, None]
    xx = np.arange(w)[None, :]
    return amp * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * sigma**2))


def moving_spot_movie(
    n_frames=30,
    shape=(96, 96),
    start_yx=(48.0, 20.0),
    direction_rad=0.0,
    speed_px_per_frame=2.0,
    sigma=1.5,
    amp=1000.0,
    noise=0.0,
    rng=None,
):
    """A single Gaussian spot travelling in a straight line at a known speed."""
    rng = rng or np.random.default_rng(0)
    uy, ux = math.sin(direction_rad), math.cos(direction_rad)
    frames = np.zeros((n_frames, *shape), dtype=np.float32)
    truth = []
    for t in range(n_frames):
        d = speed_px_per_frame * t
        y = start_yx[0] + d * uy
        x = start_yx[1] + d * ux
        truth.append((y, x))
        frames[t] = gaussian_spot(shape, y, x, amp=amp, sigma=sigma)
        if noise:
            frames[t] += rng.normal(0, noise, shape).astype(np.float32)
    return frames, np.array(truth)


def draw_line(img, p0, p1, amp=1000.0, sigma=1.2):
    """Add a Gaussian-blurred straight line between two (y, x) points."""
    from scipy import ndimage as ndi

    h, w = img.shape
    n = int(max(abs(p1[0] - p0[0]), abs(p1[1] - p0[1]))) * 3 + 2
    ys = np.linspace(p0[0], p1[0], n)
    xs = np.linspace(p0[1], p1[1], n)
    canvas = np.zeros_like(img)
    yi = np.clip(np.round(ys).astype(int), 0, h - 1)
    xi = np.clip(np.round(xs).astype(int), 0, w - 1)
    canvas[yi, xi] = amp
    img += ndi.gaussian_filter(canvas, sigma) * (2 * math.pi * sigma**2) ** 0.5
    return img


def extend_line(p0, p1, pad=6.0):
    """Extend a 2-point line by ``pad`` px at both ends.

    Needed by any test that measures a slope: if the spot sits in the first or
    last column, the centroid window is clipped and the fitted slope is biased
    toward zero. This is exactly why ``track_kymograph`` extends its ROI by
    default.
    """
    p0 = np.asarray(p0, float)
    p1 = np.asarray(p1, float)
    d = p1 - p0
    d = d / max(float(np.hypot(*d)), 1e-12)
    return [tuple(p0 - d * pad), tuple(p1 + d * pad)]


def kymo_peak_positions(kymo: np.ndarray) -> np.ndarray:
    """Sub-pixel peak column per row, by intensity centroid around the maximum."""
    out = np.empty(kymo.shape[0])
    for t, row in enumerate(kymo):
        k = int(np.argmax(row))
        a, b = max(0, k - 3), min(row.size, k + 4)
        seg = row[a:b].astype(float)
        seg = np.maximum(seg - seg.min(), 0.0)
        idx = np.arange(a, b, dtype=float)
        out[t] = (seg @ idx) / seg.sum() if seg.sum() > 0 else float(k)
    return out


# --------------------------------------------------------------------------- #
# unit conversion
# --------------------------------------------------------------------------- #


def test_slope_conversion_hand_computed():
    # 1 px/frame * 0.107 µm/px * 60 s/min / 2 s/frame = 3.21 µm/min
    assert abs(fil.kymograph_slope_to_um_min(1.0, CAL) - 3.21) < 1e-12
    # 20 µm/min * 2 s / (60 * 0.107) = 6.2305 px/frame -- the QC sanity anchor
    got = fil.kymograph_slope_from_um_min(20.0, CAL)
    assert abs(got - 20.0 * 2.0 / (60.0 * 0.107)) < 1e-12
    assert abs(got - 6.2305) < 1e-3
    note(f"1 px/frame -> {fil.kymograph_slope_to_um_min(1.0, CAL):.6f} µm/min (hand-computed 3.210000)")
    note(f"20 µm/min -> {got:.4f} px/frame (hand-computed 6.2305, matches qc.expected_step_px_at_20um_min)")

    # round trip over a range
    for v in (-30.0, -1.0, 0.0, 3.21, 12.5, 25.0):
        rt = fil.kymograph_slope_to_um_min(fil.kymograph_slope_from_um_min(v, CAL), CAL)
        assert abs(rt - v) < 1e-9, (v, rt)
    note("round trip µm/min -> px/frame -> µm/min exact to 1e-9 over -30..25 µm/min")

    # step_px scales it: half a source pixel per column halves the speed
    assert abs(
        fil.kymograph_slope_to_um_min(1.0, CAL, step_px=0.5) - 3.21 / 2
    ) < 1e-12
    assert abs(fil.kymograph_slope_from_um_min(3.21, CAL, step_px=0.5) - 2.0) < 1e-9
    note("step_px=0.5 (2 kymograph columns per source px): 1 px/frame -> 1.605 µm/min")

    # a different calibration, by hand: 0.065 µm/px, 0.5 s/frame
    c2 = Calibration(
        pixel_size_um=0.065, frame_interval_s=0.5, source="user"
    )
    assert abs(fil.kymograph_slope_to_um_min(2.0, c2) - 2 * 0.065 * 60 / 0.5) < 1e-12
    note(f"at 0.065 µm/px, 0.5 s/frame: 2 px/frame -> {fil.kymograph_slope_to_um_min(2.0, c2):.3f} µm/min (hand-computed 15.600)")


def test_slope_conversion_rejects_coerced_or_nonfinite_quantities():
    invalid_values = (True, "1", np.nan, np.inf)
    for value in invalid_values:
        for operation in (
            lambda value=value: fil.kymograph_slope_to_um_min(value, CAL),
            lambda value=value: fil.kymograph_slope_from_um_min(value, CAL),
        ):
            try:
                operation()
            except ValueError as exc:
                assert "finite number" in str(exc)
            else:
                raise AssertionError(f"coerced/non-finite quantity {value!r} was accepted")

    for step in (True, "1", 0, -1, np.nan, np.inf):
        for operation in (
            lambda step=step: fil.kymograph_slope_to_um_min(1.0, CAL, step),
            lambda step=step: fil.kymograph_slope_from_um_min(1.0, CAL, step),
        ):
            try:
                operation()
            except ValueError as exc:
                assert "step_px" in str(exc)
            else:
                raise AssertionError(f"invalid step_px {step!r} was accepted")

    ky = fil.Kymograph(
        image=np.zeros((2, 2), dtype=np.float32),
        coords_yx=np.array([[0.0, 0.0], [0.0, 1.0]]),
        vertices_yx=np.array([[0.0, 0.0], [0.0, 1.0]]),
        width_px=1.0,
        step_px=1.0,
        calib=CAL,
    )
    for value in invalid_values:
        try:
            ky.slope_to_um_min(value)
        except ValueError as exc:
            assert "finite number" in str(exc)
        else:
            raise AssertionError(f"Kymograph accepted invalid slope {value!r}")


def test_explicit_kymograph_geometry_is_not_implicit_review():
    movie = np.zeros((2, 8, 8), dtype=np.float32)
    proposed = fil.line_kymograph(movie, [(2, 1), (2, 6)], width_px=1)
    accepted = fil.line_kymograph(
        movie, [(2, 1), (2, 6)], width_px=1, review_status="accepted"
    )
    assert proposed.review_status == "proposed"
    assert accepted.review_status == "accepted"
    np.testing.assert_array_equal(proposed.image, accepted.image)
    np.testing.assert_array_equal(proposed.coords_yx, accepted.coords_yx)
    constructed = fil.Kymograph(
        image=proposed.image, coords_yx=proposed.coords_yx,
        vertices_yx=proposed.vertices_yx, width_px=1, step_px=1,
    )
    assert constructed.review_status == "proposed"


def test_kymograph_physical_surfaces_reject_assumed_calibration():
    assumed = Calibration()
    ky = fil.Kymograph(
        image=np.zeros((4, 6), dtype=np.float32),
        coords_yx=np.column_stack([np.zeros(6), np.arange(6)]),
        vertices_yx=np.array([[0.0, 0.0], [0.0, 5.0]]),
        width_px=3.0,
        step_px=1.0,
        calib=assumed,
    )
    assert ky.length_px == 5.0
    for operation in (
        lambda: ky.length_um,
        lambda: ky.duration_s,
        lambda: ky.extent(),
        lambda: ky.slope_to_um_min(1.0),
        lambda: fil.kymograph_slope_to_um_min(1.0, assumed),
        lambda: fil.kymograph_slope_from_um_min(10.0, assumed),
    ):
        try:
            operation()
        except ValueError as exc:
            assert "calibration source is assumed" in str(exc)
        else:
            raise AssertionError("fallback calibration leaked into a physical value")


def test_kymograph_frame_indices_reject_lossy_fractional_coercion():
    """A fractional loaded-frame index must not silently become another frame."""
    movie = np.zeros((4, 8, 8), dtype=np.float32)
    line = [(3.0, 1.0), (3.0, 6.0)]
    for operation in (
        lambda: fil.kymograph(movie, line, width_px=1.0, frames=[1.9]),
        lambda: fil.line_kymograph(movie, line, width_px=1.0, frames=[1.9]),
    ):
        try:
            operation()
        except ValueError as exc:
            assert "integral indices" in str(exc)
        else:
            raise AssertionError("fractional frame index was silently truncated")

    import pandas as pd

    points = pd.DataFrame(
        {
            "track_id": [0, 0],
            "frame": [0, 1],
            "y_px": [3.0, 3.0],
            "x_px": [2.0, 4.0],
        }
    )
    try:
        fil.track_kymograph(movie, points, frames=[1.9])
    except ValueError as exc:
        assert "integral indices" in str(exc)
    else:
        raise AssertionError("fractional track frame index was silently truncated")


def test_kymograph_rejects_a_zero_frame_movie_without_an_explicit_selection():
    """The strict index helper must retain the existing empty-movie guard."""
    movie = np.zeros((0, 8, 8), dtype=np.float32)
    line = [(3.0, 1.0), (3.0, 6.0)]
    try:
        fil.kymograph(movie, line, width_px=1.0)
    except ValueError as exc:
        assert "at least one movie frame" in str(exc)
    else:
        raise AssertionError("a zero-frame movie produced an empty kymograph")


# --------------------------------------------------------------------------- #
# kymograph sampling
# --------------------------------------------------------------------------- #


def test_kymograph_recovers_known_speed():
    """A spot moving at exactly 2 px/frame must give a slope of 2 px/frame."""
    for direction, label in ((0.0, "horizontal"), (math.pi / 4, "45 deg"), (0.7, "0.7 rad")):
        speed = 2.0
        frames, truth = moving_spot_movie(
            n_frames=25, direction_rad=direction, speed_px_per_frame=speed
        )
        line = extend_line(truth[0], truth[-1], pad=6.0)
        k = fil.kymograph(frames, line, width_px=3)
        assert k.shape[0] == 25
        pos = kymo_peak_positions(k)
        slope = np.polyfit(np.arange(25), pos, 1)[0]
        v_true = fil.kymograph_slope_to_um_min(speed, CAL)
        v_got = fil.kymograph_slope_to_um_min(slope, CAL)
        assert abs(slope - speed) < 0.01, (label, slope)
        note(
            f"{label:>11} track at {speed} px/frame: kymograph slope {slope:.4f} px/frame "
            f"-> {v_got:.3f} µm/min (true {v_true:.3f}, {abs(v_got-v_true)/v_true*100:.2f}% off)"
        )

    # An ROI that stops exactly at the track's ends clips the peak-finding window
    # in the first and last rows, which biases the slope low. Quantify it, since
    # it is the reason track_kymograph and auto_kymograph_lines both extend.
    frames, truth = moving_spot_movie(n_frames=25, direction_rad=0.0, speed_px_per_frame=2.0)
    tight = np.polyfit(
        np.arange(25),
        kymo_peak_positions(fil.kymograph(frames, [tuple(truth[0]), tuple(truth[-1])], width_px=3)),
        1,
    )[0]
    loose = np.polyfit(
        np.arange(25),
        kymo_peak_positions(fil.kymograph(frames, extend_line(truth[0], truth[-1], 6.0), width_px=3)),
        1,
    )[0]
    assert abs(loose - 2.0) < abs(tight - 2.0)
    note(
        f"ROI truncated at the track ends biases the slope low ({tight:.4f} vs {loose:.4f} "
        "px/frame for the extended ROI) -- this is why the ROI builders extend by default"
    )


def test_kymograph_shape_and_bounds():
    frames = np.zeros((7, 40, 40), dtype=np.float32)
    frames[:, 20, :] = 100.0
    k = fil.kymograph(frames, [(20, 5), (20, 35)], width_px=1)
    assert k.shape == (7, 31), k.shape
    assert np.allclose(k, 100.0)
    note(f"straight 30 px line -> kymograph shape {k.shape} (31 columns at 1 px spacing)")

    k2 = fil.kymograph(frames, [(20, 5), (20, 35)], width_px=1, step_px=0.5)
    assert k2.shape == (7, 61), k2.shape
    note(f"step_px=0.5 -> shape {k2.shape}")

    # off-image samples read as 0 rather than raising or wrapping
    k3 = fil.kymograph(frames, [(20, -10), (20, 10)], width_px=1)
    assert k3[0, 0] == 0.0 and k3[0, -1] == 100.0
    note("samples outside the image read as 0")

    coords = fil.kymograph_coords([(20, 5), (20, 35)])
    assert coords.shape == (31, 2)
    assert np.allclose(coords[:, 0], 20.0)
    note("kymograph_coords returns the (31, 2) sample centres the viewer draws")


def test_kymograph_width_averaging():
    """width_px must average perpendicular to the line, not along it."""
    frames = np.zeros((3, 40, 40), dtype=np.float32)
    frames[:, 19:22, :] = 90.0  # a 3-px-thick horizontal band
    thin = fil.kymograph(frames, [(20, 5), (20, 35)], width_px=1)
    wide = fil.kymograph(frames, [(20, 5), (20, 35)], width_px=9)
    assert np.allclose(thin, 90.0)
    # 9 px band across a 3 px stripe: samples at -4.5..4.5, 3 of 9 inside
    assert wide.mean() < thin.mean()
    note(f"3 px bright band: width_px=1 gives {thin.mean():.1f}, width_px=9 gives {wide.mean():.1f} (dilution by the dark surround, so averaging is perpendicular)")

    # a vertical line with a horizontal ROI: widening must pull in the dark rows
    frames2 = np.zeros((3, 40, 40), dtype=np.float32)
    frames2[:, :, 19:22] = 90.0
    v = fil.kymograph(frames2, [(5, 20), (35, 20)], width_px=1)
    assert np.allclose(v, 90.0)
    note("same result for a vertical ROI, so the perpendicular is computed from the local tangent")


def test_polyline_kymograph():
    """An L-shaped path: arc length along the polyline must be preserved."""
    frames = np.zeros((3, 60, 60), dtype=np.float32)
    frames[:, 30, 10:31] = 100.0  # horizontal arm
    frames[:, 30:51, 30] = 100.0  # vertical arm
    k = fil.kymograph(frames, [(30, 10), (30, 30), (50, 30)], width_px=1)
    assert k.shape == (3, 41), k.shape  # 20 + 20 px of arc length
    assert (k[0] > 50).mean() > 0.9, k[0]
    note(f"L-shaped polyline (20 px + 20 px arms) -> {k.shape[1]} columns, {(k[0] > 50).mean()*100:.0f}% of the line lit")

    # a curved comet path followed by a polyline
    frames3, truth = moving_spot_movie(n_frames=20, direction_rad=0.3, speed_px_per_frame=2.0)
    e = extend_line(truth[0], truth[-1], 6.0)
    verts = [e[0], tuple(truth[10]), e[1]]
    k3 = fil.kymograph(frames3, verts, width_px=3)
    slope = np.polyfit(np.arange(20), kymo_peak_positions(k3), 1)[0]
    assert abs(slope - 2.0) < 0.02, slope
    note(f"3-vertex polyline along a 2 px/frame track: slope {slope:.4f} px/frame")


def test_interpolation_modes():
    frames, truth = moving_spot_movie(n_frames=20, direction_rad=0.4, speed_px_per_frame=1.7)
    line = extend_line(truth[0], truth[-1], 6.0)
    slopes = {}
    for mode in ("nearest", "linear", "cubic"):
        k = fil.kymograph(frames, line, width_px=3, interpolation=mode)
        slopes[mode] = float(np.polyfit(np.arange(20), kymo_peak_positions(k), 1)[0])
    note(
        "slope for a 1.7 px/frame track by interpolation: "
        + ", ".join(f"{m}={s:.4f}" for m, s in slopes.items())
    )
    for m, s in slopes.items():
        assert abs(s - 1.7) < 0.02, (m, s)
    try:
        fil.kymograph(frames, line, interpolation="bogus")
        raise AssertionError("bad interpolation should raise")
    except ValueError:
        pass


# --------------------------------------------------------------------------- #
# track kymograph
# --------------------------------------------------------------------------- #


def test_track_kymograph_recovers_speed():
    import pandas as pd

    speed = 2.0
    frames, truth = moving_spot_movie(
        n_frames=30, direction_rad=0.6, speed_px_per_frame=speed, noise=5.0
    )
    n = 30
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": truth[:, 0],
            "x_px": truth[:, 1],
            "det_id": np.arange(n),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    mov = Movie(frames=frames, calib=CAL)
    ky = fil.track_kymograph(mov, pts, width_px=3)
    assert isinstance(ky, fil.Kymograph)
    assert ky.image.shape[0] == 30
    assert ky.track_id == 0
    slope = float(np.polyfit(np.arange(30), kymo_peak_positions(ky.image), 1)[0])
    v = ky.slope_to_um_min(slope)
    v_true = fil.kymograph_slope_to_um_min(speed, CAL)
    assert abs(slope - speed) < 0.05, slope
    note(
        f"track_kymograph on a noisy 2.0 px/frame comet: slope {slope:.4f} px/frame -> "
        f"{v:.3f} µm/min (true {v_true:.3f}); line length {ky.length_px:.1f} px "
        f"= {ky.length_um:.2f} µm over {ky.duration_s:.0f} s"
    )

    # the line is extended past the track, so it is longer than the track itself
    track_len = float(np.hypot(*(truth[-1] - truth[0])))
    assert ky.length_px > track_len
    note(f"line extends past the track: {ky.length_px:.1f} px of ROI for a {track_len:.1f} px track")

    # restricted to the track's own frames
    ky2 = fil.track_kymograph(mov, pts, all_frames=False)
    assert ky2.image.shape[0] == 30
    # curved variant follows the path
    ky3 = fil.track_kymograph(mov, pts, curved=True)
    assert ky3.vertices_yx.shape[0] > 2
    s3 = float(np.polyfit(np.arange(30), kymo_peak_positions(ky3.image), 1)[0])
    assert abs(s3 - speed) < 0.2, s3
    note(f"curved=True follows the path with {ky3.vertices_yx.shape[0]} vertices, slope {s3:.4f} px/frame")


def test_track_kymograph_covers_untracked_frames():
    """The point of sampling all frames: the comet's life before and after the
    track exists is visible."""
    import pandas as pd

    frames, truth = moving_spot_movie(n_frames=40, direction_rad=0.0, speed_px_per_frame=1.5)
    keep = np.arange(10, 25)
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(keep.size, dtype=np.int64),
            "frame": keep.astype(np.int64),
            "y_px": truth[keep, 0],
            "x_px": truth[keep, 1],
            "det_id": np.arange(keep.size),
            "gap": np.zeros(keep.size, dtype=bool),
        }
    )
    ky = fil.track_kymograph(Movie(frames=frames, calib=CAL), pts, extend_px=25.0)
    assert ky.image.shape[0] == 40
    lit = (ky.image.max(axis=1) > 0.3 * ky.image.max()).sum()
    assert lit > 20, lit
    note(f"track detected in frames 10-24 only: kymograph has all 40 rows and the spot is visible in {lit} of them")


def test_track_kymograph_records_frames_and_orients_axis():
    """The PCA sign is deterministic and rows keep their source-frame mapping."""
    import pandas as pd

    frames = np.zeros((8, 32, 32), dtype=np.float32)
    points = pd.DataFrame(
        {
            "track_id": [4, 4, 4],
            "frame": [1, 3, 5],
            "y_px": [12.0, 12.0, 12.0],
            "x_px": [8.0, 12.0, 16.0],
            "det_id": [1, 2, 3],
            "gap": [False, False, False],
        }
    )
    ky = fil.track_kymograph(
        Movie(frames=frames, calib=CAL),
        points,
        track_id=4,
        frames=[1, 3, 5],
    )
    assert np.array_equal(ky.frame_indices, [1, 3, 5])
    assert ky.duration_frames == 4
    assert ky.vertices_yx[-1, 1] > ky.vertices_yx[0, 1]
    assert ky.source_track_id == ky.track_id == 4
    assert ky.roi_source == "track_axis"
    assert ky.interpolation == "linear"
    assert ky.reduce == "mean"


def test_kymograph_coords_rejects_invalid_step():
    for bad in (0, -1, np.nan, np.inf):
        try:
            fil.kymograph_coords([(1, 1), (1, 5)], step_px=bad)
            raise AssertionError(f"step_px={bad!r} should raise")
        except ValueError as exc:
            assert "positive finite" in str(exc)


# --------------------------------------------------------------------------- #
# filament detection
# --------------------------------------------------------------------------- #


def test_ridge_filters_exist():
    from skimage import filters as skf

    for name in fil.RIDGE_FILTERS:
        assert hasattr(skf, name), name
    note(f"scikit-image 0.26 provides all of {fil.RIDGE_FILTERS}")


def test_detect_filaments_preflights_scientific_controls_and_pixels():
    frame = np.zeros((8, 8), dtype=np.float32)
    valid_boundaries = fil.detect_filaments(
        frame,
        threshold=0.0,
        noise_floor_sd=0.0,
        min_length_px=0.0,
        max_component_px=0,
        simplify_eps_px=0.0,
    )
    assert valid_boundaries.params["max_component_px"] == 0

    cases = (
        (dict(sigmas=[]), "sigmas"),
        (dict(sigmas=(1.0, np.nan)), "sigma"),
        (dict(black_ridges=1), "black_ridges"),
        (dict(threshold=True), "threshold"),
        (dict(threshold=np.nan), "threshold"),
        (dict(threshold="p101"), "percentile"),
        (dict(noise_floor_sd=-1), "noise_floor_sd"),
        (dict(min_length_px=np.inf), "min_length_px"),
        (dict(min_size_px=1.5), "min_size_px"),
        (dict(max_component_px=-1), "max_component_px"),
        (dict(simplify_eps_px=-1), "simplify_eps_px"),
    )
    for kwargs, label in cases:
        try:
            fil.detect_filaments(frame, **kwargs)
        except ValueError as exc:
            assert label in str(exc), (kwargs, exc)
        else:
            raise AssertionError(f"invalid filament controls accepted: {kwargs!r}")

    invalid_frame = frame.copy()
    invalid_frame[0, 0] = np.nan
    try:
        fil.detect_filaments(invalid_frame)
    except ValueError as exc:
        assert "finite pixels" in str(exc)
    else:
        raise AssertionError("non-finite filament pixels were accepted")


def test_detect_filaments_known_geometry():
    """Three straight filaments of known length and orientation."""
    img = np.zeros((160, 160), dtype=np.float32)
    truth = [
        ((20.0, 20.0), (20.0, 100.0)),   # 80 px, horizontal (0 rad)
        ((60.0, 20.0), (140.0, 20.0)),   # 80 px, vertical (pi/2)
        ((80.0, 60.0), (140.0, 120.0)),  # 84.85 px, 45 deg
    ]
    for p0, p1 in truth:
        draw_line(img, p0, p1)
    def circ(a, b):
        d = abs(a - b) % 180.0
        return min(d, 180.0 - d)

    results = {}
    for method in fil.RIDGE_FILTERS:
        det = fil.detect_filaments(img, method=method, min_length_px=20.0)
        seg = det.segments.sort_values("length_px", ascending=False).head(3)
        lengths = sorted(seg["length_px"].tolist(), reverse=True)
        angs = seg["orientation_deg"].tolist()
        # orientation is undirected and wrapped into [0, 180), so a horizontal
        # filament can report either ~0 or ~180 -- match circularly, not by rank
        matched = [min(angs, key=lambda a: circ(a, exp)) for exp in (0.0, 45.0, 90.0)]
        results[method] = (det.n_filaments, lengths, matched)
        note(
            f"{method:>10}: {det.n_filaments} components ({det.n_filaments - 3} spurious); "
            f"3 longest lengths {[round(v,1) for v in lengths]} (true [84.9, 80.0, 80.0]); "
            f"nearest orientations {[round(a,1) for a in matched]} deg to true [0.0, 45.0, 90.0]"
        )
        # --- sanity criteria, required of every backend
        assert det.n_filaments >= 3, (method, det.n_filaments)
        assert abs(lengths[0] - 84.85) / 84.85 < 0.10, (method, lengths[0])
        assert det.n_filaments <= 10, (method, det.n_filaments)

    # --- strict criteria, required only of the DEFAULT backend. Demanding every
    # backend be equally good would make this test fail for a reason that is not
    # a defect: frangi's vesselness combines both Hessian eigenvalues with a
    # blobness term tuned for tubular structures of a particular contrast
    # profile, so on thin straight lines it fires at junctions and fragments.
    n_def, lengths_def, matched_def = results[fil.DEFAULT_RIDGE_FILTER]
    assert n_def == 3, (fil.DEFAULT_RIDGE_FILTER, n_def)
    for got, exp in zip(lengths_def, [84.85, 80.0, 80.0]):
        assert abs(got - exp) / exp < 0.10, (got, exp)
    assert len(set(matched_def)) == 3, matched_def
    for got, exp in zip(matched_def, (0.0, 45.0, 90.0)):
        assert circ(got, exp) < 4.0, (got, exp)
    det = fil.detect_filaments(img, method=fil.DEFAULT_RIDGE_FILTER, min_length_px=20.0)
    assert (det.segments["straightness"] > 0.97).all(), det.segments["straightness"]
    assert det.calib.source == "assumed"
    assert det.segments["length_um"].isna().all()
    assert det.params["calibration_source"] == "assumed"
    assert det.params["pixel_size_um"] is None
    note(
        f"default backend is '{fil.DEFAULT_RIDGE_FILTER}': "
        f"{n_def}/3 filaments, 0 spurious, orientations exact. Alternates are held to "
        "sanity criteria only -- "
        + ", ".join(f"{m}={v[0]} components" for m, v in results.items())
    )

    det = fil.detect_filaments(img, method="sato", min_length_px=20.0, calib=CAL)
    lu = sorted(det.segments["length_um"].tolist(), reverse=True)
    assert det.calib is CAL
    assert det.params["calibration_source"] == "user"
    assert det.params["pixel_size_um"] == CAL.pixel_size_um
    note(f"lengths in µm at 0.107 µm/px: {[round(v,2) for v in lu]} (true [9.08, 8.56, 8.56])")
    assert abs(lu[0] - 84.85 * 0.107) / (84.85 * 0.107) < 0.10


def test_detect_filaments_honest_about_crossings():
    """Two crossing filaments become ONE component. The docstring says so; this
    proves the failure is visible rather than silent."""
    img = np.zeros((160, 160), dtype=np.float32)
    draw_line(img, (80.0, 20.0), (80.0, 140.0))   # 120 px horizontal
    draw_line(img, (20.0, 80.0), (140.0, 80.0))   # 120 px vertical, crossing it
    det = fil.detect_filaments(img, min_length_px=20.0)
    total_true = 240.0
    got = float(det.segments["length_px"].sum())
    note(
        f"two crossing 120 px filaments: reported as {det.n_filaments} component(s) totalling "
        f"{got:.1f} px against {total_true:.0f} px of true filament "
        f"({(1 - got/total_true)*100:.0f}% underestimate) -- see the module docstring"
    )
    assert det.n_filaments == 1
    assert got < 0.6 * total_true


def test_detect_filaments_empty_and_noise():
    empty = fil.detect_filaments(np.zeros((64, 64), dtype=np.float32))
    assert empty.n_filaments == 0
    assert empty.mask.sum() == 0
    note("blank image -> 0 filaments, empty mask, no exception")

    rng = np.random.default_rng(4)
    noise = rng.normal(100, 10, (128, 128)).astype(np.float32)
    n = fil.detect_filaments(noise, min_length_px=25.0)
    off = fil.detect_filaments(noise, min_length_px=25.0, noise_floor_sd=0.0)
    note(
        f"128x128 field of pure Gaussian noise: {n.n_filaments} filaments with the default "
        f"5-sigma significance floor vs {off.n_filaments} with the floor disabled "
        "(plain Otsu) -- this is what the floor is for"
    )
    assert n.n_filaments == 0, n.n_filaments
    assert off.n_filaments > 10, off.n_filaments

    # ...and the floor must not cost anything on a real image
    real = np.zeros((160, 160), dtype=np.float32)
    for p0, p1 in [((20.0, 20.0), (20.0, 100.0)), ((60.0, 20.0), (140.0, 20.0))]:
        draw_line(real, p0, p1)
    real_noisy = real + rng.normal(0, 20, real.shape).astype(np.float32)
    a = fil.detect_filaments(real_noisy, min_length_px=20.0)
    b = fil.detect_filaments(real_noisy, min_length_px=20.0, noise_floor_sd=0.0)
    assert a.n_filaments == b.n_filaments == 2, (a.n_filaments, b.n_filaments)
    la = sorted(a.segments["length_px"].tolist(), reverse=True)
    note(
        f"two real filaments in heavy noise: {a.n_filaments} found with the floor and "
        f"{b.n_filaments} without it, lengths {[round(v,1) for v in la]} (true [80.0, 80.0]) "
        "-- the floor is free when there is real structure"
    )

    d = fil.detect_filaments(np.zeros((32, 32), dtype=np.float32), black_ridges=True)
    assert d.n_filaments == 0
    note("black_ridges=True still returns a valid empty result")


def test_detect_filaments_params_recorded():
    img = np.zeros((100, 100), dtype=np.float32)
    draw_line(img, (50.0, 10.0), (50.0, 90.0))
    det = fil.detect_filaments(img, method="frangi", sigmas=(1.0, 2.0), threshold="p99")
    p = det.params
    assert p["method"] == "frangi"
    assert p["sigmas"] == [1.0, 2.0]
    assert p["black_ridges"] is False
    assert p["threshold_spec"] == "p99"
    assert isinstance(p["threshold"], float)
    note(f"params recorded: method={p['method']}, sigmas={p['sigmas']}, threshold spec '{p['threshold_spec']}' -> value {p['threshold']:.4g}")


# --------------------------------------------------------------------------- #
# automatic ROI proposal
# --------------------------------------------------------------------------- #


def test_auto_kymograph_lines_finds_comet_trails():
    """The whole feature, end to end: a movie of comets in, kymographs out, with
    the right speeds, without anyone drawing an ROI."""
    shape = (128, 128)
    n_frames = 30
    speeds = [2.0, 1.5, 2.5]
    starts = [(25.0, 15.0), (64.0, 15.0), (100.0, 15.0)]
    frames = np.zeros((n_frames, *shape), dtype=np.float32)
    rng = np.random.default_rng(1)
    for t in range(n_frames):
        f = np.zeros(shape, dtype=np.float32)
        for (y0, x0), v in zip(starts, speeds):
            f += gaussian_spot(shape, y0, x0 + v * t, amp=1200.0, sigma=1.5)
        frames[t] = f + rng.normal(0, 8.0, shape).astype(np.float32)

    mov = Movie(frames=frames, calib=CAL)
    rois = fil.auto_kymograph_lines(mov, n_lines=3, min_length_px=25.0)
    note(f"auto_kymograph_lines proposed {len(rois)} ROIs from a 3-comet movie with no user input")
    assert len(rois) == 3, len(rois)

    # each proposed ROI must sit on one of the true trails and recover its speed
    recovered = []
    for roi in rois:
        mid_y = float(np.mean(roi.vertices_yx[:, 0]))
        nearest = min(range(3), key=lambda i: abs(starts[i][0] - mid_y))
        k = fil.kymograph(mov, roi.vertices_yx, width_px=3)
        slope = float(np.polyfit(np.arange(n_frames), kymo_peak_positions(k), 1)[0])
        recovered.append((nearest, abs(slope), speeds[nearest]))
    matched = {r[0] for r in recovered}
    assert matched == {0, 1, 2}, matched
    for idx, got, true in recovered:
        v_got = fil.kymograph_slope_to_um_min(got, CAL)
        v_true = fil.kymograph_slope_to_um_min(true, CAL)
        note(
            f"  ROI on trail {idx}: |slope| {got:.4f} px/frame -> {v_got:.2f} µm/min "
            f"(true {true} px/frame = {v_true:.2f} µm/min, {abs(v_got-v_true)/v_true*100:.1f}% off)"
        )
        assert abs(got - true) / true < 0.10, (idx, got, true)

    straight = fil.auto_kymograph_lines(mov, n_lines=3, min_length_px=25.0, straight=True)
    assert all(r.is_straight for r in straight)
    note(f"straight=True gives {len(straight)} two-vertex ROIs")

    ordered = [r.score for r in rois]
    assert ordered == sorted(ordered, reverse=True), ordered
    note(f"ROIs returned best-first, scores {[round(s) for s in ordered]}")


def test_auto_kymograph_lines_deduplicates_and_degrades():
    shape = (96, 96)
    frames = np.zeros((5, *shape), dtype=np.float32)
    for t in range(5):
        frames[t] = draw_line(np.zeros(shape, dtype=np.float32), (48.0, 10.0), (48.0, 85.0))
    rois = fil.auto_kymograph_lines(frames, n_lines=5, min_length_px=20.0)
    assert len(rois) == 1, len(rois)
    note(f"one filament, n_lines=5 -> {len(rois)} ROI returned (no duplicates invented)")

    blank = fil.auto_kymograph_lines(np.zeros((5, 64, 64), dtype=np.float32), n_lines=4)
    assert blank == []
    note("blank movie -> empty list, which is the honest answer")

    det = fil.detect_filaments(fil.project_movie(frames, "max"), min_length_px=20.0)
    reused = fil.auto_kymograph_lines(frames, n_lines=2, detection=det)
    assert len(reused) == 1
    note("an existing detection can be reused instead of recomputing the ridge filter")


def test_projection_modes():
    frames, truth = moving_spot_movie(n_frames=30, direction_rad=0.0, speed_px_per_frame=2.0)
    mx = fil.project_movie(frames, "max")
    mn = fil.project_movie(frames, "mean")
    sd = fil.project_movie(frames, "std")
    # the max projection paints the whole trail; the mean smears it out
    bright_max = (mx > 0.5 * mx.max()).sum()
    bright_mean = (mn > 0.5 * mn.max()).sum()
    assert bright_max > bright_mean
    assert mx.shape == frames.shape[1:] == sd.shape
    note(
        f"max projection lights {bright_max} px of the comet trail vs {bright_mean} px for the "
        "mean projection -- this is why auto_kymograph_lines projects with max"
    )
    try:
        fil.project_movie(frames, "bogus")
        raise AssertionError("bad projection should raise")
    except ValueError:
        pass


def test_kymograph_accepts_movie_or_array():
    frames, truth = moving_spot_movie(n_frames=10, speed_px_per_frame=1.0)
    line = [tuple(truth[0]), tuple(truth[-1])]
    a = fil.kymograph(frames, line)
    b = fil.kymograph(Movie(frames=frames, calib=CAL), line)
    assert np.allclose(a, b)
    note("kymograph accepts a bare (T, Y, X) array or a Movie interchangeably")

    try:
        fil.kymograph(frames, [(1, 1)])
        raise AssertionError("a 1-vertex line should raise")
    except ValueError:
        pass
    try:
        fil.kymograph(frames, [(5, 5), (5, 5)])
        raise AssertionError("a zero-length line should raise")
    except ValueError:
        pass
    note("a 1-vertex or zero-length line raises ValueError rather than returning nonsense")


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


if __name__ == "__main__":
    failed = []
    for fn in TESTS:
        print(f"\n{fn.__name__}")
        try:
            fn()
            print("  PASS")
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            failed.append((fn.__name__, exc))
            print("  FAIL")
    print("\n" + "=" * 72)
    print(f"{len(TESTS) - len(failed)}/{len(TESTS)} passed")
    for name, exc in failed:
        print(f"  FAILED {name}: {exc}")
    sys.exit(1 if failed else 0)

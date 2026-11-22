"""Tests for mtrack.preprocess."""

from __future__ import annotations

import os
import sys
import warnings

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from _synthetic import gaussian_spot, moving_spots_movie  # noqa: E402

from mtrack.io import load_movie  # noqa: E402
from mtrack.preprocess import (  # noqa: E402
    apply_drift,
    correct_bleach,
    denoise,
    estimate_drift,
    estimate_drift_with_report,
    preprocess,
    subtract_background,
)
from mtrack.types import Calibration, Movie, SourceMeta  # noqa: E402

CALIB = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")


def _movie(frames: np.ndarray) -> Movie:
    return Movie(
        frames=frames.astype(np.float32),
        calib=Calibration(CALIB.pixel_size_um, CALIB.frame_interval_s, CALIB.source),
        meta=SourceMeta(filename="synth.tif", dtype="uint16", channel=1),
    )


def _gradient_background(shape: tuple[int, int], amplitude: float = 500.0) -> np.ndarray:
    """A smooth 2-D ramp plus a broad blob: the kind of thing TIRF actually has."""
    yy, xx = np.mgrid[0 : shape[0], 0 : shape[1]]
    ramp = amplitude * (yy / shape[0] + xx / shape[1]) / 2.0
    blob = amplitude * np.exp(
        -0.5 * ((yy - shape[0] / 2) ** 2 + (xx - shape[1] / 2) ** 2) / 30.0 ** 2
    )
    return ramp + blob


# --------------------------------------------------------------------------
# purity: nothing may mutate its input
# --------------------------------------------------------------------------


def test_all_operations_are_pure_and_preserve_type():
    frames, _ = moving_spots_movie(n_frames=5, seed=1)
    movie = _movie(frames)
    original = movie.frames.copy()

    operations = [
        lambda m: subtract_background(m, "gaussian"),
        lambda m: subtract_background(m, "tophat"),
        lambda m: subtract_background(m, "temporal_median"),
        lambda m: subtract_background(m, "none"),
        lambda m: correct_bleach(m, "ratio"),
        lambda m: correct_bleach(m, "exponential"),
        lambda m: correct_bleach(m, "none"),
        lambda m: denoise(m, "gaussian", 1.0),
        lambda m: denoise(m, "none"),
        lambda m: apply_drift(m, np.zeros((5, 2))),
    ]
    for op in operations:
        out, record = op(movie)
        assert isinstance(out, Movie)
        assert out is not movie
        assert out.frames is not movie.frames
        assert out.frames.dtype == np.float32, out.frames.dtype
        assert out.frames.shape == movie.frames.shape
        assert isinstance(record, dict) and record
        # The input must be untouched.
        assert np.array_equal(movie.frames, original)
        # Calibration and provenance must carry through.
        assert out.calib.pixel_size_um == movie.calib.pixel_size_um
        assert out.calib.frame_interval_s == movie.calib.frame_interval_s
        assert out.calib.source == movie.calib.source
        assert out.meta.filename == "synth.tif"
        assert out.meta.channel == 1
        assert out.meta.dtype == "uint16"


def test_preprocessing_preserves_normalized_source_frame_mapping(tmp_path):
    path = tmp_path / "ranged.npy"
    np.save(path, np.zeros((8, 12, 10), dtype=np.float32))
    movie = load_movie(path, axes="TYX", frame_range=slice(-7, None, 3))

    processed, _ = preprocess(
        movie,
        background="none",
        bleach="none",
        denoise_method="none",
        estimate_drift_always=False,
    )

    assert processed.meta.__dict__["_source_n_frames"] == 8
    assert processed.meta.__dict__["_source_frame_indices"] == [1, 4, 7]


# --------------------------------------------------------------------------
# background
# --------------------------------------------------------------------------


def test_background_subtraction_flattens_and_keeps_spots():
    """Every method must remove the ramp while preserving spot amplitude."""
    shape = (96, 96)
    background = _gradient_background(shape)
    spot = gaussian_spot(shape, 48.0, 70.0, 1.5, 1.5, 0.0, 400.0)
    frames = np.stack([background + spot] * 4)
    movie = _movie(frames)

    baseline_range = float(background.max() - background.min())
    for method in ("gaussian", "tophat", "rolling_ball"):
        out, record = subtract_background(movie, method=method, radius_px=12.0)
        assert record["method"] == method
        # The large-scale variation must be substantially reduced. Measured on a
        # spot-free strip so the spot itself does not count as "structure".
        strip = out.frames[0][:, :40]
        assert float(strip.max() - strip.min()) < 0.35 * baseline_range, (
            f"{method}: residual background range "
            f"{float(strip.max() - strip.min()):.1f} vs {baseline_range:.1f}"
        )
        # The spot must survive, near its original amplitude.
        peak = float(out.frames[0][44:52, 66:74].max())
        assert peak > 250.0, f"{method}: spot peak fell to {peak:.1f} from 400"

    unchanged, record = subtract_background(movie, method="none")
    assert np.array_equal(unchanged.frames, movie.frames)
    assert record["method"] == "none"


def test_temporal_median_removes_static_debris():
    """A fixed bright speck must vanish; a moving spot must not."""
    shape = (64, 64)
    n = 12
    frames = np.empty((n, *shape))
    for t in range(n):
        image = np.full(shape, 100.0)
        image += gaussian_spot(shape, 20.0, 20.0, 1.5, 1.5, 0.0, 500.0)   # static
        image += gaussian_spot(shape, 40.0, 10.0 + 3.0 * t, 1.5, 1.5, 0.0, 500.0)  # moving
        frames[t] = image
    out, _ = subtract_background(_movie(frames), method="temporal_median")

    static_peak = float(out.frames[6][16:25, 16:25].max())
    moving_peak = float(out.frames[6][36:45, 24:34].max())
    assert abs(static_peak) < 25.0, static_peak
    assert moving_peak > 400.0, moving_peak


def test_background_clip_negative():
    frames, _ = moving_spots_movie(n_frames=3, seed=2)
    movie = _movie(frames)
    unclipped, _ = subtract_background(movie, "gaussian", clip_negative=False)
    clipped, record = subtract_background(movie, "gaussian", clip_negative=True)
    assert unclipped.frames.min() < 0.0
    assert clipped.frames.min() >= 0.0
    assert record["clip_negative"] is True


def test_background_rejects_unknown_method_and_short_stack():
    frames, _ = moving_spots_movie(n_frames=2, seed=3)
    try:
        subtract_background(_movie(frames), method="magic")
    except ValueError as exc:
        assert "magic" in str(exc)
    else:
        raise AssertionError("an unknown background method must raise")

    try:
        subtract_background(_movie(frames), method="temporal_median")
    except ValueError as exc:
        assert "3 frames" in str(exc), str(exc)
    else:
        raise AssertionError("temporal_median on 2 frames must raise")


# --------------------------------------------------------------------------
# bleaching
# --------------------------------------------------------------------------


def test_bleach_correction_flattens_frame_means():
    """An exponentially decaying stack must come back with a flat mean."""
    shape = (48, 48)
    n = 30
    tau = 12.0
    base = np.full(shape, 200.0) + gaussian_spot(shape, 24.0, 24.0, 1.5, 1.5, 0.0, 600.0)
    frames = np.stack([base * np.exp(-t / tau) for t in range(n)])
    movie = _movie(frames)

    raw_means = movie.frames.reshape(n, -1).mean(axis=1)
    assert raw_means[-1] < 0.15 * raw_means[0]      # it really did decay

    for method in ("ratio", "exponential"):
        out, record = correct_bleach(movie, method=method)
        means = out.frames.reshape(n, -1).mean(axis=1)
        drift = float(abs(means[-1] - means[0]) / means[0])
        assert drift < 0.02, f"{method}: mean still drifts by {drift:.1%}"
        assert abs(float(means[0]) - float(raw_means[0])) < 1e-3   # normalised to frame 0
        assert record["applied"] is True
    # The exponential path must recover the time constant it was given.
    _, record = correct_bleach(movie, method="exponential")
    assert record["method_used"] == "exponential", record
    assert abs(record["tau_frames"] - tau) < 0.15 * tau, record


def test_bleach_reference_mean_and_none():
    shape = (32, 32)
    n = 10
    frames = np.stack([np.full(shape, 100.0) * (1.0 - 0.05 * t) for t in range(n)])
    movie = _movie(frames)
    out, _ = correct_bleach(movie, method="ratio", reference="mean")
    means = out.frames.reshape(n, -1).mean(axis=1)
    assert np.allclose(means, means[0], rtol=1e-5)
    assert abs(float(means[0]) - float(movie.frames.reshape(n, -1).mean())) < 1e-2

    unchanged, record = correct_bleach(movie, method="none")
    assert np.array_equal(unchanged.frames, movie.frames)
    assert record["method"] == "none"


def test_bleach_handles_zero_signal_and_bad_method():
    zeros = _movie(np.zeros((5, 16, 16)))
    out, record = correct_bleach(zeros, method="ratio")
    assert record["applied"] is False
    assert "reason" in record
    assert np.array_equal(out.frames, zeros.frames)

    try:
        correct_bleach(_movie(np.ones((4, 8, 8))), method="linear")
    except ValueError as exc:
        assert "linear" in str(exc)
    else:
        raise AssertionError("an unknown bleach method must raise")


def test_bleach_preserves_snr():
    """A multiplicative correction must not change signal-to-noise."""
    rng = np.random.default_rng(4)
    shape = (64, 64)
    n = 15
    frames = np.empty((n, *shape))
    for t in range(n):
        scale = np.exp(-t / 10.0)
        clean = np.full(shape, 200.0) + gaussian_spot(shape, 32, 32, 1.5, 1.5, 0.0, 600.0)
        frames[t] = clean * scale + rng.normal(0.0, 8.0 * scale, shape)
    out, _ = correct_bleach(_movie(frames), method="ratio")

    def snr(image: np.ndarray) -> float:
        peak = float(image[28:37, 28:37].max())
        bg = image[:20, :20]
        return (peak - float(np.median(bg))) / float(np.std(bg))

    before = [snr(frames[t]) for t in (0, n - 1)]
    after = [snr(out.frames[t]) for t in (0, n - 1)]
    for b, a in zip(before, after):
        assert abs(a - b) / b < 0.1, (before, after)


# --------------------------------------------------------------------------
# drift
# --------------------------------------------------------------------------


def test_estimate_drift_recovers_known_shift():
    """A synthetic constant translation must be measured to a fraction of a pixel."""
    import scipy.ndimage as ndi

    rng = np.random.default_rng(5)
    shape = (96, 96)
    base = np.full(shape, 100.0)
    for _ in range(25):
        base += gaussian_spot(
            shape, rng.uniform(10, 86), rng.uniform(10, 86), 1.8, 1.8, 0.0, 400.0
        )
    dy, dx = 0.5, -0.25
    n = 8
    frames = np.stack(
        [ndi.shift(base, (dy * t, dx * t), order=3, mode="nearest") for t in range(n)]
    )
    movie = _movie(frames)

    expected = np.array([[dy * t, dx * t] for t in range(n)])

    # reference='first' registers every frame against frame 0, so its error does
    # not accumulate and it must land within one upsampling bin (1/8 px).
    from_first = estimate_drift(movie, upsample=8, reference="first")
    assert from_first.shape == (n, 2)
    assert np.allclose(from_first[0], 0.0)
    assert np.allclose(from_first, expected, atol=0.15), from_first

    # reference='previous' (the default) cumulative-sums consecutive-frame
    # estimates, so a single step landing one quantisation bin off is carried
    # forward for the rest of the movie. That is the documented tradeoff, so the
    # tolerance here is deliberately looser -- a few bins over the whole stack.
    shifts = estimate_drift(movie, upsample=8)
    assert shifts.shape == (n, 2)
    assert np.allclose(shifts[0], 0.0)
    assert np.allclose(shifts, expected, atol=0.4), shifts
    # Per-step accuracy is what it actually measures, and that stays tight.
    per_step = np.diff(shifts, axis=0)
    assert np.allclose(per_step, [dy, dx], atol=0.15), per_step
    reported, drift_report = estimate_drift_with_report(movie, upsample=8)
    assert drift_report["estimable"] is True
    np.testing.assert_allclose(
        np.asarray(drift_report["cumulative_shift_yx_px"]), reported
    )

    # Correcting must undo it: every frame should match frame 0 again.
    corrected, record = apply_drift(movie, shifts)
    assert record["applied"] is True
    interior = (slice(12, -12), slice(12, -12))
    residual = np.abs(corrected.frames[-1][interior] - corrected.frames[0][interior]).max()
    raw = np.abs(movie.frames[-1][interior] - movie.frames[0][interior]).max()
    assert residual < 0.35 * raw, (residual, raw)
    # Same cumulative tolerance as the shifts it is derived from.
    assert np.allclose(record["total_drift_px"], [dy * (n - 1), dx * (n - 1)], atol=0.4), (
        record["total_drift_px"]
    )
    np.testing.assert_allclose(record["cumulative_shift_yx_px"], shifts)


def test_drift_is_refused_on_unregistrable_data():
    """The guard against the worst failure mode this module had.

    Pure noise contains nothing to register, so phase cross-correlation returns
    a random peak per frame pair and cumulative-summing them fabricates an
    enormous drift. Before the confidence/magnitude/extent guards this reported
    54-61 px per frame and a cumulative 415 px on a 256x256 image — a field of
    view that had left the frame twice — and the QC layer then advised the user
    to "correct" it, which would have destroyed their movie.
    """
    rng = np.random.default_rng(0)
    noise = rng.normal(500.0, 50.0, (20, 256, 256)).astype(np.float32)
    shifts, report = estimate_drift_with_report(_movie(noise))

    assert report["estimable"] is False, report
    assert np.all(shifts == 0.0), "a non-estimable drift must be zero, not a guess"
    assert report["confidence"] < 0.5, report
    assert report["reason"], "a refusal must say why"
    # The plain wrapper must agree: no fabricated numbers leak through it.
    assert np.all(estimate_drift(_movie(noise)) == 0.0)

    # And it must never be silently reported as a real measurement downstream.
    _, record = preprocess(_movie(noise), background="none")
    assert record["drift_estimable"] is False
    assert record["drift_px_per_frame"] is None, record["drift_px_per_frame"]
    assert record["drift_reject_reason"]


def test_correct_drift_refuses_rather_than_corrupting():
    """Asking to correct an unmeasurable drift must leave the pixels alone."""
    rng = np.random.default_rng(1)
    noise = rng.normal(500.0, 50.0, (12, 128, 128)).astype(np.float32)
    movie = _movie(noise)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out, record = preprocess(movie, background="none", correct_drift=True)
    assert record["drift"]["applied"] is False
    assert np.array_equal(out.frames, movie.frames), "frames must be untouched"
    assert any("not estimable" in str(w.message) for w in caught), [
        str(w.message) for w in caught
    ]


def test_drift_guards_reject_impossible_jumps():
    """A single huge inter-frame jump is rejected on magnitude alone."""
    import scipy.ndimage as ndi

    rng = np.random.default_rng(2)
    shape = (128, 128)
    base = np.full(shape, 100.0)
    for _ in range(30):
        base += gaussian_spot(shape, rng.uniform(8, 120), rng.uniform(8, 120), 1.8, 1.8, 0.0, 400.0)
    # Frames 0-3 are static; frame 4 teleports 40 px, which no stage does.
    frames = np.stack([base] * 4 + [ndi.shift(base, (40.0, 0.0), mode="nearest")] * 2)
    shifts, report = estimate_drift_with_report(_movie(frames))
    assert report["n_rejected_magnitude"] >= 1, report
    assert report["estimable"] is False, report
    assert report["rejected_pair_indices"], report
    assert "Unresolved frame pairs: 4; later cumulative shifts are unknown" in report["reason"]
    assert report["cumulative_shift_yx_px"] is None
    assert np.array_equal(shifts, np.zeros_like(shifts))


def test_drift_message_ranges_preserve_every_rejected_pair(monkeypatch):
    rejected = [1, 2, 3, 6, 8, 9]
    pairs = iter(range(1, 10))

    def correlate(*args, **kwargs):
        pair = next(pairs)
        return np.array([20.0 if pair in rejected else 0.0, 0.0]), 0.0, 0.0

    monkeypatch.setattr("skimage.registration.phase_cross_correlation", correlate)
    frame = _gradient_background((32, 32))
    shifts, report = estimate_drift_with_report(_movie(np.stack([frame] * 10)))
    assert report["rejected_pair_indices"] == rejected
    assert "Unresolved frame pairs: 1-3, 6, 8-9;" in report["reason"]
    encoded = report["reason"].split(": ", 1)[1].split(";", 1)[0]
    decoded = []
    for part in encoded.split(", "):
        bounds = [int(value) for value in part.split("-")]
        decoded.extend(range(bounds[0], bounds[-1] + 1))
    assert decoded == rejected  # Valid pairs 4, 5 and 7 must stay out.
    assert report["estimable"] is False
    assert not shifts.any()


def test_previous_frame_drift_never_inserts_zero_for_a_missing_internal_link(
    monkeypatch,
):
    """Four accepted pairs cannot repair one missing cumulative transform."""
    calls = 0

    def fake_phase_cross_correlation(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            return np.array([20.0, 0.0]), 1.0, 0.0
        return np.array([-1.0, 0.0]), 1.0, 0.0

    monkeypatch.setattr(
        "skimage.registration.phase_cross_correlation",
        fake_phase_cross_correlation,
    )
    # Frames need some structure, or the featureless guard rejects every pair
    # before the patched correlation is consulted.
    frames = np.random.default_rng(0).normal(100.0, 5.0, (6, 32, 32))
    movie = _movie(frames.astype(np.float32))
    shifts, report = estimate_drift_with_report(movie, reference="previous")
    assert report["confidence"] == pytest.approx(0.8)
    assert report["rejected_pair_indices"] == [3]
    assert report["estimable"] is False
    assert np.array_equal(shifts, np.zeros((6, 2)))


def test_drift_from_a_reference_channel():
    """A structural channel can supply the drift for a sparse comet channel."""
    import scipy.ndimage as ndi

    rng = np.random.default_rng(3)
    shape = (128, 128)
    # Structural channel: dense texture, registrable.
    structure = np.full(shape, 100.0)
    for _ in range(60):
        structure += gaussian_spot(shape, rng.uniform(5, 123), rng.uniform(5, 123), 2.5, 2.5, 0.0, 400.0)
    n, dy = 6, 0.8
    struct_frames = np.stack(
        [ndi.shift(structure, (dy * t, 0.0), order=3, mode="nearest") for t in range(n)]
    )
    comet_frames = rng.normal(500.0, 50.0, (n, *shape))  # unregistrable on its own

    alone, alone_report = estimate_drift_with_report(_movie(comet_frames))
    assert alone_report["estimable"] is False

    shifts, report = estimate_drift_with_report(
        _movie(comet_frames), reference_movie=_movie(struct_frames)
    )
    assert report["estimable"] is True, report
    assert report["source"] == "reference_movie"
    assert abs(shifts[-1, 0] - dy * (n - 1)) < 0.5, shifts

    try:
        estimate_drift_with_report(
            _movie(comet_frames), reference_movie=_movie(np.zeros((n, 64, 64)))
        )
    except ValueError as exc:
        assert "shape" in str(exc)
    else:
        raise AssertionError("a mismatched reference_movie must raise")


def _drifting_static_spots(drift, n=30, noise=False, seed=0):
    """Static spots rendered analytically at known sub-pixel offsets.

    Rendered rather than resampled with ``ndi.shift``, so the truth carries no
    interpolation error of its own.
    """
    rng = np.random.default_rng(seed)
    shape = (128, 128)
    ys = rng.uniform(12, shape[0] - 12, 40)
    xs = rng.uniform(12, shape[1] - 12, 40)
    yy, xx = np.mgrid[0 : shape[0], 0 : shape[1]].astype(np.float64)
    frames = []
    for t in range(n):
        image = np.full(shape, 100.0)
        for y, x in zip(ys + drift[0] * t, xs + drift[1] * t):
            image += 400.0 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.5**2))
        frames.append(rng.poisson(image).astype(np.float64) if noise else image)
    return _movie(np.stack(frames))


@pytest.mark.parametrize(
    "drift", [(0.1, 0.1), (0.4, -0.7), (0.1234, -0.0456), (0.0137, -0.0071)]
)
def test_default_drift_grid_does_not_round_slow_drift_away(drift):
    """Per-pair rounding is a bias, and the cumulative sum carries it forward.

    On the former 0.25 px grid a constant (0.1, 0.1) px/frame drift rounded to
    zero at every pair and came out as (0, 0) with confidence 1.0; the
    ``drift_uncorrected`` QC flag reads the same number.
    """
    n = 30
    movie = _drifting_static_spots(drift, n=n)
    shifts, report = estimate_drift_with_report(movie)
    assert report["estimable"] is True, report
    # 0.01 px/frame: the correlation itself is ~0.009 off at (0.4, -0.7) on any
    # grid finer than 1/20 px. The old grid misses every case here by more.
    per_frame = shifts[-1] / (n - 1)
    assert np.allclose(per_frame, drift, atol=0.01), (per_frame, drift)
    truth = np.outer(np.arange(n), drift)
    assert np.max(np.abs(shifts - truth)) < 0.3, shifts - truth

    _, record = preprocess(movie, background="none")
    assert np.allclose(record["drift_px_per_frame"], drift, atol=0.01), record


def test_old_quarter_pixel_grid_hid_slow_drift():
    """Pins the failure the default change fixed, so it cannot creep back."""
    movie = _drifting_static_spots((0.1, 0.1), noise=True)
    coarse, _ = estimate_drift_with_report(movie, upsample=4)
    fine, _ = estimate_drift_with_report(movie)
    assert np.allclose(coarse[-1], 0.0), coarse[-1]
    assert np.allclose(fine[-1] / 29, (0.1, 0.1), atol=0.005), fine[-1]


def test_drift_registration_is_not_limited_by_single_precision():
    """Pair shifts are the float64 registration of the movie's float32 pixels.

    ``Movie.frames`` is float32, and ``phase_cross_correlation`` keeps its
    input precision. Registering the frames as given ran the upsampled DFT in
    complex64, where the sub-pixel argmax of a comet movie's broad peak at
    ``DRIFT_UPSAMPLE`` = 100 moved with rounding: on the 60-frame e2e movie,
    pair shifts were up to 0.90 px from float64 and differed by up to 0.91 px
    between numpy 2.4/scipy 1.18 and numpy 1.24/scipy 1.10, which made reported
    drift and the identities that digest it depend on the dependency stack.
    """
    from skimage.registration import phase_cross_correlation

    from mtrack import synth
    from mtrack.preprocess import DRIFT_UPSAMPLE

    simulated, _ = synth.simulate_preset("drifting", n_frames=12)
    frames = np.ascontiguousarray(simulated.frames[:, :128, :128])
    assert frames.dtype == np.float32
    movie = _movie(frames)

    def pair_shifts(dtype):
        return np.array([
            phase_cross_correlation(
                frames[t - 1].astype(dtype), frames[t].astype(dtype),
                upsample_factor=DRIFT_UPSAMPLE, normalization=None,
            )[0]
            for t in range(1, len(frames))
        ], dtype=np.float64)

    double, single = pair_shifts(np.float64), pair_shifts(np.float32)
    # The fixture must be one where the cast matters, or the checks below
    # cannot fail. Measured: 0.28 px on both numpy 2.4/scipy 1.18 and the
    # numpy 1.24/scipy 1.10 floor, with 5 of 11 pairs off by more than 0.05.
    assert np.max(np.abs(single - double)) > 0.1, np.abs(single - double)

    shifts, report = estimate_drift_with_report(movie)
    assert report["estimable"] is True, report
    # estimate_drift reports the displacement, the negated cumulative sum of
    # the registration shifts. 1e-9 px is far below the 0.01 px grid and below
    # any float32 effect; only float64 summation order is left.
    assert np.max(np.abs(np.diff(shifts, axis=0) + double)) < 1e-9
    assert np.max(np.abs(shifts[-1] + double.sum(axis=0))) < 1e-9

    _, record = preprocess(movie, background="none")
    n = len(frames) - 1
    assert np.allclose(record["drift_total_px"], -double.sum(axis=0), atol=1e-9)
    assert np.allclose(record["drift_px_per_frame"], -double.sum(axis=0) / n, atol=1e-9)


@pytest.mark.parametrize("reference", ["previous", "first"])
@pytest.mark.parametrize(
    "frames",
    [
        np.ones((8, 32, 64), dtype=np.float32),
        np.zeros((8, 32, 64), dtype=np.float32),
        # Structure along x only: a y shift has nothing to register.
        np.broadcast_to(np.arange(64, dtype=np.float32), (8, 32, 64)).copy(),
    ],
    ids=["ones", "zeros", "x-ramp"],
)
def test_featureless_frames_are_not_registered(frames, reference):
    """A flat correlation surface has no peak; its argmax is not a shift.

    Eight identical constant frames measured -0.75 px per pair (the first
    sample of the upsampled search window), and the chain reported 5.25 px of
    drift with confidence 1.0, which QC then flagged as ``drift_uncorrected``.
    """
    shifts, report = estimate_drift_with_report(_movie(frames), reference=reference)
    assert report["estimable"] is False, report
    assert report["n_rejected_featureless"] == 7
    assert "constant along y or x" in report["reason"]
    assert np.array_equal(shifts, np.zeros((8, 2)))

    _, record = preprocess(_movie(frames), background="none")
    assert record["drift_estimable"] is False
    assert record["drift_px_per_frame"] is None


def test_estimate_drift_on_static_movie_is_zero():
    frames, _ = moving_spots_movie(n_frames=6, velocity=(0.0, 0.0), noise_sigma=5.0, seed=6)
    shifts = estimate_drift(_movie(frames), upsample=4)
    assert np.abs(shifts).max() < 0.5, shifts


def test_estimate_drift_single_frame_and_bad_reference():
    single = _movie(np.zeros((1, 16, 16)))
    assert estimate_drift(single).shape == (1, 2)
    assert np.allclose(estimate_drift(single), 0.0)

    try:
        estimate_drift(_movie(np.zeros((3, 16, 16))), reference="sideways")
    except ValueError as exc:
        assert "sideways" in str(exc)
    else:
        raise AssertionError("an unknown drift reference must raise")


def test_apply_drift_shape_check():
    movie = _movie(np.zeros((4, 16, 16)))
    try:
        apply_drift(movie, np.zeros((3, 2)))
    except ValueError as exc:
        assert "shape" in str(exc)
    else:
        raise AssertionError("a mismatched shifts array must raise")


# --------------------------------------------------------------------------
# denoise
# --------------------------------------------------------------------------


def test_denoise_reduces_noise_and_defaults_to_off():
    rng = np.random.default_rng(7)
    frames = np.full((4, 64, 64), 100.0) + rng.normal(0.0, 20.0, (4, 64, 64))
    movie = _movie(frames)

    off, record = denoise(movie)
    assert record["method"] == "none"
    assert np.array_equal(off.frames, movie.frames)

    smoothed, record = denoise(movie, method="gaussian", sigma=1.5)
    assert record["method"] == "gaussian" and record["sigma_px"] == 1.5
    assert smoothed.frames.std() < 0.6 * movie.frames.std()

    try:
        denoise(movie, method="bilateral")
    except ValueError as exc:
        assert "bilateral" in str(exc)
    else:
        raise AssertionError("an unknown denoise method must raise")


# --------------------------------------------------------------------------
# the chain
# --------------------------------------------------------------------------


def test_preprocess_chain_records_everything():
    frames, _ = moving_spots_movie(n_frames=8, seed=8)
    movie = _movie(frames)
    out, record = preprocess(movie, background="tophat", bleach="ratio", correct_drift=False)

    assert isinstance(out, Movie) and out is not movie
    assert out.frames.dtype == np.float32
    for key in ("background", "bleach", "denoise", "drift", "drift_px_per_frame"):
        assert key in record, key
    assert record["background"]["method"] == "tophat"
    assert record["bleach"]["method"] == "ratio"
    assert record["drift"]["applied"] is False
    # The drift estimate must be present even though it was not applied, so QC
    # can raise drift_uncorrected.
    assert record["drift_px_per_frame"] is not None
    assert len(record["drift_px_per_frame"]) == 2

    # The whole record must be JSON-serialisable, since it lands in params.
    import json

    json.dumps(record)


def test_preprocess_can_skip_drift_estimation():
    frames, _ = moving_spots_movie(n_frames=5, seed=9)
    _, record = preprocess(_movie(frames), estimate_drift_always=False, correct_drift=False)
    assert record["drift_px_per_frame"] is None


def test_preprocess_drift_correction_applies():
    import scipy.ndimage as ndi

    rng = np.random.default_rng(10)
    shape = (80, 80)
    base = np.full(shape, 100.0)
    for _ in range(20):
        base += gaussian_spot(shape, rng.uniform(8, 72), rng.uniform(8, 72), 1.8, 1.8, 0.0, 400.0)
    n = 6
    frames = np.stack([ndi.shift(base, (0.8 * t, 0.0), order=3, mode="nearest") for t in range(n)])
    out, record = preprocess(_movie(frames), background="none", correct_drift=True)
    assert record["drift"]["applied"] is True
    assert abs(record["drift_px_per_frame"][0] - 0.8) < 0.2, record["drift_px_per_frame"]

    interior = (slice(12, -12), slice(12, -12))
    residual = np.abs(out.frames[-1][interior] - out.frames[0][interior]).max()
    raw = np.abs(frames[-1][interior] - frames[0][interior]).max()
    assert residual < 0.4 * raw, (residual, raw)


def test_preprocess_improves_detection_on_uneven_background():
    """The end-to-end point of background subtraction."""
    from mtrack.detect import detect_spots

    shape = (128, 128)
    n = 5
    rng = np.random.default_rng(11)
    centres = [(30.0, 30.0), (60.0, 64.0), (96.0, 40.0), (40.0, 100.0)]
    frames = np.empty((n, *shape))
    for t in range(n):
        image = _gradient_background(shape, amplitude=3000.0)
        for y, x in centres:
            image += gaussian_spot(shape, y, x, 1.5, 1.5, 0.0, 300.0)
        frames[t] = image + rng.normal(0.0, 10.0, shape)
    movie = _movie(frames)

    corrected, _ = preprocess(movie, background="gaussian", background_radius_px=15.0)
    n_raw = len(detect_spots(movie, sigma_px=1.5))
    n_corrected = len(detect_spots(corrected, sigma_px=1.5))
    expected = n * len(centres)
    print(f"    detections raw={n_raw} corrected={n_corrected} truth={expected}")
    assert n_corrected == expected, (n_corrected, expected)


def test_public_controls_reject_invalid_values_before_processing():
    """Controls that define provenance must not be coerced or silently ignored."""
    movie = _movie(np.ones((3, 16, 16), dtype=np.float32))
    bad_calls = [
        (lambda: subtract_background(movie, "gaussian", float("nan")), "radius_px"),
        (lambda: subtract_background(movie, "gaussian", "15"), "radius_px"),
        (lambda: subtract_background(movie, "gaussian", 15, 1), "clip_negative"),
        (lambda: correct_bleach(movie, "ratio", reference="typo"), "reference"),
        (lambda: denoise(movie, "gaussian", -1.0), "sigma"),
        (lambda: denoise(movie, "gaussian", float("inf")), "sigma"),
        (
            lambda: estimate_drift_with_report(
                movie, max_drift_px_per_frame=float("nan")
            ),
            "max_drift_px_per_frame",
        ),
        (
            lambda: estimate_drift_with_report(movie, max_phasediff_rad=-1.0),
            "max_phasediff_rad",
        ),
        (lambda: estimate_drift_with_report(movie, upsample=0), "upsample"),
        (lambda: estimate_drift_with_report(movie, upsample=1.5), "upsample"),
        (lambda: estimate_drift_with_report(movie, upsample=True), "upsample"),
        (
            lambda: estimate_drift_with_report(movie, normalization="typo"),
            "normalization",
        ),
        (
            lambda: apply_drift(
                movie, np.array([[0.0, 0.0], [np.nan, 0.0], [0.0, 0.0]])
            ),
            "finite",
        ),
        (lambda: apply_drift(movie, np.zeros((3, 2)), order=1.5), "order"),
        (lambda: apply_drift(movie, np.zeros((3, 2)), mode="typo"), "mode"),
        (
            lambda: preprocess(
                movie,
                background="none",
                bleach="none",
                denoise_method="none",
                correct_drift="false",
            ),
            "correct_drift",
        ),
    ]
    for call, field in bad_calls:
        try:
            call()
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(f"invalid {field} control was accepted")


def test_public_control_boundaries_remain_valid_and_are_recorded_exactly():
    movie = _movie(np.ones((1, 16, 16), dtype=np.float32))

    _, drift = estimate_drift_with_report(
        movie,
        upsample=np.int64(1),
        max_phasediff_rad=np.float64(0.0),
    )
    assert drift["max_phasediff_rad"] == 0.0
    assert drift["estimable"] is True

    _, shifted = apply_drift(movie, np.zeros((1, 2)), order=np.int64(0))
    assert shifted["order"] == 0
    _, background = subtract_background(
        movie, "none", radius_px=np.float64(0.0), clip_negative=np.bool_(False)
    )
    assert background == {
        "method": "none",
        "radius_px": 0.0,
        "clip_negative": False,
    }
    _, smooth = denoise(movie, "none", sigma=0.0)
    assert smooth == {"method": "none", "sigma_px": 0.0}
    _, chain = preprocess(
        movie,
        background="none",
        background_radius_px=0.0,
        bleach="none",
        denoise_method="none",
        denoise_sigma=0.0,
        estimate_drift_always=False,
    )
    assert chain["background"]["radius_px"] == 0.0
    assert chain["denoise"]["sigma_px"] == 0.0


# --------------------------------------------------------------------------

if __name__ == "__main__":
    import traceback

    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failures = 0
    for fn in tests:
        try:
            fn()
        except Exception:
            failures += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
        else:
            print(f"ok   {fn.__name__}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    sys.exit(1 if failures else 0)

"""Tests for mtrack.detect.

Runnable either with pytest or directly (``python test_detect.py``), because
pytest is not guaranteed to be installed in the analysis conda env.
"""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from _synthetic import gaussian_spot, match_to_truth, moving_spots_movie  # noqa: E402

import mtrack.detect as detect_module  # noqa: E402
from mtrack.detect import (  # noqa: E402
    DEFAULT_THRESHOLD_SNR,
    detect_spots,
    dog_response,
    estimate_noise,
    find_threshold_knee,
    null_peak_level,
    plateau_index,
    static_background_fraction,
    steerable_response,
    suggest_params,
    threshold_for_negative_control,
)
from mtrack.types import DETECTION_COLUMNS, Calibration, Movie, SourceMeta  # noqa: E402

CALIB = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")
REPO_ROOT = Path(__file__).resolve().parents[2]


def _movie(**kw) -> Movie:
    frames, truth = moving_spots_movie(**kw)
    return Movie(frames=frames, calib=CALIB), truth


def _legacy_find_threshold_knee(
    responses,
    noise,
    min_separation_px,
    thresholds=None,
    flat_slope=0.15,
    drop_fraction=0.1,
    persistence=3,
):
    """The pre-searchsorted implementation, kept only as a test oracle."""
    if thresholds is None:
        thresholds = np.arange(2.0, 30.5, 0.5)
    thresholds = np.asarray(thresholds, dtype=float)
    counts = np.array(
        [
            float(
                np.median(
                    [
                        detect_module._local_maxima(
                            response, threshold * noise, min_separation_px
                        )[0].size
                        for response in responses
                    ]
                )
            )
            for threshold in thresholds
        ]
    )
    at, diag = plateau_index(
        thresholds,
        counts,
        flat_slope=flat_slope,
        drop_fraction=drop_fraction,
        persistence=persistence,
    )
    diag["thresholds"] = [round(float(threshold), 2) for threshold in thresholds]
    diag["counts"] = [float(count) for count in counts]
    if at is None:
        return None, diag
    knee = float(thresholds[at])
    diag["knee"] = knee
    diag["knee_count"] = float(counts[at])
    return knee, diag


def _suggest_params_with_legacy_knee(movie, method="dog"):
    """Capture the complete suggestion produced by the old knee sweep."""
    current = detect_module.find_threshold_knee
    detect_module.find_threshold_knee = _legacy_find_threshold_knee
    try:
        return detect_module.suggest_params(movie, method=method)
    finally:
        detect_module.find_threshold_knee = current


# --------------------------------------------------------------------------


def test_detection_columns_exact():
    """The table must carry exactly the contract's columns, in order, first."""
    movie, _ = _movie(n_frames=3)
    det = detect_spots(movie, sigma_px=1.5)
    assert tuple(det.columns[: len(DETECTION_COLUMNS)]) == DETECTION_COLUMNS
    assert det["frame"].dtype.kind == "i", det["frame"].dtype
    assert det["det_id"].dtype.kind == "i"
    # det_id unique across the whole movie, not per frame.
    assert det["det_id"].is_unique
    assert len(det) > 0


def test_finds_every_spot_no_false_positives():
    """All three detectors should return exactly one detection per true spot."""
    n_frames, n_spots = 8, 5
    movie, truth = _movie(n_frames=n_frames)
    expected = n_frames * n_spots
    for method in ("dog", "log", "steerable"):
        det = detect_spots(movie, method=method, sigma_px=1.5)
        assert len(det) == expected, (
            f"{method}: got {len(det)} detections, expected exactly {expected} "
            f"({n_spots} spots x {n_frames} frames)"
        )


def test_subpixel_localisation_accuracy():
    """Localisation error must be well under a pixel at SNR ~ 40."""
    movie, truth = _movie(n_frames=6, noise_sigma=10.0)
    for method, tol in (("dog", 0.35), ("log", 0.35), ("steerable", 0.7)):
        det = detect_spots(movie, method=method, sigma_px=1.5)
        errors = []
        for frame, centres in truth.items():
            sel = det[det["frame"] == frame]
            errors.extend(
                match_to_truth(sel["y_px"].to_numpy(), sel["x_px"].to_numpy(), centres)
            )
        errors = np.asarray(errors)
        assert np.median(errors) < tol, (
            f"{method}: median localisation error {np.median(errors):.3f} px "
            f"exceeds {tol} px"
        )
        assert np.all(np.isfinite(errors))


def test_subpixel_beats_integer_grid():
    """Sub-pixel refinement must actually improve on the integer maximum."""
    movie, truth = _movie(n_frames=6, noise_sigma=8.0)
    errs = {}
    for subpixel in ("none", "centroid", "parabolic"):
        det = detect_spots(movie, sigma_px=1.5, subpixel=subpixel)
        e = []
        for frame, centres in truth.items():
            sel = det[det["frame"] == frame]
            e.extend(match_to_truth(sel["y_px"].to_numpy(), sel["x_px"].to_numpy(), centres))
        errs[subpixel] = float(np.median(e))
    assert errs["centroid"] < errs["none"], errs
    assert errs["parabolic"] < errs["none"], errs


def test_dog_response_is_not_double_scale_normalised():
    """The DoG peak over sigma must land at sigma_s / sqrt(ratio), not run away.

    This is the regression guard for the bug where an extra ``sigma**2`` factor
    made the response monotonically increasing in sigma, so every scale sweep
    returned the largest sigma offered.
    """
    shape = (96, 96)
    true_sigma = 2.0
    image = np.full(shape, 100.0) + gaussian_spot(shape, 48, 48, true_sigma, true_sigma)
    sigmas = np.geomspace(0.6, 8.0, 30)
    peak = [dog_response(image, float(s))[48, 48] for s in sigmas]
    best = float(sigmas[int(np.argmax(peak))])
    expected = true_sigma / np.sqrt(1.6)
    assert abs(best - expected) / expected < 0.15, (
        f"DoG response peaked at sigma={best:.3f}, expected ~{expected:.3f}"
    )
    # And it must fall off again at large sigma rather than plateau.
    assert peak[-1] < 0.5 * max(peak)


def test_threshold_snr_is_in_noise_units():
    """Raising threshold_snr must monotonically reduce detections, and the
    absolute threshold must be an independent route to the same behaviour."""
    movie, _ = _movie(n_frames=4, noise_sigma=25.0, amplitude=300.0)
    counts = [len(detect_spots(movie, sigma_px=1.5, threshold_snr=t)) for t in (3, 5, 8, 15)]
    assert counts == sorted(counts, reverse=True), counts
    assert counts[0] > counts[-1]
    abs_few = len(detect_spots(movie, sigma_px=1.5, threshold_abs=1e9))
    assert abs_few == 0


def test_null_peak_level_is_higher_for_the_bank():
    """A max-over-orientations statistic must show a heavier tail than one filter.

    This is what justifies the per-method defaults in DEFAULT_THRESHOLD_SNR; if
    it ever stops holding, those defaults are wrong.
    """
    dog_level = null_peak_level((256, 256), 10.0, method="dog", sigma_px=1.5)
    bank_level = null_peak_level((256, 256), 10.0, method="steerable", sigma_px=1.5)
    assert 3.5 < dog_level < 6.0, dog_level
    assert bank_level > dog_level + 1.0, (dog_level, bank_level)
    assert DEFAULT_THRESHOLD_SNR["steerable"] > DEFAULT_THRESHOLD_SNR["dog"]


def test_default_thresholds_reject_pure_noise():
    """On a signal-free movie the default thresholds must find (almost) nothing."""
    rng = np.random.default_rng(5)
    frames = (rng.normal(100.0, 10.0, (5, 256, 256))).astype(np.float32)
    movie = Movie(frames=frames, calib=CALIB)
    for method in ("dog", "steerable"):
        det = detect_spots(movie, method=method, sigma_px=1.5)
        per_frame = len(det) / frames.shape[0]
        assert per_frame <= 1.0, (
            f"{method}: {per_frame:.1f} detections/frame on pure noise at the "
            f"default threshold {DEFAULT_THRESHOLD_SNR[method]}"
        )


def test_edge_margin_and_min_separation():
    shape = (64, 64)
    image = np.full(shape, 100.0)
    image += gaussian_spot(shape, 2.0, 32.0)      # within the margin
    image += gaussian_spot(shape, 32.0, 32.0)     # safely inside
    image += gaussian_spot(shape, 33.2, 33.2)     # 1.7 px from the previous one
    movie = Movie(frames=image[None].astype(np.float32), calib=CALIB)

    det = detect_spots(movie, sigma_px=1.5, edge_margin_px=5.0, min_separation_px=3.0)
    assert np.all(det["y_px"] >= 5.0)
    assert np.all(det["y_px"] <= shape[0] - 5.0)
    # The close pair must have been merged into one.
    near_centre = det[(det["y_px"] > 25) & (det["y_px"] < 40)]
    assert len(near_centre) == 1, near_centre[["y_px", "x_px"]]


def test_snr_tracks_real_signal_level():
    """SNR must rise with amplitude and fall with noise, and be finite."""
    shape = (64, 64)

    def one(amplitude: float, noise: float) -> float:
        rng = np.random.default_rng(2)
        image = np.full(shape, 100.0) + gaussian_spot(shape, 32, 32, 1.5, 1.5, 0.0, amplitude)
        image = image + rng.normal(0.0, noise, shape)
        movie = Movie(frames=image[None].astype(np.float32), calib=CALIB)
        det = detect_spots(movie, sigma_px=1.5, threshold_snr=3.0)
        assert len(det) >= 1
        row = det.iloc[int(np.argmin(np.hypot(det["y_px"] - 32, det["x_px"] - 32)))]
        return float(row["snr"])

    bright, dim = one(600.0, 10.0), one(120.0, 10.0)
    noisy = one(600.0, 40.0)
    assert np.isfinite(bright) and np.isfinite(dim) and np.isfinite(noisy)
    assert bright > dim, (bright, dim)
    assert bright > noisy, (bright, noisy)
    # A 600-amplitude spot on sigma=10 noise should be tens of sigma, not 2 or 2000.
    assert 10.0 < bright < 200.0, bright


def test_steerable_recovers_comet_orientation():
    """The bank's angle must match a known elongated spot's orientation."""
    shape = (96, 96)
    rng = np.random.default_rng(7)
    for true_deg in (0, 25, 50, 75, 110, 155):
        theta = np.deg2rad(true_deg)
        image = np.full(shape, 100.0) + gaussian_spot(
            shape, 48, 48, sigma_y=1.5, sigma_x=4.5, theta=theta, amplitude=500.0
        )
        image = image + rng.normal(0.0, 8.0, shape)
        movie = Movie(frames=image[None].astype(np.float32), calib=CALIB)
        det = detect_spots(movie, method="steerable", sigma_px=1.5, elongation=3.0)
        assert len(det) >= 1, f"no detection at {true_deg} deg"
        row = det.iloc[int(np.argmin(np.hypot(det["y_px"] - 48, det["x_px"] - 48)))]
        got = np.rad2deg(float(row["angle_rad"]))
        # Orientation is modulo 180 degrees.
        err = abs((got - true_deg + 90) % 180 - 90)
        assert err < 12.0, f"true {true_deg} deg, got {got:.1f} deg (error {err:.1f})"
        assert row["elongation"] > 1.3, f"elongation {row['elongation']:.2f} at {true_deg} deg"


def test_elongation_separates_round_from_elongated():
    shape = (96, 96)
    rng = np.random.default_rng(3)

    def elong(sigma_x: float) -> float:
        image = np.full(shape, 100.0) + gaussian_spot(
            shape, 48, 48, sigma_y=1.5, sigma_x=sigma_x, theta=0.0, amplitude=500.0
        )
        image = image + rng.normal(0.0, 6.0, shape)
        movie = Movie(frames=image[None].astype(np.float32), calib=CALIB)
        det = detect_spots(movie, method="steerable", sigma_px=1.5, threshold_snr=6.0)
        row = det.iloc[int(np.argmin(np.hypot(det["y_px"] - 48, det["x_px"] - 48)))]
        return float(row["elongation"])

    round_e, long_e = elong(1.5), elong(5.0)
    assert round_e < 1.35, round_e
    assert long_e > round_e + 0.4, (round_e, long_e)


def test_steerable_response_is_dc_free():
    """A flat image, and a linear ramp, must give ~zero ridge response."""
    flat = np.full((64, 64), 500.0, dtype=np.float32)
    resp, _ = steerable_response(flat, 1.5, 3.0, 8)
    assert np.abs(resp).max() < 1e-3 * 500.0, np.abs(resp).max()

    ramp = np.tile(np.linspace(0, 1000, 64, dtype=np.float32), (64, 1))
    resp, _ = steerable_response(ramp, 1.5, 3.0, 8)
    interior = resp[10:-10, 10:-10]
    assert np.abs(interior).max() < 5.0, np.abs(interior).max()


def test_estimate_noise_is_robust_to_spots():
    """MAD-based noise must ignore bright outliers that would inflate std()."""
    rng = np.random.default_rng(1)
    image = rng.normal(0.0, 5.0, (128, 128))
    assert abs(estimate_noise(image) - 5.0) < 0.5
    image[::16, ::16] = 5000.0  # 0.4% of pixels, very bright
    robust = estimate_noise(image)
    assert abs(robust - 5.0) < 0.6, robust
    assert image.std() > 3 * robust  # std is wrecked; MAD is not
    assert estimate_noise(np.zeros((8, 8))) == 0.0


# --------------------------------------------------------------------------
# A zero MAD is a failed measurement, not a noise-free frame.
# --------------------------------------------------------------------------


def _two_spot_frame(bright_amp=1000.0, dim_amp=20.0, shape=(128, 128)):
    """One noise-free frame: a bright spot at (32, 32), a dim one at (96, 96)."""
    frame = np.zeros(shape, dtype=np.float64)
    frame += gaussian_spot(shape, 32, 32, 1.5, 1.5, 0.0, bright_amp)
    frame += gaussian_spot(shape, shape[0] - 32, shape[1] - 32, 1.5, 1.5, 0.0, dim_amp)
    return frame.astype(np.float32)


def _detect_quietly(movie, **kw):
    """``detect_spots`` with the unmeasurable-noise warning captured, not shown."""
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = detect_spots(movie, **kw)
    return out, [str(w.message) for w in caught]


def test_zero_mad_threshold_is_not_relative_to_the_brightest_object():
    """With zero response MAD, a dim spot's survival must be independent of a brighter
    neighbour. A frame-relative cutoff would let one artefact raise the threshold for
    the whole image.
    """
    dim_yx = (96.0, 96.0)
    for bright_amp in (100.0, 400.0, 1000.0, 20000.0):
        movie = Movie(frames=_two_spot_frame(bright_amp=bright_amp)[None], calib=CALIB)
        det, _ = _detect_quietly(movie, sigma_px=1.5)
        found = {(round(r.y_px, 1), round(r.x_px, 1)) for r in det.itertuples()}
        assert dim_yx in found, (
            f"the dim spot disappeared when the *other* spot was brightened to "
            f"{bright_amp:g}; the threshold is tracking frame brightness rather "
            f"than the requested SNR. found={sorted(found)}"
        )
        assert (32.0, 32.0) in found, sorted(found)

    # And the SNR rule on a zero-noise response is exactly a zero cut, so the
    # two routes must agree detection for detection.
    movie = Movie(frames=_two_spot_frame()[None], calib=CALIB)
    by_snr, _ = _detect_quietly(movie, sigma_px=1.5)
    by_abs = detect_spots(movie, sigma_px=1.5, threshold_abs=0.0)
    assert len(by_snr) == len(by_abs) == 2, (len(by_snr), len(by_abs))
    assert np.allclose(
        by_snr[["y_px", "x_px"]].to_numpy(), by_abs[["y_px", "x_px"]].to_numpy()
    )


def test_unmeasurable_response_noise_is_recorded_and_warned():
    """A threshold that could not be applied must be visible in the result.

    The arithmetic is only half of it: a caller handed a detection count has no
    way to know the count answers a different question from the one asked, so
    the abandoned criterion has to reach them. Both surfaces are asserted —
    ``.attrs`` because that is what a script reads, the warning because that is
    what a person at a prompt sees.
    """
    movie = Movie(frames=_two_spot_frame()[None], calib=CALIB)
    det, messages = _detect_quietly(movie, sigma_px=1.5)

    recorded = det.attrs["mtrack_detect"]
    assert recorded["threshold_snr_applied_to_all_frames"] is False, recorded
    assert recorded["frames_without_measurable_noise"] == [0], recorded
    assert recorded["n_frames_without_measurable_noise"] == 1, recorded
    assert recorded["threshold_snr"] == DEFAULT_THRESHOLD_SNR["dog"], recorded
    assert 0.0 < recorded["tied_response_fraction"] <= 1.0, recorded

    assert len(messages) == 1, messages
    assert "could not be applied on 1 of 1 frames" in messages[0], messages[0]

    # The empty-result path has to carry it too: a run that returned nothing is
    # exactly the run whose caller most needs to know the threshold was not the
    # one they asked for.
    empty = Movie(frames=np.zeros((2, 64, 64), dtype=np.float32), calib=CALIB)
    det_empty, _ = _detect_quietly(empty, sigma_px=1.5)
    assert len(det_empty) == 0
    assert det_empty.attrs["mtrack_detect"]["n_frames_without_measurable_noise"] == 2


def test_measurable_noise_leaves_the_threshold_and_the_record_alone():
    """The ordinary path must be untouched, and must say so.

    Without this the previous two tests are satisfied by a detector that gives
    up on every frame.
    """
    frames, _ = moving_spots_movie(n_frames=3, noise_sigma=10.0, seed=11)
    movie = Movie(frames=frames, calib=CALIB)
    det, messages = _detect_quietly(movie, sigma_px=1.5)

    assert messages == [], messages
    recorded = det.attrs["mtrack_detect"]
    assert recorded["threshold_snr_applied_to_all_frames"] is True, recorded
    assert recorded["frames_without_measurable_noise"] == [], recorded
    assert recorded["tied_response_fraction"] is None, recorded
    assert recorded["n_frames"] == 3, recorded
    assert len(det) > 0

    # threshold_abs takes over the record rather than leaving a stale snr in it.
    absolute = detect_spots(movie, sigma_px=1.5, threshold_abs=5.0)
    assert absolute.attrs["mtrack_detect"]["threshold_abs"] == 5.0
    assert absolute.attrs["mtrack_detect"]["threshold_snr"] is None


def test_suggest_params_does_not_promise_counts_detect_spots_will_not_produce():
    """With zero response MAD, the suggestion's threshold ladder must describe what the
    detector will do.
    """
    frames = np.stack([_two_spot_frame() for _ in range(3)])
    movie = Movie(frames=frames, calib=CALIB)
    suggestion = suggest_params(movie)

    assert suggestion["noise_response"] == 0.0
    assert suggestion["noise_response_measurable"] is False, suggestion
    assert "THE THRESHOLD WAS NOT APPLIED" in suggestion["note"], suggestion["note"]

    # A zero response MAD cannot support a measured knee. Equal thresholds produce a flat
    # count curve by construction.
    assert suggestion["knee_found"] is False, suggestion
    assert suggestion["threshold_knee"] is None, suggestion

    # Likewise the slope. 0.0 reads as "the count is a property of the movie,
    # not of the threshold" and clears mtrack.qc's bound, which is the most
    # reassuring possible summary of a threshold that never varied.
    assert suggestion["detection_count_log_slope"] is None, suggestion

    actual, _ = _detect_quietly(
        movie, sigma_px=suggestion["sigma_px"],
        threshold_snr=suggestion["threshold_snr"],
        min_separation_px=suggestion["min_separation_px"],
        edge_margin_px=suggestion["edge_margin_px"],
    )
    per_frame = len(actual) / frames.shape[0]
    assert suggestion["detections_per_frame_at_threshold"] > 0, suggestion
    assert abs(suggestion["detections_per_frame_at_threshold"] - per_frame) <= 1.0, (
        f"suggestion promises "
        f"{suggestion['detections_per_frame_at_threshold']} detections/frame, "
        f"detect_spots produces {per_frame}"
    )


def test_suggest_params_measures_spot_size():
    """The suggested sigma must match the true spot width within 15%."""
    for true_sigma in (1.0, 1.5, 2.5):
        frames, _ = moving_spots_movie(
            n_frames=4, sigma_px=true_sigma, noise_sigma=10.0, seed=3
        )
        movie = Movie(frames=frames, calib=CALIB)
        suggestion = suggest_params(movie)
        got = suggestion["sigma_px"]
        assert abs(got - true_sigma) / true_sigma < 0.15, (
            f"true sigma {true_sigma}, suggested {got}"
        )
        assert suggestion["n_peaks_measured"] > 0
        assert suggestion["threshold_snr"] >= 3.0
        assert "note" in suggestion and len(suggestion["note"]) > 40


def test_suggest_params_never_converts_spot_size_through_fallback_pixels():
    frames, _ = moving_spots_movie(
        n_frames=4, sigma_px=1.5, noise_sigma=10.0, seed=3
    )
    suggestion = suggest_params(Movie(frames=frames))
    note = suggestion["note"]
    assert "px FWHM" in note
    assert "physical FWHM is unavailable" in note
    assert "um FWHM" not in note
    assert "placeholder 0.1 um" not in note


def test_suggest_params_threshold_is_method_specific():
    frames, _ = moving_spots_movie(n_frames=4, seed=3)
    movie = Movie(frames=frames, calib=CALIB)
    dog = suggest_params(movie, method="dog")
    bank = suggest_params(movie, method="steerable")
    assert bank["threshold_snr"] > dog["threshold_snr"], (dog, bank)
    # And the suggested settings must actually work.
    det = detect_spots(
        movie, method="steerable",
        sigma_px=bank["sigma_px"], threshold_snr=bank["threshold_snr"],
    )
    assert len(det) == 4 * 5, len(det)


def test_suggest_params_rejects_controls_that_would_make_evidence_invalid():
    """Parameter suggestions must not return NaN or the wrong detector path."""
    movie = Movie(
        frames=np.zeros((2, 16, 16), dtype=np.float32),
        calib=CALIB,
    )
    invalid = (
        ({"method": "bogus"}, "method"),
        ({"sigma_range": (2.0, 1.0)}, "sigma_range"),
        ({"sigma_range": (float("nan"), 2.0)}, "sigma_range"),
        ({"n_scales": 0}, "n_scales"),
        ({"n_scales": 1}, "n_scales"),
        ({"max_frames": 0}, "max_frames"),
        ({"safety": float("nan")}, "safety"),
        ({"use_knee": "false"}, "use_knee"),
    )
    for kwargs, field in invalid:
        try:
            suggest_params(movie, **kwargs)
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(f"suggest_params accepted invalid {field}: {kwargs!r}")


def _asymmetric_comet(shape=(96, 120), cy=48.0, cx=60.0, noise=6.0, seed=0):
    """A comet with a sharp leading edge at +x and a decaying tail behind it."""
    yy, xx = np.mgrid[0 : shape[0], 0 : shape[1]]
    along, across = xx - cx, yy - cy
    head = np.exp(-np.clip(along, 0, None) ** 2 / (2 * 1.2 ** 2))
    tail = np.exp(-np.clip(-along, 0, None) / 4.0)
    profile = np.where(along >= 0, head, tail)
    image = 100.0 + 600.0 * profile * np.exp(-across ** 2 / (2 * 1.5 ** 2))
    rng = np.random.default_rng(seed)
    return (image + rng.normal(0.0, noise, shape)).astype(np.float32)


def test_tip_estimate_leads_the_centroid():
    """The plus end must come out ahead of the centroid, on the sharp side.

    An EB comet's intensity peaks at the growing end and decays behind it, so a
    centroid sits systematically *behind* the plus end. Biologists want the plus
    end (distance from the centrosome, microtubule length), so it is reported
    separately while y_px/x_px stay the centroid.
    """
    cx = 60.0
    image = _asymmetric_comet(cx=cx)
    movie = Movie(frames=image[None], calib=CALIB)
    det = detect_spots(movie, method="steerable", sigma_px=1.5, elongation=3.0,
                       threshold_snr=6.0)
    assert {
        "tip_y_px",
        "tip_x_px",
        "comet_halfmax_extent_px",
        "comet_front_halfwidth_px",
        "comet_rear_halfwidth_px",
        "tip_direction_asymmetry",
        "comet_length_px",
    } <= set(det.columns)

    row = det.iloc[int(np.argmin(np.hypot(det["y_px"] - 48.0, det["x_px"] - cx)))]
    assert np.isfinite(row["tip_x_px"]) and np.isfinite(row["comet_length_px"])
    # The tip leads the centroid, and both are near the true comet.
    assert row["tip_x_px"] > row["x_px"], (row["tip_x_px"], row["x_px"])
    assert abs(row["tip_x_px"] - cx) < 3.0, row["tip_x_px"]
    # The tip stays on the comet axis (no drift across it).
    assert abs(row["tip_y_px"] - row["y_px"]) < 1.0
    # A plausible EB comet length, not a degenerate 0 or the whole window.
    assert 1.0 < row["comet_length_px"] < 25.0, row["comet_length_px"]
    assert row["comet_halfmax_extent_px"] == row["comet_length_px"]
    assert np.isclose(
        row["comet_halfmax_extent_px"],
        row["comet_front_halfwidth_px"] + row["comet_rear_halfwidth_px"],
    )
    assert 0.0 <= row["tip_direction_asymmetry"] <= 1.0


def test_incomplete_measurement_support_is_null_and_named():
    """A border copy is not evidence for photometry or a profile crossing."""
    image = _asymmetric_comet(cx=20.0)
    movie = Movie(frames=image[None], calib=CALIB)
    det = detect_spots(
        movie,
        method="steerable",
        sigma_px=1.5,
        elongation=3.0,
        threshold_snr=6.0,
        edge_margin_px=0.0,
    )
    row = det.iloc[
        int(np.argmin(np.hypot(det["y_px"] - 48.0, det["x_px"] - 20.0)))
    ]
    # The 6 px photometry annulus fits, but the 27 px profile does not.  The
    # detection remains linkable while the unsupported profile measurements do
    # not become plausible-looking numbers sampled from replicated edge pixels.
    assert np.isfinite(row["intensity"])
    assert np.isnan(row["tip_x_px"])
    assert np.isnan(row["comet_halfmax_extent_px"])
    provenance = det.attrs["mtrack_detect"]["measurement_provenance"]
    assert int(row["det_id"]) in provenance[
        "detections_with_incomplete_tip_profile_support"
    ]
    assert provenance["tip_profile_support_complete_for_all_detections"] is False
    assert provenance["incomplete_support_policy"] == (
        "measurement_null_detection_retained"
    )


def test_photometry_stage_and_support_are_explicit():
    image = _asymmetric_comet(cx=60.0)
    movie = Movie(frames=image[None], calib=CALIB)
    loaded = detect_spots(movie, sigma_px=1.5, threshold_snr=6.0)
    loaded_record = loaded.attrs["mtrack_detect"]["measurement_provenance"]
    assert loaded_record["detection_image_stage"] == "loaded"
    assert loaded_record["photometry_image_stage"] == "loaded"
    assert loaded_record["profile_measurement_image_stage"] is None
    assert loaded_record["photometry_support_complete_for_all_detections"] is True

    movie.meta.__dict__["_image_stage"] = "analysis_preprocessed"
    processed = detect_spots(movie, method="steerable", sigma_px=1.5, threshold_snr=6.0)
    processed_record = processed.attrs["mtrack_detect"]["measurement_provenance"]
    assert processed_record["detection_image_stage"] == "analysis_preprocessed"
    assert processed_record["photometry_image_stage"] == "analysis_preprocessed"
    assert processed_record["profile_measurement_image_stage"] == (
        "analysis_preprocessed"
    )


def test_comet_length_grows_with_comet_size():
    """comet_length_px must track the actual comet extent, since it is itself a
    reported quantity that scales with growth rate."""
    lengths = []
    for decay in (2.0, 6.0):
        yy, xx = np.mgrid[0:96, 0:140]
        along, across = xx - 70.0, yy - 48.0
        head = np.exp(-np.clip(along, 0, None) ** 2 / (2 * 1.2 ** 2))
        tail = np.exp(-np.clip(-along, 0, None) / decay)
        image = 100.0 + 600.0 * np.where(along >= 0, head, tail) * np.exp(
            -across ** 2 / (2 * 1.5 ** 2)
        )
        rng = np.random.default_rng(1)
        movie = Movie(frames=(image + rng.normal(0, 5.0, image.shape))[None].astype(np.float32),
                      calib=CALIB)
        det = detect_spots(movie, method="steerable", sigma_px=1.5, threshold_snr=6.0)
        row = det.iloc[int(np.argmin(np.hypot(det["y_px"] - 48.0, det["x_px"] - 70.0)))]
        lengths.append(float(row["comet_length_px"]))
    assert lengths[1] > lengths[0] * 1.3, lengths


def test_comet_length_does_not_depend_on_the_sampling_window():
    """Regression guard: the width must measure the comet, not the window.

    Two bugs made it track ``reach`` instead. The background was read from the
    profile's own ends, which sit inside the tail when the window is short; and
    the profile used a fixed sample *count*, so resolution degraded as the
    window grew and crossings were interpolated between ever-more-distant
    samples. Together they moved the same comets from 5.47 to 7.24 px purely by
    changing ``elongation``, which is a filter parameter and says nothing about
    how long a real tail is.
    """
    # A comet with a sharp front and a long exponential rear, so window length
    # genuinely matters.
    yy, xx = np.mgrid[0:96, 0:200]
    along, across = xx - 100.0, yy - 48.0
    profile = np.where(along >= 0, np.exp(-np.clip(along, 0, None) ** 2 / (2 * 1.2 ** 2)),
                       np.exp(along / 7.0))
    image = 100.0 + 600.0 * profile * np.exp(-across ** 2 / (2 * 1.5 ** 2))
    rng = np.random.default_rng(4)
    movie = Movie(frames=(image + rng.normal(0, 5.0, image.shape))[None].astype(np.float32),
                  calib=CALIB)

    lengths = []
    for elongation in (3.0, 5.0, 8.0):
        det = detect_spots(movie, method="steerable", sigma_px=1.5,
                           elongation=elongation, threshold_snr=6.0)
        row = det.iloc[int(np.argmin(np.hypot(det["y_px"] - 48.0, det["x_px"] - 100.0)))]
        lengths.append(float(row["comet_length_px"]))

    spread = max(lengths) - min(lengths)
    assert spread < 1.0, (
        f"comet_length_px varied by {spread:.2f} px across sampling windows "
        f"{lengths}; it must measure the comet, not the window"
    )
    assert all(
        np.isfinite(length) and length > 1.0 for length in lengths
    ), lengths


def test_tip_columns_are_opt_in_for_dog():
    """Default dog output must be unchanged; the tip is available on request."""
    movie = Movie(frames=_asymmetric_comet()[None], calib=CALIB)
    plain = detect_spots(movie, sigma_px=1.5, threshold_snr=6.0)
    assert "tip_x_px" not in plain.columns
    assert tuple(plain.columns[: len(DETECTION_COLUMNS)]) == DETECTION_COLUMNS

    opted = detect_spots(movie, sigma_px=1.5, threshold_snr=6.0, estimate_tip=True)
    assert "tip_x_px" in opted.columns
    # y_px/x_px must be untouched by asking for the tip.
    assert np.allclose(plain["x_px"].to_numpy(), opted["x_px"].to_numpy())


def test_find_threshold_knee_locates_the_shelf():
    """The count-vs-threshold curve has a noise cliff and a signal shelf; the
    knee is the boundary, and it is what makes the tool self-tuning."""
    frames, _ = moving_spots_movie(n_frames=6, noise_sigma=12.0, seed=5)
    responses = [dog_response(frames[t], 1.5) for t in range(frames.shape[0])]
    noise = float(np.median([estimate_noise(r) for r in responses]))

    knee, diag = find_threshold_knee(responses, noise, min_separation_px=3.0)
    assert knee is not None, diag
    assert 3.0 <= knee <= 10.0, knee
    counts = np.array(diag["counts"])
    # Cliff then shelf: many more detections at the low end, flat at the high end.
    assert counts[0] > 3 * counts[-1], counts
    # At the knee the count is close to the truth (5 spots per frame).
    assert abs(diag["knee_count"] - 5.0) <= 2.0, diag["knee_count"]

    # Pure noise has no shelf, so there is no honest threshold to report.
    rng = np.random.default_rng(2)
    pure = [dog_response(rng.normal(100.0, 10.0, (192, 192)).astype(np.float32), 1.5)
            for _ in range(3)]
    pure_noise = float(np.median([estimate_noise(r) for r in pure]))
    knee_none, diag_none = find_threshold_knee(
        pure, pure_noise, min_separation_px=3.0, thresholds=np.arange(2.0, 4.1, 0.5)
    )
    assert knee_none is None, diag_none
    assert "reason" in diag_none


def test_threshold_sweep_preserves_strict_boundary_edges_and_plateaus():
    """Counting keeps the old strict ``>`` cut and all maximum-filter ties."""
    response = np.full((24, 24), -1.0, dtype=np.float32)
    response[0, 0] = 2.0  # edge maximum, exactly on the first threshold
    response[10, 10:12] = 3.0  # both pixels of a tied plateau are maxima
    response[20, 20] = 4.0

    _, diag = find_threshold_knee(
        [response],
        noise=1.0,
        min_separation_px=1.0,
        thresholds=np.array([2.0, 3.0, 4.0]),
    )
    assert diag["counts"] == [3.0, 1.0, 0.0], diag["counts"]


def test_suggest_params_document_preserves_the_strict_threshold_boundary():
    """The complete suggestion must expose a ``>``/``>=`` boundary change.

    The response contains local maxima exactly on swept thresholds, including
    an edge peak and a two-pixel plateau.  Comparing the optimized suggestion
    with the legacy implementation makes a ``searchsorted`` side change fail at
    the document boundary rather than only in a private helper.
    """
    response = np.full((64, 64), -1.0, dtype=np.float32)
    coords = [(0, 0)] + [
        (y, x)
        for y in range(4, 61, 8)
        for x in range(4, 61, 8)
    ]
    for y, x in coords[:20]:
        response[y, x] = 2.0
    for y, x in coords[20:40]:
        response[y, x] = 3.0
    for y, x in coords[40:44]:
        response[y, x] = 100.0
    response[60, 52:54] = 100.0  # tied plateau: both pixels must count

    movie = Movie(frames=np.zeros((3, 64, 64), dtype=np.float32), calib=CALIB)
    originals = {
        "dog_response": detect_module.dog_response,
        "estimate_noise": detect_module.estimate_noise,
        "_measure_spot_scale": detect_module._measure_spot_scale,
        "null_peak_level": detect_module.null_peak_level,
    }

    def fake_dog_response(_frame, _sigma):
        return response

    detect_module.dog_response = fake_dog_response
    detect_module.estimate_noise = lambda _image: 1.0
    detect_module._measure_spot_scale = (
        lambda _frame, _sigmas, z_min, min_separation_px: (1.5, 1)
    )
    detect_module.null_peak_level = lambda *args, **kwargs: 1.0
    try:
        legacy = _suggest_params_with_legacy_knee(movie)
        optimized = detect_module.suggest_params(movie)
    finally:
        for name, value in originals.items():
            setattr(detect_module, name, value)

    assert optimized == legacy, (
        "detect_suggestion changed at the strict > threshold boundary:\n"
        f"legacy={legacy!r}\noptimized={optimized!r}"
    )


def test_suggest_params_documents_match_legacy_on_synthetic_and_real_inputs():
    """Full synthetic and registered-real suggestions are exactly unchanged."""
    frames, _ = moving_spots_movie(n_frames=8, noise_sigma=12.0, seed=5)
    synthetic = Movie(frames=frames, calib=CALIB)
    synthetic_legacy = _suggest_params_with_legacy_knee(synthetic)
    synthetic_optimized = detect_module.suggest_params(synthetic)
    assert synthetic_optimized == synthetic_legacy, (
        "synthetic detect_suggestion changed:\n"
        f"legacy={synthetic_legacy!r}\noptimized={synthetic_optimized!r}"
    )

    real_path = REPO_ROOT / "data" / "eb3_timelapse.tif"
    if not real_path.exists():
        return

    from mtrack.io import load_movie
    from mtrack.preprocess import preprocess

    real = load_movie(real_path, frame_range=range(60), channel=0)
    processed, _ = preprocess(real)
    real_legacy = _suggest_params_with_legacy_knee(processed, method="steerable")
    real_optimized = detect_module.suggest_params(processed, method="steerable")
    assert real_optimized == real_legacy, (
        "registered-real detect_suggestion changed:\n"
        f"legacy={real_legacy!r}\noptimized={real_optimized!r}"
    )


def test_knee_finder_refuses_a_smoothly_declining_curve():
    """A plateau means the slope *stays* low, not that it dips below a line once.

    This is the regression guard for a real defect: on a live-cell movie whose
    count-vs-threshold curve never flattens, a single-crossing test reported a
    confident knee at 9.0 — a threshold at which 58% of the detection count
    survived depolymerising the microtubules being detected.
    """
    # A genuine shelf: cliff then flat.
    thresholds = np.arange(2.0, 20.5, 0.5)
    shelf_counts = np.where(thresholds < 5.0, 4000 * np.exp(-1.4 * thresholds), 60.0)
    # A smooth decline with no shelf anywhere, of the kind real cytoplasm gives.
    # A power law, not an exponential, because that reproduces the failure mode:
    # its log-slope *declines*, so the tail dips below the absolute flat_slope of
    # 0.15 (12 of these 37 samples do) exactly as the live-cell EB3 curve did,
    # while never plateauing. An exponential's slope is constant and would be
    # rejected by the absolute gate alone, testing nothing.
    smooth_counts = 20000.0 * thresholds**-2.2

    at_shelf, diag_shelf = plateau_index(thresholds, shelf_counts)
    at_smooth, diag_smooth = plateau_index(thresholds, smooth_counts)

    assert at_shelf is not None, "a genuine shelf must be recognised as a knee"
    assert 4.0 <= thresholds[at_shelf] <= 5.5, thresholds[at_shelf]
    assert at_smooth is None, "a smooth decline must not be reported as a knee"
    assert "never" in diag_smooth["reason"] and "structured" in diag_smooth["reason"]

    # The discriminator is the drop relative to each curve's *own* peak, not the
    # absolute slope. Assert both halves of that, because the absolute gate
    # passing on the smooth curve is what makes this test meaningful.
    smooth_slope = np.asarray(diag_smooth["log_slope"])
    shelf_slope = np.asarray(diag_shelf["log_slope"])
    assert (smooth_slope < diag_smooth["flat_slope"]).sum() >= 8, "absolute gate must be crossed"
    assert smooth_slope.min() > diag_smooth["peak_log_slope"] * diag_smooth["drop_fraction"]
    assert shelf_slope.min() < diag_shelf["peak_log_slope"] * diag_shelf["drop_fraction"]


def test_static_background_fraction_separates_moving_from_stationary():
    """Comets move; cytoplasmic structure does not. Time separates them where
    intensity cannot."""
    import pandas as pd

    n_frames = 20
    moving = pd.DataFrame([
        {"frame": t, "y_px": 10.0 + 3.0 * t, "x_px": 10.0 + 2.0 * t}
        for t in range(n_frames)
    ])
    assert static_background_fraction(moving) == 0.0

    stationary = pd.DataFrame([
        {"frame": t, "y_px": 40.0, "x_px": 55.0} for t in range(n_frames)
    ])
    assert static_background_fraction(stationary) == 1.0

    mixed = pd.concat([moving, stationary], ignore_index=True)
    frac = static_background_fraction(mixed)
    assert 0.4 < frac < 0.6, frac

    # Too few frames to judge recurrence at all.
    assert np.isnan(static_background_fraction(moving[moving["frame"] < 3]))
    assert np.isnan(static_background_fraction(moving.iloc[:0]))


def test_static_background_fraction_counts_blank_acquisition_frames():
    """Recurrence is occupancy of the movie, not only frames with a hit."""
    import pandas as pd

    sparse = pd.DataFrame(
        [
            {"frame": frame, "y_px": 40.0, "x_px": 55.0}
            for frame in (0, 5, 10, 15)
        ]
    )
    assert static_background_fraction(sparse, n_frames=20) == 0.0
    assert static_background_fraction(sparse, n_frames=16) == 0.0
    # If these really were the only four acquisition frames, the same position
    # would correctly be classified as recurrent.
    consecutive = sparse.assign(frame=[0, 1, 2, 3])
    assert static_background_fraction(consecutive, n_frames=4) == 1.0


def test_static_background_fraction_includes_the_full_recurrence_boundary():
    """A bin present in every frame remains static at recur_frac=1."""
    import pandas as pd

    detections = pd.DataFrame(
        [{"frame": frame, "y_px": 40.0, "x_px": 55.0} for frame in range(4)]
    )
    assert static_background_fraction(
        detections, recur_frac=1.0, n_frames=4
    ) == 1.0


def test_static_background_fraction_has_no_packed_bin_collisions():
    """Distant bins whose old shifted integers aliased stay independent."""
    import pandas as pd

    detections = pd.DataFrame(
        [
            {"frame": frame, "y_px": 0.0, "x_px": float(2**20)}
            for frame in (0, 1)
        ]
        + [
            {"frame": frame, "y_px": 1.0, "x_px": 0.0}
            for frame in (4, 5)
        ]
    )
    assert static_background_fraction(
        detections, bin_px=1.0, recur_frac=0.25, n_frames=8
    ) == 0.0


def test_static_background_fraction_measured_from_pixels():
    """The same measure, run on rendered pixels rather than a hand-built table.

    A table built by the test can only confirm the arithmetic. This runs the
    whole path — render, detect, measure — so it also catches the ways real
    detections differ from ideal ones: sub-pixel jitter moving a stationary
    punctum between bins frame to frame, and comets that happen to sit still for
    a frame or two at a catastrophe.
    """
    from mtrack import synth  # noqa: PLC0415

    kw = dict(n_frames=20, height_px=200, width_px=200, n_microtubules=10, snr=8.0, seed=7)
    clean_mv, _ = synth.simulate(**kw)
    cluttered_mv, _ = synth.simulate(n_static_puncta=60, **kw)

    def measure(mv):
        det = detect_spots(mv, sigma_px=1.4, threshold_snr=6.0, min_separation_px=3.0)
        return static_background_fraction(det)

    clean_frac = measure(clean_mv)
    dirty_frac = measure(cluttered_mv)
    # Comets move every frame, so a movie of nothing but comets must read ~0 even
    # though real detections jitter. This is the assertion that would fail if the
    # recurrence bin were too coarse.
    assert clean_frac < 0.1, f"comets alone should not look static: {clean_frac}"
    assert dirty_frac > 0.5, f"a cluttered movie should look static: {dirty_frac}"


def test_threshold_for_negative_control_finds_the_ratio():
    """A perturbation that destroys the signal calibrates the threshold against
    biology rather than against a noise model."""
    shape = (80, 90)
    n_frames = 20
    perturb = 10
    rng = np.random.default_rng(9)
    frames = np.empty((n_frames, *shape), dtype=np.float32)
    for t in range(n_frames):
        image = np.full(shape, 100.0)
        if t < perturb:                      # comets present only before
            for k in range(6):
                image += gaussian_spot(shape, 15.0 + 9 * k, 20.0 + 3 * t, 1.5, 1.5, 0.0, 900.0)
        frames[t] = image + rng.normal(0.0, 8.0, shape)
    movie = Movie(frames=frames, calib=CALIB)

    out = threshold_for_negative_control(
        movie, perturbation_frame=perturb, sigma_px=1.5, target_ratio=10.0,
        settle_frames=2,
    )
    assert out["threshold_snr"] is not None, out["note"]
    picked = next(r for r in out["sweep"] if r["threshold_snr"] == out["threshold_snr"])
    assert picked["ratio"] >= 10.0, picked
    assert picked["before_per_frame"] > 0
    assert "sweep" in out and len(out["sweep"]) > 3

    # A movie where nothing is destroyed cannot reach the ratio, and says so.
    steady = Movie(
        frames=np.stack([frames[0]] * n_frames), calib=CALIB
    )
    none_out = threshold_for_negative_control(
        steady, perturbation_frame=perturb, sigma_px=1.5, target_ratio=10.0,
        settle_frames=2,
    )
    assert none_out["threshold_snr"] is None
    assert "did not remove" in none_out["note"] or "every threshold" in none_out["note"]

    for bad in (0, -1, 999):
        try:
            threshold_for_negative_control(movie, perturbation_frame=bad)
        except ValueError as exc:
            assert "perturbation_frame" in str(exc)
        else:
            raise AssertionError(f"perturbation_frame={bad} should have raised")


def test_negative_control_rejects_coerced_controls_and_empty_windows():
    movie = Movie(
        frames=np.random.default_rng(11).normal(size=(8, 12, 12)).astype(np.float32),
        calib=CALIB,
    )
    cases = [
        {"perturbation_frame": 4.5},
        {"perturbation_frame": True},
        {"perturbation_frame": 4, "target_ratio": -2},
        {"perturbation_frame": 4, "target_ratio": 1},
        {"perturbation_frame": 4, "settle_frames": -1},
        {"perturbation_frame": 4, "settle_frames": 1.5},
        {"perturbation_frame": 4, "settle_frames": 4},
        {"perturbation_frame": 4, "thresholds": []},
        {"perturbation_frame": 4, "thresholds": [4, float("nan")]},
        {"perturbation_frame": 4, "threshold_abs": 0.1},
    ]
    for kwargs in cases:
        try:
            threshold_for_negative_control(movie, **kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid negative-control inputs: {kwargs!r}")

    ordered = threshold_for_negative_control(
        movie,
        perturbation_frame=4,
        settle_frames=0,
        thresholds=[20, 4, 20, 8],
    )
    assert [row["threshold_snr"] for row in ordered["sweep"]] == [4.0, 8.0, 20.0]


def test_no_knee_subsampling_does_not_mutate_source_metadata():
    movie = Movie(
        frames=np.random.default_rng(12).normal(size=(8, 16, 16)).astype(np.float32),
        calib=CALIB,
        meta=SourceMeta(filename="source.tif", dtype="uint16"),
    )
    before = (
        movie.meta.n_frames,
        movie.meta.height_px,
        movie.meta.width_px,
    )
    detect_module._threshold_without_a_knee(
        movie,
        "dog",
        1.5,
        3.0,
        5.0,
        {},
        max_frames=4,
    )
    assert (
        movie.meta.n_frames,
        movie.meta.height_px,
        movie.meta.width_px,
    ) == before


def test_suggest_params_reports_whether_it_found_a_knee():
    """On synthetic data (noise background) a knee exists; the report says so and
    carries a range rather than a bare point."""
    frames, _ = moving_spots_movie(n_frames=8, noise_sigma=12.0, seed=5)
    movie = Movie(frames=frames, calib=CALIB)
    suggestion = suggest_params(movie)
    assert "knee_found" in suggestion and isinstance(suggestion["knee_found"], bool)
    lo, hi = suggestion["plausible_range"]
    assert lo <= suggestion["threshold_snr"] <= hi, suggestion["plausible_range"]
    assert hi > lo


def test_suggest_params_reports_how_it_chose_the_threshold():
    frames, _ = moving_spots_movie(n_frames=6, noise_sigma=12.0, seed=5)
    movie = Movie(frames=frames, calib=CALIB)
    suggestion = suggest_params(movie)
    # The simulated-noise floor chooses (docs/SCIENCE.md §5.5); the count
    # ladder is still measured for the sensitivity check.
    assert suggestion["threshold_source"] == "null_floor"
    assert suggestion["threshold_snr"] == suggestion["threshold_floor"]
    assert suggestion["threshold_knee"] is None
    assert suggestion["detections_per_frame_by_snr"]

    # Disabling the knee must fall back to the simulated-noise floor alone.
    plain = suggest_params(movie, use_knee=False)
    assert plain["threshold_source"] == "null_floor"
    assert plain["threshold_snr"] == plain["threshold_floor"]


def test_the_count_log_slope_is_absent_rather_than_infinite_when_a_count_is_zero():
    """``log(0)`` is where this measurement would quietly return an infinity.

    `qc` compares the returned value against a bound, so an infinity or a NaN
    here is worse than no value: one fires every time and the other never does,
    and neither says so. The arithmetic is checked against a hand computation on
    the same ladder, because a guard that returns ``None`` for everything would
    pass the guard assertions alone.
    """
    slope_of = detect_module._count_log_slope

    # Two-sided: both bracketing rungs have detections.
    slope, bracket, counts = slope_of(
        {"13.3": 40.0, "20": 10.0, "30": 5.0}, 20.0
    )
    expected = abs(math.log(5.0 / 40.0) / math.log(30.0 / 13.3))
    assert bracket == [13.3, 30.0] and counts == [40.0, 5.0]
    assert abs(slope - expected) < 1e-9, (slope, expected)
    assert abs(slope - 2.556) < 1e-3, slope

    # The count collapses to zero just above the chosen threshold. That is the
    # worst case, not an unmeasurable one, so the slope is taken one-sided over
    # the lower half and the returned bracket says which pair it used.
    steep, steep_bracket, steep_counts = slope_of(
        {"13.3": 40.0, "20": 10.0, "30": 0.0}, 20.0
    )
    assert steep_bracket == [13.3, 20.0] and steep_counts == [40.0, 10.0]
    one_sided = abs(math.log(10.0 / 40.0) / math.log(20.0 / 13.3))
    assert abs(steep - one_sided) < 1e-9, (steep, one_sided)
    assert steep > slope, "a collapse to zero must not read flatter than a decline"

    # Nothing detected at the chosen threshold: the suggestion has a more
    # visible problem than its slope, and there is no ratio to take.
    for ladder in (
        {"13.3": 5.0, "20": 0.0, "30": 0.0},      # zero at the chosen threshold
        {"13.3": 0.0, "20": 3.0, "30": 1.0},      # zero below it: not monotonic
        {"20": 10.0, "30": 5.0},                  # the lower rung is missing
        {"13.3": 40.0, "20": 10.0},               # the upper rung is missing
    ):
        assert slope_of(ladder, 20.0) == (None, None, None), ladder


def test_a_zero_detection_count_leaves_the_threshold_sensitivity_unmeasured():
    """The whole document, not just the helper: a movie with nothing in it
    reports no slope rather than a number derived from an empty ladder."""
    flat = Movie(frames=np.full((6, 48, 48), 100.0, dtype=np.float32), calib=CALIB)
    suggestion = suggest_params(flat)
    assert suggestion["detections_per_frame_at_threshold"] == 0.0
    assert suggestion["detection_count_log_slope"] is None
    assert suggestion["detection_count_log_slope_bracket_snr"] is None
    assert (
        suggestion["detection_count_log_slope_bracket_detections_per_frame"] is None
    )
    # A movie with no signal has a more basic problem than its threshold
    # sensitivity, and the note says that one instead of quoting a slope.
    assert "No peak rose above the noise floor" in suggestion["note"]


def test_the_sensitivity_bracket_is_measured_around_the_chosen_threshold():
    """The rungs the slope needs must exist in the ladder the document reports.

    The fixed ladder is 3, 4, 5, 6, 8, 10, so at a chosen threshold of 27.5 the
    nearest rung below is 10 and a slope taken across that gap describes the
    whole curve rather than the operating point.
    """
    frames, _ = moving_spots_movie(n_frames=6, noise_sigma=12.0, seed=5)
    suggestion = suggest_params(Movie(frames=frames, calib=CALIB))
    chosen = suggestion["threshold_snr"]
    counts = suggestion["detections_per_frame_by_snr"]
    for rung in (chosen / 1.5, chosen * 1.5):
        assert f"{round(rung, 1):g}" in counts, (round(rung, 1), sorted(counts))
    bracket = suggestion["detection_count_log_slope_bracket_snr"]
    assert bracket is not None and bracket[0] < chosen <= bracket[1]


def test_empty_and_degenerate_inputs():
    """A flat movie yields an empty, correctly-typed table rather than a crash."""
    flat = Movie(frames=np.full((3, 32, 32), 100.0, dtype=np.float32), calib=CALIB)
    det = detect_spots(flat, sigma_px=1.5)
    assert len(det) == 0
    assert tuple(det.columns[: len(DETECTION_COLUMNS)]) == DETECTION_COLUMNS
    assert det["frame"].dtype.kind == "i"

    single = Movie(frames=np.zeros((1, 16, 16), dtype=np.float32), calib=CALIB)
    assert len(detect_spots(single, sigma_px=1.0)) == 0


def test_bad_arguments_raise():
    movie, _ = _movie(n_frames=2)
    for kwargs, needle in (
        ({"sigma_px": 0.0}, "sigma_px"),
        ({"method": "banana"}, "banana"),
        ({"subpixel": "wiggle"}, "wiggle"),
        ({"threshold_snr": np.nan}, "threshold_snr"),
        ({"threshold_abs": np.inf}, "threshold_abs"),
        ({"min_separation_px": np.nan}, "min_separation_px"),
        ({"edge_margin_px": -1}, "edge_margin_px"),
        ({"elongation": np.inf}, "elongation"),
        ({"n_orientations": 2.5}, "n_orientations"),
        ({"dog_ratio": 1.0}, "dog_ratio"),
        ({"max_detections_per_frame": 1.5}, "max_detections_per_frame"),
        ({"log_max_sigma_px": np.nan}, "log_max_sigma_px"),
        ({"log_num_sigma": 0}, "log_num_sigma"),
        ({"estimate_tip": "false"}, "estimate_tip"),
        ({"tip_fraction": np.nan}, "tip_fraction"),
    ):
        try:
            detect_spots(movie, **kwargs)
        except ValueError as exc:
            assert needle in str(exc), (kwargs, str(exc))
        else:
            raise AssertionError(f"detect_spots({kwargs}) should have raised")


def test_max_detections_per_frame_caps_output():
    movie, _ = _movie(n_frames=3, noise_sigma=30.0)
    det = detect_spots(movie, sigma_px=1.5, threshold_snr=3.0, max_detections_per_frame=2)
    per_frame = det.groupby("frame").size()
    assert per_frame.max() <= 2, per_frame.to_dict()
    provenance = det.attrs["mtrack_detect"]
    assert provenance["max_detections_per_frame"] == 2
    assert provenance["frames_capped"]
    assert all(
        row["n_candidates"] > 2
        for row in provenance["candidate_counts_before_cap"]
    )


def test_uncapped_pathological_candidate_field_fails_before_patch_allocation():
    side = 240
    yy, xx = np.indices((side, side))
    checker = ((yy + xx) % 2 == 0).astype(np.float32)
    movie = Movie(
        frames=np.zeros((1, side, side), dtype=np.float32),
        calib=CALIB,
    )
    original = detect_module.dog_response
    detect_module.dog_response = lambda *_args, **_kwargs: checker
    try:
        try:
            detect_spots(
                movie,
                threshold_abs=0.5,
                min_separation_px=0.0,
                edge_margin_px=0.0,
            )
        except ValueError as exc:
            message = str(exc)
            assert "candidate peaks" in message
            assert "max_detections_per_frame" in message
            assert str(detect_module.MAX_UNCAPPED_CANDIDATES_PER_FRAME) in message
        else:
            raise AssertionError("uncapped pathological candidate field should fail")
    finally:
        detect_module.dog_response = original


def test_performance_budget():
    """A 60x512x512 movie must detect fast enough to imply <60 s for 300 frames."""
    import time

    rng = np.random.default_rng(0)
    n = 60
    frames = np.full((n, 512, 512), 100.0, dtype=np.float32)
    for t in range(n):
        for k in range(30):
            y = (17 * k + 3 * t) % 500 + 6
            x = (29 * k + 5 * t) % 500 + 6
            frames[t] += gaussian_spot((512, 512), y, x, 1.5, 1.5, 0.0, 400.0).astype(np.float32)
    frames += rng.normal(0.0, 10.0, frames.shape).astype(np.float32)
    movie = Movie(frames=frames, calib=CALIB)

    timings = {}
    for method in ("dog", "steerable"):
        t0 = time.perf_counter()
        det = detect_spots(movie, method=method, sigma_px=1.5)
        timings[method] = time.perf_counter() - t0
        assert len(det) > 0
    scaled = {k: v * 300 / n for k, v in timings.items()}
    print(f"    detect timings for 300x512x512 (extrapolated): "
          f"{ {k: round(v, 1) for k, v in scaled.items()} } s")
    for method, seconds in scaled.items():
        assert seconds < 60.0, f"{method} would take {seconds:.1f} s for 300 frames"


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

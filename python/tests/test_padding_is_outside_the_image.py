"""Padding (one value in every frame, touching the border) is outside the image.

A deskewed light-sheet plane in the demo z stack had five zero columns on its
right edge; the background subtraction and the DoG turned that step into a
column of about 35 false comets per frame, each one a track. These movies
reproduce it with a straight band and with a wedge, a comet beside the padding
and one far from it.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy import ndimage as ndi

from mtrack.detect import detect_spots, suggest_params
from mtrack.preprocess import preprocess
from mtrack.types import Calibration, Movie

H, W, T = 96, 112, 12
SIGMA = 1.5


def _comet_movie(seed: int = 3) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Noisy background near 100 with two comets moving straight down."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    frames = 100.0 + rng.normal(0.0, 5.0, size=(T, H, W))
    truth = {
        # 8 px from the band edge (x = 96): beside the padding, past the margin.
        "near": np.array([[14.0 + 5.0 * t, 88.0] for t in range(T)]),
        "far": np.array([[20.0 + 4.0 * t, 30.0] for t in range(T)]),
    }
    for path in truth.values():
        for t, (cy, cx) in enumerate(path):
            frames[t] += 90.0 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * SIGMA**2))
    return np.round(frames).astype(np.float32), truth


def _band() -> np.ndarray:
    mask = np.zeros((H, W), dtype=bool)
    mask[:, 96:] = True
    return mask


def _wedge() -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W]
    # A deskew wedge: wide at the top, gone by row 80, never below x = 97.
    return xx >= 97 + (yy * 15) // 80


def _movie(frames: np.ndarray) -> Movie:
    return Movie(
        frames=np.ascontiguousarray(frames, dtype=np.float32),
        calib=Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="user"),
    )


def _padded(mask: np.ndarray) -> tuple[Movie, Movie, dict[str, np.ndarray]]:
    frames, truth = _comet_movie()
    padded = frames.copy()
    padded[:, mask] = 0.0
    return _movie(padded), _movie(frames), truth


def _detections(movie: Movie):
    processed, _ = preprocess(movie)
    return detect_spots(processed, sigma_px=SIGMA, threshold_snr=6.0)


def _found(det, path: np.ndarray, tol: float = 1.5) -> int:
    hits = 0
    for t, (cy, cx) in enumerate(path):
        d = det[det["frame"] == t]
        if len(d) and np.min(np.hypot(d["y_px"] - cy, d["x_px"] - cx)) <= tol:
            hits += 1
    return hits


@pytest.mark.parametrize("shape", ["band", "wedge"])
def test_no_detection_on_the_padding_step_and_comets_beside_it_survive(shape):
    mask = _band() if shape == "band" else _wedge()
    padded, _clean, truth = _padded(mask)
    det = _detections(padded)
    distance = ndi.distance_transform_edt(~mask)
    yi = np.clip(np.round(det["y_px"].to_numpy()).astype(int), 0, H - 1)
    xi = np.clip(np.round(det["x_px"].to_numpy()).astype(int), 0, W - 1)
    # This fixture puts the padding step close to the data so any admitted padding
    # detections occur inside the image boundary.
    assert int(np.count_nonzero(distance[yi, xi] <= 4.0)) == 0
    assert _found(det, truth["near"]) >= T - 1
    assert _found(det, truth["far"]) >= T - 1


@pytest.mark.parametrize("shape", ["band", "wedge"])
def test_padding_mask_is_exactly_the_fill(shape):
    from mtrack.detect import padding_mask

    mask = _band() if shape == "band" else _wedge()
    padded, clean, _truth = _padded(mask)
    found = padding_mask(padded.frames)
    assert found is not None
    assert np.array_equal(found, mask)
    assert padding_mask(clean.frames) is None


@pytest.mark.parametrize("shape", ["band", "wedge"])
def test_noise_and_suggested_threshold_match_the_unpadded_movie(shape):
    mask = _band() if shape == "band" else _wedge()
    padded, clean, _truth = _padded(mask)
    with_pad = suggest_params(preprocess(padded)[0])
    without = suggest_params(preprocess(clean)[0])
    assert with_pad["noise_raw"] == pytest.approx(without["noise_raw"], rel=0.05)
    assert with_pad["noise_response"] == pytest.approx(without["noise_response"], rel=0.05)
    assert with_pad["sigma_px"] == pytest.approx(without["sigma_px"], rel=0.1)
    assert abs(with_pad["threshold_snr"] - without["threshold_snr"]) <= 1.0


def test_real_dark_pixels_are_not_padding():
    """Clipped background, a noise-free background and two frames stay in the image."""
    from mtrack.detect import padding_mask

    frames, _truth = _comet_movie()
    # Background-subtracted and clipped at zero: a dark corner is 0 in every
    # frame, but the data beside it reaches 0 too.
    clipped = np.maximum(frames - 104.0, 0.0)
    clipped[:, :10, :10] = 0.0
    assert padding_mask(clipped) is None
    # A noise-free synthetic: the background is one value in every frame and
    # touches the border, and the comet paths beside it return to that value.
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    clean = np.full((T, H, W), 100.0)
    for t in range(T):
        clean[t] += np.round(90.0 * np.exp(-((yy - 10 - 6 * t) ** 2 + (xx - 50) ** 2) / 4.5))
    assert padding_mask(clean.astype(np.float32)) is None
    # Two frames are not temporal evidence.
    two = frames[:2].copy()
    two[:, :, 100:] = 0.0
    assert padding_mask(two) is None


def test_a_saturated_core_is_not_padding():
    """A constant value above the data can hold a comet; only fill below it is padding."""
    from mtrack.detect import padding_mask

    frames, _truth = _comet_movie()
    frames[:, 40:50, :6] = 65535.0
    assert padding_mask(frames) is None


@pytest.mark.parametrize("stage", ["correct_bleach", "denoise"])
def test_a_stage_run_before_background_keeps_the_padding(stage):
    """The connector's curated replay runs bleach, then background, by hand."""
    import mtrack.preprocess as pre

    mask = _band()
    padded, _clean, _truth = _padded(mask)
    first, _ = getattr(pre, stage)(padded, method="none")
    processed, _ = pre.subtract_background(first)
    det = detect_spots(processed, sigma_px=SIGMA, threshold_snr=6.0)
    distance = ndi.distance_transform_edt(~mask)
    xi = np.clip(np.round(det["x_px"].to_numpy()).astype(int), 0, W - 1)
    yi = np.clip(np.round(det["y_px"].to_numpy()).astype(int), 0, H - 1)
    assert int(np.count_nonzero(distance[yi, xi] <= 4.0)) == 0


def test_nan_fill_is_padding():
    from mtrack.detect import padding_mask

    frames, _truth = _comet_movie()
    frames[:, :, 100:] = np.nan
    found = padding_mask(frames)
    assert found is not None and int(found.sum()) == H * 12


def test_result_records_the_padding_and_raises_one_info_flag():
    import mtrack

    mask = _band()
    padded, clean, _truth = _padded(mask)
    result = mtrack.track(padded, compute_hash=False)
    assert result.params["preprocess"]["padding"]["n_pixels"] == int(mask.sum())
    assert result.qc["padding_excluded"]["n_pixels"] == int(mask.sum())
    flags = [flag for flag in result.flags if flag.code == "padding_excluded"]
    assert len(flags) == 1 and flags[0].level == "info"
    assert flags[0].message.startswith(
        f"{int(mask.sum())} px of edge padding lie outside the image;"
    )

    plain = mtrack.track(clean, compute_hash=False)
    assert "padding" not in plain.params["preprocess"]
    assert "padding_excluded" not in plain.qc
    assert all(flag.code != "padding_excluded" for flag in plain.flags)
    assert "padding_pixels" not in plain.params["detect"]["threshold_provenance"]

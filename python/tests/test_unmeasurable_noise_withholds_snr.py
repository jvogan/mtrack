"""A detection whose background noise cannot be measured has no SNR.

A 31 x 31 frame equal to 100 except for one central pixel of 200 has a zero
MAD in the annulus and in the whole frame, and an amplitude of 100. A zero MAD
needs only a majority of tied background values, so it does not show that the
physical noise is zero: the SNR is undefined, not infinite.
"""

from __future__ import annotations

import math

import numpy as np

from mtrack.detect import _photometry, detect_spots, estimate_noise
from mtrack.types import Calibration, Movie

CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def _image() -> np.ndarray:
    image = np.full((31, 31), 100.0)
    image[15, 15] = 200.0
    return image


def test_photometry_returns_nan_when_no_noise_estimate_is_positive():
    image = _image()
    assert estimate_noise(image) == 0.0
    amplitude, snr, background, measurable = _photometry(
        image, np.array([15]), np.array([15]), 2.0, 5.0,
        frame_noise=estimate_noise(image),
    )
    assert amplitude[0] == 100.0
    assert background[0] == 100.0
    assert math.isnan(snr[0])
    assert not measurable[0]


def test_photometry_uses_frame_noise_when_only_the_annulus_is_flat():
    image = _image()
    amplitude, snr, _, measurable = _photometry(
        image, np.array([15]), np.array([15]), 2.0, 5.0, frame_noise=10.0
    )
    assert amplitude[0] == 100.0
    assert snr[0] == 10.0
    assert measurable[0]


def test_detection_table_and_provenance_record_unmeasurable_noise():
    movie = Movie(frames=_image()[None].astype(np.float32), calib=CALIB)
    det = detect_spots(movie, method="dog", sigma_px=1.0, threshold_snr=1.0)
    centre = det[(det["y_px"].round() == 15) & (det["x_px"].round() == 15)]
    assert len(centre) == 1
    assert not np.isinf(det["snr"].to_numpy(dtype=float)).any()
    assert math.isnan(float(centre["snr"].iloc[0]))
    provenance = det.attrs["mtrack_detect"]["measurement_provenance"]
    assert int(centre["det_id"].iloc[0]) in provenance[
        "detections_with_unmeasurable_background_noise"
    ]
    assert int(centre["det_id"].iloc[0]) not in provenance[
        "detections_with_incomplete_photometry_support"
    ]

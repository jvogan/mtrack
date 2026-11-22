"""A featureless reference frame is not registered against.

Drift registration skips a frame pair when either frame has no features. The
existing test makes every frame featureless, so it cannot tell whether the
reference frame of the pair is checked. Here only the first frame is blank (a
shutter that opened late) and every frame is registered against it.
"""

from __future__ import annotations

import numpy as np

from mtrack import synth
from mtrack.preprocess import estimate_drift_with_report


def test_a_blank_first_frame_is_not_used_as_the_reference() -> None:
    movie, _truth = synth.simulate_preset("drifting", n_frames=12)
    frames = movie.frames.copy()
    frames[0] = 0.0
    blank_first = type(movie)(frames, calib=movie.calib, meta=movie.meta)
    shifts, report = estimate_drift_with_report(blank_first, reference="first")
    assert report["estimable"] is False
    assert report["n_rejected_featureless"] == 11
    assert np.allclose(shifts[-1], 0.0)

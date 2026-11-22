"""``roi_restricted`` states the dropped and total detection counts in order.

The existing test reads the message prefix and one later phrase, so a sentence
reading "132 of 102 detections lay outside it" passed.
"""

from __future__ import annotations

import mtrack
from mtrack import synth


def test_roi_flag_counts_match_the_record() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    result = mtrack.track(movie, roi=(20, 20, 100, 100), run_dynamics=False,
                          compute_hash=False)
    record = result.params["roi"]
    outside = record["n_detections_outside_roi"]
    before = record["n_detections_before_roi"]
    assert 0 < outside < before
    message = next(f.message for f in result.flags if f.code == "roi_restricted")
    assert f" {outside} of {before} detections lay outside" in message

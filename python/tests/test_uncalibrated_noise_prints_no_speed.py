"""A px/frame speed is printed only when missing calibration is all that is wrong.

A channel of smooth noise with no calibration (mean SNR 1.2, spots too close to
tell apart, 49% of tracks zigzagging) was reported as "Track speed: 1.5
px/frame (3024 tracks)" under the EB comet marker line; the reasons that made
it noise never reached the reply. The movie's real comet channel without
calibration must still print its px/frame speed.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from test_short_track_reply import _result  # noqa: E402

from mtrack import cli  # noqa: E402
from mtrack.types import Flag  # noqa: E402

CROWDED = Flag(
    "warn", "linking_too_permissive",
    "Crowded spots make speeds and rates unreliable. More.",
)
FAINT = Flag(
    "warn", "low_snr",
    "Faint spots give unreliable positions; improve the signal rather than tuning settings. More.",
)


def _noise():
    result = _result(calibrated=False)
    result.flags = [CROWDED, FAINT]
    result.qc.update(mean_snr=1.163, fraction_detections_with_same_frame_neighbour_inside_gate=0.3)
    return result


def test_a_noise_channel_without_calibration_says_what_is_wrong_and_prints_no_speed() -> None:
    text = cli._short_reply(_noise())
    first = text.splitlines()[0]
    assert "px/frame" not in text and "1.7" not in text, text
    assert first.startswith("Growth rate withheld: crowded spots make speeds and rates unreliable"), first
    assert "pixel size and frame interval also unknown." in first
    assert "Spots are barely above the noise (SNR 1.2)." in first
    next_line = next(line for line in text.splitlines() if line.startswith("Next:"))
    assert "Detections layer" in next_line and "--pixel-size-um" not in next_line, next_line
    for sentence in first.split(". "):
        assert len([w for w in sentence.split() if any(c.isalpha() for c in w)]) <= 20, sentence


def test_a_comet_channel_without_calibration_still_prints_its_speed() -> None:
    text = cli._short_reply(_result(calibrated=False))
    assert text.splitlines()[0].startswith("Track speed: 1.7 px/frame"), text
    faint_only = _result(calibrated=False)
    faint_only.flags = [FAINT]
    faint_only.qc["mean_snr"] = 2.5
    # Faint spots only qualify a rate, so they do not take the speed away.
    assert cli._short_reply(faint_only).splitlines()[0].startswith("Track speed: 1.7 px/frame")

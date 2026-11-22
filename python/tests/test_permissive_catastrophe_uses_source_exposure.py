"""Permissive catastrophe counts divide by the exposure their events came from.

One track grows for 1 min and then shrinks; another pauses for 9 min and then
shrinks. The strict convention counts one growth-to-shrink event over 1 min of
growth: 1 per minute of growth. The permissive convention counts both entries
into shrinkage, one from growth and one from pause, so its exposure is growth
plus pause time: 2 / 10 min = 0.2 per minute of growth or pause. Dividing both
events by growth time alone gave 2 per minute, a third estimand under the
label "per minute of growth".

The permissive counts come from the raw phase sequence. Pause bridging, the
strict convention's rule, turned shrink -> pause -> shrink into one shrink run
(0 entries and 0 exits while the pause minutes stayed in the denominator) and
labelled growth -> pause -> shrink an entry from growth. The leading pause in
the first fixture is one the bridge never changes, so the later tests put the
pause after a phase.
"""

from __future__ import annotations

import pandas as pd
import pytest

from mtrack import dynamics as D
from mtrack.types import Calibration

CALIB = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def _segments() -> pd.DataFrame:
    rows = [
        dict(track_id=0, segment_index=0, kind="growth", start_frame=0,
             end_frame=30, duration_s=60.0, length_um=5.0, speed_um_min=5.0,
             r2=1.0, backward=False),
        dict(track_id=0, segment_index=1, kind="shrink", start_frame=30,
             end_frame=45, duration_s=30.0, length_um=-5.0, speed_um_min=-10.0,
             r2=1.0, backward=False),
        dict(track_id=1, segment_index=0, kind="pause", start_frame=0,
             end_frame=270, duration_s=540.0, length_um=0.0, speed_um_min=0.0,
             r2=0.5, backward=False),
        dict(track_id=1, segment_index=1, kind="shrink", start_frame=270,
             end_frame=285, duration_s=30.0, length_um=-5.0, speed_um_min=-10.0,
             r2=1.0, backward=False),
    ]
    seg = pd.DataFrame(rows)
    seg.attrs["mtrack_dynamics"] = {"comet_mode": False, "min_segment_frames": 3}
    return seg


def _summary(strict: bool, bridge: bool) -> dict:
    points = pd.DataFrame(
        {"track_id": [0, 1], "frame": [0, 0], "y_px": [1.0, 1.0],
         "x_px": [1.0, 50.0], "det_id": [0, 1], "gap": [False, False]}
    )
    return D.compute_summary(
        points, pd.DataFrame(), _segments(), CALIB, comet_mode=False,
        strict_transitions=strict, bridge_pauses=bridge,
    )


def test_strict_rate_is_growth_to_shrink_over_growth_time():
    summary = _summary(strict=True, bridge=True)
    rate = summary["catastrophe_freq_per_min"]
    assert rate["point"] == pytest.approx(1.0)
    assert rate["convention"] == "per minute of growth"
    assert summary["catastrophe_freq_per_um"]["upper"] == pytest.approx(0.2)


@pytest.mark.parametrize("bridge", [False, True])
def test_permissive_rate_divides_by_growth_plus_pause(bridge):
    summary = _summary(strict=False, bridge=bridge)
    rate = summary["catastrophe_freq_per_min"]
    for key in ("point", "upper", "lower", "excluding_border_terminations"):
        assert rate[key] == pytest.approx(0.2)
    assert rate["convention"] == "per minute of growth or pause"
    catastrophe = summary["dynamics"]["catastrophe"]
    assert catastrophe["n_events"] == 2
    assert catastrophe["n_events_from_growth"] == 1
    assert catastrophe["n_events_from_pause"] == 1
    assert catastrophe["growth_time_min"] == pytest.approx(1.0)
    assert catastrophe["pause_time_min"] == pytest.approx(9.0)
    assert catastrophe["exposure_time_min"] == pytest.approx(10.0)
    # Growth length is not the exposure of a pause-origin event.
    assert summary["catastrophe_freq_per_um"] == {"upper": None, "lower": None}
    assert "pause" in catastrophe["freq_per_um_withheld_reason"]


def test_permissive_rescue_names_exits_from_shrink():
    summary = _summary(strict=False, bridge=False)
    convention = summary["dynamics"]["rescue"]["convention"]
    assert "exits from shrink" in convention
    assert "raw phase sequence" in convention
    assert "raw phase sequence" in summary["dynamics"]["transition_convention"]
    strict = _summary(strict=True, bridge=True)
    assert strict["dynamics"]["rescue"]["convention"] == (
        "shrink->growth transitions per minute of shrink"
    )
    assert strict["dynamics"]["transition_convention"] == (
        "catastrophe = growth->shrink, rescue = shrink->growth"
    )


# One track per call, phases in order, each lasting whole minutes. At 2 s per
# frame a minute is 30 frames.
_SPEED = {"growth": 3.0, "shrink": -3.0, "pause": 0.0}


def _track(kinds: list[str], minutes: list[float]) -> pd.DataFrame:
    rows, start = [], 0
    for index, (kind, length_min) in enumerate(zip(kinds, minutes)):
        end = start + int(round(length_min * 30))
        rows.append(dict(
            track_id=0, segment_index=index, kind=kind, start_frame=start,
            end_frame=end, duration_s=60.0 * length_min,
            length_um=_SPEED[kind] * length_min, speed_um_min=_SPEED[kind],
            r2=1.0, backward=False,
        ))
        start = end
    seg = pd.DataFrame(rows)
    seg.attrs["mtrack_dynamics"] = {"comet_mode": False, "min_segment_frames": 3}
    return seg


def _summary_of(kinds, minutes, *, strict: bool, bridge: bool) -> dict:
    points = pd.DataFrame(
        {"track_id": [0, 0], "frame": [0, 30], "y_px": [20.0, 20.0],
         "x_px": [20.0, 30.0], "det_id": [0, 1], "gap": [False, False]}
    )
    return D.compute_summary(
        points, pd.DataFrame(), _track(kinds, minutes), CALIB,
        comet_mode=False, strict_transitions=strict, bridge_pauses=bridge,
    )


@pytest.mark.parametrize("bridge", [False, True])
def test_a_pause_after_shrink_is_one_exit_and_one_entry(bridge):
    # shrink 1 min, pause 9 min, shrink 1 min. The raw sequence has one exit
    # from shrink (to pause) and one entry into shrink (from pause). Bridging
    # first relabelled the pause as shrink and counted neither, while the
    # 9 pause minutes stayed in the denominator: 0 per minute of growth or
    # pause and a rescue rate of 0.
    summary = _summary_of(
        ["shrink", "pause", "shrink"], [1, 9, 1], strict=False, bridge=bridge
    )
    rate = summary["catastrophe_freq_per_min"]
    for key in ("point", "upper", "lower", "excluding_border_terminations"):
        assert rate[key] == pytest.approx(1.0 / 9.0)
    catastrophe = summary["dynamics"]["catastrophe"]
    assert catastrophe["n_events"] == 1
    assert catastrophe["n_events_from_pause"] == 1
    assert catastrophe["n_events_from_growth"] == 0
    assert catastrophe["exposure_time_min"] == pytest.approx(9.0)
    # One exit over 2 min of shrink.
    assert summary["dynamics"]["rescue"]["n_events"] == 1
    assert summary["rescue_freq_per_min"] == pytest.approx(0.5)


@pytest.mark.parametrize("bridge", [False, True])
def test_an_entry_after_a_pause_is_labelled_from_pause(bridge):
    # growth 1 min, pause 9 min, shrink 1 min: the track entered shrink from
    # pause. Bridging labelled it "from growth" while counting the 9 pause
    # minutes as the exposure of entries from pause.
    summary = _summary_of(
        ["growth", "pause", "shrink"], [1, 9, 1], strict=False, bridge=bridge
    )
    catastrophe = summary["dynamics"]["catastrophe"]
    assert catastrophe["n_events_from_pause"] == 1
    assert catastrophe["n_events_from_growth"] == 0
    assert summary["catastrophe_freq_per_min"]["point"] == pytest.approx(0.1)


def test_a_track_ending_in_pause_after_shrink_made_an_exit():
    # shrink 2 min, then pause for 4 min until the track ends. The permissive
    # rescue counts that exit: 1 / 2 min of shrink. Bridging made it a track
    # censored while shrinking, with no exit.
    summary = _summary_of(["shrink", "pause"], [2, 4], strict=False, bridge=True)
    rescue = summary["dynamics"]["rescue"]
    assert rescue["n_events"] == 1
    assert rescue["n_tracks_ending_in_shrink_censored"] == 0
    assert summary["rescue_freq_per_min"] == pytest.approx(0.5)


def test_the_strict_convention_still_bridges_pauses():
    # Control: the default path. growth -> pause -> shrink is one catastrophe
    # from growth over 1 min of growth; shrink -> pause -> shrink is none.
    across = _summary_of(
        ["growth", "pause", "shrink"], [1, 9, 1], strict=True, bridge=True
    )
    assert across["catastrophe_freq_per_min"]["point"] == pytest.approx(1.0)
    assert across["catastrophe_freq_per_min"]["convention"] == "per minute of growth"
    assert across["dynamics"]["time_bridged_pause_min"] == pytest.approx(9.0)
    within = _summary_of(
        ["shrink", "pause", "shrink"], [1, 9, 1], strict=True, bridge=True
    )
    assert within["dynamics"]["catastrophe"]["n_events"] == 0
    assert within["dynamics"]["rescue"]["n_events"] == 0
    assert within["rescue_freq_per_min"] == pytest.approx(0.0)

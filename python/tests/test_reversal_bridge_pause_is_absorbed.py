"""A reversal between two frames leaves no three-point pause behind.

In labelled-tip mode the change-point search gives the transition sample to
both phases. When growth turns to shrinkage, or shrinkage to growth, between
two samples, that sample lies on only one of the two lines, and a three-point
bridge between them can fit better than any two-phase split. The bridge moves
less than the 0.5 um displacement floor, so it classifies as pause: on
growth-then-shrink tracks at 20 nm noise, 18.9% of reversals gained one.

For labelled tips under the change-point method, ``_finish_segments`` now
fits each rate without a boundary sample it shares with a neighbour, while
``min_segment_frames`` observations remain. After merging, it replaces a pause
between growth and shrink by the crossing of its two neighbouring lines when
that hinge fits the pause's samples within one change-point penalty. Comet
mode and the velocity method take neither step. These tests pin both parts,
each condition in them, and that scope.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mtrack import dynamics as dyn
from mtrack.types import Calibration

CAL = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")
DT = CAL.frame_interval_s
THETA = 0.6
DIRECTION_YX = (math.sin(THETA), math.cos(THETA))


def _track(phases, noise_um=0.0, seed=0, track_id=0):
    """A straight track whose along-axis position is piecewise linear in time.

    ``phases`` is ``[(rate_um_min, duration_s), ...]``. A duration need not be
    a whole number of frames, so a reversal can fall between two samples.
    """
    rng = np.random.default_rng(seed)
    ends = np.concatenate([[0.0], np.cumsum([d for _, d in phases])])
    n = int(math.floor(ends[-1] / DT + 1e-9)) + 1
    t = np.arange(n) * DT
    along_um = np.zeros(n)
    for (rate, duration), start in zip(phases, ends[:-1]):
        along_um += rate / 60.0 * np.clip(t - start, 0.0, duration)
    along_px = along_um / CAL.pixel_size_um
    y = 60.0 + along_px * DIRECTION_YX[0]
    x = 40.0 + along_px * DIRECTION_YX[1]
    if noise_um > 0:
        y = y + rng.normal(0.0, noise_um / CAL.pixel_size_um, n)
        x = x + rng.normal(0.0, noise_um / CAL.pixel_size_um, n)
    return pd.DataFrame(
        {
            "track_id": np.full(n, track_id, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": y,
            "x_px": x,
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
        }
    )


def _segments(points, **kw):
    kw.setdefault("comet_mode", False)
    kw.setdefault("growth_direction_yx", DIRECTION_YX)
    return dyn.segment_tracks(points, CAL, **kw)


def _kinds(seg):
    return list(seg.sort_values("segment_index")["kind"])


def _rows(seg):
    seg = seg.sort_values("segment_index")
    return [
        (str(k), int(a), int(b), float(v))
        for k, a, b, v in zip(
            seg["kind"], seg["start_frame"], seg["end_frame"], seg["speed_um_min"]
        )
    ]


#: Any penalty switches the two labelled-tip steps on; ``segment_tracks``
#: passes one for the change-point method only.
PENALTY = 1.0


def _finish(frames, sig_um, bounds, **kw):
    """``_finish_segments`` with the defaults ``segment_tracks`` uses."""
    args = dict(
        dt_s=DT,
        pause_speed_um_min=0.5,
        min_displacement_um=0.5,
        min_segment_frames=3,
        merge_slope_tol_um_min=None,
        comet_mode=False,
        refine_breakpoints=False,
        noise_sigma_um=0.02,
        n_sigma_pause=2.0,
    )
    args.update(kw)
    segs, _ = dyn._finish_segments(
        np.asarray(frames, dtype=float), np.asarray(sig_um, dtype=float), bounds, **args
    )
    return segs


# --------------------------------------------------------------------------- #
# the rate fit and the shared boundary sample
# --------------------------------------------------------------------------- #


def test_a_lone_segment_is_fitted_on_every_sample():
    """Only a sample shared with a neighbour is left out; a track's own first
    and last samples are not."""
    rng = np.random.default_rng(3)
    frames = np.arange(20, dtype=float)
    sig = 0.5 * frames + rng.normal(0.0, 0.05, frames.size)
    (seg,) = _finish(frames, sig, [0, frames.size], changepoint_penalty=PENALTY)
    slope = dyn._fit(frames, sig, 0, frames.size - 1)[0]
    assert seg["speed_um_min"] == pytest.approx(slope * 60.0 / DT, abs=1e-12)


@pytest.mark.parametrize(
    ("growth_s", "boundary", "biased_before"),
    [
        # The reversal is 0.3 of a frame after frame 10. Frame 10 belongs to the growth
        # fit.
        (20.6, 10, "shrink"),
        # The reversal is 0.7 of a frame after frame 10. Frame 11 belongs to the shrink
        # fit.
        (21.4, 11, "growth"),
    ],
)
def test_each_rate_leaves_out_the_sample_it_shares(growth_s, boundary, biased_before):
    seg = _segments(_track([(15.0, growth_s), (-30.0, 20.0)]))
    got = _rows(seg)
    assert [(k, a, b) for k, a, b, _ in got] == [
        ("growth", 0, boundary),
        ("shrink", boundary, 20),
    ]
    assert [v for *_, v in got] == pytest.approx([15.0, -30.0], abs=1e-9), biased_before


def test_a_three_point_phase_keeps_its_shared_sample():
    """Leaving the boundary out of a three-point phase would fit two points,
    which always fit exactly, so the full phase is fitted instead."""
    frames = np.arange(5, dtype=float)
    sig = np.array([0.0, 0.6, 0.9, 0.4, -0.5])
    rise, fall = _finish(frames, sig, [0, 2, 5], changepoint_penalty=PENALTY)
    assert (rise["kind"], fall["kind"]) == ("growth", "shrink")
    assert rise["speed_um_min"] == pytest.approx(0.45 * 60.0 / DT, abs=1e-12)
    assert fall["speed_um_min"] == pytest.approx(-0.7 * 60.0 / DT, abs=1e-12)


def test_leaving_out_the_shared_sample_can_cost_a_short_phase_its_class():
    """A known cost. A four-sample growth phase at the 0.5 um displacement
    floor: fitted on all four samples it runs at 5.13 um/min and covers
    0.513 um, a growth phase. Fitted without the sample it shares with the
    shrinkage that follows, it runs at 4.80 um/min and covers 0.480 um, under
    the floor, so it reads as a pause."""
    frames = np.arange(11, dtype=float)
    sig = np.r_[0.0, 0.16, 0.32, 0.5166666666666667, 0.0166666666666667 - 0.5 * np.arange(7)]
    every_sample = _finish(frames, sig, [0, 3, 11])[0]
    assert every_sample["kind"] == "growth"
    assert every_sample["speed_um_min"] == pytest.approx(5.13, abs=1e-9)
    without_shared = _finish(frames, sig, [0, 3, 11], changepoint_penalty=0.001)[0]
    assert without_shared["kind"] == "pause"
    assert without_shared["speed_um_min"] == pytest.approx(4.80, abs=1e-9)


def test_the_slope_standard_error_counts_only_the_fitted_samples():
    """The pause threshold's standard error comes from the samples the rate
    was fitted on: frames 0-9 for a growth phase that shares frame 10."""
    frames = np.arange(21, dtype=float)
    sig = np.where(frames <= 10, 0.5 * frames, 5.0 - (frames - 10))
    rise, _fall = _finish(
        frames, sig, [0, 10, 21], noise_sigma_um=0.05, changepoint_penalty=PENALTY
    )
    xs = frames[:10]
    sxx = float(((xs - xs.mean()) ** 2).sum())
    assert rise["se_speed_um_min"] == pytest.approx(
        0.05 / math.sqrt(sxx) * 60.0 / DT, rel=1e-12
    )


def _growth_then_pause():
    rng = np.random.default_rng(5)
    frames = np.arange(21, dtype=float)
    sig = np.where(frames <= 10, 0.5 * frames, 5.0) + rng.normal(0.0, 0.05, frames.size)
    to_um_min = 60.0 / DT
    every_sample = dyn._fit(frames, sig, 0, 10)[0] * to_um_min
    without_shared = dyn._fit(frames, sig, 0, 9)[0] * to_um_min
    assert abs(every_sample - without_shared) > 1e-3
    return frames, sig, every_sample, without_shared


@pytest.mark.parametrize(
    "mode",
    [
        # Comet mode, even when the change-point method passes its penalty.
        {"comet_mode": True, "changepoint_penalty": PENALTY},
        # The velocity method passes no penalty.
        {"comet_mode": False},
    ],
    ids=["comet mode", "velocity method"],
)
def test_comet_mode_and_the_velocity_method_fit_every_sample(mode):
    """Their output is what it was before the labelled-tip steps existed."""
    frames, sig, every_sample, _ = _growth_then_pause()
    rise, rest = _finish(frames, sig, [0, 10, 21], noise_sigma_um=0.05, **mode)
    assert (rise["kind"], rest["kind"]) == ("growth", "pause")
    assert rise["speed_um_min"] == pytest.approx(every_sample, abs=1e-12)
    xs = frames[:11]
    sxx = float(((xs - xs.mean()) ** 2).sum())
    assert rise["se_speed_um_min"] == pytest.approx(
        0.05 / math.sqrt(sxx) * 60.0 / DT, rel=1e-12
    )


def test_a_labelled_tip_under_the_change_point_method_leaves_the_shared_sample_out():
    frames, sig, _, without_shared = _growth_then_pause()
    rise, rest = _finish(
        frames, sig, [0, 10, 21], noise_sigma_um=0.05, changepoint_penalty=PENALTY
    )
    assert (rise["kind"], rest["kind"]) == ("growth", "pause")
    assert rise["speed_um_min"] == pytest.approx(without_shared, abs=1e-12)


def test_a_comet_track_gets_no_reversal_test_even_with_a_penalty():
    """The same bridge that a labelled tip loses stays in comet mode. Comet
    mode has no shrink class, so the falling phase reads as a backward pause
    and merges with the bridge; nothing is replaced by a hinge."""
    frames = np.arange(21, dtype=float)
    apex = 10.6
    sig = np.where(frames <= apex, 0.5 * frames, 0.5 * apex - (frames - apex))
    bounds = [0, 9, 11, 21]
    with_penalty = _finish(frames, sig, bounds, comet_mode=True, changepoint_penalty=1e-4)
    without = _finish(frames, sig, bounds, comet_mode=True)
    assert with_penalty == without
    assert "shrink" not in [s["kind"] for s in with_penalty]


# --------------------------------------------------------------------------- #
# which penalty reaches the reversal test
# --------------------------------------------------------------------------- #


def _spy_penalties(monkeypatch):
    seen: list = []
    real = dyn._finish_segments

    def spy(*args, **kwargs):
        seen.append(kwargs.get("changepoint_penalty"))
        return real(*args, **kwargs)

    monkeypatch.setattr(dyn, "_finish_segments", spy)
    return seen


def test_the_velocity_method_gets_no_reversal_test(monkeypatch):
    seen = _spy_penalties(monkeypatch)
    pts = _track([(15.0, 21.4), (-30.0, 20.0)], noise_um=0.02, seed=1)
    _segments(pts, method="velocity")
    assert seen == [None]


def test_the_change_point_method_passes_its_noise_scale_penalty(monkeypatch):
    seen = _spy_penalties(monkeypatch)
    pts = _track([(15.0, 21.4), (-30.0, 20.0)], noise_um=0.02, seed=1)
    seg = _segments(pts)
    sigma = seg.attrs["mtrack_dynamics"]["noise_sigma_um"]
    assert seen == [pytest.approx(2.0 * sigma * sigma * math.log(len(pts)), rel=1e-12)]


def test_a_penalty_raised_by_max_segments_does_not_reach_the_reversal_test(monkeypatch):
    """``max_segments`` doubles the search's penalty until the partition is
    short enough. The reversal test keeps the noise-scale penalty the search
    started with."""
    seen = _spy_penalties(monkeypatch)
    phases = [(15.0, 20.0), (-30.0, 10.0), (15.0, 20.0), (-30.0, 10.0), (15.0, 20.0)]
    pts = _track(phases, noise_um=0.02, seed=2)
    capped = _segments(pts, max_segments=2)
    assert len(capped) < len(_segments(pts)), "the cap must bind for this test to mean anything"
    sigma = capped.attrs["mtrack_dynamics"]["noise_sigma_um"]
    assert seen[0] == pytest.approx(2.0 * sigma * sigma * math.log(len(pts)), rel=1e-12)


def test_a_real_pause_survives_a_cap_on_segments():
    """Growth, a real 4 s pause, shrinkage, regrowth, with at most four
    segments allowed. The search needs a raised penalty to get down to four.
    Tested with that raised penalty, the hinge would win and the real pause
    would go, leaving three segments; with the noise-scale penalty it stays."""
    phases = [(15.0, 20.6), (0.0, 4.0), (-30.0, 12.0), (15.0, 20.0)]
    seg = _segments(_track(phases, noise_um=0.02, seed=2), max_segments=4)
    assert [(k, a, b) for k, a, b, _ in _rows(seg)] == [
        ("growth", 0, 10),
        ("pause", 10, 12),
        ("shrink", 12, 18),
        ("growth", 18, 28),
    ]


# --------------------------------------------------------------------------- #
# what must not change
# --------------------------------------------------------------------------- #


def test_a_comet_track_keeps_its_backward_interval():
    """Comet mode emits no shrink segment, so a backward interval between two
    growth phases is a pause with ``backward`` set, and no hinge replaces it."""
    pts = _track([(15.0, 20.0), (-20.0, 8.0), (15.0, 20.0)])
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    got = _rows(seg)
    assert [k for k, *_ in got] == ["growth", "pause", "growth"]
    assert list(seg.sort_values("segment_index")["backward"]) == [False, True, False]
    assert [(a, b) for _, a, b, _ in got] == [(0, 10), (10, 14), (14, 24)]
    assert [v for *_, v in got] == pytest.approx([15.0, -20.0, 15.0], abs=1e-9)


# --------------------------------------------------------------------------- #
# bridges are absorbed
# --------------------------------------------------------------------------- #

#: Growth at 15 um/min turns to shrinkage at 30 um/min 0.6 of a frame after
#: frame 10.
CATASTROPHE_BETWEEN_FRAMES = [(15.0, 21.2), (-30.0, 20.0)]

#: Shrinkage turns to growth 0.4 of a frame after frame 16.
RESCUE_BETWEEN_FRAMES = [(15.0, 20.0), (-30.0, 12.8), (15.0, 20.0)]


def test_a_bridge_at_a_catastrophe_is_absorbed():
    seg = _segments(_track(CATASTROPHE_BETWEEN_FRAMES))
    got = _rows(seg)
    assert [(k, a, b) for k, a, b, _ in got] == [("growth", 0, 11), ("shrink", 11, 20)]
    assert [v for *_, v in got] == pytest.approx([15.0, -30.0], abs=1e-9)


def test_a_bridge_at_a_rescue_is_absorbed():
    """The reversal test is symmetric: shrinkage to growth is the same
    geometry with the sign turned over."""
    seg = _segments(_track(RESCUE_BETWEEN_FRAMES))
    got = _rows(seg)
    assert [(k, a, b) for k, a, b, _ in got] == [
        ("growth", 0, 10),
        ("shrink", 10, 16),
        ("growth", 16, 26),
    ]
    assert [v for *_, v in got] == pytest.approx([15.0, -30.0, 15.0], abs=1e-9)


def test_a_noisy_bridge_within_one_penalty_is_absorbed():
    """At 80 nm the hinge fits this bridge's three samples worse than the
    pause line does, by less than one change-point penalty."""
    seg = _segments(_track([(15.0, 21.27), (-30.0, 20.0)], noise_um=0.08, seed=1))
    assert _kinds(seg) == ["growth", "shrink"]


def test_the_split_lands_on_the_frame_nearest_the_crossing():
    """Without breakpoint refinement the boundary is where absorption put it:
    the frame nearest the crossing of the two lines, 10.6 here."""
    seg = _segments(_track(CATASTROPHE_BETWEEN_FRAMES), refine_breakpoints=False)
    assert [(k, a, b) for k, a, b, _ in _rows(seg)] == [
        ("growth", 0, 11),
        ("shrink", 11, 20),
    ]


def test_counts_shares_and_matrix_follow_the_absorbed_segments():
    pts = _track(CATASTROPHE_BETWEEN_FRAMES)
    seg = _segments(pts)
    stats = pd.DataFrame(
        {
            "track_id": [0],
            "start_frame": [0],
            "end_frame": [20],
            "n_points": [21],
            "n_gaps": [0],
            "duration_s": [40.0],
            "displacement_um": [np.nan],
            "path_length_um": [np.nan],
            "straightness": [np.nan],
            "mean_speed_um_min": [np.nan],
            "speed_sd_um_min": [np.nan],
            "direction_rad": [THETA],
            "msd_alpha": [np.nan],
        }
    )
    summary = dyn.compute_summary(pts, stats, seg, CAL, comet_mode=False)
    d = summary["dynamics"]
    assert d["catastrophe"]["n_events"] == 1
    assert summary["transition_counts"]["growth"] == {"growth": 0, "pause": 0, "shrink": 1}
    assert summary["transition_counts"]["pause"] == {"growth": 0, "pause": 0, "shrink": 0}
    assert summary["percent_time"]["pause"] == 0.0
    assert d["time_bridged_pause_min"] == 0.0
    assert d["time_growth_min"] == pytest.approx(22.0 / 60.0, abs=1e-12)
    assert d["time_shrink_min"] == pytest.approx(18.0 / 60.0, abs=1e-12)


# --------------------------------------------------------------------------- #
# real pauses are kept
# --------------------------------------------------------------------------- #


def test_a_real_four_second_pause_is_kept():
    """Two intervals of pause, the shortest phase the segmenter reports."""
    seg = _segments(_track([(15.0, 20.6), (0.0, 4.0), (-30.0, 20.0)]))
    got = _rows(seg)
    assert [(k, a, b) for k, a, b, _ in got] == [
        ("growth", 0, 10),
        ("pause", 10, 12),
        ("shrink", 12, 22),
    ]
    assert got[0][3] == pytest.approx(15.0, abs=1e-9)
    assert got[2][3] == pytest.approx(-30.0, abs=1e-9)


def test_a_noisy_real_pause_beyond_one_penalty_is_kept():
    """At 80 nm this real 4 s pause beats the hinge by more than one penalty
    and less than four."""
    seg = _segments(
        _track([(15.0, 20.8), (0.0, 4.0), (-30.0, 20.0)], noise_um=0.08, seed=2)
    )
    assert [(k, a, b) for k, a, b, _ in _rows(seg)] == [
        ("growth", 0, 10),
        ("pause", 10, 12),
        ("shrink", 12, 22),
    ]


def test_a_real_pause_survives_a_fragment_of_its_neighbour():
    """A real 8 s pause (frames 20.4-24.4) at 80 nm, 2 s frames, +12 and
    -24 um/min. Before merging, a fragment of the growth phase has a line
    that crosses inside the pause and fits its samples within one penalty;
    the whole growth phase does not. The reversal test runs after merging,
    so the pause stays."""
    rng = np.random.default_rng(994070)
    dt, pause = 2.0, 8.0
    turn = 40 + rng.uniform(0, dt)
    t = np.arange(int((turn + pause + 40) // dt) + 1) * dt
    along = 12.0 / 60 * np.minimum(t, turn) - 24.0 / 60 * np.maximum(0, t - turn - pause)
    xy = np.column_stack((np.zeros(t.size), along)) + rng.normal(0, 0.08, (t.size, 2))
    n = t.size
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": xy[:, 0] / 0.1,
            "x_px": xy[:, 1] / 0.1,
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=dt, source="user")
    seg = dyn.segment_tracks(
        pts, cal, comet_mode=False, noise_sigma_um=0.08, growth_direction_yx=(0.0, 1.0)
    )
    assert [(k, a, b) for k, a, b, _ in _rows(seg)] == [
        ("growth", 0, 21),
        ("pause", 21, 25),
        ("shrink", 25, 44),
    ]


def test_a_real_pause_whose_neighbours_cross_outside_it_is_kept():
    """With slow neighbours (4.6 and 5.2 um/min) and 80 nm noise the two fitted
    lines can cross outside a real 4 s pause; that is not a hinge."""
    seg = _segments(
        _track([(4.63, 20.64), (0.0, 4.0), (-5.2, 20.0)], noise_um=0.08, seed=672)
    )
    assert [(k, a, b) for k, a, b, _ in _rows(seg)] == [
        ("growth", 0, 9),
        ("pause", 9, 11),
        ("shrink", 11, 22),
    ]


def test_a_gap_row_enters_neither_residual_of_the_reversal_test():
    """Rows the linker filled in are not measurements. Here the pause's four
    measured samples are flat, and the gap row at frame 12 is 1 um off them.
    The hinge misses the measured samples by 1.25 um^2 against 0 for the pause
    line, more than the 0.6 um^2 penalty, so the pause stays. Counted as a
    measurement, the same row makes the hinge win."""
    frames = np.arange(25, dtype=float)
    sig = np.where(frames <= 10, 0.5 * frames, np.where(frames <= 14, 5.0, 19.0 - frames))
    sig[12] = 6.0
    real = np.ones(frames.size, dtype=bool)
    real[12] = False
    bounds = [0, 10, 14, 25]
    kept = _finish(frames, sig, bounds, real_observations=real, changepoint_penalty=0.6)
    assert [s["kind"] for s in kept] == ["growth", "pause", "shrink"]
    measured = _finish(frames, sig, bounds, changepoint_penalty=0.6)
    assert [s["kind"] for s in measured] == ["growth", "shrink"]


def test_a_gap_row_in_a_neighbour_cannot_delete_a_measured_pause():
    """The two neighbouring lines are fitted on measured samples too. Here the
    growth phase's row at frame 9 was filled in by the linker and sits 1.5 um
    below the line. Left out, the growth line passes above the 8 s pause and
    the hinge misses it; counted as a measurement, it tilts the growth line
    into the pause and the hinge wins."""
    frames = np.arange(25, dtype=float)
    sig = np.where(frames <= 10, 0.5 * frames, np.where(frames <= 14, 5.0, 19.0 - frames))
    sig[9] -= 1.5
    real = np.ones(frames.size, dtype=bool)
    real[9] = False
    bounds = [0, 10, 14, 25]
    kept = _finish(frames, sig, bounds, real_observations=real, changepoint_penalty=1.5)
    assert [(s["kind"], s["lo"], s["hi"]) for s in kept] == [
        ("growth", 0, 10),
        ("pause", 10, 14),
        ("shrink", 14, 24),
    ]
    measured = _finish(frames, sig, bounds, changepoint_penalty=1.5)
    assert [s["kind"] for s in measured] == ["growth", "shrink"]


def test_a_gap_row_in_the_following_phase_has_no_say_either():
    """The same on the other side. With the filled-in row at frame 15 lifted
    2 um off the shrinkage line, the outcome is what it is with that row on
    the line. Counted as a measurement, the lifted row changes it."""
    frames = np.arange(25, dtype=float)
    on_the_line = np.where(
        frames <= 10, 0.5 * frames, np.where(frames <= 14, 5.0, 19.0 - frames)
    )
    lifted = on_the_line.copy()
    lifted[15] += 2.0
    real = np.ones(frames.size, dtype=bool)
    real[15] = False
    bounds = [0, 10, 14, 25]

    def spans(segs):
        return [(seg["kind"], seg["lo"], seg["hi"]) for seg in segs]

    reference = spans(
        _finish(frames, on_the_line, bounds, real_observations=real, changepoint_penalty=2.5)
    )
    assert spans(
        _finish(frames, lifted, bounds, real_observations=real, changepoint_penalty=2.5)
    ) == reference
    assert spans(_finish(frames, lifted, bounds, changepoint_penalty=2.5)) != reference


def test_without_a_penalty_the_bridge_stays():
    """``_finish_segments`` runs the reversal test only when it is given the
    change-point penalty; the same bridge stays a pause without it."""
    frames = np.arange(21, dtype=float)
    apex = 10.6
    sig = np.where(frames <= apex, 0.5 * frames, 0.5 * apex - (frames - apex))
    bounds = [0, 9, 11, 21]
    plain = _finish(frames, sig, bounds)
    assert [s["kind"] for s in plain] == ["growth", "pause", "shrink"]
    tested = _finish(frames, sig, bounds, changepoint_penalty=1e-4)
    assert [s["kind"] for s in tested] == ["growth", "shrink"]


# --------------------------------------------------------------------------- #
# the scope of the reversal test
# --------------------------------------------------------------------------- #


def test_a_pause_between_two_growth_phases_is_not_tested_against_a_hinge():
    """Growth at 3.1 um/min, a pause, growth at 23.4 um/min, 80 nm noise. The
    two growth lines cross inside the pause and would fit it within one
    penalty; replacing it would then merge both growth phases into one at
    11.6 um/min. Only a pause between growth and shrinkage is a reversal."""
    seg = _segments(
        _track([(3.13, 21.02), (0.0, 2.0), (23.4, 20.0)], noise_um=0.08, seed=2892)
    )
    got = _rows(seg)
    assert [(k, a, b) for k, a, b, _ in got] == [
        ("growth", 0, 10),
        ("pause", 10, 12),
        ("growth", 12, 21),
    ]
    assert got[0][3] < 5.0 < 20.0 < got[2][3]

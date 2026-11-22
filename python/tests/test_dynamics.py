"""Validation of mtrack.dynamics against tracks whose answer is known exactly.

Every test here builds a point table by hand with prescribed growth rates,
pause durations and catastrophe times, runs the segmentation, and asserts that
the prescribed numbers come back. Where noise is added the degradation is
printed, so a regression shows up as a number rather than as a vibe.

pytest is not installed in the analysis env, so each test is a plain function
and ``python test_dynamics.py`` runs them all.
"""

from __future__ import annotations

import io
import json
import math
import sys

import numpy as np
import pandas as pd
import pytest

from mtrack import dynamics as dyn
from mtrack import types as mtypes

Calibration = mtypes.Calibration
SEGMENT_COLUMNS = mtypes.SEGMENT_COLUMNS

#: Typical spinning-disk / TIRF EB3 acquisition: 0.107 µm/px, 2 s frames.
CAL = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")

REPORT: list[str] = []


def note(msg: str) -> None:
    REPORT.append(msg)
    print("    " + msg)


# --------------------------------------------------------------------------- #
# synthesis
# --------------------------------------------------------------------------- #


def make_track(
    track_id: int,
    phases: list[tuple[float, int]],
    calib: Calibration = CAL,
    *,
    start_yx: tuple[float, float] = (60.0, 40.0),
    direction_rad: float = 0.6,
    noise_um: float = 0.0,
    start_frame: int = 0,
    rng: np.random.Generator | None = None,
) -> pd.DataFrame:
    """A straight track whose along-axis speed is prescribed exactly.

    ``phases`` is a list of ``(speed_um_min, n_intervals)``. ``n_intervals`` is
    the number of frame-to-frame steps, so a phase list of ``[(15, 10), (0, 5)]``
    spans frames 0..15 (16 points) with the transition at frame 10 — matching
    the boundary-sharing convention of ``segment_tracks``.
    """
    rng = rng or np.random.default_rng(0)
    dt_min = calib.frame_interval_s / 60.0
    d_um = [0.0]
    for speed, n in phases:
        for _ in range(int(n)):
            d_um.append(d_um[-1] + speed * dt_min)
    d_um_arr = np.array(d_um)
    d_px = d_um_arr / calib.pixel_size_um
    uy, ux = math.sin(direction_rad), math.cos(direction_rad)
    y = start_yx[0] + d_px * uy
    x = start_yx[1] + d_px * ux
    if noise_um > 0:
        s = noise_um / calib.pixel_size_um
        y = y + rng.normal(0.0, s, y.size)
        x = x + rng.normal(0.0, s, x.size)
    n_pts = d_px.size
    return pd.DataFrame(
        {
            "track_id": np.full(n_pts, track_id, dtype=np.int64),
            "frame": np.arange(start_frame, start_frame + n_pts, dtype=np.int64),
            "y_px": y,
            "x_px": x,
            "det_id": np.arange(n_pts, dtype=np.int64),
            "gap": np.zeros(n_pts, dtype=bool),
        }
    )


def track_stats_from_points(points: pd.DataFrame, calib: Calibration = CAL) -> pd.DataFrame:
    """The minimal per-track table ``compute_summary`` reads (built by hand so
    these tests never import link.py)."""
    rows = []
    for tid, g in points.groupby("track_id", sort=True):
        g = g.sort_values("frame")
        y = g["y_px"].to_numpy(float) * calib.pixel_size_um
        x = g["x_px"].to_numpy(float) * calib.pixel_size_um
        step = np.hypot(np.diff(y), np.diff(x))
        path = float(step.sum())
        dur = float((g["frame"].iloc[-1] - g["frame"].iloc[0]) * calib.frame_interval_s)
        disp = float(math.hypot(y[-1] - y[0], x[-1] - x[0]))
        rows.append(
            {
                "track_id": int(tid),
                "start_frame": int(g["frame"].iloc[0]),
                "end_frame": int(g["frame"].iloc[-1]),
                "n_points": int(len(g)),
                "n_gaps": 0,
                "duration_s": dur,
                "displacement_um": disp,
                "path_length_um": path,
                "straightness": disp / path if path > 0 else np.nan,
                "mean_speed_um_min": path / dur * 60.0 if dur > 0 else np.nan,
                "speed_sd_um_min": float(np.std(step / calib.frame_interval_s * 60.0, ddof=1))
                if step.size > 1
                else np.nan,
                "direction_rad": math.atan2(y[-1] - y[0], x[-1] - x[0]),
                "msd_alpha": np.nan,
            }
        )
    return pd.DataFrame(rows)


def kinds_and_speeds(segments: pd.DataFrame, track_id: int) -> list[tuple[str, float]]:
    g = segments[segments["track_id"] == track_id].sort_values("segment_index")
    return [(str(k), float(v)) for k, v in zip(g["kind"], g["speed_um_min"])]


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #


def test_columns_and_empty_input():
    empty = dyn.segment_tracks(pd.DataFrame(columns=list(mtypes.POINT_COLUMNS)), CAL)
    assert list(empty.columns) == list(SEGMENT_COLUMNS), list(empty.columns)
    assert empty.empty
    s = dyn.compute_summary(
        pd.DataFrame(columns=list(mtypes.POINT_COLUMNS)),
        pd.DataFrame(),
        empty,
        CAL,
    )
    assert s["growth_rate_um_min"] is None
    assert s["catastrophe_freq_per_min"] is None
    assert s["dynamicity_um_min"] is None
    note("empty input -> empty table with SEGMENT_COLUMNS, all summary stats None")


def test_summary_preserves_known_zero_analysed_tracks():
    """An explicit empty stats table means no track passed the filter."""
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(4, dtype=np.int64),
            "frame": np.arange(4, dtype=np.int64),
            "y_px": np.arange(4, dtype=float),
            "x_px": np.zeros(4, dtype=float),
            "det_id": np.arange(4, dtype=np.int64),
            "gap": np.zeros(4, dtype=bool),
        }
    )
    seg = dyn.segment_tracks(pts, CAL)
    summary = dyn.compute_summary(
        pts,
        pd.DataFrame(),
        seg,
        CAL,
        n_frames=4,
    )
    assert summary["n_tracks"] == 1
    assert summary["n_tracks_analysed"] == 0


def test_summary_controls_reject_truthy_and_truncating_coercions():
    """Summary controls must not silently change a metric's meaning."""
    pts = make_track(0, [(15.0, 8)])
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    bad = [
        ({"comet_mode": "False"}, "comet_mode"),
        ({"strict_transitions": "False"}, "strict_transitions"),
        ({"bridge_pauses": 0}, "bridge_pauses"),
        ({"n_frames": 4.5}, "n_frames"),
        ({"border_px": float("nan")}, "border_px"),
        ({"shape_yx": (100.5, 100)}, "shape_yx"),
        ({"shape_yx": (100, 0)}, "shape_yx"),
        ({"calibration_ratio": float("inf")}, "calibration_ratio"),
        ({"min_track_length_frames": 2.5}, "min_track_length_frames"),
        ({"n_detections": 1.5}, "n_detections"),
    ]
    for kwargs, field in bad:
        try:
            dyn.compute_summary(
                pts,
                track_stats_from_points(pts),
                seg,
                CAL,
                **kwargs,
            )
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(
                f"compute_summary accepted invalid {field}: {kwargs}"
            )


def test_unit_conversion_hand_computed():
    """1 px/frame at 0.107 µm/px and 2 s/frame is 0.107*60/2 = 3.21 µm/min."""
    assert abs(CAL.speed_px_per_frame_to_um_min(1.0) - 3.21) < 1e-12

    # A track moving exactly 1 px per frame along a 30-degree diagonal.
    n = 21
    u = np.array([math.sin(math.radians(30.0)), math.cos(math.radians(30.0))])
    d = np.arange(n, dtype=float)
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": 50.0 + d * u[0],
            "x_px": 50.0 + d * u[1],
            "det_id": np.arange(n),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    seg = dyn.segment_tracks(pts, CAL)
    assert len(seg) == 1, seg
    got = float(seg["speed_um_min"].iloc[0])
    assert abs(got - 3.21) < 1e-6, got
    # length: 20 px * 0.107 = 2.14 µm; duration 20 frames * 2 s = 40 s
    assert abs(float(seg["length_um"].iloc[0]) - 2.14) < 1e-6
    assert abs(float(seg["duration_s"].iloc[0]) - 40.0) < 1e-9
    # self-consistency: length == speed * duration / 60
    assert abs(2.14 - 3.21 * 40.0 / 60.0) < 1e-9
    note(f"1 px/frame -> {got:.6f} µm/min (hand-computed 3.210000); length 2.14 µm over 40.0 s")


def test_single_growth_phase_exact():
    truth = 15.0
    pts = make_track(0, [(truth, 40)])
    seg = dyn.segment_tracks(pts, CAL)
    assert len(seg) == 1, kinds_and_speeds(seg, 0)
    assert seg["kind"].iloc[0] == "growth"
    got = float(seg["speed_um_min"].iloc[0])
    assert abs(got - truth) < 1e-6, got
    assert float(seg["r2"].iloc[0]) > 0.999
    note(f"pure growth: true {truth:.2f} -> recovered {got:.6f} µm/min, r2={seg['r2'].iloc[0]:.4f}")


def test_growth_pause_shrink_noiseless():
    """The canonical three-phase tip: grow, pause, catastrophe."""
    phases = [(15.0, 30), (0.0, 10), (-28.0, 12)]
    pts = make_track(0, phases)
    seg = dyn.segment_tracks(pts, CAL)
    got = kinds_and_speeds(seg, 0)
    assert [k for k, _ in got] == ["growth", "pause", "shrink"], got
    for (true_v, _), (kind, v) in zip(phases, got):
        assert abs(v - true_v) < 0.05, (true_v, kind, v)
    starts = seg["start_frame"].tolist()
    ends = seg["end_frame"].tolist()
    assert starts == [0, 30, 40], starts
    assert ends == [30, 40, 52], ends
    note(
        "growth/pause/shrink noiseless: true (15.0, 0.0, -28.0) -> recovered "
        f"({got[0][1]:.3f}, {got[1][1]:.3f}, {got[2][1]:.3f}) µm/min; "
        f"breakpoints true (30, 40) -> recovered ({starts[1]}, {starts[2]})"
    )


def test_growth_pause_shrink_with_noise():
    """Same track with realistic localisation noise; degradation is reported."""
    phases = [(15.0, 30), (0.0, 10), (-28.0, 12)]
    truth = np.array([15.0, 0.0, -28.0])
    for noise_um in (0.05, 0.10, 0.20):
        errs, bp_errs, n_ok = [], [], 0
        for rep in range(30):
            pts = make_track(
                0, phases, noise_um=noise_um, rng=np.random.default_rng(1000 + rep)
            )
            seg = dyn.segment_tracks(pts, CAL)
            got = kinds_and_speeds(seg, 0)
            if [k for k, _ in got] != ["growth", "pause", "shrink"]:
                continue
            n_ok += 1
            errs.append(np.array([v for _, v in got]) - truth)
            bp = seg["start_frame"].tolist()
            bp_errs.append([abs(bp[1] - 30), abs(bp[2] - 40)])
        frac = n_ok / 30
        if n_ok:
            e = np.abs(np.array(errs)).mean(axis=0)
            b = np.array(bp_errs).mean(axis=0)
            note(
                f"noise {noise_um*1000:>3.0f} nm: correct 3-phase call in {frac*100:.0f}% of 30 reps; "
                f"|rate error| growth {e[0]:.2f}, pause {e[1]:.2f}, shrink {e[2]:.2f} µm/min; "
                f"breakpoint error {b[0]:.1f}/{b[1]:.1f} frames"
            )
        else:
            note(f"noise {noise_um*1000:.0f} nm: never recovered 3 phases")
        if noise_um <= 0.10:
            assert frac >= 0.8, (noise_um, frac)
            assert e[0] < 1.5 and e[2] < 3.0, (noise_um, e)


def test_pause_duration_recovered():
    """A 20-frame (40 s) pause between two growth phases must come back as a
    pause of the right length."""
    pts = make_track(0, [(18.0, 20), (0.0, 20), (18.0, 20)])
    seg = dyn.segment_tracks(pts, CAL)
    got = kinds_and_speeds(seg, 0)
    assert [k for k, _ in got] == ["growth", "pause", "growth"], got
    p = seg[seg["kind"] == "pause"].iloc[0]
    assert abs(float(p["duration_s"]) - 40.0) < 1e-9, p["duration_s"]
    note(f"pause duration: true 40.0 s -> recovered {float(p['duration_s']):.1f} s")


def test_velocity_method_agrees_on_rates():
    phases = [(15.0, 30), (0.0, 12), (-28.0, 14)]
    pts = make_track(0, phases, noise_um=0.05, rng=np.random.default_rng(7))
    cp = dyn.segment_tracks(pts, CAL, method="changepoint")
    vt = dyn.segment_tracks(pts, CAL, method="velocity")
    note(
        "method comparison on the same noisy track: changepoint "
        + ", ".join(f"{k}={v:.2f}" for k, v in kinds_and_speeds(cp, 0))
        + " | velocity "
        + ", ".join(f"{k}={v:.2f}" for k, v in kinds_and_speeds(vt, 0))
    )
    for tbl in (cp, vt):
        g = tbl[tbl["kind"] == "growth"]
        s = tbl[tbl["kind"] == "shrink"]
        assert len(g) >= 1 and len(s) >= 1
        assert abs(float(g["speed_um_min"].iloc[0]) - 15.0) < 3.0
        assert abs(float(s["speed_um_min"].iloc[0]) + 28.0) < 6.0


def test_min_segment_frames_and_merging():
    """A 1-frame blip must not survive as its own segment, and two adjacent
    growth phases of similar rate must come back merged."""
    pts = make_track(0, [(15.0, 20), (-40.0, 1), (15.0, 20)])
    seg = dyn.segment_tracks(pts, CAL, min_segment_frames=3)
    assert (seg["end_frame"] - seg["start_frame"] + 1 >= 3).all(), seg
    note(f"1-frame blip absorbed: {len(seg)} segment(s), kinds {seg['kind'].tolist()}")

    pts2 = make_track(0, [(15.0, 20), (15.4, 20)])
    seg2 = dyn.segment_tracks(pts2, CAL)
    assert len(seg2) == 1, seg2
    note("two near-identical growth phases merged into 1 segment")


def test_min_segment_frames_counts_observations_not_elapsed_frame_span():
    """Missing frame numbers cannot turn two measurements into a resolved phase.

    The velocity partition proposes a boundary after the observations at frames
    0 and 4.  Those two points span five nominal frame numbers, but still define
    a perfect line by construction.  With a three-observation minimum the
    candidate must be absorbed rather than published as an r²=1 phase.
    """
    frames = np.array([0, 4, 5, 6, 7, 8], dtype=np.int64)
    x = np.array([0.0, -4.0, -3.0, -2.0, -1.0, 0.0])
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(frames.size, dtype=np.int64),
            "frame": frames,
            "y_px": np.zeros(frames.size),
            "x_px": x / CAL.pixel_size_um,
            "det_id": np.arange(frames.size, dtype=np.int64),
            "gap": np.zeros(frames.size, dtype=bool),
        }
    )
    seg = dyn.segment_tracks(
        pts,
        CAL,
        method="velocity",
        min_track_frames=2,
        min_segment_frames=3,
        max_internal_gap_frames=3,
        smooth_window_frames=1,
        pause_speed_um_min=0.0,
        n_sigma_pause=0.0,
        min_displacement_um=0.0,
        noise_sigma_um=0.01,
    )
    measured_frames = set(frames.tolist())
    supports = [
        sum(int(start) <= frame <= int(end) for frame in measured_frames)
        for start, end in zip(seg["start_frame"], seg["end_frame"])
    ]
    assert supports and min(supports) >= 3, (supports, seg)
    assert not (
        (seg["start_frame"] == 0) & (seg["end_frame"] == 4)
    ).any(), "the two-observation, five-nominal-frame phase survived"


def test_internal_gap_bound_withholds_sparse_track_from_dynamics():
    frames = np.array([0, 1, 2, 10, 11, 12], dtype=np.int64)
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(frames.size, dtype=np.int64),
            "frame": frames,
            "y_px": np.zeros(frames.size),
            "x_px": np.arange(frames.size, dtype=float),
            "det_id": np.arange(frames.size, dtype=np.int64),
            "gap": np.zeros(frames.size, dtype=bool),
        }
    )
    withheld = dyn.segment_tracks(pts, CAL, min_track_frames=3)
    allowed = dyn.segment_tracks(
        pts, CAL, min_track_frames=3, max_internal_gap_frames=7
    )
    assert withheld.empty
    assert withheld.attrs["mtrack_dynamics"]["n_tracks_excluded_internal_gap"] == 1
    assert not allowed.empty


def test_interpolated_rows_cannot_conceal_an_internal_observation_gap():
    """Including interpolation in a fit must not turn it into evidence.

    ``exclude_gap_points=False`` is an explicit choice to use linker-generated
    coordinates in the regression.  It does not make those invented rows
    measured observations for either the phase minimum or the independent
    maximum-gap guard.
    """
    frames = np.arange(9, dtype=np.int64)
    gaps = np.array([False, False, False, True, True, True, True, True, False])
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(frames.size, dtype=np.int64),
            "frame": frames,
            "y_px": np.zeros(frames.size),
            "x_px": frames.astype(float),
            "det_id": np.where(gaps, -1, np.arange(frames.size)),
            "gap": gaps,
        }
    )
    seg = dyn.segment_tracks(
        pts,
        CAL,
        min_track_frames=3,
        exclude_gap_points=False,
        max_internal_gap_frames=3,
    )
    assert seg.empty
    meta = seg.attrs["mtrack_dynamics"]
    assert meta["n_tracks_excluded_internal_gap"] == 1


def test_interpolated_rows_do_not_count_toward_phase_observation_minimum():
    frames = np.arange(9, dtype=np.int64)
    gaps = np.array([False, True, True, True, False, False, False, False, False])
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(frames.size, dtype=np.int64),
            "frame": frames,
            "y_px": np.zeros(frames.size),
            "x_px": np.array(
                [0.0, -1.0, -2.0, -3.0, -4.0, -3.0, -2.0, -1.0, 0.0]
            )
            / CAL.pixel_size_um,
            "det_id": np.where(gaps, -1, np.arange(frames.size)),
            "gap": gaps,
        }
    )
    seg = dyn.segment_tracks(
        pts,
        CAL,
        method="velocity",
        min_track_frames=3,
        min_segment_frames=3,
        max_internal_gap_frames=10,
        exclude_gap_points=False,
        smooth_window_frames=1,
        pause_speed_um_min=0.0,
        n_sigma_pause=0.0,
        min_displacement_um=0.0,
        noise_sigma_um=0.01,
    )
    measured_frames = set(frames[~gaps].tolist())
    supports = [
        sum(int(start) <= frame <= int(end) for frame in measured_frames)
        for start, end in zip(seg["start_frame"], seg["end_frame"])
    ]
    assert supports and min(supports) >= 3, (supports, seg)
    assert not (
        (seg["start_frame"] == 0) & (seg["end_frame"] == 4)
    ).any(), "interpolated rows made a two-observation phase look resolved"


def test_min_displacement_criterion():
    """A segment above the rate threshold but below the minimum displacement is
    a pause. 4 frames at 3 µm/min = 3 * (8/60) = 0.4 µm < the 0.5 µm default."""
    pts = make_track(0, [(3.0, 4)])
    on = dyn.segment_tracks(pts, CAL, min_displacement_um=0.5)
    off = dyn.segment_tracks(pts, CAL, min_displacement_um=0.0)
    assert abs(float(on["length_um"].iloc[0]) - 0.4) < 1e-9, on["length_um"].iloc[0]
    assert list(on["kind"]) == ["pause"], on
    assert list(off["kind"]) == ["growth"], off
    note(
        "isolated 0.4 µm / 3.0 µm-min segment: min_displacement 0.5 µm -> 'pause', "
        "0.0 µm -> 'growth'"
    )

    # embedded in a long flat track, so merging cannot rescue it either
    emb = make_track(0, [(0.0, 30), (3.0, 4), (0.0, 30)])
    seg = dyn.segment_tracks(emb, CAL, min_displacement_um=0.5)
    assert set(seg["kind"]) == {"pause"}, seg
    note("same excursion embedded in a 64-frame flat track: all pause")


def test_orientation_growth_then_long_shrink():
    """A tip that grows 1.25 µm then depolymerises 5 µm past its start.

    The naive "furthest point from the start is positive" rule inverts this
    track. The default first-phase rule must not.
    """
    pts = make_track(0, [(15.0, 5), (-30.0, 10)])
    good = dyn.segment_tracks(pts, CAL, orient="first_phase")
    bad = dyn.segment_tracks(pts, CAL, orient="max_excursion")
    g = kinds_and_speeds(good, 0)
    b = kinds_and_speeds(bad, 0)
    assert [k for k, _ in g] == ["growth", "shrink"], g
    assert abs(g[0][1] - 15.0) < 1e-6 and abs(g[1][1] + 30.0) < 1e-6, g
    note(
        f"grow 1.25 µm then shrink 5.0 µm: orient='first_phase' -> {g} (correct); "
        f"orient='max_excursion' -> {b} (inverted)"
    )
    assert [k for k, _ in b] == ["shrink", "growth"], b

    # explicit growth direction removes the ambiguity even for max_excursion
    direction = (math.sin(0.6), math.cos(0.6))
    fixed = dyn.segment_tracks(pts, CAL, growth_direction_yx=direction)
    assert [k for k, _ in kinds_and_speeds(fixed, 0)] == ["growth", "shrink"]
    note("explicit growth_direction_yx also resolves it")


def test_first_phase_orientation_requires_actual_observations():
    """A wide frame span must not turn a two-point line into orientation evidence."""
    frames = np.array([0.0, 4.0, 5.0, 6.0, 7.0])
    signal = np.array([0.0, 2.0, 1.0, 0.0, -1.0])
    sign = dyn._orientation_sign(
        frames,
        signal,
        [0, 1, 5],
        dt_s=1.0,
        pause_speed_um_min=0.1,
        min_displacement_um=0.0,
        min_segment_frames=3,
        noise_sigma_um=0.01,
        n_sigma_pause=2.0,
        real_observations=np.ones(frames.size, dtype=bool),
        policy="first_phase",
    )
    assert sign == -1.0
    note(
        "orientation skipped the two observations spanning frames 0-4 and used "
        "the first phase with >=3 measured positions"
    )


def test_irregular_gap_noise_estimate_stays_in_position_units():
    """Alternating gaps contain no equally spaced sample triple for estimating noise."""
    rng = np.random.default_rng(514)
    truth_sigma_um = 0.08
    signals = []
    for _ in range(500):
        frames = np.r_[0, np.cumsum([2, 5, 2, 5, 2, 5])].astype(float)
        slope = rng.uniform(-0.3, 0.3)
        signal = slope * frames + rng.normal(0.0, truth_sigma_um, frames.size)
        signals.append((frames, signal))
    estimated = dyn._pooled_noise_sigma(signals)
    assert abs(estimated - truth_sigma_um) <= 0.012
    note(
        f"500 irregular linear tracks: recovered localisation sigma {estimated:.4f} "
        f"um (truth {truth_sigma_um:.4f} um)"
    )


def test_two_point_noise_fallback_does_not_shrink_with_frame_gap():
    """A position residual remains a position residual across a long time gap."""
    signals = [
        (np.array([0.0, 10.0]), np.array([0.0, value]))
        for value in (-0.20, -0.10, 0.0, 0.10, 0.20)
    ]
    got = dyn._pooled_noise_sigma(signals)
    expected = dyn._mad_sigma(np.array([-0.20, -0.10, 0.0, 0.10, 0.20])) / math.sqrt(2.0)
    assert abs(got - expected) < 1e-12
    assert got > 0.05


def test_r2_flags_junk():
    """r2 must be high for a clean ramp and low for noise-only, so users can
    filter."""
    clean = dyn.segment_tracks(make_track(0, [(15.0, 30)]), CAL)
    rng = np.random.default_rng(3)
    n = 31
    noisy = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": 50 + rng.normal(0, 1.0, n),
            "x_px": 50 + rng.normal(0, 1.0, n),
            "det_id": np.arange(n),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    junk = dyn.segment_tracks(noisy, CAL)
    r2_clean = float(clean["r2"].max())
    r2_junk = float(junk["r2"].max())
    assert r2_clean > 0.99, r2_clean
    assert r2_junk < 0.6, r2_junk
    note(f"r2: clean ramp {r2_clean:.4f} vs stationary noise {r2_junk:.4f}")


def test_projection_choice_matters():
    """Cumulative path length invents growth from noise; PCA projection does
    not. This is the number quoted in the dynamics module docstring."""
    rng = np.random.default_rng(11)
    n = 101
    noise_px = 0.1 / CAL.pixel_size_um
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": 60 + rng.normal(0, noise_px, n),
            "x_px": 40 + rng.normal(0, noise_px, n),
            "det_id": np.arange(n),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    pca = dyn.segment_tracks(pts, CAL, projection="pca")
    path = dyn.segment_tracks(pts, CAL, projection="path")
    v_pca = float(np.abs(pca["speed_um_min"]).max())
    v_path = float(np.abs(path["speed_um_min"]).max())
    note(
        f"stationary tip, 100 nm noise: PCA projection reports {v_pca:.2f} µm/min "
        f"(all pause), cumulative path length reports {v_path:.2f} µm/min "
        f"(classified {sorted(set(path['kind']))})"
    )
    assert set(pca["kind"]) == {"pause"}
    assert v_path > 3.0, v_path


def test_projection_rejects_unknown_method_and_orientation():
    y = np.array([0.0, 1.0])
    x = np.array([0.0, 1.0])
    for kwargs, field in (
        ({"method": "typo"}, "method"),
        ({"orient": "typo"}, "orient"),
    ):
        try:
            dyn.project_track(y, x, **kwargs)
        except ValueError as exc:
            assert field in str(exc), str(exc)
        else:
            raise AssertionError(f"project_track accepted unknown {field}")


def test_segment_controls_reject_coercion_nonfinite_and_invalid_domains():
    pts = make_track(0, [(15.0, 8)])
    bad = [
        ({"comet_mode": "false"}, "comet_mode"),
        ({"exclude_gap_points": 1}, "exclude_gap_points"),
        ({"refine_breakpoints": 0}, "refine_breakpoints"),
        ({"pause_speed_um_min": float("nan")}, "pause_speed_um_min"),
        ({"pause_speed_um_min": float("inf")}, "pause_speed_um_min"),
        ({"n_sigma_pause": -1.0}, "n_sigma_pause"),
        ({"min_displacement_um": -1.0}, "min_displacement_um"),
        ({"min_segment_frames": 2.5}, "min_segment_frames"),
        ({"min_segment_frames": "3"}, "min_segment_frames"),
        ({"min_track_frames": True}, "min_track_frames"),
        ({"penalty_scale": 0.0}, "penalty_scale"),
        ({"max_segments": 0}, "max_segments"),
        ({"max_segments": 1.5}, "max_segments"),
        ({"smooth_window_frames": 0}, "smooth_window_frames"),
        ({"noise_sigma_um": -1.0}, "noise_sigma_um"),
        ({"merge_slope_tol_um_min": float("nan")}, "merge_slope_tol_um_min"),
    ]
    for kwargs, field in bad:
        try:
            dyn.segment_tracks(pts, CAL, **kwargs)
        except ValueError as exc:
            assert field in str(exc), (field, str(exc))
        else:
            raise AssertionError(f"segment_tracks accepted invalid {field}: {kwargs}")


def test_segment_control_boundaries_are_valid_and_recorded_exactly():
    pts = make_track(0, [(15.0, 8)])
    seg = dyn.segment_tracks(
        pts,
        CAL,
        comet_mode=np.bool_(False),
        exclude_gap_points=np.bool_(True),
        refine_breakpoints=np.bool_(False),
        pause_speed_um_min=np.float64(0.0),
        n_sigma_pause=np.float64(0.0),
        min_displacement_um=np.float64(0.0),
        min_segment_frames=np.int64(2),
        min_track_frames=np.int64(2),
        penalty_scale=np.float64(0.25),
        max_segments=np.int64(1),
        smooth_window_frames=np.int64(1),
        merge_slope_tol_um_min=np.float64(0.0),
        noise_sigma_um=np.float64(0.01),
    )
    meta = seg.attrs["mtrack_dynamics"]
    assert meta["pause_speed_um_min"] == 0.0
    assert meta["n_sigma_pause"] == 0.0
    assert meta["min_displacement_um"] == 0.0
    assert meta["min_segment_frames"] == 2
    assert meta["min_track_frames"] == 2
    assert meta["penalty_scale"] == 0.25
    assert meta["max_segments"] == 1
    assert meta["smooth_window_frames"] == 1
    assert meta["merge_slope_tol_um_min"] == 0.0
    assert meta["noise_sigma_um"] == 0.01
    assert meta["noise_sigma_source"] == "supplied"
    assert meta["exclude_gap_points"] is True
    assert meta["refine_breakpoints"] is False
    json.dumps(meta, allow_nan=False)


def test_segment_tracks_rejects_malformed_point_contract_before_fitting():
    pts = make_track(0, [(15.0, 8)])
    cases = (
        (pts.assign(frame=[0, 1, 2, 3, 4, 5, 6, 7, 7]), "duplicate frame"),
        (
            pts.assign(frame=np.arange(len(pts), dtype=float) + 0.5),
            "safe finite integer",
        ),
        (pts.assign(gap=["False"] * len(pts)), "gap must be a boolean"),
        (pts.assign(x_px=[*pts["x_px"].iloc[:-1], np.inf]), "finite number"),
    )
    for broken, message in cases:
        try:
            dyn.segment_tracks(broken, CAL)
        except ValueError as exc:
            assert message in str(exc), (message, str(exc))
        else:
            raise AssertionError(
                f"segment_tracks accepted malformed points: {broken.to_dict('list')}"
            )


def test_comet_mode_never_emits_shrink():
    """Feed comet mode a track with a large, unambiguous shrinkage phase."""
    pts = make_track(0, [(15.0, 30), (-30.0, 20)])
    normal = dyn.segment_tracks(pts, CAL, comet_mode=False)
    comet = dyn.segment_tracks(pts, CAL, comet_mode=True)
    assert "shrink" in set(normal["kind"])
    assert "shrink" not in set(comet["kind"]), comet
    assert comet.attrs["mtrack_dynamics"]["n_backward_segments"] >= 1
    assert "backward" in comet.columns
    assert comet["backward"].any()
    single = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        comet,
        CAL,
        n_frames=int(pts["frame"].max()) + 2,
    )
    backward_min = float(
        comet.loc[comet["backward"], "duration_s"].sum()
    ) / 60.0
    assert abs(
        single["dynamics"]["time_backward_comet_min"] - backward_min
    ) < 1e-12
    # Backward comet time is a likely mislink, so it is left out of the phase
    # split: growth and forward pause are shares of the remaining time.
    visible_min = (
        single["dynamics"]["time_growth_min"]
        + single["dynamics"]["time_pause_min"]
        - backward_min
    )
    shares = single["percent_time"]
    assert backward_min > 0 and visible_min > 0
    assert abs(
        shares["growth"]
        - 100.0 * single["dynamics"]["time_growth_min"] / visible_min
    ) < 1e-9
    assert abs(shares["growth"] + shares["pause"] - 100.0) < 1e-9
    assert "backward" in shares["note"]
    assert abs(
        single["dynamics"]["time_growth_for_fcat_min"]
        - single["dynamics"]["time_growth_min"]
    ) < 1e-12
    assert single["dynamics"]["time_bridged_pause_min"] == 0.0, (
        "a known backward interval must not be transition-bridged"
    )
    assert single["catastrophe_freq_per_min"]["upper"] == 0.0, (
        "a terminal backward comet interval is likely mislinked evidence, not "
        "an unexplained growth termination"
    )
    assert single["dynamics"]["n_tracks_ending_backward_comet"] == 1
    note(
        f"comet mode: non-comet kinds {normal['kind'].tolist()} -> comet kinds "
        f"{comet['kind'].tolist()}, n_backward_segments="
        f"{comet.attrs['mtrack_dynamics']['n_backward_segments']}"
    )

    # and across a whole population
    parts = []
    rng = np.random.default_rng(5)
    for i in range(40):
        parts.append(
            make_track(
                i,
                [(rng.uniform(10, 22), 25), (-rng.uniform(20, 35), 15)],
                noise_um=0.08,
                rng=rng,
            )
        )
    many = pd.concat(parts, ignore_index=True)
    seg = dyn.segment_tracks(many, CAL, comet_mode=True)
    assert "shrink" not in set(seg["kind"])
    s = dyn.compute_summary(many, track_stats_from_points(many), seg, CAL, n_frames=200)
    assert s["shrink_rate_um_min"] is None
    assert s["rescue_freq_per_min"] is None
    assert s["dynamicity_um_min"] is None
    assert s["percent_time"]["shrink"] is None
    fc = s["catastrophe_freq_per_min"]
    assert fc["upper"] is not None and fc["lower"] is not None
    assert fc["point"] is None, "comet mode must not publish a point estimate"
    assert fc["upper"] >= fc["lower"], fc
    assert s["dynamics"]["catastrophe"]["basis"] == "comet_track_termination"
    # dynamics signals the condition; qc.assess is the sole author of the flag,
    # so that one finding cannot appear twice under two different wordings
    assert dyn.comet_mode_of(seg, s) is True
    assert dyn.dynamics_flags(seg, s) == [], "qc.assess owns flag emission now"
    note(
        "comet population (40 tracks): shrink_rate=None, rescue=None, "
        "dynamicity=None, percent_time.shrink=None, catastrophe basis="
        f"'{s['dynamics']['catastrophe']['basis']}', comet_mode_of=True"
    )


def test_comet_mode_censoring():
    """A comet still alive at the last frame is censored, not a catastrophe."""
    a = make_track(0, [(15.0, 20)], start_frame=0)  # ends at frame 20
    b = make_track(1, [(15.0, 20)], start_frame=79)  # ends at frame 99 == last
    pts = pd.concat([a, b], ignore_index=True)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL, n_frames=100)
    cat = s["dynamics"]["catastrophe"]
    assert cat["n_tracks_ending_in_growth"] == 2
    assert cat["n_events"] == 1, cat
    assert cat["n_censored"] == 1
    note(
        "censoring: 2 comets end while growing, 1 alive at the last frame -> "
        f"n_events={cat['n_events']}, n_censored={cat['n_censored']}"
    )


def test_comet_border_censoring_includes_exact_boundary_distance():
    """A point exactly ``border_px`` from an edge is within the border band."""
    # Four points ending at y=5.0 make the final point exactly five pixels from
    # the top edge.  The track ends before the acquisition, so only border
    # censoring can change its termination category.
    pts = make_track(
        0,
        [(16.05, 3)],
        start_yx=(20.0, 40.0),
        direction_rad=-math.pi / 2,
    )
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        seg,
        CAL,
        comet_mode=True,
        n_frames=10,
        shape_yx=(100, 100),
        border_px=5.0,
    )
    assert summary["dynamics"]["catastrophe"]["terminations"] == {
        "movie_end": 0,
        "border": 1,
        "interior_cause_unknown": 0,
    }


def test_comet_disappearance_rate_uses_growth_only_exposure():
    """A terminal observed pause is bridged for counting, not for exposure."""
    pts = make_track(0, [(15.0, 20), (0.0, 8)])
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    assert seg["kind"].tolist() == ["growth", "pause"], seg["kind"].tolist()
    s = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        seg,
        CAL,
        comet_mode=True,
        n_frames=50,
        shape_yx=(256, 256),
    )
    d = s["dynamics"]
    assert d["catastrophe"]["n_events_upper"] == 1
    assert abs(d["time_growth_min"] - 40.0 / 60.0) < 1e-9
    assert abs(d["time_pause_min"] - 16.0 / 60.0) < 1e-9
    assert abs(d["time_bridged_pause_min"] - 16.0 / 60.0) < 1e-9
    assert d["time_growth_for_fcat_min"] == d["time_growth_min"]
    # The old figure, 1 ending over all 40 s of growth, is kept for comparison.
    legacy = d["catastrophe"]["events_over_all_growth_time"]
    assert abs(legacy["upper_per_min"] - 1.5) < 1e-9
    # The rate counts growth intervals after the 4th detection (frame 3):
    # frames 3..20 give 17, plus the one in which the comet ended. The bridged
    # terminal pause counts the ending but adds no exposure. h = 1/18 at 2 s.
    risk = d["catastrophe"]["risk_set"]
    assert risk["qualifying_detections"] == 4
    assert risk["intervals_at_risk_upper"] == 18
    assert abs(
        s["catastrophe_freq_per_min"]["upper"] - 30.0 * math.log(18.0 / 17.0)
    ) < 1e-9
    assert s["catastrophe_freq_per_min"]["point"] is None


def test_catastrophe_frequency_poisson():
    """Known Poisson catastrophe rate must be recovered within sampling error.

    Each track grows for an Exp(1/lambda) time then shrinks, so the estimator
    ``n_catastrophes / total_growth_time`` is an estimate of lambda with
    relative standard error 1/sqrt(N).
    """
    lam = 0.5  # catastrophes per minute of growth
    growth_rate = 15.0
    rng = np.random.default_rng(2024)
    n_tracks = 300
    dt_min = CAL.frame_interval_s / 60.0
    parts = []
    for i in range(n_tracks):
        dur_min = max(rng.exponential(1.0 / lam), 4 * dt_min)
        n_grow = max(4, int(round(dur_min / dt_min)))
        parts.append(
            make_track(
                i,
                [(growth_rate, n_grow), (-30.0, 10)],
                direction_rad=rng.uniform(0, 2 * math.pi),
                start_yx=(200.0, 200.0),
                rng=rng,
            )
        )
    pts = pd.concat(parts, ignore_index=True)
    seg = dyn.segment_tracks(pts, CAL)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL)
    # contract: catastrophe frequency is a bracketed object, not a scalar. Outside
    # comet mode the transitions are directly observed, so upper == lower == point.
    fc = s["catastrophe_freq_per_min"]
    assert fc["upper"] == fc["lower"] == fc["point"], fc
    assert fc["convention"] == "per minute of growth"
    est_min = fc["point"]
    est_um = s["catastrophe_freq_per_um"]["upper"]
    n_ev = s["dynamics"]["catastrophe"]["n_events"]
    se = lam / math.sqrt(max(n_ev, 1))
    true_um = lam / growth_rate
    note(
        f"catastrophe frequency, true lambda={lam:.3f}/min over {n_tracks} tracks: "
        f"recovered {est_min:.4f}/min (n_events={n_ev}, 1 s.e.={se:.4f}) "
        f"= {abs(est_min - lam) / se:.2f} s.e. away"
    )
    note(
        f"catastrophe frequency per length, true {true_um:.5f}/µm: recovered "
        f"{est_um:.5f}/µm ({abs(est_um - true_um) / true_um * 100:.1f}% off)"
    )
    assert abs(est_min - lam) < 3 * se, (est_min, lam, se)
    assert abs(est_um - true_um) / true_um < 0.15, (est_um, true_um)

    g = s["growth_rate_um_min"]
    note(
        f"growth rate: true {growth_rate:.2f} -> median {g['median']:.3f} (mean {g['mean']:.3f}) µm/min "
        f"(n={g['n']} segments from {g['n_tracks_contributing']} tracks)"
    )
    assert abs(g["median"] - growth_rate) < 0.3
    assert g["n_tracks_contributing"] == n_tracks

    # the two conventions are related by the growth rate, exactly for one rate
    assert abs(est_um - est_min / g["median"]) / est_um < 0.05


def test_rescue_frequency_and_percent_time():
    """Tracks that grow, shrink, and are rescued: check the rescue rate and the
    percent-time budget against hand arithmetic."""
    # per track: grow 20 frames, shrink 10, grow 20, shrink 10  -> 1 rescue
    # times: growth 2*20*2s = 80 s, shrink 2*10*2s = 40 s, total 120 s
    n = 50
    parts = [
        make_track(
            i,
            [(15.0, 20), (-30.0, 10), (15.0, 20), (-30.0, 10)],
            direction_rad=0.3 + 0.01 * i,
        )
        for i in range(n)
    ]
    pts = pd.concat(parts, ignore_index=True)
    seg = dyn.segment_tracks(pts, CAL)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL)
    # 1 rescue per track, shrink time 40 s = 0.6667 min per track
    expected_rescue = 1.0 / (40.0 / 60.0)
    got = s["rescue_freq_per_min"]
    assert abs(got - expected_rescue) < 1e-6, (got, expected_rescue)
    pt = s["percent_time"]
    assert abs(pt["growth"] - 100 * 80 / 120) < 1e-6, pt
    assert abs(pt["shrink"] - 100 * 40 / 120) < 1e-6, pt
    assert abs(pt["pause"] - 0.0) < 1e-6, pt
    # dynamicity: grown 2*(15*40/60)=20 µm, shrunk 2*(30*20/60)=20 µm over 2 min
    expected_dyn = (20.0 + 20.0) / 2.0
    assert abs(s["dynamicity_um_min"] - expected_dyn) < 1e-6, s["dynamicity_um_min"]
    sh = s["shrink_rate_um_min"]
    assert sh["mean"] > 0, "summary shrink rate must be a positive magnitude"
    assert abs(sh["mean"] - 30.0) < 1e-6
    note(
        f"rescue freq: hand-computed {expected_rescue:.4f}/min -> {got:.4f}/min; "
        f"percent_time growth/pause/shrink = {pt['growth']:.1f}/{pt['pause']:.1f}/"
        f"{pt['shrink']:.1f} (hand-computed 66.7/0.0/33.3); dynamicity "
        f"{s['dynamicity_um_min']:.3f} µm/min (hand-computed {expected_dyn:.3f})"
    )
    note(
        f"segment speeds are signed (shrink {float(seg[seg['kind']=='shrink']['speed_um_min'].iloc[0]):.1f} "
        f"µm/min) but summary shrink_rate is a magnitude ({sh['mean']:.1f} µm/min)"
    )


def test_pause_bridging_is_required_for_strict_counting():
    """growth -> pause -> shrink is one catastrophe.

    Under strict counting without pause bridging it is scored as ZERO
    catastrophes, which would make f_cat a function of the pause threshold --
    the circularity Wittmann's "we allow growth phases preceding a catastrophe
    to be interrupted by apparent pauses" exists to avoid.
    """
    pts = make_track(0, [(15.0, 20), (0.0, 8), (-28.0, 12)])
    seg = dyn.segment_tracks(pts, CAL)
    assert seg["kind"].tolist() == ["growth", "pause", "shrink"], seg["kind"].tolist()
    ts = track_stats_from_points(pts)
    got = {}
    for strict in (True, False):
        for bridge in (True, False):
            s = dyn.compute_summary(
                pts, ts, seg, CAL, strict_transitions=strict, bridge_pauses=bridge
            )
            got[(strict, bridge)] = (
                s["dynamics"]["catastrophe"]["n_events"],
                s["catastrophe_freq_per_min"]["point"],
            )
    note(
        "growth/pause/shrink track, catastrophes counted: "
        + ", ".join(
            f"strict={k[0]!s:5} bridge={k[1]!s:5} -> {v[0]}" for k, v in got.items()
        )
    )
    assert got[(True, False)][0] == 0, "strict without bridging misses it -- the bug"
    assert got[(True, True)][0] == 1
    assert got[(False, True)][0] == 1
    assert got[(False, False)][0] == 1

    # Bridging recovers the event but never relabels pause time as growth
    # exposure. The canonical denominator is the 40 s of classified growth;
    # the 16 s pause remains separately visible.
    s = dyn.compute_summary(pts, ts, seg, CAL)
    d = s["dynamics"]
    assert abs(d["time_bridged_pause_min"] - 16.0 / 60.0) < 1e-9, (
        d["time_bridged_pause_min"]
    )
    assert abs(d["time_pause_min"] - 16.0 / 60.0) < 1e-9
    assert abs(d["time_growth_min"] - 40.0 / 60.0) < 1e-9
    assert abs(d["time_growth_for_fcat_min"] - 40.0 / 60.0) < 1e-9
    assert abs(
        s["catastrophe_freq_per_min"]["point"]
        - 1.0 / d["time_growth_for_fcat_min"]
    ) < 1e-9
    assert abs(s["catastrophe_freq_per_min"]["point"] - 1.5) < 1e-9
    unbridged = dyn.compute_summary(
        pts, ts, seg, CAL, strict_transitions=True, bridge_pauses=False
    )
    assert (
        unbridged["dynamics"]["time_growth_for_fcat_min"]
        == d["time_growth_for_fcat_min"]
    ), "transition bridging must not change growth exposure"
    note(
        f"bridged pause time {d['time_bridged_pause_min']*60:.0f} s stays out of "
        "the growth-only denominator: "
        f"f_cat = 1 / {d['time_growth_for_fcat_min']:.4f} min = "
        f"{s['catastrophe_freq_per_min']['point']:.4f}/min"
    )


def test_transition_matrix_is_always_emitted():
    """Both conventions must be recoverable without re-running."""
    pts = make_track(0, [(15.0, 20), (0.0, 8), (-28.0, 12), (15.0, 20)])
    seg = dyn.segment_tracks(pts, CAL)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL)
    m = s["dynamics"]["transition_matrix"]
    mb = s["dynamics"]["transition_matrix_bridged"]
    assert set(m) == {"growth", "pause", "shrink"}
    assert all(set(v) == {"growth", "pause", "shrink"} for v in m.values())
    total = sum(v for row in m.values() for v in row.values())
    assert total == len(seg) - 1, (total, len(seg))
    assert m["growth"]["pause"] == 1 and m["pause"]["shrink"] == 1
    assert mb["growth"]["shrink"] == 1, mb
    assert s["dynamics"]["strict_transitions"] is True
    note(
        f"raw 3x3 matrix sums to {total} transitions for {len(seg)} segments; "
        f"growth->pause={m['growth']['pause']}, pause->shrink={m['pause']['shrink']}, "
        f"bridged growth->shrink={mb['growth']['shrink']}"
    )
    note(f"convention recorded: {s['dynamics']['transition_convention']}")


def test_adaptive_pause_threshold():
    """The pause threshold must adapt to the slope's standard error.

    A fixed threshold is not comparable across frame intervals or phase lengths;
    SE_slope = sigma / sqrt(sum (t - tbar)^2) is.
    """
    rows = []
    for n in (4, 10, 40):
        pts = make_track(0, [(0.0, n)], noise_um=0.1, rng=np.random.default_rng(1))
        seg = dyn.segment_tracks(pts, CAL, min_track_frames=3, min_segment_frames=3)
        a = seg.attrs["mtrack_dynamics"]
        rows.append((n, a["pause_threshold_median_um_min"], a["pause_threshold_from_significance_fraction"]))
        assert set(seg["kind"]) == {"pause"}, (n, seg["kind"].tolist())
    note(
        "flat track, 100 nm noise, adaptive pause threshold: "
        + ", ".join(f"{n} frames -> {t:.3f} µm/min ({f*100:.0f}% from significance)" for n, t, f in rows)
    )
    # a 4-frame phase cannot resolve 0.5 µm/min, so the threshold must rise
    assert rows[0][1] > 0.5, rows[0]
    # a 40-frame phase can, so the floor governs
    assert abs(rows[2][1] - 0.5) < 1e-9, rows[2]
    assert rows[0][1] > rows[2][1]

    # the floor still protects against claiming sub-optical precision
    pts = make_track(0, [(0.3, 40)])  # 0.3 µm/min, noiseless, below the 0.5 floor
    seg = dyn.segment_tracks(pts, CAL)
    assert set(seg["kind"]) == {"pause"}, seg
    note("noiseless 0.3 µm/min ramp stays 'pause': the optical floor is not overridden by a good fit")

    # n_sigma_pause=0 restores a fixed threshold
    pts2 = make_track(0, [(0.0, 4)], noise_um=0.1, rng=np.random.default_rng(1))
    fixed = dyn.segment_tracks(pts2, CAL, n_sigma_pause=0.0, min_track_frames=3)
    assert fixed.attrs["mtrack_dynamics"]["pause_threshold_median_um_min"] == 0.5
    note("n_sigma_pause=0 restores the fixed 0.5 µm/min threshold")


def test_two_interval_phases_share_the_breakpoint_without_rate_bias():
    """Two three-point phases share their apex sample. Check that five points can support
    both fits.
    """
    slow = Calibration(pixel_size_um=0.1, frame_interval_s=5.0, source="user")
    pts = make_track(
        0,
        [(15.0, 2), (-30.0, 2)],
        calib=slow,
        direction_rad=0.0,
    )
    seg = dyn.segment_tracks(
        pts,
        slow,
        orient="none",
        min_segment_frames=3,
        min_track_frames=3,
        min_displacement_um=0.0,
        n_sigma_pause=0.0,
        noise_sigma_um=0.01,
    )
    got = kinds_and_speeds(seg, 0)
    assert [kind for kind, _ in got] == ["growth", "shrink"], got
    assert abs(got[0][1] - 15.0) < 1e-9
    assert abs(got[1][1] + 30.0) < 1e-9
    assert seg[["start_frame", "end_frame"]].to_numpy().tolist() == [
        [0, 2],
        [2, 4],
    ]
    assert seg.attrs["mtrack_dynamics"]["min_phase_intervals"] == 2


def test_shared_endpoint_cost_does_not_turn_two_point_noise_fits_into_phases():
    """The two-interval fix must still score three observations per phase."""
    short = Calibration(pixel_size_um=0.1, frame_interval_s=5.0, source="user")
    for speed in (0.0, 15.0):
        pts = make_track(
            0,
            [(speed, 4)],
            calib=short,
            direction_rad=0.0,
            noise_um=0.1,
            rng=np.random.default_rng(0),
        )
        seg = dyn.segment_tracks(
            pts,
            short,
            orient="none",
            noise_sigma_um=0.1,
            refine_breakpoints=False,
        )
        assert len(seg) == 1, (speed, seg.to_dict(orient="records"))


def test_all_pause_summary_distinguishes_stationary_from_unresolved_motion():
    slow = Calibration(pixel_size_um=0.1, frame_interval_s=10.0, source="user")

    def _points(x_um: list[float]) -> pd.DataFrame:
        n = len(x_um)
        return pd.DataFrame(
            {
                "track_id": np.zeros(n, dtype=np.int64),
                "frame": np.arange(n, dtype=np.int64),
                "y_px": np.zeros(n),
                "x_px": np.asarray(x_um) / slow.pixel_size_um,
                "det_id": np.arange(n, dtype=np.int64),
                "gap": np.zeros(n, dtype=bool),
            }
        )

    # One-interval half-periods are below the three-frame phase minimum. Their
    # single fitted slope is zero, but the raw 1 µm excursion is not stasis.
    rapid = _points([0.0, 1.0, 0.0, 1.0, 0.0])
    rapid_seg = dyn.segment_tracks(rapid, slow, noise_sigma_um=None)
    assert set(rapid_seg["kind"]) == {"pause"}
    rapid_summary = dyn.compute_summary(
        rapid, track_stats_from_points(rapid, slow), rapid_seg, slow,
        comet_mode=False, n_frames=len(rapid),
    )
    obs = rapid_summary["dynamics"]["phase_observability"]
    assert obs["status"] == "unresolved_motion_below_phase_resolution", obs
    assert abs(obs["max_raw_axis_excursion_um"] - 1.0) < 1e-9
    assert rapid_summary["percent_time"] is None
    assert rapid_summary["dynamicity_um_min"] is None

    stationary = _points([0.0] * 5)
    stationary_seg = dyn.segment_tracks(stationary, slow)
    stationary_summary = dyn.compute_summary(
        stationary,
        track_stats_from_points(stationary, slow),
        stationary_seg,
        slow,
        comet_mode=False,
        n_frames=len(stationary),
    )
    stationary_obs = stationary_summary["dynamics"]["phase_observability"]
    assert stationary_obs["status"] == "stationary_within_measurement_floor"
    assert stationary_summary["dynamicity_um_min"] == 0.0
    assert abs(stationary_summary["percent_time"]["pause"] - 100.0) < 1e-9
    assert "not proof of biological stasis" in stationary_summary["percent_time"]["note"]

    # Disabling the configured displacement cutoff does not disable the
    # independently measured localisation-noise floor. This 0.1 µm wobble is
    # bounded by the supplied 0.06 µm localisation sigma and remains an honest
    # operational non-detection of directed motion.
    noise_bounded = _points([0.0, 0.1, 0.0, 0.1, 0.0])
    noise_bounded_seg = dyn.segment_tracks(
        noise_bounded,
        slow,
        min_displacement_um=0.0,
        noise_sigma_um=0.06,
    )
    noise_bounded_summary = dyn.compute_summary(
        noise_bounded,
        track_stats_from_points(noise_bounded, slow),
        noise_bounded_seg,
        slow,
        comet_mode=False,
        n_frames=len(noise_bounded),
    )
    noise_obs = noise_bounded_summary["dynamics"]["phase_observability"]
    assert noise_obs["status"] == "stationary_within_measurement_floor", noise_obs
    assert noise_obs["raw_excursion_floor_um"] > 0.1
    assert noise_bounded_summary["dynamicity_um_min"] == 0.0


def test_sampling_collapse_is_detected_before_the_event_numerator():
    """A zero recovered count must not silence the temporal-resolution guard.

    The continuous trace alternates 20 s growth at +15 µm/min with 20 s
    shrinkage at -30 µm/min, so its true catastrophe frequency is 3/min. At
    10 s sampling each phase has the required two intervals and is exact. At
    15 s sampling the phase rule collapses the trajectory to one shrink and one
    pause segment; the numerator is zero, but raw above-floor reversals survive.
    """

    def sampled_trace(dt_s: float) -> tuple[pd.DataFrame, Calibration]:
        times = np.arange(0.0, 401.0, dt_s)
        cycle = np.floor(times / 40.0)
        within = times % 40.0
        x_um = cycle * -5.0 + np.where(
            within <= 20.0,
            15.0 * within / 60.0,
            5.0 - 30.0 * (within - 20.0) / 60.0,
        )
        calib = Calibration(
            pixel_size_um=0.1,
            frame_interval_s=dt_s,
            source="user",
        )
        n = len(times)
        points = pd.DataFrame(
            {
                "track_id": np.zeros(n, dtype=np.int64),
                "frame": np.arange(n, dtype=np.int64),
                "y_px": np.zeros(n),
                "x_px": x_um / calib.pixel_size_um,
                "det_id": np.arange(n, dtype=np.int64),
                "gap": np.zeros(n, dtype=bool),
            }
        )
        return points, calib

    evidence = {}
    summaries = {}
    for dt_s in (10.0, 15.0):
        points, calib = sampled_trace(dt_s)
        segments = dyn.segment_tracks(
            points,
            calib,
            orient="none",
            noise_sigma_um=0.01,
        )
        summary = dyn.compute_summary(
            points,
            track_stats_from_points(points, calib),
            segments,
            calib,
            comet_mode=False,
            n_frames=len(points),
        )
        summaries[dt_s] = summary
        evidence[dt_s] = summary["dynamics"]["phase_sampling_resolution"]

    assert summaries[10.0]["catastrophe_freq_per_min"]["point"] == 3.0
    assert evidence[10.0]["sampling_collapse_suspected"] is False, evidence[10.0]

    collapsed = summaries[15.0]
    assert collapsed["catastrophe_freq_per_min"]["point"] is None
    assert evidence[15.0]["sampling_collapse_suspected"] is True, evidence[15.0]
    assert evidence[15.0]["raw_axis_reversals_above_floor"] >= 2
    assert (
        evidence[15.0]["raw_axis_reversals_above_floor"]
        > evidence[15.0]["resolved_direction_reversals"]
    )
    assert collapsed["percent_time"]["shrink"] > 90.0

    # Frequent reversals inflate the noise estimate from second differences to 4.54 µm.
    # Keep the conflicting raw reversals visible because this estimate is derived from the
    # same trajectory.
    points_15, calib_15 = sampled_trace(15.0)
    default_segments = dyn.segment_tracks(points_15, calib_15, orient="none")
    default_summary = dyn.compute_summary(
        points_15,
        track_stats_from_points(points_15, calib_15),
        default_segments,
        calib_15,
        comet_mode=False,
        n_frames=len(points_15),
    )
    default_evidence = default_summary["dynamics"]["phase_sampling_resolution"]
    assert default_segments.attrs["mtrack_dynamics"]["noise_sigma_source"] == (
        "estimated_from_trajectory"
    )
    assert default_summary["percent_time"]["shrink"] == 100.0
    assert default_evidence["sampling_collapse_suspected"] is True, default_evidence
    assert default_evidence["status"] == (
        "estimated_noise_conflicts_with_phase_scale_reversals"
    )
    assert default_evidence["raw_axis_reversals_above_phase_floor"] == 13
    assert default_evidence["raw_axis_reversals_above_noise_floor"] == 0
    assert default_evidence["raw_step_phase_displacement_floor_um"] == 0.25
    assert default_evidence["raw_step_noise_floor_um"] > 12.0

    # Ordinary sub-floor localisation noise on a straight trajectory must not
    # turn this deliberately conservative warning into a general noise alarm.
    rng = np.random.default_rng(20260810)
    n = 120
    straight_um = 5.0 * (np.arange(n) * 15.0) / 60.0
    straight_um += rng.normal(0.0, 0.03, size=n)
    straight = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": np.arange(n, dtype=np.int64),
            "y_px": np.zeros(n),
            "x_px": straight_um / calib_15.pixel_size_um,
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
        }
    )
    straight_segments = dyn.segment_tracks(straight, calib_15, orient="none")
    straight_summary = dyn.compute_summary(
        straight,
        track_stats_from_points(straight, calib_15),
        straight_segments,
        calib_15,
        comet_mode=False,
        n_frames=n,
    )
    straight_evidence = straight_summary["dynamics"]["phase_sampling_resolution"]
    assert straight_evidence["sampling_collapse_suspected"] is False, straight_evidence
    assert straight_evidence["raw_axis_reversals_above_phase_floor"] == 0


def test_observable_ceiling_and_censored_segments():
    pts = make_track(0, [(15.0, 20), (-28.0, 12)])
    seg = dyn.segment_tracks(pts, CAL)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL)
    d = s["dynamics"]
    # Acquisition samples at 30 intervals/min, but an admissible phase needs
    # two intervals, so this analysis can resolve at most 15 transitions/min.
    assert abs(d["f_cat_acquisition_ceiling_per_min"] - 30.0) < 1e-9
    assert abs(d["f_cat_max_observable_per_min"] - 15.0) < 1e-9
    assert d["catastrophe"]["near_observable_ceiling"] is False
    # both segments are first-or-last, so both are censored
    assert d["n_segments_censored"] == 2 and d["n_segments_complete"] == 0
    note(
        f"observable phase ceiling = {d['f_cat_max_observable_per_min']:.0f}/min at dt=2 s; "
        f"{d['n_segments_censored']} of {d['n_segments']} segments are truncated by the track "
        "(their durations are lower bounds, their rates are not)"
    )
    fast = Calibration(pixel_size_um=0.107, frame_interval_s=5.0, source="user")
    s2 = dyn.compute_summary(pts, track_stats_from_points(pts, fast), seg, fast)
    assert abs(s2["dynamics"]["f_cat_acquisition_ceiling_per_min"] - 12.0) < 1e-9
    assert abs(s2["dynamics"]["f_cat_max_observable_per_min"] - 6.0) < 1e-9
    note("at dt=5 s the two-interval phase ceiling drops to 6/min")

    # Under the default strict convention, each event consumes at least one
    # admissible growth phase and the estimate cannot exceed its ceiling. The
    # permissive, unbridged convention counts pause->shrink entries too, and
    # divides them by growth plus pause time, so each event again consumes an
    # admissible phase inside the denominator and the bound still holds.
    permissive_points = make_track(
        0,
        [(15.0, 2), (0.0, 2), (-28.0, 2), (0.0, 2), (-28.0, 2)],
        calib=fast,
    )
    permissive_segments = dyn.segment_tracks(
        permissive_points,
        fast,
        min_displacement_um=0.0,
        n_sigma_pause=0.0,
        orient="none",
    )
    default_summary = dyn.compute_summary(
        permissive_points,
        track_stats_from_points(permissive_points, fast),
        permissive_segments,
        fast,
    )
    assert default_summary["dynamics"]["catastrophe"]["exceeds_observable_ceiling"] is False
    permissive_summary = dyn.compute_summary(
        permissive_points,
        track_stats_from_points(permissive_points, fast),
        permissive_segments,
        fast,
        strict_transitions=False,
        bridge_pauses=False,
    )
    permissive_catastrophe = permissive_summary["dynamics"]["catastrophe"]
    assert permissive_catastrophe["n_events_from_pause"] >= 1
    assert permissive_catastrophe["exceeds_observable_ceiling"] is False
    assert permissive_summary["catastrophe_freq_per_min"]["upper"] <= (
        permissive_summary["dynamics"]["f_cat_max_observable_per_min"]
    )


def test_boolean_phase_interval_metadata_is_unknown_not_one():
    pts = make_track(0, [(15.0, 8)])
    seg = dyn.segment_tracks(pts, CAL)
    metadata = dict(seg.attrs["mtrack_dynamics"])
    metadata["min_phase_intervals"] = True
    metadata.pop("min_segment_frames", None)
    seg.attrs["mtrack_dynamics"] = metadata
    summary = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        seg,
        CAL,
        n_frames=len(pts),
    )
    dynamics = summary["dynamics"]
    assert dynamics["min_phase_intervals"] is None
    assert dynamics["f_cat_max_observable_per_min"] is None
    assert dynamics["catastrophe"]["near_observable_ceiling"] is None


def test_median_is_the_robust_headline():
    """One mislinked outlier destroys the mean and barely moves the median."""
    parts = [make_track(i, [(15.0, 25)], direction_rad=0.2 + 0.05 * i) for i in range(19)]
    parts.append(make_track(99, [(120.0, 25)], direction_rad=1.0))  # a stitched track
    pts = pd.concat(parts, ignore_index=True)
    seg = dyn.segment_tracks(pts, CAL)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL)
    g = s["growth_rate_um_min"]
    note(
        f"19 tracks at 15.0 µm/min plus one 120 µm/min stitch: mean {g['mean']:.2f}, "
        f"median {g['median']:.2f} (true 15.00) -- mean is {abs(g['mean']-15)/15*100:.0f}% off, "
        f"median {abs(g['median']-15)/15*100:.1f}%"
    )
    assert abs(g["median"] - 15.0) < 0.1
    assert g["mean"] > 18.0


def test_summary_reports_none_not_zero():
    """A population with no shrinkage at all must report None, not 0.0."""
    pts = pd.concat([make_track(i, [(15.0, 30)]) for i in range(5)], ignore_index=True)
    seg = dyn.segment_tracks(pts, CAL)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL)
    assert s["shrink_rate_um_min"] is None
    assert s["rescue_freq_per_min"] is None  # no shrink time -> not estimable
    assert s["catastrophe_freq_per_min"]["point"] == 0.0  # observable, genuinely zero
    assert s["percent_time"]["shrink"] == 0.0
    note(
        "no-shrinkage population: shrink_rate=None and rescue_freq=None "
        "(not estimable), catastrophe_freq=0.0 (observable and genuinely zero)"
    )


def test_msd_ballistic_and_diffusive():
    straight = make_track(0, [(15.0, 40)])
    r = dyn.msd(straight, CAL)
    a_ball = float(r["per_track"]["msd_fit_alpha"].iloc[0])
    assert abs(a_ball - 2.0) < 0.02, a_ball

    rng = np.random.default_rng(99)
    parts = []
    step_px = 1.0
    for i in range(120):
        n = 51
        y = 200 + np.cumsum(rng.normal(0, step_px, n))
        x = 200 + np.cumsum(rng.normal(0, step_px, n))
        parts.append(
            pd.DataFrame(
                {
                    "track_id": np.full(n, i, dtype=np.int64),
                    "frame": np.arange(n, dtype=np.int64),
                    "y_px": y,
                    "x_px": x,
                    "det_id": np.arange(n),
                    "gap": np.zeros(n, dtype=bool),
                }
            )
        )
    walk = pd.concat(parts, ignore_index=True)
    rw = dyn.msd(walk, CAL)
    a_diff = rw["ensemble_alpha"]
    # MSD(tau) = 2 * sigma^2 * tau in 2-D with per-axis step sigma
    lag1 = float(rw["ensemble"]["msd_um2"].iloc[0])
    expected_lag1 = 2 * (step_px * CAL.pixel_size_um) ** 2
    note(
        f"MSD alpha: straight track {a_ball:.4f} (true 2.0); 120-track random walk "
        f"ensemble {a_diff:.4f} (true 1.0), MSD(1 frame)={lag1:.5f} µm^2 "
        f"(true {expected_lag1:.5f})"
    )
    assert abs(a_diff - 1.0) < 0.1, a_diff
    assert abs(lag1 - expected_lag1) / expected_lag1 < 0.05

    short = make_track(0, [(15.0, 2)])  # 3 points, below the contract's n<5
    rs = dyn.msd(short, CAL)
    assert not np.isfinite(rs["per_track"]["msd_fit_alpha"].iloc[0])
    note("MSD alpha is NaN for a 3-point track, per the contract's 'null if n<5'")


def test_msd_alpha_helper_and_gaps():
    pts = make_track(0, [(15.0, 20)])
    pts.loc[5:7, "gap"] = True
    s = dyn.per_track_msd_alpha(pts, CAL)
    assert s.index.name == "track_id"
    assert abs(float(s.iloc[0]) - 2.0) < 0.05
    note(f"per_track_msd_alpha with 3 gap points excluded: alpha={float(s.iloc[0]):.4f}")


def test_msd_masks_physical_axes_when_calibration_is_assumed():
    pts = make_track(0, [(15.0, 20)])
    assumed = Calibration()
    result = dyn.msd(pts, assumed)
    per_track = result["per_track"].iloc[0]
    ensemble = result["ensemble"]

    assert abs(float(per_track["msd_fit_alpha"]) - 2.0) < 0.05
    assert np.isfinite(per_track["msd_fit_r2"])
    assert np.isnan(per_track["msd_at_1s_um2"])
    assert ensemble["lag_s"].isna().all()
    assert ensemble["msd_um2"].isna().all()
    assert ensemble["pair_sd_um2"].isna().all()
    assert abs(float(result["ensemble_alpha"]) - 2.0) < 0.05
    assert result["ensemble_msd_at_1s_um2"] is None

    spatial_only = Calibration(
        pixel_size_um=0.2,
        frame_interval_s=1.0,
        source="assumed",
        pixel_size_source="user",
        frame_interval_source="assumed",
    )
    spatial = dyn.msd(pts, spatial_only)
    assert spatial["ensemble"]["lag_s"].isna().all()
    assert spatial["ensemble"]["msd_um2"].notna().all()
    assert np.isnan(spatial["per_track"]["msd_at_1s_um2"].iloc[0])

    temporal_only = Calibration(
        pixel_size_um=0.1,
        frame_interval_s=2.0,
        source="assumed",
        pixel_size_source="assumed",
        frame_interval_source="user",
    )
    temporal = dyn.msd(pts, temporal_only)
    assert temporal["ensemble"]["lag_s"].notna().all()
    assert temporal["ensemble"]["msd_um2"].isna().all()
    assert np.isnan(temporal["per_track"]["msd_at_1s_um2"].iloc[0])


def test_msd_rejects_controls_that_would_be_silently_coerced():
    pts = make_track(0, [(15.0, 10)])
    cases = [
        ("max_lag_fraction", -1),
        ("max_lag_fraction", 1.01),
        ("max_lag_fraction", float("nan")),
        ("max_lag_frames", -1),
        ("max_lag_frames", 1.5),
        ("min_points", 1.5),
        ("exclude_gaps", "false"),
    ]
    for keyword, value in cases:
        try:
            dyn.msd(pts, CAL, **{keyword: value})
        except ValueError as exc:
            assert keyword in str(exc), str(exc)
        else:
            raise AssertionError(f"msd accepted {keyword}={value!r}")


def test_msd_rejects_non_boolean_gap_values_before_filtering():
    pts = make_track(0, [(15.0, 10)]).assign(gap="false")
    try:
        dyn.msd(pts, CAL)
    except ValueError as exc:
        assert "gap must be a boolean" in str(exc), str(exc)
    else:
        raise AssertionError("msd accepted string-valued gap flags")


def test_segments_tile_the_track():
    pts = make_track(0, [(15.0, 20), (0.0, 10), (-25.0, 15)])
    seg = dyn.segment_tracks(pts, CAL).sort_values("segment_index")
    assert int(seg["start_frame"].iloc[0]) == 0
    assert int(seg["end_frame"].iloc[-1]) == 45
    for a, b in zip(seg.itertuples(), list(seg.itertuples())[1:]):
        assert a.end_frame == b.start_frame, (a, b)
    total = float(seg["duration_s"].sum())
    assert abs(total - 45 * CAL.frame_interval_s) < 1e-9, total
    note(f"segments share boundary frames and tile the track: durations sum to {total:.1f} s (track span 90.0 s)")


def test_gaps_in_frame_index():
    """Missing frames must not distort the slope: it is fitted against the frame
    index, not against the point index."""
    pts = make_track(0, [(15.0, 30)])
    pts = pts[~pts["frame"].isin([7, 8, 9, 20])].reset_index(drop=True)
    seg = dyn.segment_tracks(pts, CAL)
    got = float(seg["speed_um_min"].iloc[0])
    assert abs(got - 15.0) < 1e-6, got
    note(f"4 missing frames: recovered {got:.6f} µm/min (true 15.0)")


def test_interpolated_gaps_cannot_make_a_track_eligible_for_dynamics():
    pts = pd.DataFrame(
        {
            "track_id": [0] * 5,
            "frame": [0, 1, 2, 3, 4],
            "y_px": [10.0] * 5,
            "x_px": [0.0, 1.0, 2.0, 3.0, 4.0],
            "det_id": [0, -1, 1, -1, 2],
            "gap": [False, True, False, True, False],
        }
    )
    default = dyn.segment_tracks(pts, CAL, min_track_frames=4)
    explicitly_included = dyn.segment_tracks(
        pts,
        CAL,
        min_track_frames=4,
        exclude_gap_points=False,
    )
    assert default.empty
    assert explicitly_included.empty
    assert default.attrs["mtrack_dynamics"]["exclude_gap_points"] is True


def test_physical_dynamics_reject_assumed_calibration():
    pts = make_track(0, [(15.0, 20)])
    assumed = Calibration()
    try:
        dyn.segment_tracks(pts, assumed)
    except ValueError as exc:
        assert "segment_tracks requires calibrated" in str(exc)
        assert "source is assumed" in str(exc)
    else:
        raise AssertionError("fallback units must not classify physical dynamics")

    try:
        dyn.compute_summary(
            pts,
            track_stats_from_points(pts),
            pd.DataFrame(columns=SEGMENT_COLUMNS),
            assumed,
        )
    except ValueError as exc:
        assert "compute_summary requires calibrated" in str(exc)
        assert "source is assumed" in str(exc)
    else:
        raise AssertionError("fallback units must not produce a dynamics summary")


def test_params_recorded():
    seg = dyn.segment_tracks(make_track(0, [(15.0, 20)]), CAL, penalty_scale=4.0)
    a = seg.attrs["mtrack_dynamics"]
    assert a["penalty_scale"] == 4.0
    assert a["method"] == "changepoint"
    assert a["noise_sigma_um"] is not None
    assert a["noise_sigma_source"] == "estimated_from_trajectory"
    assert set(dyn.DEFAULT_PARAMS) <= set(a) | {"noise_sigma_um"}
    note(f"params recorded in .attrs: method={a['method']}, penalty_scale={a['penalty_scale']}, sigma={a['noise_sigma_um']:.2e} µm")


def test_nested_export_shape():
    pts = pd.concat([make_track(i, [(15.0, 20), (-25.0, 10)]) for i in range(3)], ignore_index=True)
    seg = dyn.segment_tracks(pts, CAL)
    nested = dyn.segments_to_nested(seg)
    assert set(nested) == {0, 1, 2}
    first = nested[0][0]
    assert set(first) == {
        "kind",
        "start_frame",
        "end_frame",
        "speed_um_min",
        "length_um",
        "duration_s",
        "r2",
    }
    note("segments_to_nested emits exactly the contract's tracks[].segments keys")


def test_penalty_scale_sensitivity():
    """The default penalty must not be a magic number.

    Sensitivity is the fraction of replicates where a growth/pause/shrink track
    is called as three phases; specificity is the fraction where a
    single-phase growth track is *not* split into invented phases. Both are
    measured at 100 nm localisation noise. The default (2.0) is the BIC penalty
    for the two parameters each extra segment adds; this records how little the
    answer depends on it.
    """
    phases = [(15.0, 30), (0.0, 10), (-28.0, 12)]
    results = {}
    for ps in (0.25, 1.0, 2.0, 5.0, 20.0):
        n_ok = 0
        for rep in range(40):
            pts = make_track(0, phases, noise_um=0.1, rng=np.random.default_rng(500 + rep))
            seg = dyn.segment_tracks(pts, CAL, penalty_scale=ps)
            if [str(k) for k in seg["kind"]] == ["growth", "pause", "shrink"]:
                n_ok += 1
        n_one = 0
        for rep in range(40):
            pts = make_track(0, [(15.0, 52)], noise_um=0.1, rng=np.random.default_rng(4000 + rep))
            seg = dyn.segment_tracks(pts, CAL, penalty_scale=ps)
            if len(seg) == 1 and seg["kind"].iloc[0] == "growth":
                n_one += 1
        results[ps] = (n_ok / 40, n_one / 40)
        note(
            f"penalty_scale={ps:>5}: sensitivity (3 phases recovered) "
            f"{n_ok/40*100:>3.0f}%, specificity (1 phase stays 1) {n_one/40*100:>3.0f}%"
        )
    sens = [v[0] for v in results.values()]
    spec = [v[1] for v in results.values()]
    assert min(spec) >= 0.95, results
    assert max(sens) - min(sens) <= 0.20, results
    note(
        f"penalty_scale spans 80x; sensitivity varies by "
        f"{(max(sens)-min(sens))*100:.0f} points and specificity stays >= "
        f"{min(spec)*100:.0f}% -- the default is not load-bearing"
    )


def test_first_phase_orientation_inverts_a_track_that_begins_by_shrinking():
    """The precondition in §1a of the module docstring, pinned.

    ``orient="first_phase"`` *defines* the first resolvable phase to be growth,
    so it cannot detect a tip picked up mid-depolymerisation — it inverts one.
    Every phase of such a track is relabelled, which turns its one rescue into one
    catastrophe and reports zero rescues. No local rule can do better: a single
    track carries no evidence of where its minus end is.

    This is asserted rather than fixed because the alternative rules are worse
    (see ``test_orientation_growth_then_long_shrink``) and because the cure is a
    parameter, not a heuristic. A precondition nobody tests is a precondition
    nobody knows about.
    """
    # Shrink 10 µm at 30 µm/min, then grow 5 µm back out at 15 µm/min. "Out" is
    # the direction make_track lays the track along.
    pts = make_track(0, [(-30.0, 10), (15.0, 10)])
    direction = (math.sin(0.6), math.cos(0.6))

    inverted = dyn.segment_tracks(pts, CAL)  # orient="first_phase", the default
    truth = dyn.segment_tracks(pts, CAL, growth_direction_yx=direction)
    got = kinds_and_speeds(inverted, 0)
    want = kinds_and_speeds(truth, 0)
    assert [k for k, _ in want] == ["shrink", "growth"], want
    assert [k for k, _ in got] == ["growth", "shrink"], got
    # The speeds are the same magnitudes with the signs swapped: the labels moved,
    # the fits did not.
    assert [round(abs(v), 6) for _k, v in got] == [round(abs(v), 6) for _k, v in want]

    stats = track_stats_from_points(pts)
    bad = dyn.compute_summary(pts, stats, inverted, CAL, comet_mode=False, n_frames=21)
    good = dyn.compute_summary(pts, stats, truth, CAL, comet_mode=False, n_frames=21)
    assert (bad["transition_counts"]["growth"]["shrink"],
            bad["transition_counts"]["shrink"]["growth"]) == (1, 0)
    assert (good["transition_counts"]["growth"]["shrink"],
            good["transition_counts"]["shrink"]["growth"]) == (0, 1)
    note(
        "shrink-then-grow track: orient='first_phase' reports "
        f"{[k for k, _ in got]} with 1 catastrophe and 0 rescues; the truth is "
        f"{[k for k, _ in want]} with 0 and 1. growth_direction_yx recovers it."
    )


def test_degenerate_growth_direction_is_not_silently_ignored():
    """Refuse a zero or nonfinite growth direction. A requested direction must be usable
    for assigning growth and shrink.
    """
    pts = pd.concat(
        [
            make_track(0, [(15.0, 10)], direction_rad=0.0),
            make_track(1, [(-15.0, 10)], direction_rad=0.0, start_yx=(90.0, 140.0)),
        ],
        ignore_index=True,
    )
    for bad in ((0.0, 0.0), (float("nan"), 1.0), (float("inf"), 0.0), (0.0, 0.0, 1.0)):
        try:
            dyn.segment_tracks(pts, CAL, growth_direction_yx=bad)
        except ValueError as exc:
            assert "growth_direction_yx" in str(exc), str(exc)
            assert "nonzero norm" in str(exc), str(exc)
        else:
            raise AssertionError(f"growth_direction_yx={bad!r} should have raised")

    # A usable direction still orients both tracks against it: track 1 travels
    # the other way, so relative to a single outward direction it is shrinking.
    seg = dyn.segment_tracks(pts, CAL, growth_direction_yx=(0.0, 1.0))
    assert [k for k, _ in kinds_and_speeds(seg, 0)] == ["growth"]
    assert [k for k, _ in kinds_and_speeds(seg, 1)] == ["shrink"]
    note("a zero-norm or non-finite growth_direction_yx now raises instead of "
         "falling through to the arbitrary canonical sign")


def test_ensemble_msd_pair_sd_keeps_within_track_variance():
    """One track, four lag-1 squared displacements of 1, 4, 9, 16 µm².

    The ensemble accumulator squared the *track mean* and weighted it by the pair
    count, which measures only the scatter between track means — so the spread
    of a perfectly variable single-track curve came back as exactly 0.0.
    """
    unit = Calibration(pixel_size_um=1.0, frame_interval_s=1.0, source="user")
    x = np.array([0.0, 1.0, 3.0, 6.0, 10.0])  # steps 1, 2, 3, 4 µm
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(x.size, dtype=np.int64),
            "frame": np.arange(x.size, dtype=np.int64),
            "y_px": np.zeros(x.size),
            "x_px": x,
            "det_id": np.arange(x.size, dtype=np.int64),
            "gap": np.zeros(x.size, dtype=bool),
        }
    )
    ens = dyn.msd(pts, unit, max_lag_frames=1)["ensemble"]
    assert list(ens["lag_frames"]) == [1]
    assert int(ens["n_pairs"].iloc[0]) == 4
    sq = np.array([1.0, 4.0, 9.0, 16.0])
    assert abs(float(ens["msd_um2"].iloc[0]) - float(sq.mean())) < 1e-12
    expected = float(sq.std(ddof=1))
    got = float(ens["pair_sd_um2"].iloc[0])
    assert got > 0.0, "a curve built from 1, 4, 9, 16 has a nonzero spread"
    assert abs(got - expected) < 1e-12, (got, expected)
    note(f"single-track ensemble pair s.d. at lag 1: {got:.6f} µm² (was 0.0)")


def test_comet_catastrophe_lower_can_exceed_upper():
    """``upper`` counts terminations, ``lower`` counts backward gaps, and a
    backward gap is a mid-track event — so a comet that vanishes and reappears
    behind itself three times while surviving to the last frame contributes three
    to ``lower`` and nothing to ``upper``. The pair is then not an interval, and
    the result must say so rather than emit a negative-width bracket that reads
    as one.
    """
    px = CAL.pixel_size_um
    rows = []
    # Track 0 simply stops growing in the interior: the only event `upper` counts.
    for f in range(9):
        rows.append((0, f, 100.0, 20.0 + 5.0 * f))
    # Track 1 survives to the last frame, interrupted three times by a two-frame
    # disappearance after which it resumes 4 µm behind where it vanished.
    x, f = 160.0, 0
    for burst in range(4):
        for _ in range(6):
            rows.append((1, f, 30.0, x))
            x += 5.0
            f += 1
        if burst < 3:
            f += 2
            x -= 4.0 / px
    pts = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px"])
    pts["det_id"] = np.arange(len(pts), dtype=np.int64)
    pts["gap"] = np.zeros(len(pts), dtype=bool)
    n_frames = int(pts["frame"].max()) + 1

    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    assert seg.attrs["mtrack_dynamics"]["n_backward_gaps"] == 3
    summary = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        seg,
        CAL,
        comet_mode=True,
        n_frames=n_frames,
        shape_yx=(256, 256),
    )
    cat = summary["dynamics"]["catastrophe"]
    assert cat["terminations"] == {
        "movie_end": 1, "border": 0, "interior_cause_unknown": 1
    }, cat["terminations"]
    assert cat["n_events_upper"] == 1 and cat["n_events_lower"] == 3
    assert cat["bracket_inverted"] is True
    br = summary["catastrophe_freq_per_min"]
    assert br["lower"] > br["upper"], br
    assert br["unexplained_termination_rate"] == br["upper"]
    assert br["backgap_linked_reappearance_rate"] == br["lower"]
    note(
        f"comet bracket came out inverted (upper={br['upper']:.2f}, "
        f"lower={br['lower']:.2f} per min); bracket_inverted records it"
    )

    # Ordered brackets must not be flagged, and non-comet mode counts the same
    # transitions for both, so it can never invert.
    plain = pd.concat(
        [make_track(i, [(15.0, 8)], start_frame=0) for i in range(3)],
        ignore_index=True,
    )
    plain_seg = dyn.segment_tracks(plain, CAL, comet_mode=True)
    plain_summary = dyn.compute_summary(
        plain, track_stats_from_points(plain), plain_seg, CAL,
        comet_mode=True, n_frames=40,
    )
    assert plain_summary["dynamics"]["catastrophe"]["bracket_inverted"] is False


def test_comet_percent_time_names_its_dataset_independent_denominator():
    """Comet-mode percentages describe tracked comet lifetimes."""
    pts = pd.concat(
        [make_track(i, [(15.0, 6), (0.0, 3)], start_frame=0) for i in range(4)],
        ignore_index=True,
    )
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL,
                            comet_mode=True)
    pt = s["percent_time"]
    assert pt["basis"] == "observed_comet_lifetime"
    assert pt["shrink"] is None
    note = pt["note"]
    assert "observed comet-lifetime time" in note
    assert "within tracked comet lifetimes" in note
    assert "LLC-PK1" not in note
    assert "doi:" not in note


def test_comet_catastrophe_note_defines_apparent_rate_without_global_numbers():
    pts = pd.concat(
        [make_track(i, [(15.0, 8)], start_frame=0) for i in range(4)],
        ignore_index=True,
    )
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    summary = dyn.compute_summary(
        pts, track_stats_from_points(pts), seg, CAL, comet_mode=True, n_frames=20
    )
    note = summary["dynamics"]["catastrophe"]["note"]
    assert "Apparent comet-disappearance rate" in note
    assert "not a bound on catastrophe frequency" in note
    assert "bracket_covers_truth" in note
    assert "calibration_ratio" in note
    assert "6 presets" not in note
    assert "LLC-PK1" not in note


def test_comet_summary_does_not_invent_gap_counts_or_movie_end_censoring():
    pts = make_track(0, [(15.0, 8)])
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    meta = dict(seg.attrs["mtrack_dynamics"])
    meta.pop("n_backward_gaps")
    meta.pop("n_forward_gaps")
    seg.attrs["mtrack_dynamics"] = meta

    known_end = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        seg,
        CAL,
        comet_mode=True,
        n_frames=20,
    )
    cat = known_end["dynamics"]["catastrophe"]
    assert cat["n_events_upper"] == 1
    assert cat["n_events_lower"] is None
    assert cat["n_backward_gaps"] is None
    assert cat["n_forward_gaps"] is None
    assert cat["bracket_inverted"] is None
    assert known_end["catastrophe_freq_per_min"]["lower"] is None

    unknown_end = dyn.compute_summary(
        pts,
        track_stats_from_points(pts),
        seg,
        CAL,
        comet_mode=True,
    )
    cat_unknown = unknown_end["dynamics"]["catastrophe"]
    assert cat_unknown["movie_end_censoring_known"] is False
    assert cat_unknown["n_events"] is None
    assert cat_unknown["n_events_upper"] is None
    assert cat_unknown["n_censored"] is None
    assert unknown_end["catastrophe_freq_per_min"]["upper"] is None
    assert cat_unknown["terminations"] == {
        "movie_end": None,
        "border": None,
        "interior_cause_unknown": None,
    }


# --------------------------------------------------------------------------- #
# comet_mode is metadata, and metadata evaporates
# --------------------------------------------------------------------------- #


def _comet_population(n_tracks: int = 40) -> pd.DataFrame:
    parts = []
    rng = np.random.default_rng(5)
    for i in range(n_tracks):
        parts.append(
            make_track(
                i,
                [(rng.uniform(10, 22), 25), (-rng.uniform(20, 35), 15)],
                noise_um=0.08,
                rng=rng,
            )
        )
    return pd.concat(parts, ignore_index=True)


def test_comet_mode_is_never_guessed_when_the_attrs_are_lost():
    """A segment table that crossed a table boundary must not be summarised.

    ``comet_mode`` rides in ``DataFrame.attrs``, which every tabular
    reconstruction drops while keeping every value. Defaulting the missing mode
    to ``False`` turns four quantities that are *not observable* from EB comets
    into measured zeros — the exact thing §4 of the dynamics docstring forbids.
    """
    pts = _comet_population()
    stats = track_stats_from_points(pts)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    good = dyn.compute_summary(pts, stats, seg, CAL, n_frames=200)
    assert good["catastrophe_freq_per_min"]["point"] is None
    assert good["dynamicity_um_min"] is None
    assert good["percent_time"]["shrink"] is None
    assert good["dynamics"]["time_shrink_min"] is None

    # Every boundary that keeps the values and drops the metadata. `concat`
    # propagates attrs only while every input agrees, so pooling a comet movie
    # with anything else -- the obvious thing to do with two movies -- loses it.
    other = dyn.segment_tracks(_comet_population(3), CAL, comet_mode=False)
    boundaries = {
        "DataFrame(records)": pd.DataFrame(seg.to_dict(orient="records")),
        "to_csv/read_csv": pd.read_csv(io.StringIO(seg.to_csv(index=False))),
        "to_json/read_json": pd.DataFrame(json.loads(seg.to_json(orient="records"))),
        "concat(pooled movies)": pd.concat([seg, other], ignore_index=True),
    }
    for name, crossed in boundaries.items():
        assert dyn.dynamics_metadata(crossed) == {}, name
        try:
            dyn.compute_summary(pts, stats, crossed, CAL, n_frames=200)
        except ValueError as exc:
            assert "comet_mode" in str(exc), (name, str(exc))
        else:
            raise AssertionError(
                f"{name}: compute_summary guessed comet_mode instead of raising"
            )

    crossed = boundaries["DataFrame(records)"]
    # The values really are intact -- only the mode was lost, which is why the
    # loss is invisible to any check that compares the tables.
    assert seg[list(SEGMENT_COLUMNS)].reset_index(drop=True).equals(
        crossed[list(SEGMENT_COLUMNS)].reset_index(drop=True)
    )

    # ...and the mode is what decides all four. Told False, the same rows report
    # measurements where the honest answer is "not observable".
    wrong = dyn.compute_summary(pts, stats, crossed, CAL, comet_mode=False, n_frames=200)
    assert wrong["catastrophe_freq_per_min"]["point"] == 0.0
    assert wrong["dynamicity_um_min"] is not None and wrong["dynamicity_um_min"] > 0
    assert wrong["percent_time"]["shrink"] == 0.0
    assert wrong["dynamics"]["time_shrink_min"] == 0.0

    # Explicit mode restores modality honesty, but cannot invent the gap-event
    # counters that disappeared with the attrs. Restoring the full metadata is
    # the only route to the exact operational estimates.
    explicit = dyn.compute_summary(pts, stats, crossed, CAL, comet_mode=True, n_frames=200)
    restored = dyn.compute_summary(
        pts,
        stats,
        dyn.attach_dynamics_metadata(crossed, dyn.dynamics_metadata(seg)),
        CAL,
        n_frames=200,
    )
    assert explicit["catastrophe_freq_per_min"]["point"] is None
    assert explicit["catastrophe_freq_per_min"]["lower"] is None
    assert explicit["dynamics"]["catastrophe"]["n_backward_gaps"] is None
    assert restored["dynamics"]["comet_mode"] is True
    assert restored["catastrophe_freq_per_min"] == good["catastrophe_freq_per_min"]
    assert restored["dynamicity_um_min"] is None

    for bad in ({}, {"method": "changepoint"}, None):
        try:
            dyn.attach_dynamics_metadata(pd.DataFrame(seg), bad)
        except ValueError as exc:
            assert "comet_mode" in str(exc), bad
        else:
            raise AssertionError(f"attach_dynamics_metadata accepted {bad!r}")

    note(
        "comet_mode across a records round-trip: values identical, metadata "
        f"gone; told False the same rows report point={wrong['catastrophe_freq_per_min']['point']}, "
        f"dynamicity={wrong['dynamicity_um_min']:.2f} µm/min, shrink time="
        f"{wrong['dynamics']['time_shrink_min']} -- so compute_summary raises "
        "instead of defaulting"
    )


def test_summary_carries_comet_mode_through_json():
    """The durable carrier is the summary dict, and it survives what attrs do not."""
    pts = _comet_population(6)
    seg = dyn.segment_tracks(pts, CAL, comet_mode=True)
    s = dyn.compute_summary(pts, track_stats_from_points(pts), seg, CAL, n_frames=200)
    reloaded = json.loads(json.dumps(s))
    assert reloaded["dynamics"]["comet_mode"] is True
    assert dyn.comet_mode_of(pd.DataFrame(seg.to_dict(orient="records")), reloaded) is True


# --------------------------------------------------------------------------- #
# which coordinate the rate is measured on
# --------------------------------------------------------------------------- #

#: 1 µm/px and 60 s frames, so 1 px/frame is exactly 1.0 µm/min and the numbers
#: below can be read without arithmetic.
UNIT_CAL = Calibration(pixel_size_um=1.0, frame_interval_s=60.0, source="user")


def _lengthening_comet(n: int = 20, tip_step_px: float = 1.0) -> pd.DataFrame:
    """A comet whose centroid is stationary while its plus end advances.

    This is a comet getting longer, which is what a comet does when growth
    accelerates. A *constant* centroid-to-tip offset cancels out of a slope, so
    only a changing one separates the two conventions.
    """
    frame = np.arange(n, dtype=np.int64)
    return pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": frame,
            "y_px": np.full(n, 50.0),
            "x_px": np.full(n, 50.0),
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
            "tip_y_px": np.full(n, 50.0),
            "tip_x_px": 50.0 + tip_step_px * frame.astype(float),
            "comet_length_px": tip_step_px * frame.astype(float),
        }
    )


def _seg(pts, **kw):
    kw.setdefault("comet_mode", True)
    kw.setdefault("growth_direction_yx", (0.0, 1.0))
    return dyn.segment_tracks(pts, UNIT_CAL, **kw)


def test_coordinate_source_decides_which_quantity_is_measured():
    """Centroid and tip are different measurements, and the result says which."""
    pts = _lengthening_comet()

    centroid = _seg(pts, coordinate_source="centroid")
    assert centroid["kind"].tolist() == ["pause"]
    assert abs(float(centroid["speed_um_min"].iloc[0])) < 1e-9
    assert centroid.attrs["mtrack_dynamics"]["coordinate_source_used"] == "centroid"

    tip = _seg(pts, coordinate_source="tip")
    assert tip["kind"].tolist() == ["growth"]
    assert abs(float(tip["speed_um_min"].iloc[0]) - 1.0) < 1e-9
    assert tip.attrs["mtrack_dynamics"]["coordinate_source_used"] == "tip"

    # Default is unchanged: no number moves unless someone asks for it.
    assert _seg(pts)["kind"].tolist() == centroid["kind"].tolist()
    assert dyn.DEFAULT_PARAMS["coordinate_source"] == "centroid"

    note(
        "same rows, stationary centroid, plus end +1 px/frame: centroid reports "
        f"{centroid['kind'].iloc[0]} at {float(centroid['speed_um_min'].iloc[0]):.1f} "
        f"µm/min, tip reports {tip['kind'].iloc[0]} at "
        f"{float(tip['speed_um_min'].iloc[0]):.1f} µm/min"
    )


def test_a_constant_tip_offset_cancels_which_is_why_fixtures_missed_this():
    """The two conventions agree exactly on a comet of fixed length.

    Recorded so the reason the defect survived is part of the suite: a fixture
    built from constant comets cannot tell the conventions apart, and comet
    length changing is the biology.
    """
    n = 20
    frame = np.arange(n, dtype=np.int64)
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(n, dtype=np.int64),
            "frame": frame,
            "y_px": np.full(n, 50.0),
            "x_px": 50.0 + frame.astype(float),
            "det_id": np.arange(n, dtype=np.int64),
            "gap": np.zeros(n, dtype=bool),
            "tip_y_px": np.full(n, 50.0),
            "tip_x_px": 50.0 + frame.astype(float) + 3.0,  # constant 3 px offset
            "comet_length_px": np.full(n, 6.0),
        }
    )
    centroid = _seg(pts, coordinate_source="centroid")
    tip = _seg(pts, coordinate_source="tip")
    assert centroid["kind"].tolist() == tip["kind"].tolist() == ["growth"]
    assert abs(
        float(centroid["speed_um_min"].iloc[0]) - float(tip["speed_um_min"].iloc[0])
    ) < 1e-9
    note(
        "constant 3 px centroid-to-tip offset: both conventions report "
        f"{float(tip['speed_um_min'].iloc[0]):.1f} µm/min -- the offset cancels "
        "out of a slope, so a constant-comet fixture cannot see the difference"
    )


def test_auto_takes_the_tip_only_when_a_detector_really_produced_one():
    pts = _lengthening_comet()

    assert _seg(pts, coordinate_source="auto").attrs["mtrack_dynamics"][
        "coordinate_source_used"
    ] == "tip"
    # Outside comet mode there is no comet for the centroid to sit behind.
    assert _seg(pts, coordinate_source="auto", comet_mode=False).attrs[
        "mtrack_dynamics"
    ]["coordinate_source_used"] == "centroid"

    plain = pts.drop(columns=["tip_y_px", "tip_x_px", "comet_length_px"])
    assert _seg(plain, coordinate_source="auto").attrs["mtrack_dynamics"][
        "coordinate_source_used"
    ] == "centroid"

    # Columns present but empty is what a non-steerable detector looks like.
    hollow = pts.copy()
    hollow[["tip_y_px", "tip_x_px"]] = np.nan
    assert _seg(hollow, coordinate_source="auto").attrs["mtrack_dynamics"][
        "coordinate_source_used"
    ] == "centroid"

    # An explicit request never degrades silently.
    for table, needle in ((plain, "needs"), (hollow, "not one finite value")):
        try:
            _seg(table, coordinate_source="tip")
        except ValueError as exc:
            assert needle in str(exc), str(exc)
        else:
            raise AssertionError("coordinate_source='tip' fell back to the centroid")

    try:
        _seg(pts, coordinate_source="peak")
    except ValueError as exc:
        assert "coordinate_source must be one of" in str(exc)
    else:
        raise AssertionError("an unknown coordinate_source was accepted")


def test_points_without_a_tip_are_dropped_not_filled_from_the_centroid():
    """Gap-filled points have no plus-end estimate, and mixing conventions is a step."""
    pts = _lengthening_comet(n=20)
    pts.loc[8:10, "gap"] = True
    pts.loc[8:10, ["tip_y_px", "tip_x_px"]] = np.nan

    seg = _seg(pts, coordinate_source="tip", exclude_gap_points=False)
    meta = seg.attrs["mtrack_dynamics"]
    assert meta["coordinate_source_used"] == "tip"
    assert meta["n_points_without_tip"] == 3
    # Dropped, not back-filled: back-filling would put the centroid (3 px behind
    # by frame 8, 10 px behind by frame 10) into the middle of the fit.
    assert seg["kind"].tolist() == ["growth"]
    assert abs(float(seg["speed_um_min"].iloc[0]) - 1.0) < 1e-9
    assert dyn.segment_tracks(
        pts,
        UNIT_CAL,
        comet_mode=True,
        coordinate_source="tip",
        growth_direction_yx=(0.0, 1.0),
    ).attrs["mtrack_dynamics"]["n_points_without_tip"] == 3


def test_the_summary_says_which_coordinate_every_rate_was_fitted_on():
    pts = _lengthening_comet()
    stats = track_stats_from_points(pts, UNIT_CAL)
    for source, expected in (("centroid", "centroid"), ("tip", "tip")):
        seg = _seg(pts, coordinate_source=source)
        s = dyn.compute_summary(pts, stats, seg, UNIT_CAL, n_frames=20)
        assert s["dynamics"]["coordinate_source_used"] == expected
        # survives the carrier that matters
        assert json.loads(json.dumps(s))["dynamics"]["coordinate_source_used"] == expected

    # Both halves of the request are recorded, so "auto" is auditable after the
    # fact rather than something a reader has to re-derive.
    meta = _seg(pts, coordinate_source="auto").attrs["mtrack_dynamics"]
    assert meta["coordinate_source"] == "auto"
    assert meta["coordinate_source_used"] == "tip"
    empty = dyn.segment_tracks(
        pd.DataFrame(columns=list(mtypes.POINT_COLUMNS)), CAL, coordinate_source="auto"
    )
    assert empty.attrs["mtrack_dynamics"]["coordinate_source_used"] == "centroid"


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


# --------------------------------------------------------------------------- #
# Comet transitions are not observable
# --------------------------------------------------------------------------- #


def _comet_with_backward_interval() -> pd.DataFrame:
    """Grow 10 frames, jump back 7.5 px over 4 frames, grow again (t6)."""
    rows, x = [], 20.0
    for f in range(10):
        rows.append(dict(track_id=1, frame=f, y_px=50.0, x_px=x))
        x += 2.0
    for f in range(10, 14):
        x -= 7.5 / 4
        rows.append(dict(track_id=1, frame=f, y_px=50.0, x_px=x))
    for f in range(14, 24):
        x += 2.0
        rows.append(dict(track_id=1, frame=f, y_px=50.0, x_px=x))
    pts = pd.DataFrame(rows)
    pts["gap"] = False
    return pts


def test_comet_transition_counts_are_null_not_zero():
    """A comet shows no growth->shrink or shrink->growth transition.

    The contract says an unobservable quantity is null, never 0. Before the
    fix the comet summary wrote the full 3x3 matrix: zeros in the shrink row and
    column, and the backward interval counted as growth->pause, pause->growth.
    """
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    pts = _comet_with_backward_interval()
    seg = dyn.segment_tracks(pts, cal, comet_mode=True, noise_sigma_um=0.01)
    assert seg["backward"].any(), seg
    s = dyn.compute_summary(pts, None, seg, cal, n_frames=60)
    assert s["transition_counts"] is None
    d = s["dynamics"]
    assert d["transition_matrix"] is None
    assert d["transition_matrix_bridged"] is None
    assert d["transition_pairs"] is None
    motion = d["comet_motion_class_transitions"]
    assert set(motion) == {"forward", "slow", "backward"}
    assert motion["forward"]["backward"] == 1
    assert motion["backward"]["forward"] == 1
    assert sum(v for row in motion.values() for v in row.values()) == 2
    assert "not observable" in d["transition_convention"]
    # Empty comet input: still null, not a zero matrix.
    empty = dyn.compute_summary(
        pts.iloc[0:0], None, seg.iloc[0:0], cal, comet_mode=True, n_frames=60
    )
    assert empty["transition_counts"] is None
    # Labelled tips keep the matrix.
    tip = dyn.compute_summary(pts, None, seg, cal, comet_mode=False, n_frames=60)
    assert isinstance(tip["transition_counts"], dict)


def test_comet_transition_metrics_are_nan_not_scored_as_zero():
    """validate keeps the benchmark columns but scores nothing unobservable."""
    from mtrack import validate
    from mtrack.types import GroundTruth, Result

    cal = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    tru = {"growth": {"growth": 0, "pause": 2, "shrink": 3},
           "pause": {"growth": 1, "pause": 0, "shrink": 0},
           "shrink": {"growth": 1, "pause": 0, "shrink": 0}}
    res = Result(calib=cal)
    res.summary = {"transition_counts": None}
    m = validate._transition_metrics(res, {"transition_counts": tru})
    assert math.isnan(m["transition_abs_err"]) and math.isnan(m["transition_rel_err"])
    assert m["transition_total_true"] == 7.0
    assert math.isnan(m["transition_growth_to_shrink_est"])
    assert m["transition_growth_to_shrink_true"] == 3.0
    assert GroundTruth is not None


# --------------------------------------------------------------------------- #
# Endings inside the gap-closing window before the last frame
# --------------------------------------------------------------------------- #


def _comet_ending_at(last_frame: int, track_id: int = 1) -> pd.DataFrame:
    rows = [
        dict(track_id=track_id, frame=f, y_px=50.0, x_px=20.0 + 2.0 * f)
        for f in range(0, last_frame + 1)
    ]
    pts = pd.DataFrame(rows)
    pts["gap"] = False
    return pts


def test_comet_ending_inside_gap_window_before_movie_end_is_censored():
    """Last seen at frame 18 of 20 with a 2-frame gap window: not an ending.

    A reappearance at frame 21 would have been linked, but frame 21 is past
    the end of the movie, so the disappearance was never observed. Before
    the fix it counted as interior_cause_unknown and set upper to 1/0.6 min.
    """
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    pts = _comet_ending_at(18)
    seg = dyn.segment_tracks(
        pts, cal, comet_mode=True, noise_sigma_um=0.01, max_internal_gap_frames=2
    )
    s = dyn.compute_summary(pts, None, seg, cal, n_frames=20)
    cat = s["dynamics"]["catastrophe"]
    assert cat["terminations"]["interior_cause_unknown"] == 0
    assert cat["terminations"]["movie_end"] == 1
    assert s["catastrophe_freq_per_min"]["upper"] == 0.0
    assert cat["movie_end_window_frames"] == 2
    assert cat["movie_end_window_source"] == "segment_metadata_max_internal_gap_frames"
    # Growth after the cutoff (frame 17) is not exposure for the estimate:
    # 17 of the 18 growth intervals remain.
    d = s["dynamics"]
    assert d["time_growth_min"] == pytest.approx(18 * 2.0 / 60.0)
    assert d["time_growth_movie_end_window_min"] == pytest.approx(1 * 2.0 / 60.0)
    assert d["time_growth_for_fcat_min"] == pytest.approx(17 * 2.0 / 60.0)
    # The lower estimate counts mid-track backward gaps and keeps all growth.
    assert cat["growth_time_lower_min"] == pytest.approx(18 * 2.0 / 60.0)

    # An explicit 0 keeps the old last-frame-only rule.
    old = dyn.compute_summary(pts, None, seg, cal, n_frames=20, max_gap_frames=0)
    assert old["dynamics"]["catastrophe"]["terminations"]["interior_cause_unknown"] == 1
    # Seen at frames 0..18, kept from its 4th detection (frame 3): 15 survived
    # intervals and the one it ended in, h = 1/16 at 2 s.
    assert old["catastrophe_freq_per_min"]["upper"] == pytest.approx(
        30.0 * math.log(16.0 / 15.0)
    )
    assert old["dynamics"]["catastrophe"]["events_over_all_growth_time"][
        "upper_per_min"
    ] == pytest.approx(1 / 0.6)

    # One frame earlier than the window: a reappearance at frame 17..19 was
    # observable, so the ending counts, over the same 17-interval exposure
    # it would have had.
    early = _comet_ending_at(16)
    seg_e = dyn.segment_tracks(
        early, cal, comet_mode=True, noise_sigma_um=0.01, max_internal_gap_frames=2
    )
    s_e = dyn.compute_summary(early, None, seg_e, cal, n_frames=20)
    assert s_e["dynamics"]["catastrophe"]["terminations"]["interior_cause_unknown"] == 1
    # Frames 3..16 after qualifying: 13 survived intervals plus the ending one.
    assert s_e["catastrophe_freq_per_min"]["upper"] == pytest.approx(
        30.0 * math.log(14.0 / 13.0)
    )


def test_comet_ending_exactly_at_the_window_cutoff_is_censored():
    """Last seen at frame 17 of 20 with a 2-frame window: the cutoff itself.

    A reappearance at frame 20 would have been linked across the 2-frame gap,
    and frame 20 is past the end, so this ending was not observed either. The
    test above stops one frame short of the cutoff on each side (16 and 18).
    """
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    pts = _comet_ending_at(17)
    seg = dyn.segment_tracks(
        pts, cal, comet_mode=True, noise_sigma_um=0.01, max_internal_gap_frames=0
    )
    s = dyn.compute_summary(pts, None, seg, cal, n_frames=20, max_gap_frames=2)
    cat = s["dynamics"]["catastrophe"]
    assert cat["movie_end_window_frames"] == 2
    assert cat["movie_end_window_source"] == "argument"
    assert cat["terminations"]["movie_end"] == 1
    assert cat["terminations"]["interior_cause_unknown"] == 0
    assert s["catastrophe_freq_per_min"]["upper"] == 0.0
    # All 17 intervals lie before the cutoff, so none leave the exposure.
    d = s["dynamics"]
    assert d["time_growth_movie_end_window_min"] == pytest.approx(0.0)
    assert d["time_growth_for_fcat_min"] == pytest.approx(17 * 2.0 / 60.0)
    # With no window the cutoff is frame 19 and the same ending counts.
    none = dyn.compute_summary(pts, None, seg, cal, n_frames=20, max_gap_frames=0)
    assert none["dynamics"]["catastrophe"]["terminations"]["interior_cause_unknown"] == 1


# --------------------------------------------------------------------------- #
# Comet ceiling follows the track minimum
# --------------------------------------------------------------------------- #


def test_comet_ceiling_follows_track_minimum_and_states_expected_loss():
    """Count comet endings once tracks reach the detection minimum. With 2 s frames and
    four detections, the observable rate ceiling is 10/min. With five detections it is
    7.5/min.
    """
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")
    pts = pd.concat([_comet_ending_at(9, track_id=t) for t in range(3)])
    seg = dyn.segment_tracks(pts, cal, comet_mode=True, noise_sigma_um=0.01)
    s = dyn.compute_summary(pts, None, seg, cal, n_frames=40)
    d = s["dynamics"]
    assert d["f_cat_max_observable_per_min"] == pytest.approx(10.0)
    assert d["f_cat_max_observable_basis"] == "comet_track_minimum"
    assert d["min_track_intervals"] == 3
    assert d["f_cat_phase_ceiling_per_min"] == pytest.approx(15.0)
    five = dyn.compute_summary(
        pts, None, seg, cal, n_frames=40, min_track_length_frames=5
    )
    assert five["dynamics"]["f_cat_max_observable_per_min"] == pytest.approx(7.5)
    cat = d["catastrophe"]
    assert cat["near_ceiling_fraction"] == 0.1
    assert cat["near_ceiling_threshold_per_min"] == pytest.approx(1.0)
    assert cat["expected_loss_at_near_ceiling_fraction"] == pytest.approx(
        1 - math.exp(-0.1)
    )
    upper = s["catastrophe_freq_per_min"]["upper"]
    # Each track (frames 0..9) is at risk from its 4th detection: 6 survived
    # intervals plus the ending one, so h = 3/21 at 2 s.
    assert upper == pytest.approx(30.0 * math.log(7.0 / 6.0))
    assert cat["expected_loss_at_upper"] == pytest.approx(1 - math.exp(-upper / 10.0))
    assert cat["near_observable_ceiling"] is True

    # Labelled tips keep the phase minimum.
    tip = dyn.compute_summary(pts, None, seg, cal, comet_mode=False, n_frames=40)
    assert tip["dynamics"]["f_cat_max_observable_per_min"] == pytest.approx(15.0)
    assert tip["dynamics"]["f_cat_max_observable_basis"] == "phase_minimum"
    assert tip["dynamics"]["min_track_intervals"] is None


# --------------------------------------------------------------------------- #
# One msd_alpha, one estimator
# --------------------------------------------------------------------------- #


def test_per_track_msd_alpha_is_the_track_stats_value():
    """Match ``track_stats`` on a noisy gapped track. Its exponent uses lags up to
    ``max(3, n // 4)`` and requires two pairs per lag.
    """
    from mtrack import link as mlink

    rng = np.random.default_rng(7)
    n = 40
    frames = np.array([f for f in range(n + 6) if f not in (9, 10, 23, 31, 32, 40)])
    y = 30.0 + 0.4 * frames + rng.normal(0, 0.8, frames.size)
    x = 30.0 + 0.3 * frames + rng.normal(0, 0.8, frames.size)
    pts = pd.DataFrame(
        {
            "track_id": np.zeros(frames.size, dtype=np.int64),
            "frame": frames.astype(np.int64),
            "y_px": y,
            "x_px": x,
            "det_id": np.arange(frames.size),
            "gap": np.zeros(frames.size, dtype=bool),
        }
    )
    stats = mlink.track_statistics(pts, CAL)
    helper = dyn.per_track_msd_alpha(pts, CAL)
    fit = dyn.msd(pts, CAL)["per_track"]
    assert float(helper.iloc[0]) == pytest.approx(float(stats["msd_alpha"].iloc[0]), abs=1e-12)
    assert "msd_alpha" not in fit.columns and "msd_fit_alpha" in fit.columns
    assert abs(float(fit["msd_fit_alpha"].iloc[0]) - float(helper.iloc[0])) > 1e-6
    with pytest.raises(ValueError, match="no options"):
        dyn.per_track_msd_alpha(pts, CAL, max_lag_fraction=0.5)

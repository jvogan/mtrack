"""Tests for mtrack.synth.

The load-bearing tests here are the *self-consistency* ones: if the growth rate,
catastrophe frequency and rescue frequency that come out of the ground truth are
not the ones that went into ``SimParams``, the simulator is wrong and every
number produced by ``mtrack.validate`` downstream is meaningless.

Runs under pytest, or directly:

    PYTHONPATH=python/src python python/tests/test_synth.py
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


def _import_mtrack():
    """Import through the real package so lazy resolution exercises the public API."""
    src = Path(__file__).resolve().parents[1] / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from mtrack import synth  # noqa: PLC0415

    return synth


synth = _import_mtrack()


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #


def test_determinism_identical_pixels():
    """Same seed must give byte-identical pixels, not merely similar ones."""
    kw = dict(n_frames=12, height_px=96, width_px=96, n_microtubules=5, seed=1234)
    a, gta = synth.simulate(**kw)
    b, gtb = synth.simulate(**kw)
    assert np.array_equal(a.frames, b.frames), "same seed gave different pixels"
    pd.testing.assert_frame_equal(gta.points, gtb.points)
    pd.testing.assert_frame_equal(gta.segments, gtb.segments)


def test_different_seed_gives_different_movie():
    a, _ = synth.simulate(n_frames=8, height_px=96, width_px=96, seed=1)
    b, _ = synth.simulate(n_frames=8, height_px=96, width_px=96, seed=2)
    assert not np.array_equal(a.frames, b.frames)


def test_movie_shape_dtype_and_calibration():
    mv, gt = synth.simulate(
        n_frames=7, height_px=64, width_px=48, pixel_size_um=0.11,
        frame_interval_s=1.5, seed=3,
    )
    assert mv.frames.shape == (7, 64, 48)
    assert mv.frames.dtype == np.float32
    assert mv.n_frames == 7 and mv.shape_yx == (64, 48)
    assert mv.calib.pixel_size_um == 0.11
    assert mv.calib.frame_interval_s == 1.5
    assert mv.calib.source == "metadata"
    assert gt.source.n_frames == 7
    # Camera offset means no pixel can sit at zero.
    assert mv.frames.min() > 0


def test_truth_exposure_ends_at_the_last_sample():
    """Frames are samples; N frames contain N-1 elapsed observation intervals."""
    for n_frames in (1, 2, 7):
        n_microtubules = 3
        dt_s = 2.0
        gt = synth.simulate_tracks_only(
            n_frames=n_frames,
            n_microtubules=n_microtubules,
            frame_interval_s=dt_s,
            height_px=64,
            width_px=64,
            seed=17,
        )
        truth = gt.params["truth_dynamics"]
        exposure_s = 60.0 * sum(
            truth[f"{kind}_time_min"] for kind in ("growth", "shrink", "pause")
        )
        expected_s = n_microtubules * (n_frames - 1) * dt_s
        assert abs(exposure_s - expected_s) < 1e-9, (
            n_frames,
            exposure_s,
            expected_s,
        )
        assert set(gt.points["frame"]) <= set(range(n_frames))
        if len(gt.segments):
            assert (gt.segments["t1_s"] <= (n_frames - 1) * dt_s + 1e-9).all()
        if n_frames == 1:
            assert sum(truth["n_episodes"].values()) == 0
            assert sum(
                sum(row.values()) for row in truth["transition_counts"].values()
            ) == 0
            assert truth["end_causes"] == {}


def test_truth_does_not_count_events_after_the_last_sample():
    """The crowded seed contains a known late-catastrophe regression case."""
    p = synth.preset_params("crowded")
    mts = synth._build_microtubules(p, np.random.default_rng(p.seed))
    end_s = p.total_duration_s()
    all_catastrophes = [
        ep
        for mt in mts
        for ep in mt.episodes
        if ep.kind == "growth" and ep.end_cause == "catastrophe"
    ]
    late = [ep for ep in all_catastrophes if ep.t1_s > end_s + 1e-9]
    assert late, "fixture no longer exercises a post-observation catastrophe"

    gt = synth.simulate_tracks_only(p)
    counted = gt.params["truth_dynamics"]["end_causes"].get(
        "growth:catastrophe", 0
    )
    expected = sum(ep.t1_s <= end_s + 1e-9 for ep in all_catastrophes)
    assert counted == expected
    assert counted == len(all_catastrophes) - len(late)


def test_unknown_parameter_is_rejected():
    try:
        synth.simulate(not_a_real_parameter=1)
    except TypeError as exc:
        assert "not_a_real_parameter" in str(exc)
    else:
        raise AssertionError("a typo'd parameter was silently ignored")


# --------------------------------------------------------------------------- #
# Self-consistency: recover the inputs from the ground truth
# --------------------------------------------------------------------------- #

#: Large, boundary-free population used for the statistical tests. Rendering is
#: skipped (``simulate_tracks_only``) so this costs a few seconds, not minutes.
_STATS_KW = dict(
    n_frames=900,
    n_microtubules=150,
    frame_interval_s=2.0,
    growth_rate_um_min=15.0,
    growth_rate_sd_um_min=4.0,
    shrink_rate_um_min=30.0,
    shrink_rate_sd_um_min=8.0,
    catastrophe_freq_per_min=1.2,
    rescue_freq_per_min=0.5,
    # No field-edge or length-cap catastrophes: this test is about whether the
    # state machine reproduces its own rate parameters, and a boundary event
    # would confound that with the geometry.
    boundary_catastrophe=False,
    max_length_um=1e6,
)


def test_growth_rate_recovered_from_ground_truth():
    """The growth-rate distribution out must be the one specified in."""
    gt = synth.simulate_tracks_only(**_STATS_KW, seed=101)
    d = gt.params["truth_dynamics"]["growth_rate_um_min"]
    assert d["n"] > 2000, f"only {d['n']} growth episodes; test is underpowered"
    assert abs(d["mean"] - 15.0) / 15.0 < 0.02, f"mean growth rate {d['mean']}"
    assert abs(d["sd"] - 4.0) / 4.0 < 0.05, f"growth rate sd {d['sd']}"


def test_shrink_rate_recovered_from_ground_truth():
    gt = synth.simulate_tracks_only(**_STATS_KW, seed=102)
    d = gt.params["truth_dynamics"]["shrink_rate_um_min"]
    assert abs(d["mean"] - 30.0) / 30.0 < 0.02, f"mean shrink rate {d['mean']}"
    assert abs(d["sd"] - 8.0) / 8.0 < 0.06, f"shrink rate sd {d['sd']}"


def test_catastrophe_and_rescue_frequency_recovered():
    """f_cat and f_rescue are events per minute of the relevant state."""
    fc, fr = [], []
    for seed in (201, 202, 203):
        d = synth.simulate_tracks_only(**_STATS_KW, seed=seed).params["truth_dynamics"]
        fc.append(d["catastrophe_freq_per_min"])
        fr.append(d["rescue_freq_per_min"])
    mfc, mfr = float(np.mean(fc)), float(np.mean(fr))
    assert abs(mfc - 1.2) / 1.2 < 0.04, f"catastrophe frequency {mfc} (want 1.2)"
    assert abs(mfr - 0.5) / 0.5 < 0.08, f"rescue frequency {mfr} (want 0.5)"


def test_catastrophe_frequency_per_um_is_consistent():
    """f_cat per µm must equal f_cat per min divided by the growth rate."""
    d = synth.simulate_tracks_only(**_STATS_KW, seed=204).params["truth_dynamics"]
    expected = d["catastrophe_freq_per_min"] / d["growth_rate_um_min"]["mean"]
    assert abs(d["catastrophe_freq_per_um"] - expected) / expected < 0.03


def test_gamma_catastrophe_changes_the_distribution_not_the_rate():
    """Gamma(k=3) waiting times: same mean rate, coefficient of variation 1/sqrt(3).

    This is the point of the option. An estimator of catastrophe *frequency*
    should be unaffected; an estimator that assumes memoryless catastrophe and
    reports a lifetime distribution should be caught out.
    """
    kw = dict(_STATS_KW)
    exp_gt = synth.simulate_tracks_only(**kw, gamma_catastrophe=False, seed=301)
    gam_gt = synth.simulate_tracks_only(
        **kw, gamma_catastrophe=True, gamma_catastrophe_shape=3.0, seed=301
    )
    for gt, want_cv, label in (
        (exp_gt, 1.0, "exponential"),
        (gam_gt, 1.0 / math.sqrt(3.0), "gamma k=3"),
    ):
        d = gt.params["truth_dynamics"]
        # Only episodes that actually ended in a catastrophe are complete
        # observations of the waiting time; censored ones would bias the CV.
        segs = gt.segments
        g = segs[(segs["kind"] == "growth") & (segs["end_cause"] == "catastrophe")]
        dur = (g["t1_s"] - g["t0_s"]).to_numpy()
        cv = float(dur.std(ddof=1) / dur.mean())
        assert abs(cv - want_cv) < 0.06, f"{label}: CV {cv:.3f}, want {want_cv:.3f}"
        assert abs(d["catastrophe_freq_per_min"] - 1.2) / 1.2 < 0.05, (
            f"{label}: frequency drifted to {d['catastrophe_freq_per_min']}"
        )


def _step_speeds_um_min(gt) -> tuple[np.ndarray, np.ndarray]:
    """Per-step and per-episode speeds derived from ground-truth tip positions."""
    px, dt = gt.calib.pixel_size_um, gt.calib.frame_interval_s
    steps: list[float] = []
    per_episode: list[float] = []
    for _tid, g in gt.points.groupby("track_id"):
        g = g.sort_values("frame")
        if len(g) < 3:
            continue
        y = g["tip_y_px"].to_numpy()
        x = g["tip_x_px"].to_numpy()
        f = g["frame"].to_numpy()
        v = np.hypot(np.diff(y), np.diff(x)) * px / (np.diff(f) * dt) * 60.0
        steps.extend(v.tolist())
        per_episode.append(float(v.mean()))
    return np.asarray(steps), np.asarray(per_episode)


def test_positions_agree_exactly_with_the_segment_table():
    """Every step of a growth episode must move at that segment's stated speed.

    This is the tightest available check that the geometry, the state machine
    and the segment table are the same object seen three ways. It is exact, not
    statistical: any disagreement is a bug, not noise.
    """
    gt = synth.simulate_tracks_only(
        n_frames=150, n_microtubules=30, height_px=256, width_px=256,
        boundary_catastrophe=False, max_length_um=1e6, seed=402,
    )
    px, dt = gt.calib.pixel_size_um, gt.calib.frame_interval_s
    seg_speed = {
        int(r.comet_track_id): float(r.speed_um_min)
        for r in gt.segments.itertuples()
        if int(r.comet_track_id) >= 0
    }
    checked = 0
    for tid, g in gt.points.groupby("track_id"):
        if len(g) < 3 or int(tid) not in seg_speed:
            continue
        g = g.sort_values("frame")
        y, x = g["tip_y_px"].to_numpy(), g["tip_x_px"].to_numpy()
        v = np.hypot(np.diff(y), np.diff(x)) * px / dt * 60.0
        want = seg_speed[int(tid)]
        assert np.allclose(v, want, rtol=1e-6), (
            f"comet track {tid}: steps imply {v[:3]} µm/min, segment says {want}"
        )
        checked += 1
    assert checked > 100, f"only {checked} episodes checked"


def test_growth_rate_recoverable_from_the_points_alone():
    """Differentiating the ground-truth positions must return the input rate.

    Run without boundary catastrophe: see
    :func:`test_boundary_truncation_biases_duration_weighted_speed` for why that
    matters.
    """
    gt = synth.simulate_tracks_only(
        n_frames=400, n_microtubules=80, growth_rate_um_min=15.0,
        growth_rate_sd_um_min=4.0, catastrophe_freq_per_min=1.2,
        boundary_catastrophe=False, max_length_um=1e6, seed=401,
    )
    steps, per_episode = _step_speeds_um_min(gt)
    assert steps.size > 2000, f"only {steps.size} steps"
    assert abs(steps.mean() - 15.0) / 15.0 < 0.02, (
        f"step speed from positions is {steps.mean():.3f} µm/min"
    )
    assert abs(per_episode.mean() - 15.0) / 15.0 < 0.02, (
        f"per-episode speed is {per_episode.mean():.3f} µm/min"
    )


def test_boundary_truncation_biases_duration_weighted_speed():
    """A documented, deliberate property of the simulator, asserted so it stays
    documented.

    With ``boundary_catastrophe=True`` a fast-growing plus end reaches the edge
    of the field sooner than a slow one, so it contributes fewer frames. Any
    estimator that averages over *steps* (or over frames) therefore reads low,
    while averaging over *episodes* stays unbiased. This is not an artefact of
    the simulator: it is exactly the sampling bias that afflicts real
    field-of-view-limited comet measurements, which is why the simulator
    reproduces it rather than papering over it.
    """
    kw = dict(n_frames=200, n_microtubules=60, height_px=256, width_px=256,
              growth_rate_um_min=15.0, growth_rate_sd_um_min=4.0,
              catastrophe_freq_per_min=0.6, max_length_um=25.0, seed=403)
    bounded = synth.simulate_tracks_only(**kw, boundary_catastrophe=True)
    free = synth.simulate_tracks_only(**kw, boundary_catastrophe=False)
    b_steps, b_ep = _step_speeds_um_min(bounded)
    f_steps, _f_ep = _step_speeds_um_min(free)
    assert abs(f_steps.mean() - 15.0) / 15.0 < 0.03, f_steps.mean()
    assert b_steps.mean() < f_steps.mean(), (
        "expected the bounded field to bias step-weighted speed downward"
    )
    # Per-episode averaging is much closer to the truth than step averaging.
    assert abs(b_ep.mean() - 15.0) < abs(b_steps.mean() - 15.0)


# --------------------------------------------------------------------------- #
# The comet exists only during growth
# --------------------------------------------------------------------------- #


def _sparse_kw(**over):
    kw = dict(
        n_frames=80, height_px=256, width_px=256, n_microtubules=3,
        snr=20.0, lattice_frac=0.0, seed_frac=0.0, curvature_rad_per_um=0.0,
        catastrophe_freq_per_min=1.5, rescue_freq_per_min=1.0,
        pause_freq_per_min=0.8, resume_freq_per_min=1.5,
        max_length_um=8.0, seed=501,
    )
    kw.update(over)
    return kw


def test_ground_truth_has_no_point_outside_a_growth_segment():
    """Every ground-truth point must lie inside a growth episode of its MT."""
    _mv, gt = synth.simulate(**_sparse_kw())
    growth = gt.segments[gt.segments["kind"] == "growth"]
    allowed: set[tuple[int, int]] = set()
    for r in growth.itertuples():
        for f in range(int(r.start_frame), int(r.end_frame) + 1):
            allowed.add((int(r.track_id), f))
    bad = [
        (int(r.mt_id), int(r.frame))
        for r in gt.points.itertuples()
        if (int(r.mt_id), int(r.frame)) not in allowed
    ]
    assert not bad, f"{len(bad)} ground-truth points outside a growth segment: {bad[:5]}"
    assert (gt.points["state"] == "growth").all()


def test_no_comet_is_rendered_during_pause_or_shrinkage():
    """The pixels must agree with the biology, not just the tables.

    For every (microtubule, frame) the state is known exactly. Measure the
    rendered signal above background in a window at the plus end, and require
    that pause and shrink frames are dark while growth frames are bright.
    """
    kw = _sparse_kw()
    mv, gt, clean = synth.simulate_with_clean(**kw)
    bg = float(kw["snr"] and gt.params["background_photons"])
    h, w = mv.shape_yx

    # Tip position for every (mt, frame) reachable from the segment table.
    by_state: dict[str, list[float]] = {"growth": [], "pause": [], "shrink": []}
    pts = gt.points.set_index(["mt_id", "frame"])
    for r in gt.segments.itertuples():
        for f in range(int(r.start_frame), int(r.end_frame) + 1):
            # Use the ground-truth tip when we have it (growth frames); for
            # pause/shrink take the tip of the nearest growth frame of the same
            # microtubule, which is where a comet would be if one existed.
            key = (int(r.track_id), f)
            if key in pts.index:
                row = pts.loc[key]
                y, x = float(row["tip_y_px"]), float(row["tip_x_px"])
            else:
                same = gt.points[gt.points["mt_id"] == int(r.track_id)]
                if same.empty:
                    continue
                near = same.iloc[(same["frame"] - f).abs().argsort().iloc[0]]
                y, x = float(near["tip_y_px"]), float(near["tip_x_px"])
            yi, xi = int(round(y)), int(round(x))
            if not (2 <= yi < h - 2 and 2 <= xi < w - 2):
                continue
            patch = clean[f, yi - 2 : yi + 3, xi - 2 : xi + 3]
            by_state[str(r.kind)].append(float(patch.max()) - bg)

    assert len(by_state["growth"]) > 30, "not enough growth frames sampled"
    assert len(by_state["shrink"]) > 10, "not enough shrink frames sampled"
    growth_signal = float(np.median(by_state["growth"]))
    for state in ("pause", "shrink"):
        vals = by_state[state]
        if not vals:
            continue
        worst = float(np.max(vals))
        assert worst < 0.05 * growth_signal, (
            f"{state} frames carry signal: max {worst:.2f} photons vs median "
            f"growth signal {growth_signal:.2f}"
        )


def test_shrinking_microtubule_contributes_no_point_that_frame():
    """A shrink segment's frames must be absent from the points table."""
    _mv, gt = synth.simulate(**_sparse_kw())
    shrink = gt.segments[gt.segments["kind"].isin(["shrink", "pause"])]
    present = set(zip(gt.points["mt_id"].tolist(), gt.points["frame"].tolist()))
    overlaps = [
        (int(r.track_id), f, r.kind)
        for r in shrink.itertuples()
        for f in range(int(r.start_frame), int(r.end_frame) + 1)
        if (int(r.track_id), f) in present
    ]
    assert not overlaps, f"points during non-growth frames: {overlaps[:5]}"


# --------------------------------------------------------------------------- #
# Optics and noise
# --------------------------------------------------------------------------- #


def test_psf_sigma_from_optics():
    s = synth.psf_sigma_from_optics(na=1.45, wavelength_nm=520.0, pixel_size_um=0.107)
    exact_coefficient = 0.51 / (2.0 * math.sqrt(2.0 * math.log(2.0)))
    implementation_coefficient = s * 1.45 * 0.107 / 0.520
    assert implementation_coefficient == pytest.approx(0.21664)
    assert abs(implementation_coefficient / exact_coefficient - 1.0) < 3e-4
    # Higher NA is a tighter PSF; larger pixels mean fewer pixels per PSF.
    assert synth.psf_sigma_from_optics(1.49, 520, 0.107) < s
    assert synth.psf_sigma_from_optics(1.45, 520, 0.214) < s
    assert synth.psf_sigma_from_optics(1.45, 680, 0.107) > s
    for bad in ((0.0, 520, 0.1), (1.4, 0.0, 0.1), (1.4, 520, 0.0)):
        try:
            synth.psf_sigma_from_optics(*bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid optics {bad}")


def test_snr_is_calibrated_to_the_request():
    """The realised peak SNR must track the requested one within ~15%."""
    for target in (2.5, 6.0, 10.0, 15.0):
        mv, gt, clean = synth.simulate_with_clean(
            n_frames=20, height_px=160, width_px=160, n_microtubules=8,
            snr=target, seed=601,
        )
        m = synth.measured_snr(mv, clean, gt)
        assert m["n"] > 20, f"only {m['n']} comets measured"
        ratio = m["median"] / target
        assert 0.85 <= ratio <= 1.15, (
            f"requested SNR {target}, measured {m['median']:.2f} (ratio {ratio:.3f})"
        )


def test_snr_is_monotone_and_noise_grows_with_signal():
    """Poisson before Gaussian: the noise must scale with the square root of
    the signal, which is what makes the SNR axis physical."""
    lo_mv, lo_gt, lo_clean = synth.simulate_with_clean(
        n_frames=6, height_px=128, width_px=128, n_microtubules=6, snr=3.0, seed=602
    )
    hi_mv, hi_gt, hi_clean = synth.simulate_with_clean(
        n_frames=6, height_px=128, width_px=128, n_microtubules=6, snr=12.0, seed=602
    )
    assert hi_clean.max() > lo_clean.max()
    lo_res = (lo_mv.frames - lo_gt.params["offset_adu"]) - lo_clean
    hi_res = (hi_mv.frames - hi_gt.params["offset_adu"]) - hi_clean
    assert hi_res.std() > lo_res.std(), "brighter movie did not get noisier"
    # Residual std at background level should be ~sqrt(B + read^2).
    read = lo_gt.params["read_noise_e"]
    bg = lo_gt.params["background_photons"]
    expected = math.sqrt(bg + read**2)
    dark = lo_clean < bg * 1.05
    got = float(lo_res[dark].std())
    assert abs(got - expected) / expected < 0.1, (
        f"background noise {got:.2f}, physical model predicts {expected:.2f}"
    )


def test_ground_truth_peak_position_matches_the_rendered_maximum():
    """``gt_position='peak'`` must land on the brightest pixel of the render."""
    mv, gt, clean = synth.simulate_with_clean(
        n_frames=30, height_px=256, width_px=256, n_microtubules=4,
        snr=30.0, max_length_um=8.0, seed=701,
    )
    h, w = mv.shape_yx
    errs = []
    for r in gt.points.itertuples():
        yi, xi = int(round(r.y_px)), int(round(r.x_px))
        if not (6 <= yi < h - 6 and 6 <= xi < w - 6):
            continue
        patch = clean[int(r.frame), yi - 5 : yi + 6, xi - 5 : xi + 6]
        dy, dx = np.unravel_index(int(np.argmax(patch)), patch.shape)
        errs.append(math.hypot(yi - 5 + dy - r.y_px, xi - 5 + dx - r.x_px))
    errs = np.asarray(errs)
    assert errs.size > 50
    # A pixel grid cannot resolve better than ~0.4 px, so this is near-exact.
    assert np.median(errs) < 0.8, f"median offset {np.median(errs):.2f} px"
    assert float((errs < 1.5).mean()) > 0.9, (
        f"only {(errs < 1.5).mean():.2%} of peaks within 1.5 px"
    )


def test_position_conventions_are_ordered_along_the_axis():
    """tip is ahead of peak, which is ahead of the full-comet centroid."""
    _mv, gt = synth.simulate(
        n_frames=40, height_px=256, width_px=256, n_microtubules=6,
        comet_length_um=1.0, max_length_um=10.0, seed=702,
    )
    long = gt.points[gt.points["length_um"] > 5.0]
    assert len(long) > 20
    d_tip_peak = np.hypot(
        long["tip_y_px"] - long["peak_y_px"], long["tip_x_px"] - long["peak_x_px"]
    )
    d_tip_cent = np.hypot(
        long["tip_y_px"] - long["centroid_y_px"],
        long["tip_x_px"] - long["centroid_x_px"],
    )
    assert (d_tip_peak < d_tip_cent).all(), "peak is not between tip and centroid"
    px = gt.calib.pixel_size_um
    # The centroid of exp(-d/lambda) truncated at 5 lambda sits ~0.96 lambda back.
    assert abs(float(d_tip_cent.mean()) * px - 0.96) < 0.15, (
        f"centroid offset {float(d_tip_cent.mean()) * px:.3f} µm for lambda = 1.0"
    )
    assert float(d_tip_peak.mean()) * px < 0.4

    for mode in ("tip", "centroid", "peak"):
        _m, g = synth.simulate(
            n_frames=6, height_px=128, width_px=128, n_microtubules=3,
            gt_position=mode, seed=703,
        )
        col = {"tip": "tip_y_px", "centroid": "centroid_y_px", "peak": "peak_y_px"}[mode]
        assert np.allclose(g.points["y_px"], g.points[col])
    try:
        synth.simulate(n_frames=2, gt_position="nonsense")
    except ValueError:
        pass
    else:
        raise AssertionError("accepted an invalid gt_position")


# --------------------------------------------------------------------------- #
# Nuisances
# --------------------------------------------------------------------------- #


def test_drift_moves_the_field_and_is_recorded():
    kw = dict(n_frames=30, height_px=200, width_px=200, n_microtubules=8,
              snr=20.0, seed=801)
    _a, gt0 = synth.simulate(**kw, drift_px_per_frame=(0.0, 0.0))
    _b, gt1 = synth.simulate(**kw, drift_px_per_frame=(0.5, -0.25))
    drift = np.asarray(gt1.params["drift_yx_px"])
    assert drift.shape == (30, 2)
    assert abs(drift[10, 0] - 5.0) < 1e-9 and abs(drift[10, 1] + 2.5) < 1e-9
    # Same seed, so the same microtubules: positions differ by exactly the drift.
    j = gt0.points.merge(gt1.points, on=["mt_id", "frame"], suffixes=("_0", "_1"))
    assert len(j) > 50
    dy = j["tip_y_px_1"] - j["tip_y_px_0"]
    expected = drift[j["frame"].to_numpy(), 0]
    assert np.allclose(dy, expected, atol=1e-6)


def test_random_walk_drift_is_not_linear():
    _mv, gt = synth.simulate(
        n_frames=60, height_px=128, width_px=128, n_microtubules=2,
        drift_px_per_frame=(0.0, 0.0), drift_random_walk_px=0.3, seed=802,
    )
    d = np.asarray(gt.params["drift_yx_px"])
    assert abs(d[0]).max() == 0.0
    assert abs(d[-1]).max() > 0.3
    # A random walk's increments are not constant, unlike linear drift.
    assert np.diff(d[:, 0]).std() > 1e-6


def test_bleaching_decays_the_signal():
    mv_no, gt_no, clean_no = synth.simulate_with_clean(
        n_frames=60, height_px=128, width_px=128, n_microtubules=10,
        snr=12.0, bleach_tau_frames=None, seed=803,
    )
    mv_b, gt_b, clean_b = synth.simulate_with_clean(
        n_frames=60, height_px=128, width_px=128, n_microtubules=10,
        snr=12.0, bleach_tau_frames=20.0, seed=803,
    )
    bg = gt_b.params["background_photons"]
    sig = (clean_b - bg).reshape(60, -1).max(axis=1)
    ref = (clean_no - bg).reshape(60, -1).max(axis=1)
    assert sig[0] / ref[0] > 0.9, "bleaching altered frame 0"
    # exp(-40/20) = 0.135; allow for which comet happens to be brightest.
    assert sig[40] / ref[40] < 0.35, f"ratio at frame 40 is {sig[40] / ref[40]:.3f}"
    assert np.allclose(clean_b[0], clean_no[0], rtol=1e-9)


def test_uneven_illumination_dims_the_corners():
    _mv, gt, clean = synth.simulate_with_clean(
        n_frames=3, height_px=128, width_px=128, n_microtubules=1,
        illumination_unevenness=0.4, seed=804,
    )
    f = clean[0]
    centre = f[60:68, 60:68].mean()
    corner = f[:8, :8].mean()
    assert corner < 0.75 * centre, f"corner {corner:.1f} vs centre {centre:.1f}"


def test_static_puncta_do_not_move_and_do_not_disturb_the_microtubules():
    """The clutter must be immobile, and switching it on must not reshuffle anything.

    The second half matters more than it looks. The puncta are drawn from a
    generator keyed off the same seed but separate from the microtubule stream,
    precisely so that a test comparing 0 puncta against 80 is comparing the same
    movie plus clutter — not two different random draws.
    """
    kw = dict(n_frames=6, height_px=128, width_px=128, n_microtubules=4, seed=4242)
    _clean_mv, gt_a = synth.simulate(**kw)
    _dirty_mv, gt_b = synth.simulate(n_static_puncta=60, **kw)
    pd.testing.assert_frame_equal(gt_a.points, gt_b.points)

    # Immobile: the difference between two frames of the clutter is the comets
    # moving, so subtracting frames must not reveal punctum-shaped residue at
    # positions that persist. Test it directly on the clean stack instead: with
    # no microtubules at all, every frame is identical.
    _mv, _gt, clean = synth.simulate_with_clean(
        n_frames=5, height_px=96, width_px=96, n_microtubules=0,
        n_static_puncta=40, background_photons=0.0, seed=11,
    )
    assert clean[0].max() > 0, "puncta must actually be rendered"
    for f in range(1, clean.shape[0]):
        assert np.allclose(clean[f], clean[0]), f"frame {f} differs; puncta moved"


def test_no_threshold_separates_static_clutter_from_comets():
    """The point of the regime: the clutter *outlives the signal*.

    Measured on this movie (40 puncta, 10 microtubules, snr 8):

    =====  ============  ============
    ``thr``  comet recall  puncta found
    =====  ============  ============
    4       0.936         33/40
    14      0.884         16/40
    20      **0.021**     12/40
    =====  ============  ============

    Raising the threshold destroys the comets before it clears the clutter. That
    is not a tuning failure, it is the shape of the problem: the two populations
    overlap in intensity, so no intensity threshold is a good one, and every
    threshold-based accuracy figure on such a movie is reporting the clutter.
    This is the measurement that motivates rejecting clutter by *motion* rather
    than by brightness — and it is why :func:`mtrack.detect.suggest_params` on a
    structured background reports a range rather than a confident number.
    """
    src = Path(__file__).resolve().parents[1] / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from mtrack.detect import detect_spots  # noqa: PLC0415
    from mtrack.validate import score_frames  # noqa: PLC0415

    mv, gt = synth.simulate(
        n_frames=20, height_px=200, width_px=200, n_microtubules=10,
        snr=8.0, n_static_puncta=40, seed=7,
    )
    puncta = np.array(gt.params["static_puncta_yx"])
    assert puncta.shape == (40, 2)

    def survey(thr):
        det = detect_spots(mv, sigma_px=1.4, threshold_snr=thr, min_separation_px=3.0)
        recall = float(score_frames(det, gt)["recall"].mean())
        first = det[det.frame == 0][["y_px", "x_px"]].to_numpy()
        if first.size == 0:
            return recall, 0
        dist = np.linalg.norm(first[:, None, :] - puncta[None, :, :], axis=2)
        return recall, int((dist.min(axis=0) < 2.0).sum())

    recall_low, puncta_low = survey(4.0)
    recall_high, puncta_high = survey(20.0)

    assert recall_low > 0.8, f"comets must be findable at a low threshold: {recall_low}"
    assert puncta_low > 20, f"clutter must be detected too, else there is no test: {puncta_low}"
    # The claim: a threshold high enough to kill the comets still admits clutter.
    assert recall_high < 0.2, f"threshold 20 should have destroyed the comets: {recall_high}"
    assert puncta_high >= 8, (
        f"only {puncta_high} puncta survive at a threshold that killed the comets; "
        "if this drops to 0 the populations became separable and the regression "
        "guard is no longer guarding anything"
    )


def test_background_texture_flattens_the_count_curve_like_a_live_cell():
    """Texture must reproduce the *shape* that broke threshold selection.

    The measured signature on the live-cell EB3 movie is a shallow
    count-vs-threshold curve: peak log-slope 0.51, against 1.9-2.1 on every
    noise-limited synthetic movie in this suite. Discrete puncta alone do not
    produce it — they form a population with an upper edge, so a high enough
    threshold clears them and the curve flattens again. A heavy-tailed continuum
    has no upper edge, which is the physical reason real cytoplasm has no knee.
    """
    src = Path(__file__).resolve().parents[1] / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from mtrack.detect import (  # noqa: PLC0415
        dog_response, find_threshold_knee, suggest_params,
    )
    from mtrack.types import Calibration, Movie  # noqa: PLC0415

    calib = Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="user")
    slopes = {}
    for tex in (0.0, 0.3):
        mv, _gt = synth.simulate(
            n_frames=24, height_px=200, width_px=200, n_microtubules=10,
            snr=8.0, n_static_puncta=60, background_texture=tex, seed=7,
        )
        s = suggest_params(Movie(frames=mv.frames, calib=calib), max_frames=8)
        # Measure the count curve on the frames `suggest_params` samples.
        idx = np.unique(np.linspace(0, mv.frames.shape[0] - 1, 8).astype(int))
        resp = [dog_response(mv.frames[i], s["sigma_px"]) for i in idx]
        _knee, diag = find_threshold_knee(
            resp, s["noise_response"], s["min_separation_px"]
        )
        slopes[tex] = diag["peak_log_slope"]

    assert slopes[0.0] > 1.0, f"a noise-limited movie should fall steeply: {slopes[0.0]}"
    assert slopes[0.3] < 0.7, f"a textured movie should fall shallowly: {slopes[0.3]}"


def test_crowding_increases_comet_density():
    _a, sparse = synth.simulate(n_frames=25, height_px=200, width_px=200,
                                n_microtubules=5, seed=805)
    _b, dense = synth.simulate(n_frames=25, height_px=200, width_px=200,
                               n_microtubules=60, seed=805)
    assert len(dense.points) > 5 * len(sparse.points)
    # In the crowded case some comets must be within a typical linking distance
    # of each other, or the preset is not actually testing crowding.
    f0 = dense.points[dense.points["frame"] == dense.points["frame"].iloc[0]]
    yx = f0[["y_px", "x_px"]].to_numpy()
    if len(yx) > 2:
        d = np.hypot(yx[:, None, 0] - yx[None, :, 0], yx[:, None, 1] - yx[None, :, 1])
        np.fill_diagonal(d, np.inf)
        assert d.min() < 15.0, f"closest pair is {d.min():.1f} px apart"


def test_lattice_signal_is_dim_and_continuous():
    _a, _g, no_lat = synth.simulate_with_clean(
        n_frames=4, height_px=160, width_px=160, n_microtubules=4,
        lattice_frac=0.0, seed=806,
    )
    _b, gt, lat = synth.simulate_with_clean(
        n_frames=4, height_px=160, width_px=160, n_microtubules=4,
        lattice_frac=0.15, seed=806,
    )
    bg = gt.params["background_photons"]
    assert (lat - bg).sum() > 1.3 * (no_lat - bg).sum(), "lattice added no signal"
    assert lat.max() < 1.25 * no_lat.max(), "lattice should not outshine the comet"


def test_boundary_catastrophe_is_tagged_separately():
    _mv, gt = synth.simulate(
        n_frames=120, height_px=128, width_px=128, n_microtubules=20,
        max_length_um=50.0, boundary_catastrophe=True,
        catastrophe_freq_per_min=0.2, seed=807,
    )
    causes = gt.segments[gt.segments["kind"] == "growth"]["end_cause"].value_counts()
    assert causes.get("boundary", 0) > 0, "no boundary catastrophes in a small field"
    d = gt.params["truth_dynamics"]
    # Comet disappearance is more frequent than spontaneous catastrophe here,
    # precisely because the field edge terminates growth too.
    assert d["growth_termination_freq_per_min"] > d["catastrophe_freq_per_min"]


# --------------------------------------------------------------------------- #
# Presets and I/O
# --------------------------------------------------------------------------- #


def test_every_preset_simulates_and_is_documented():
    assert set(synth.PRESETS) == set(synth.PRESET_NOTES), "preset notes out of sync"
    for name in sorted(synth.PRESETS):
        mv, gt = synth.simulate_preset(name, n_frames=12)
        p = synth.PRESETS[name]
        assert mv.frames.shape == (12, p.height_px, p.width_px), name
        assert len(gt.points) > 0, f"preset {name} produced no comets"
        assert gt.n_tracks > 0, name
        assert np.isfinite(mv.frames).all(), name
    try:
        synth.simulate_preset("does_not_exist")
    except KeyError:
        pass
    else:
        raise AssertionError("accepted an unknown preset name")


def test_preset_params_are_independent_copies():
    a = synth.preset_params("easy")
    a.n_frames = 999
    assert synth.PRESETS["easy"].n_frames != 999, "preset dict was mutated"


def test_write_movie_carries_the_calibration_in_the_tiff():
    """A synthetic movie doubles as a fixture for io.py's metadata reader."""
    import tifffile

    mv, _gt = synth.simulate(
        n_frames=5, height_px=48, width_px=64, pixel_size_um=0.1075,
        frame_interval_s=2.5, seed=901,
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = synth.write_movie(mv, Path(tmp) / "movie.tif")
        assert path.exists() and path.stat().st_size > 1000
        with tifffile.TiffFile(path) as tf:
            arr = tf.asarray()
            assert arr.shape == (5, 48, 64)
            assert arr.dtype == np.uint16
            assert tf.is_imagej
            meta = tf.imagej_metadata
            assert meta["unit"] == "um"
            assert abs(meta["finterval"] - 2.5) < 1e-6
            tags = tf.pages[0].tags
            num, den = tags["XResolution"].value
            assert abs(num / den - 1.0 / 0.1075) < 1e-3
        # Pixel values survive the round trip.
        assert abs(float(arr.max()) - float(np.rint(mv.frames.max()))) < 1.0


def test_write_movie_replaces_link_leaves_without_touching_their_targets(tmp_path):
    """Direct API writes must not corrupt unrelated symlink/hardlink targets."""
    mv, _gt = synth.simulate(
        n_frames=2, height_px=16, width_px=16, n_microtubules=0, seed=903
    )

    hardlink_victim = tmp_path / "hardlink-victim.bin"
    hardlink_victim.write_bytes(b"unrelated hardlink content")
    hardlink_destination = tmp_path / "movie-hardlink.tif"
    os.link(hardlink_victim, hardlink_destination)
    synth.write_movie(mv, hardlink_destination)
    assert hardlink_victim.read_bytes() == b"unrelated hardlink content"
    assert hardlink_destination.stat().st_ino != hardlink_victim.stat().st_ino

    symlink_victim = tmp_path / "symlink-victim.bin"
    symlink_victim.write_bytes(b"unrelated symlink content")
    symlink_destination = tmp_path / "movie-symlink.tif"
    symlink_destination.symlink_to(symlink_victim)
    synth.write_movie(mv, symlink_destination)
    assert symlink_victim.read_bytes() == b"unrelated symlink content"
    assert not symlink_destination.is_symlink()


def test_simulate_tracks_only_rejects_an_impossible_movie_shape():
    """The fast simulator must obey the same source bounds as pixel simulation."""
    with pytest.raises(ValueError, match="at least 1 frame"):
        synth.simulate_tracks_only(
            n_frames=0,
            height_px=4,
            width_px=4,
            n_microtubules=0,
        )


def test_every_shipped_preset_passes_the_common_parameter_preflight():
    for name in synth.PRESETS:
        params = synth.preset_params(name)
        assert synth._resolve_params(params, {}) is params


def test_simulator_rejects_malformed_scientific_controls_before_drawing():
    base = {
        "n_frames": 2,
        "height_px": 8,
        "width_px": 8,
        "n_microtubules": 0,
    }
    invalid = (
        ("n_frames", 1.5),
        ("n_microtubules", -1),
        ("n_microtubules", 1.5),
        ("seed", True),
        ("snr", float("nan")),
        ("snr", 0),
        ("growth_rate_um_min", -2),
        ("catastrophe_freq_per_min", -1),
        ("drift_px_per_frame", (0, float("inf"))),
        ("boundary_catastrophe", "yes"),
        ("dtype", "object"),
    )
    for field, value in invalid:
        try:
            synth.simulate(**{**base, field: value})
        except ValueError as exc:
            assert field in str(exc) or "movie" in str(exc)
        else:
            raise AssertionError(f"accepted {field}={value!r}")


def test_groundtruth_json_round_trip():
    _mv, gt = synth.simulate(
        n_frames=25, height_px=128, width_px=128, n_microtubules=6,
        pause_freq_per_min=0.5, seed=902,
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = synth.write_groundtruth(gt, Path(tmp) / "gt.json")
        back = synth.read_groundtruth(path)
        assert back.seed == gt.seed
        assert back.source.n_frames == gt.source.n_frames
        assert abs(back.calib.pixel_size_um - gt.calib.pixel_size_um) < 1e-12
        assert len(back.points) == len(gt.points)
        assert back.n_tracks == gt.n_tracks
        for col in ("y_px", "x_px", "tip_y_px", "length_um"):
            assert np.allclose(
                back.points.sort_values(["track_id", "frame"])[col].to_numpy(),
                gt.points.sort_values(["track_id", "frame"])[col].to_numpy(),
            ), col
        # The per-microtubule dynamics trace survives, pauses and shrinks too.
        assert set(back.segments["kind"]) == set(gt.segments["kind"])
        assert len(back.segments) == len(gt.segments)

        bad = Path(tmp) / "bad.json"
        bad.write_text('{"schema": "mtrack.groundtruth.v99", "tracks": []}')
        try:
            synth.read_groundtruth(bad)
        except ValueError as exc:
            assert "v99" in str(exc) or "groundtruth" in str(exc)
        else:
            raise AssertionError("an unknown schema version was accepted")


def test_groundtruth_writer_maps_empty_population_metrics_to_json_null(tmp_path):
    """No shrink events is valid evidence, not a strict-JSON write failure."""
    _movie, gt = synth.simulate(
        n_frames=4,
        height_px=32,
        width_px=32,
        n_microtubules=0,
        catastrophe_freq_per_min=0.0,
        pause_freq_per_min=0.0,
        seed=1,
    )
    shrink = gt.params["truth_dynamics"]["shrink_rate_um_min"]
    assert math.isnan(shrink["mean"])

    path = synth.write_groundtruth(gt, tmp_path / "no-shrink.json")
    text = path.read_text()
    document = json.loads(text)

    assert "NaN" not in text and "Infinity" not in text
    assert document["params"]["truth_dynamics"]["shrink_rate_um_min"] == {
        "mean": None,
        "sd": None,
        "median": None,
        "n": 0,
    }


def test_simulator_groundtruth_reader_rejects_malformed_extra_measurements(tmp_path):
    _movie, gt = synth.simulate(
        n_frames=8,
        height_px=64,
        width_px=64,
        n_microtubules=2,
        seed=904,
    )
    path = synth.write_groundtruth(gt, tmp_path / "simulated.json")
    document = json.loads(path.read_text())
    point = next(
        point
        for track in document["tracks"]
        for point in track["points"]
    )

    numeric_string = deepcopy(document)
    next(
        point
        for track in numeric_string["tracks"]
        for point in track["points"]
    )["tip_y_px"] = "1.25"
    (tmp_path / "numeric-string.json").write_text(json.dumps(numeric_string))
    with pytest.raises(ValueError, match="tip_y_px.*finite number"):
        synth.read_groundtruth(tmp_path / "numeric-string.json")

    partial = deepcopy(document)
    partial_point = next(
        candidate
        for track in partial["tracks"]
        for candidate in track["points"]
    )
    del partial_point["tip_x_px"]
    (tmp_path / "partial.json").write_text(json.dumps(partial))
    with pytest.raises(ValueError, match="missing simulator field 'tip_x_px'"):
        synth.read_groundtruth(tmp_path / "partial.json")

    assert "tip_y_px" in point  # the untouched valid fixture remains complete


def test_write_groundtruth_preserves_existing_file_on_serialisation_failure(tmp_path):
    _movie, gt = synth.simulate(
        n_frames=5,
        height_px=64,
        width_px=64,
        n_microtubules=1,
        seed=17,
    )
    destination = tmp_path / "gt.json"
    destination.write_text("existing ground truth")
    gt.params["unsupported"] = object()

    with pytest.raises(TypeError, match="not JSON-serialisable"):
        synth.write_groundtruth(gt, destination)

    assert destination.read_text() == "existing ground truth"


def test_ground_truth_tracks_are_one_growth_episode_each():
    """One comet track per growth episode, contiguous, tagged with its MT."""
    _mv, gt = synth.simulate(
        n_frames=80, height_px=200, width_px=200, n_microtubules=8,
        catastrophe_freq_per_min=2.0, rescue_freq_per_min=2.0, seed=903,
    )
    assert gt.n_tracks > gt.points["mt_id"].nunique(), (
        "no microtubule went through more than one growth episode; the test is "
        "not exercising the distinction"
    )
    for tid, g in gt.points.groupby("track_id"):
        f = np.sort(g["frame"].to_numpy())
        assert np.array_equal(f, np.arange(f[0], f[0] + len(f))), (
            f"comet track {tid} has a frame gap: {f}"
        )
        assert g["mt_id"].nunique() == 1
        assert g["episode_index"].nunique() == 1
    # The cross-reference in the segment table agrees.
    growth = gt.segments[gt.segments["comet_track_id"] >= 0]
    assert (growth["kind"] == "growth").all()
    assert set(growth["comet_track_id"]) <= set(gt.points["track_id"])


def test_kymograph_shows_growth_streaks():
    mv, gt = synth.simulate(
        n_frames=60, height_px=200, width_px=200, n_microtubules=4,
        snr=20.0, max_length_um=10.0, curvature_rad_per_um=0.0, seed=904,
    )
    mt_id = int(gt.points["mt_id"].iloc[0])
    kym, span = synth.kymograph(mv, gt, mt_id, n_samples=128)
    assert kym.shape == (60, 128)
    assert span > 0
    # The comet is brighter than the background somewhere in most growth frames.
    bg = float(np.median(kym))
    growth_frames = sorted(
        set(gt.points[gt.points["mt_id"] == mt_id]["frame"].tolist())
    )
    bright = [f for f in growth_frames if kym[f].max() > bg * 1.2]
    assert len(bright) > 0.7 * len(growth_frames), (
        f"only {len(bright)}/{len(growth_frames)} growth frames show a comet"
    )
    try:
        synth.kymograph(mv, gt, 99999)
    except ValueError:
        pass
    else:
        raise AssertionError("kymograph accepted a nonexistent microtubule")


def test_params_are_json_serialisable():
    import json

    _mv, gt = synth.simulate(n_frames=6, height_px=64, width_px=64, seed=905)
    txt = json.dumps(gt.params, allow_nan=False, default=synth._json_default)
    assert "truth_dynamics" in txt
    assert gt.params["gt_position"] == "peak"
    assert gt.params["psf_sigma_px_resolved"] > 0


# --------------------------------------------------------------------------- #
# Runner for environments without pytest
# --------------------------------------------------------------------------- #


def _main() -> int:
    import time
    import traceback

    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failed = []
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            print(f"PASS  {name}  ({time.time() - t0:.2f}s)")
        except Exception:
            print(f"FAIL  {name}  ({time.time() - t0:.2f}s)")
            traceback.print_exc()
            failed.append(name)
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed")
    if failed:
        print("failed: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())

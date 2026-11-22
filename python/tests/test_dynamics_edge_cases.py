"""Dynamics regressions with exact phases and distinct curation populations."""

from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

from mtrack import curation, dynamics, io, link, qc, synth, trust
from mtrack.types import Calibration, Result, SourceMeta


CAL = Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user")


def _points(signal, *, track_id=0, frames=None):
    n = len(signal)
    return pd.DataFrame({
        "track_id": np.full(n, track_id, dtype=int),
        "frame": np.arange(n) if frames is None else frames,
        "y_px": np.full(n, 50.0 + 30 * track_id),
        "x_px": 50.0 + np.asarray(signal) / CAL.pixel_size_um,
        "gap": np.zeros(n, dtype=bool),
        "det_id": np.arange(n) + 1000 * track_id,
    })


def _result(points, **kwargs):
    segments = dynamics.segment_tracks(points, CAL, **kwargs)
    stats = link.track_statistics(points, CAL)
    source = SourceMeta(n_frames=int(points.frame.max()) + 10,
                        height_px=256, width_px=1024)
    result = Result(
        source=source, calib=CAL, points=points, track_stats=stats,
        segments=segments,
        summary=dynamics.compute_summary(points, stats, segments, CAL,
                                         n_frames=source.n_frames),
        params={"dynamics": dynamics.dynamics_metadata(segments),
                "link": {"max_distance_px": 20, "min_track_length_frames": 4}},
    )
    result.detections = points.drop(columns=["gap", "track_id"]).assign(
        snr=20.0, intensity=200.0)
    result.qc = qc.assess(result, drift_corrected=True)
    return result


def _growth_blockers(block):
    """The codes that withhold the growth rate.

    These fixtures hold one or two growth segments, under
    ``trust.GROWTH_MIN_SEGMENTS``, so ``few_tracks`` withholds each of them on
    the count alone. What a test checks is what the reversal rule adds.
    """
    return [reason["code"] for reason in block["growth_rate"]["blocking"]]


def test_rejected_track_cannot_supply_pooled_backward_gap_events():
    retained = _points(np.arange(16) * 0.5)
    rejected = _points(np.r_[np.arange(5) * 0.5, 1 + np.arange(9) * 0.5],
                       track_id=1, frames=np.r_[np.arange(5), np.arange(7, 16)])
    result = _result(pd.concat([retained, rejected], ignore_index=True),
                     comet_mode=True, noise_sigma_um=0.02)
    original_attrs = deepcopy(result.segments.attrs)
    assert original_attrs["mtrack_dynamics"]["n_backward_gaps"] == 1
    assert result.summary["catastrophe_freq_per_min"]["backgap_linked_reappearance_rate"] > 0
    edit = curation.reject_tracks(result, curation.new_curation(result), [1])
    for drop in (False, True):
        curated = curation.apply_curation(result, edit.document, drop_rejected=drop)
        assert curated.summary["n_tracks_analysed"] == 1
        cat = curated.summary["dynamics"]["catastrophe"]
        assert cat["n_backward_gaps"] is None
        assert cat["n_forward_gaps"] is None
        assert curated.summary["catastrophe_freq_per_min"]["backgap_linked_reappearance_rate"] is None
        assert curated.summary["catastrophe_freq_per_um"]["backgap_linked_reappearance_rate"] is None
        assert cat["n_tracks_ending_in_growth"] == 1
        assert result.segments.attrs == original_attrs
        reopened = curation.apply_curation(curated, curation.new_curation(curated))
        assert reopened.summary["catastrophe_freq_per_min"]["backgap_linked_reappearance_rate"] is None
    # Saved or imported segments can retain metadata only in params.dynamics.
    result.segments.attrs = {}
    curated = curation.apply_curation(result, edit.document)
    assert curated.summary["dynamics"]["catastrophe"]["n_backward_gaps"] is None
    assert result.params["dynamics"]["n_backward_gaps"] == 1
    fresh = _result(retained, comet_mode=True, noise_sigma_um=0.02)
    assert fresh.summary["catastrophe_freq_per_min"]["backgap_linked_reappearance_rate"] == 0


def test_zero_residual_mad_preserves_exact_growth_pause_and_shrink():
    points = _points(np.r_[0, np.cumsum(np.repeat([0.5, 0, -1.0], 4))])
    result = _result(points, growth_direction_yx=(0, 1))
    assert dynamics.dynamics_metadata(result.segments)["noise_sigma_um"] == pytest.approx(0.002)
    assert list(result.segments.kind) == ["growth", "pause", "shrink"]
    assert result.summary["growth_rate_um_min"]["median"] == pytest.approx(15)
    assert result.summary["shrink_rate_um_min"]["median"] == pytest.approx(30)
    assert result.summary["catastrophe_freq_per_min"]["point"] == pytest.approx(7.5)
    assert result.summary["percent_time"]["pause"] == pytest.approx(100 / 3)
    # Two-point tracks still use the first-difference fallback (three steps pooled).
    signals = [(np.array([0, 1]), np.array([0.0, step])) for step in (0.2, 0.7, 1.5)]
    assert dynamics._pooled_noise_sigma(signals) == pytest.approx(1.4826 * 0.5 / np.sqrt(2))
    # A long noisy trace must retain its known localisation scale. Treating
    # every long trace as exact would pass the zero-MAD and short controls.
    noisy = np.arange(100) * 0.5 + np.random.default_rng(19).normal(0, 0.08, 100)
    control = _result(_points(noisy), growth_direction_yx=(0, 1))
    assert 0.04 < dynamics.dynamics_metadata(control.segments)["noise_sigma_um"] < 0.12
    assert control.summary["growth_rate_um_min"]["median"] == pytest.approx(15, abs=0.2)


def _collapsed_lengths(seed=3):
    params = synth.SimParams(
        n_frames=100, n_microtubules=1, pixel_size_um=0.1, frame_interval_s=2,
        growth_rate_um_min=15, growth_rate_sd_um_min=0,
        shrink_rate_um_min=30, shrink_rate_sd_um_min=0,
        boundary_catastrophe=False, max_length_um=100,
        catastrophe_freq_per_min=2, rescue_freq_per_min=2,
    )
    mt = synth._build_microtubules(params, np.random.default_rng(seed))[0]
    lengths = np.array([mt.episode_at(t).length_at(t) for t in np.arange(100) * 2])
    return lengths


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_lost_reversals_inside_growth_fit_withhold_its_rate(cap):
    lengths = _collapsed_lengths()
    result = _result(_points(lengths), growth_direction_yx=(0, 1),
                     noise_sigma_um=0.02, max_segments=cap)
    assert result.qc["dynamics_unresolved_direction_reversals"] == 6
    assert result.summary["growth_rate_um_min"]["median"] == pytest.approx(0.7504851016227937)
    assert result.qc["trust"]["growth_rate"]["status"] == "withheld"
    assert "catastrophe_sampling_collapse" in {
        reason["code"] for reason in result.qc["trust"]["growth_rate"]["blocking"]}
    assert result.qc["trust"]["event_rates"]["status"] == "withheld"
    assert result.summary["dynamics"]["phase_sampling_resolution"]["growth_rate_contains_unresolved_reversals"] is True
    # Reversals inside a separate shrink fit cannot invalidate clean growth.
    mixed = pd.concat([_points(np.arange(100) * 0.5),
                       _points(-lengths, track_id=1)], ignore_index=True)
    control = _result(mixed, growth_direction_yx=(0, 1),
                      noise_sigma_um=0.02, max_segments=cap)
    assert control.qc["dynamics_unresolved_direction_reversals"] == 6
    assert control.qc["trust"]["event_rates"]["status"] == "withheld"
    assert _growth_blockers(control.qc["trust"]) == ["few_tracks"]
    assert control.summary["growth_rate_um_min"]["median"] == pytest.approx(15)
    assert control.summary["dynamics"]["phase_sampling_resolution"]["growth_rate_contains_unresolved_reversals"] is False


@pytest.mark.parametrize("seed,cap,contaminated", [(4, 2, True), (2, 3, True), (1, 2, False)])
def test_lost_reversals_inside_multiple_retained_growth_phases(seed, cap, contaminated):
    result = _result(_points(_collapsed_lengths(seed)), growth_direction_yx=(0, 1),
                     noise_sigma_um=0.02, max_segments=cap)
    assert len(result.segments) == cap
    diagnostic = result.summary["dynamics"]["phase_sampling_resolution"]
    assert diagnostic["sampling_collapse_suspected"] is True
    assert diagnostic["growth_rate_contains_unresolved_reversals"] is contaminated
    assert diagnostic["n_growth_segments"] == int((result.segments.kind == "growth").sum())
    assert (diagnostic["n_growth_segments_with_unresolved_reversals"] > 0) is contaminated
    blockers = _growth_blockers(result.qc["trust"])
    if contaminated:
        assert "catastrophe_sampling_collapse" in blockers
    else:
        assert blockers == ["few_tracks"]
    if contaminated:
        assert result.summary["growth_rate_um_min"]["median"] != pytest.approx(15)
    else:
        assert result.summary["growth_rate_um_min"]["median"] == pytest.approx(15)


@pytest.mark.parametrize("uneven", [False, True])
@pytest.mark.parametrize("origin", [100_000_000, 2**52])
def test_large_frame_origin_preserves_rates_boundaries_and_phase_shares(uneven, origin):
    rng = np.random.default_rng(18)
    lengths = rng.integers(3, 18, 5)
    signal = np.r_[0, np.cumsum(np.repeat([0.5, 0, -1, 0, 0.5], lengths))]
    signal += rng.normal(0, 0.02, signal.size)
    frames = (np.r_[0, np.cumsum(np.random.default_rng(8).integers(1, 4, signal.size - 1))]
              if uneven else np.arange(signal.size))
    base = _result(_points(signal, frames=frames), growth_direction_yx=(0, 1), noise_sigma_um=0.02)
    shifted = _result(_points(signal, frames=frames + origin),
                      growth_direction_yx=(0, 1), noise_sigma_um=0.02)
    assert shifted.summary["shrink_rate_um_min"]["median"] == pytest.approx(
        base.summary["shrink_rate_um_min"]["median"], rel=1e-12)
    assert shifted.summary["percent_time"] == base.summary["percent_time"]
    restored = shifted.segments.copy()
    restored[["start_frame", "end_frame"]] -= origin
    pd.testing.assert_frame_equal(restored, base.segments, rtol=1e-12, atol=1e-12)


def test_zero_slope_is_pause_when_all_pause_thresholds_are_zero():
    result = _result(_points(np.zeros(20)), pause_speed_um_min=0,
                     min_displacement_um=0, n_sigma_pause=0)
    assert list(result.segments.kind) == ["pause"]
    assert not result.segments.backward.any()
    shares = result.summary["percent_time"]
    assert {key: shares[key] for key in ("growth", "pause", "shrink", "basis")} == {
        "growth": 0.0, "pause": 100.0, "shrink": 0.0,
        "basis": "segmented_track_time"}
    assert result.summary["shrink_rate_um_min"] is None
    assert result.summary["rescue_freq_per_min"] is None
    assert result.summary["dynamics"]["rescue"]["shrink_time_min"] == 0
    assert "95% bound" not in result.qc["trust"]["event_rates"]["line"]


@pytest.mark.parametrize("comet", [False, True])
@pytest.mark.parametrize("sign", [-1, 1])
def test_nonzero_motion_at_inclusive_pause_thresholds(comet, sign):
    # Exact equality must qualify, for the fixed speed floor, significance
    # floor and displacement floor independently as well as together.
    expected = ("growth", False) if sign > 0 else (("pause", True) if comet else ("shrink", False))
    for speed_floor, displacement_floor, se in ((15, 0, 0), (0, 1, 0), (0, 0, 7.5), (15, 1, 7.5)):
        kind, backward, _ = dynamics._classify(sign * 15, sign * 1, speed_floor,
                                               displacement_floor, comet, se, 2)
        assert (kind, backward) == expected
    assert dynamics._classify(sign * 14.9, sign * 1, 15, 0, comet)[:2] == ("pause", False)
    assert dynamics._classify(sign * 15, sign * 0.99, 0, 1, comet)[:2] == ("pause", False)


@pytest.mark.parametrize("drop", [False, True])
def test_rejecting_clean_track_preserves_collapsed_fit_noise_and_withholding(tmp_path, drop):
    points = pd.concat([_points(_collapsed_lengths()),
                        _points(np.arange(100) * 0.5, track_id=1)], ignore_index=True)
    result = _result(points, growth_direction_yx=(0, 1), noise_sigma_um=0.02, max_segments=2)
    assert result.qc["trust"]["growth_rate"]["status"] == "withheld"
    edit = curation.reject_tracks(result, curation.new_curation(result), [1])
    curated = curation.apply_curation(result, edit.document, drop_rejected=drop)
    path = tmp_path / "curated.json"
    io.write_result(curated, path)
    reread = io.read_result(path)
    again = curation.apply_curation(reread, curation.new_curation(reread))
    for scoped in (curated, again):
        diagnostic = scoped.summary["dynamics"]["phase_sampling_resolution"]
        assert diagnostic["growth_rate_contains_unresolved_reversals"] is True
        assert diagnostic["unresolved_direction_reversals"] == 6
        assert scoped.summary["growth_rate_um_min"]["median"] == pytest.approx(0.7504851, abs=2e-6)
        assert scoped.qc["trust"]["growth_rate"]["status"] == "withheld"
        assert scoped.params["dynamics"]["noise_sigma_um"] == 0.02
        assert scoped.summary["dynamics"]["noise_sigma_um"] == 0.02


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_comet_growth_with_lost_reversals_is_withheld_without_blocking_events(cap):
    steps = np.full(99, 0.5)
    steps[20:22] = -1
    steps[60:62] = -1
    result = _result(_points(np.r_[0, np.cumsum(steps)]), growth_direction_yx=(0, 1),
                     noise_sigma_um=0.02, max_segments=cap, comet_mode=True)
    diagnostic = result.summary["dynamics"]["phase_sampling_resolution"]
    assert diagnostic["unresolved_direction_reversals"] == 4
    assert diagnostic["growth_rate_contains_unresolved_reversals"] is True
    assert diagnostic["n_growth_segments_with_unresolved_reversals"] == 1
    assert diagnostic["n_growth_segments"] == 1
    assert result.summary["growth_rate_um_min"]["median"] == pytest.approx(12.8100810081)
    assert result.qc["trust"]["growth_rate"]["status"] == "withheld"
    assert result.qc["trust"]["event_rates"]["status"] == "usable_with_caveats"


@pytest.mark.parametrize("legacy", [False, True])
def test_neuron_like_comet_population_tolerates_a_few_zigzag_fits(tmp_path, legacy):
    # Short tracks use the default segmentation. Three contain a backward
    # step and two unresolved reversals each; 97 grow at exactly 15 um/min.
    zigzag = np.r_[0, np.cumsum([0.5, 0.5, -0.6, 0.5, 0.5])]
    points = pd.concat([
        _points(zigzag if tid < 3 else np.arange(6) * 0.5, track_id=tid).assign(
            y_px=15 + (tid % 6) * 40,
            x_px=lambda group: group.x_px + (tid // 6) * 35)
        for tid in range(100)
    ], ignore_index=True)
    result = _result(points, comet_mode=True)
    diagnostic = result.summary["dynamics"]["phase_sampling_resolution"]
    assert diagnostic["unresolved_direction_reversals"] == 6
    assert diagnostic["growth_rate_contains_unresolved_reversals"] is True
    assert diagnostic["n_growth_segments_with_unresolved_reversals"] == 3
    assert diagnostic["n_growth_segments"] == 100
    assert result.summary["growth_rate_um_min"]["median"] == pytest.approx(15)
    assert result.summary["growth_rate_um_min"]["n"] == 100
    if legacy:
        # Earlier today: the old revision cached a refusal and saved only the
        # boolean. Reassess its saved geometry without mutating its claims.
        diagnostic.pop("n_growth_segments_with_unresolved_reversals")
        diagnostic.pop("n_growth_segments")
        result.qc["trust_rules_revision"] = 4
        result.qc["trust"]["growth_rate"].update(
            status="withheld", line="Growth rate withheld: unresolved direction changes.",
            blocking=[{"code": "catastrophe_sampling_collapse", "source": "measurement",
                       "reason": "Unresolved direction changes inside fitted growth segments."}],
            caveats=[])
        path = tmp_path / "boolean-only.json"
        io.write_result(result, path)
        result = io.read_result(path)
    before = deepcopy(result.summary)
    growth = trust.trust_for_result(result)["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert growth["blocking"] == []
    caveats = [reason for reason in growth["caveats"]
               if reason["code"] == "catastrophe_sampling_collapse"]
    # The three fits are listed, and leaving them out keeps the median at 15:
    # a measured shift of 0, inside the expected error, so no caveat.
    assert caveats == []
    assert diagnostic is not None
    assert result.summary == before


@pytest.mark.parametrize("collapsed_growth", [False, True])
@pytest.mark.parametrize("available", ["all", "no_points", "no_segments", "no_noise"])
@pytest.mark.parametrize("boolean_only", [False, True])
def test_legacy_collapse_rebuilds_growth_diagnostic_or_withholds(tmp_path, collapsed_growth, available, boolean_only):
    lengths = _collapsed_lengths()
    points = (_points(lengths) if collapsed_growth else
              pd.concat([_points(np.arange(100) * 0.5),
                         _points(40 - lengths, track_id=1)], ignore_index=True))
    result = _result(points, growth_direction_yx=(0, 1), noise_sigma_um=0.02, max_segments=2)
    diagnostic = result.summary["dynamics"]["phase_sampling_resolution"]
    if not boolean_only:
        diagnostic.pop("growth_rate_contains_unresolved_reversals")
    diagnostic.pop("n_growth_segments_with_unresolved_reversals", None)
    diagnostic.pop("n_growth_segments", None)
    result.qc["trust_rules_revision"] = 4 if boolean_only else 2
    result.flags = [flag for flag in result.flags if flag.code != "linking_too_permissive"]
    result.qc["flags"] = [flag for flag in result.qc["flags"]
                           if flag["code"] != "linking_too_permissive"]
    path = tmp_path / "legacy.json"
    io.write_result(result, path)
    legacy = io.read_result(path)
    if available == "no_points":
        legacy.points = legacy.points.iloc[:0]
    elif available == "no_segments":
        legacy.segments = legacy.segments.iloc[:0]
    elif available == "no_noise":
        legacy.segments.attrs = {}
        legacy.params["dynamics"].pop("noise_sigma_um")
    before = deepcopy(legacy.summary)
    block = trust.trust_for_result(legacy)
    assert block["growth_rate"]["status"] == "withheld"
    if collapsed_growth or available != "all":
        assert "catastrophe_sampling_collapse" in _growth_blockers(block)
    else:
        assert _growth_blockers(block) == ["few_tracks"]
    assert legacy.summary == before
    # The summary-only entry point has no saved points to reconstruct from.
    assert trust.assess_trust(legacy.qc, legacy.summary, legacy.flags,
                              calib=legacy.calib, params=legacy.params)["growth_rate"]["status"] == "withheld"


def test_resolved_boundary_on_clean_track_does_not_inherit_other_tracks_reversals():
    frames = np.arange(30)
    cross = 10.6
    clean = _points(60 + np.where(frames <= cross, frames * 0.5,
                                  cross * 0.5 - (frames - cross) * 2))
    alone = _result(clean, growth_direction_yx=(0, 1), noise_sigma_um=0.02, max_segments=2)
    mixed = _result(pd.concat([clean, _points(40 - _collapsed_lengths(), track_id=1)],
                              ignore_index=True), growth_direction_yx=(0, 1),
                    noise_sigma_um=0.02, max_segments=2)
    for result in (alone, mixed):
        growth = result.segments.query("kind == 'growth'")
        assert growth[["start_frame", "end_frame"]].values.tolist() == [[0, 11]]
        assert growth.r2.iloc[0] == pytest.approx(1)
        assert result.summary["growth_rate_um_min"]["median"] == pytest.approx(15)
        assert _growth_blockers(result.qc["trust"]) == ["few_tracks"]
    assert mixed.summary["dynamics"]["phase_sampling_resolution"]["unresolved_direction_reversals"] == 6
    assert mixed.qc["trust"]["event_rates"]["status"] == "withheld"


def test_reversal_in_shared_but_unfitted_sample_does_not_taint_growth():
    # Keep an unmatched reversal elsewhere on this same track, so a per-track
    # count guard alone cannot protect the resolved growth boundary at 10.
    frames = np.arange(35)
    signal = np.where(frames <= 10.6, frames * 0.5, 5.3 - (frames - 10.6) * 2)
    signal[25:27] += [3, 3]
    points = _points(signal)
    segments = dynamics.segment_tracks(points, CAL, growth_direction_yx=(0, 1),
                                       noise_sigma_um=0.02, max_segments=2)
    diagnostic = dynamics._phase_sampling_resolution(points, segments, CAL,
                    dynamics.dynamics_metadata(segments), 2)
    assert segments.kind.tolist() == ["growth", "shrink"]
    assert segments.end_frame.iloc[0] == 11
    assert diagnostic["sampling_collapse_suspected"] is True
    assert diagnostic["unresolved_direction_reversals"] == 2
    assert diagnostic["growth_rate_contains_unresolved_reversals"] is False

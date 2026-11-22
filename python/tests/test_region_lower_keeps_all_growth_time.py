"""With a region, comet `lower` divides by all growth time, not the band-trimmed time.

`lower` counts backward gaps: a comet vanishes and reappears behind itself, and
the track goes on. Nothing ends, so the reason for censoring endings near the
region boundary does not apply, and the exposure is all growth. Only `upper`,
which counts endings, drops the boundary band from its denominators.

The synthetic movies here have no backward gaps of their own, so a `lower`
assertion on them could not fail; each test sets the count to 4.
"""

from __future__ import annotations

import math

import copy

import pytest

from mtrack import cli, dynamics, synth


def _summary_with_four_backward_gaps(n_frames: int, **kwargs):
    movie, _truth = synth.simulate_preset("easy", n_frames=n_frames)
    result = cli.track(movie, roi=(40, 40, 120, 120))
    segments = result.segments.copy()
    segments.attrs = copy.deepcopy(result.segments.attrs)
    segments.attrs["mtrack_dynamics"]["n_backward_gaps"] = 4
    return dynamics.compute_summary(
        result.points, result.track_stats, segments, result.calib,
        comet_mode=True, n_frames=movie.n_frames, shape_yx=movie.shape_yx,
        analysis_region=result.params["roi"],
        **kwargs,
    )


def test_lower_uses_all_growth_time_and_length_with_a_region() -> None:
    out = _summary_with_four_backward_gaps(30)
    dyn, cat = out["dynamics"], out["dynamics"]["catastrophe"]
    # 19 growth intervals of 2 s in all, 8 of them in the boundary band.
    assert dyn["time_growth_min"] == pytest.approx(19 / 30)
    assert dyn["time_growth_for_fcat_min"] == pytest.approx(11 / 30)
    assert cat["n_events_lower"] == 4
    assert out["catastrophe_freq_per_min"]["lower"] == pytest.approx(120 / 19)
    assert out["catastrophe_freq_per_min"]["backgap_linked_reappearance_rate"] == pytest.approx(
        120 / 19
    )
    assert out["catastrophe_freq_per_um"]["lower"] == pytest.approx(4 / dyn["length_grown_um"])
    assert out["catastrophe_freq_per_um"]["backgap_linked_reappearance_rate"] == pytest.approx(
        4 / dyn["length_grown_um"]
    )
    assert cat["growth_time_lower_min"] == dyn["time_growth_min"]
    assert cat["growth_length_lower_um"] == dyn["length_grown_um"]


@pytest.mark.parametrize(
    "kwargs, band, window",
    [
        # Movie-end window off: 82 growth intervals of 2 s, 18 in the band.
        ({"max_gap_frames": 0}, 18, 0),
        # Default 2-frame window: 7 intervals lie after the cutoff (frame 37).
        # Two of the 18 band intervals are among them and leave once, with
        # the window, so the band keeps 16 and 59 intervals remain.
        ({}, 16, 7),
    ],
)
def test_upper_keeps_the_band_trimmed_exposure(kwargs, band, window) -> None:
    out = _summary_with_four_backward_gaps(40, **kwargs)
    dyn, cat = out["dynamics"], out["dynamics"]["catastrophe"]
    per_min, per_um = out["catastrophe_freq_per_min"], out["catastrophe_freq_per_um"]
    kept = 82 - band - window
    # One interior ending either way.
    assert cat["n_events_upper"] == 1
    assert cat["terminations"]["interior_cause_unknown"] == 1
    assert dyn["time_growth_min"] == pytest.approx(41 / 15)
    assert dyn["time_growth_region_boundary_band_min"] == pytest.approx(band / 30)
    assert dyn["time_growth_movie_end_window_min"] == pytest.approx(window / 30)
    assert cat["growth_time_min"] == pytest.approx(kept / 30)
    # The old events-over-growth-time figure keeps the band-trimmed exposure.
    legacy = cat["events_over_all_growth_time"]
    assert legacy["upper_per_min"] == pytest.approx(30 / kept)
    assert legacy["excluding_border_per_min"] == pytest.approx(30 / kept)
    # The reported rate is the left-truncated hazard over the risk set, which
    # leaves the same band and window and the intervals before qualifying.
    risk = cat["risk_set"]
    n_int = risk["intervals_at_risk_upper"]
    assert 0 < n_int <= kept + 1
    expected = -math.log1p(-1.0 / n_int) / 2.0 * 60.0
    assert per_min["upper"] == pytest.approx(expected)
    assert per_min["unexplained_termination_rate"] == pytest.approx(expected)
    assert per_um["upper"] == pytest.approx(
        expected * ((n_int - 1) * 2.0 / 60.0) / risk["length_at_risk_um"]
    )
    assert cat["growth_length_um"] < dyn["length_grown_um"]
    assert per_min["lower"] == pytest.approx(60 / 41)

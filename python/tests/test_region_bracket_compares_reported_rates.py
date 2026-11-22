"""`bracket_inverted` compares the comet rates as reported, not the event counts.

With a region in comet mode, `upper` divides by growth outside the boundary
band and `lower` by all growth, so a larger `lower` count can still give the
smaller `lower` rate. The flag must follow the reported numbers, in each unit.
Without a region the two denominators differ only by the movie-end gap window,
where `upper` censors endings and drops their exposure. With that window set to
0 they are equal and the flag is the count comparison, as it was before the
region change.

The synthetic movies have no backward gaps of their own, so each test sets the
count, and widens the boundary band to make the two denominators differ enough.
The band scenarios set `max_gap_frames=0` so that only the band separates the
denominators, as they were tuned to do; the last test covers the window.
"""

from __future__ import annotations

import copy
from functools import lru_cache

import pytest

from mtrack import cli, dynamics, synth


@lru_cache(maxsize=None)
def _tracked(n_frames: int, roi):
    movie, _truth = synth.simulate_preset("easy", n_frames=n_frames)
    return movie, cli.track(movie, roi=roi)


def _summary(
    n_frames: int, roi, n_backward_gaps: int, boundary_px=None, max_gap_frames=0
):
    movie, result = _tracked(n_frames, roi)
    segments = result.segments.copy()
    segments.attrs = copy.deepcopy(result.segments.attrs)
    segments.attrs["mtrack_dynamics"]["n_backward_gaps"] = n_backward_gaps
    region = copy.deepcopy(result.params.get("roi"))
    if boundary_px is not None:
        region["boundary_px"] = boundary_px
    return dynamics.compute_summary(
        result.points, result.track_stats, segments, result.calib,
        comet_mode=True, n_frames=movie.n_frames, shape_yx=movie.shape_yx,
        analysis_region=region,
        **({} if max_gap_frames is None else {"max_gap_frames": max_gap_frames}),
    )


def test_more_lower_events_but_a_smaller_lower_rate_is_not_inverted() -> None:
    out = _summary(60, (40, 40, 120, 120), 5, boundary_px=16.0)
    cat = out["dynamics"]["catastrophe"]
    per_min, per_um = out["catastrophe_freq_per_min"], out["catastrophe_freq_per_um"]
    # The counts are inverted; neither reported rate pair is.
    assert (cat["n_events_lower"], cat["n_events_upper"]) == (5, 3)
    assert per_min["lower"] < per_min["upper"]
    assert per_um["lower"] < per_um["upper"]
    assert cat["bracket_inverted"] is False
    assert cat["bracket_inverted_per_min"] is False
    assert cat["bracket_inverted_per_um"] is False


def test_units_that_disagree_report_each_and_flag_the_pair() -> None:
    # Tuned for the left-truncated termination rate (dynamics risk_set): at
    # this band the per-minute pair inverts and the per-length pair does not.
    out = _summary(40, (30, 30, 130, 130), 2, boundary_px=13.0)
    cat = out["dynamics"]["catastrophe"]
    per_min, per_um = out["catastrophe_freq_per_min"], out["catastrophe_freq_per_um"]
    assert per_min["lower"] > per_min["upper"]
    assert per_um["lower"] < per_um["upper"]
    assert cat["bracket_inverted_per_min"] is True
    assert cat["bracket_inverted_per_um"] is False
    # Either unit inverted is enough: the per-minute pair is not an interval.
    assert cat["bracket_inverted"] is True


@pytest.mark.parametrize("max_gap_frames", [0, None])
def test_a_null_upper_rate_cannot_be_inverted(max_gap_frames) -> None:
    # A band as wide as the region leaves `upper` no exposure: it is null in
    # both units, so there is no reported pair to compare. With the default
    # movie-end window the band and the window together censor every growth
    # interval, and the kept exposure must still be exactly zero.
    out = _summary(
        60, (40, 40, 120, 120), 5, boundary_px=60.0, max_gap_frames=max_gap_frames
    )
    cat = out["dynamics"]["catastrophe"]
    assert out["dynamics"]["time_growth_for_fcat_min"] == 0.0
    assert out["catastrophe_freq_per_min"]["upper"] is None
    assert out["catastrophe_freq_per_um"]["upper"] is None
    assert out["catastrophe_freq_per_min"]["lower"] is not None
    assert cat["n_events_lower"] > cat["n_events_upper"]
    assert cat["bracket_inverted_per_min"] is None
    assert cat["bracket_inverted_per_um"] is None
    assert cat["bracket_inverted"] is None


@pytest.mark.parametrize("n_backward_gaps", [0, 1, 2, 3, 6])
def test_without_a_region_the_flag_is_the_count_comparison(n_backward_gaps: int) -> None:
    out = _summary(40, None, n_backward_gaps, max_gap_frames=0)
    dyn, cat = out["dynamics"], out["dynamics"]["catastrophe"]
    assert dyn["time_growth_for_fcat_min"] == dyn["time_growth_min"]
    n_lo, n_hi = cat["n_events_lower"], cat["n_events_upper"]
    assert n_lo == n_backward_gaps
    assert cat["bracket_inverted"] is (n_lo > n_hi)
    assert cat["bracket_inverted_per_min"] is (n_lo > n_hi)
    assert cat["bracket_inverted_per_um"] is (n_lo > n_hi)


@pytest.mark.parametrize("n_backward_gaps", [0, 3, 9, 10, 12])
def test_without_a_region_the_movie_end_window_splits_the_denominators(
    n_backward_gaps: int,
) -> None:
    """With the default window the flag follows the reported rates.

    `upper` drops the growth after the movie-end cutoff and `lower` keeps it,
    so the two denominators differ by exactly that window's exposure, and a
    count tie is not an inverted pair.
    """
    out = _summary(40, None, n_backward_gaps, max_gap_frames=None)
    dyn, cat = out["dynamics"], out["dynamics"]["catastrophe"]
    assert cat["movie_end_window_frames"] == 2
    assert dyn["time_growth_movie_end_window_min"] > 0
    assert dyn["time_growth_for_fcat_min"] == pytest.approx(
        dyn["time_growth_min"] - dyn["time_growth_movie_end_window_min"]
    )
    assert cat["growth_time_lower_min"] == dyn["time_growth_min"]
    per_min, per_um = out["catastrophe_freq_per_min"], out["catastrophe_freq_per_um"]
    assert cat["n_events_lower"] == n_backward_gaps
    assert cat["bracket_inverted_per_min"] is (per_min["lower"] > per_min["upper"])
    assert cat["bracket_inverted_per_um"] is (per_um["lower"] > per_um["upper"])
    assert cat["bracket_inverted"] is bool(
        cat["bracket_inverted_per_min"] or cat["bracket_inverted_per_um"]
    )

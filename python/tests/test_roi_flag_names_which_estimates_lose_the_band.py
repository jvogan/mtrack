"""``roi_restricted`` says which catastrophe estimates lose the boundary band.

On a region run in comet mode, the growth time spent where an ending would be
censored leaves the denominators of the termination estimates only. The lower
estimate counts backward gaps, mid-track events, and divides by all growth
time (``catastrophe.growth_time_lower_min``). The message must say both.
"""

from __future__ import annotations

from mtrack import qc as Q

_REGION = {
    "fraction_of_field": 0.25,
    "area_px2": 6400.0,
    "n_polygons": 1,
    "n_tracks_ending_at_region_boundary": 5,
    "boundary_px": 5.0,
    "exit_extrapolation_frames": 1,
}


def test_the_band_leaves_only_the_termination_denominators() -> None:
    message = Q._roi_restricted_flag(_REGION, comet_mode=True, n_segments=4).message
    # The band leaves the termination exposure; the lower estimate keeps all
    # growth time.
    assert (
        "the termination estimates lose that band's growth time, the lower keeps it"
    ) in message
    assert "Cortex exclusion underestimates catastrophe" in message
    assert "their denominators" not in message


def test_no_band_sentence_without_comet_segments() -> None:
    message = Q._roi_restricted_flag(_REGION, comet_mode=True, n_segments=0).message
    assert "denominator" not in message

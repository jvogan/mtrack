"""The region boundary band leaves out endings the field-edge rule already counts.

A comet ending within ``border_px`` of the field edge is counted in ``upper``
by the field-edge rule, so the growth time that leads to it stays exposure. A
region that is the whole field, read by distance alone, has its boundary on
the field edge: every ending it would censor is a field-edge ending first, so
it must change nothing.
"""

from __future__ import annotations

from mtrack import cli, dynamics, synth
from mtrack.types import AnalysisRegion


def test_a_region_equal_to_the_field_changes_no_estimate() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=40)
    height, width = movie.shape_yx
    field = AnalysisRegion(
        polygons=(
            ((-0.5, -0.5), (-0.5, width - 0.5), (height - 0.5, width - 0.5), (height - 0.5, -0.5)),
        ),
        shapes=("rectangle",),
        exit_extrapolation_frames=0,
    )
    result = cli.track(movie)
    args = (result.points, result.track_stats, result.segments, result.calib)
    common = dict(comet_mode=True, n_frames=movie.n_frames, shape_yx=movie.shape_yx)
    whole = dynamics.compute_summary(*args, **common)
    region = dynamics.compute_summary(*args, **common, analysis_region=field.to_record())
    cat, ref = region["dynamics"]["catastrophe"], whole["dynamics"]["catastrophe"]
    # Not vacuous: comets do end at the field edge in this movie.
    assert ref["terminations"]["border"] > 0
    assert cat["terminations"]["region_boundary"] == 0
    assert cat["terminations"]["border"] == ref["terminations"]["border"]
    assert region["dynamics"]["time_growth_region_boundary_band_min"] == 0.0
    assert region["dynamics"]["length_grown_region_boundary_band_um"] == 0.0
    assert (
        region["dynamics"]["time_growth_for_fcat_min"]
        == whole["dynamics"]["time_growth_for_fcat_min"]
    )
    assert region["catastrophe_freq_per_min"]["upper"] == whole["catastrophe_freq_per_min"]["upper"]

"""One tracking call settles its own linking distance and measures the rate's sensitivity.

A withheld run names a distance to try, and following that advice by hand
took two to four more calls. :func:`mtrack.track` follows the
advice itself (``mtrack.check.settle_track``) and reaches the verdict that
chain reaches, in one call.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from mtrack import synth
from mtrack.cli import track
from mtrack.trust import trust_for_result


@pytest.fixture(scope="module")
def coarse_movie():
    # 15 µm/min at 4 s per frame: about 9 px per frame. Seed 3007's automatic
    # distance (24.6 px) joins neighbouring spots; 18.5 px passes.
    params = replace(synth.preset_params("realistic_tirf"), seed=3007, frame_interval_s=4.0)
    return synth.simulate(params)[0]


def test_the_search_moves_to_the_distance_the_advice_names_and_says_why(coarse_movie) -> None:
    result = track(coarse_movie)
    search = result.qc["linking_search"]
    assert search["outcome"] == "passed"
    assert len(search["tried_px"]) == 2
    assert search["first_reason"] == "linking_too_permissive"
    assert search["tried_px"][1] == pytest.approx(result.qc["linking_distance_px"])
    growth = trust_for_result(result)["growth_rate"]
    assert growth["status"] in ("usable", "usable_with_caveats")
    from mtrack.trust import _search_clause

    assert "set because 24.6 px joined neighbouring spots" in _search_clause(result.qc)
    # The line carries the clause unless a caveat fills its word budget: the clause is then
    # the detail trust._within_budget drops, and the record above keeps the reason.
    if not growth["caveats"]:
        assert "set because 24.6 px joined neighbouring spots" in growth["line"]


def test_the_settled_call_equals_a_plain_call_at_the_chosen_distance(coarse_movie) -> None:
    settled = track(coarse_movie)
    chosen = settled.qc["linking_search"]["chosen_px"]
    plain = track(coarse_movie, max_distance_px=chosen, _settings_search=False)
    assert settled.summary["growth_rate_um_min"]["median"] == pytest.approx(
        plain.summary["growth_rate_um_min"]["median"]
    )
    assert settled.summary["n_tracks"] == plain.summary["n_tracks"]


def test_the_linking_sensitivity_keeps_the_rate_the_search_moved_away_from(coarse_movie) -> None:
    result = track(coarse_movie)
    linking = result.qc["growth_sensitivity"]["linking"]
    first = result.qc["linking_search"]["tried_px"][0]
    start = linking["search_start"]
    assert start["distance_px"] == pytest.approx(first)
    # Its median is in the range whatever its own status was, but kept apart
    # from the re-runs: it is not another setting that gives a rate.
    assert start["median_um_min"] == pytest.approx(
        track(coarse_movie, max_distance_px=first, _settings_search=False)
        .summary["growth_rate_um_min"]["median"]
    )
    assert all(distance != pytest.approx(first) for distance in linking["distances_px"])


def test_a_distance_the_user_sets_is_kept() -> None:
    params = replace(synth.preset_params("realistic_tirf"), seed=3007, frame_interval_s=4.0)
    movie = synth.simulate(params)[0]
    result = track(movie, max_distance_px=24.0)
    assert "linking_search" not in result.qc
    assert result.qc["linking_distance_px"] == pytest.approx(24.0)
    assert "growth_sensitivity" in result.qc

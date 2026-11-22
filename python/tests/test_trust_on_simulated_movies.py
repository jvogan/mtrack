"""Exercise trust status on movies with known growth, shuffled frames, pure noise, fast
comets and slow comets. Use the smallest movies that distinguish these conditions.
"""

from __future__ import annotations

import numpy as np
import pytest

from mtrack import cli, synth, trust
from mtrack.validate import score

USABLE = ("usable", "usable_with_caveats")


def _truth(movie_truth) -> float:
    rates = np.asarray(movie_truth.params["truth_dynamics"]["growth_rates_um_min"], float)
    return float(np.median(rates[np.isfinite(rates)]))


def _error(result, truth: float) -> float:
    return result.summary["growth_rate_um_min"]["median"] / truth - 1.0


def _codes(result, quantity: str = "growth_rate") -> list[str]:
    return [r["code"] for r in result.qc["trust"][quantity]["blocking"]]


@pytest.fixture(scope="module")
def easy():
    return synth.simulate_preset("easy")


def test_a_movie_with_its_frames_shuffled_gives_no_usable_number(easy) -> None:
    movie, _truth_obj = easy
    frames = np.asarray(movie.frames)
    order = np.random.default_rng(0).permutation(len(frames))
    result = cli.track(frames[order], axes="TYX", pixel_size_um=0.107, frame_interval_s=2.0)
    block = result.qc["trust"]
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "withheld", block[quantity]["line"]
        assert "tracks_not_directed" in _codes(result, quantity)
    # No printed distance: the advice ends instead of sending the user round.
    assert trust.advised_linking_px(result.qc) is None
    assert "no distance" in block["growth_rate"]["line"]


def test_pure_noise_at_a_low_threshold_gives_no_usable_number() -> None:
    rng = np.random.default_rng(0)
    noise = (100 + rng.poisson(20, size=(40, 192, 192))
             + rng.normal(0, 3, size=(40, 192, 192))).clip(0, 65535).astype(np.uint16)
    result = cli.track(noise, axes="TYX", pixel_size_um=0.107, frame_interval_s=2.0,
                       threshold_snr=2.0)
    assert result.qc["n_tracks_analysed"] > 20, "the fixture must build tracks from noise"
    for quantity in trust.QUANTITIES:
        assert result.qc["trust"][quantity]["status"] not in USABLE


def test_fast_comets_cut_off_by_the_gate_are_withheld_and_the_advice_recovers_them() -> None:
    movie, truth_obj = synth.simulate_preset("easy", growth_rate_um_min=26.0)
    truth = _truth(truth_obj)
    cut = cli.track(movie, max_distance_px=5.0)
    assert _codes(cut)[0] == "linking_gate_truncates_growth"
    # Follow the printed distance until the rate is usable or the advice ends.
    result = cut
    for _ in range(4):
        distance = trust.advised_linking_px(result.qc)
        if distance is None:
            break
        result = cli.track(movie, max_distance_px=distance)
        if distance == 7.5:
            # 17% low here: the p99 tail guard must not clear it.
            assert "linking_gate_truncates_growth" in _codes(result), result.qc["p99_step_px"]
    status = result.qc["trust"]["growth_rate"]["status"]
    if status in USABLE:
        assert abs(_error(result, truth)) <= 0.10, (status, _error(result, truth))


def test_slow_comets_are_usable_at_automatic_settings_without_naming_an_assay() -> None:
    movie, truth_obj = synth.simulate_preset(
        "easy", growth_rate_um_min=2.0, growth_rate_sd_um_min=0.5, shrink_rate_um_min=20.0,
        catastrophe_freq_per_min=0.3, rescue_freq_per_min=0.1, frame_interval_s=2.0,
        n_frames=120, max_length_um=10.0,
    )
    result = cli.track(movie)
    growth = result.qc["trust"]["growth_rate"]
    assert growth["status"] in USABLE, growth["line"]
    assert abs(_error(result, _truth(truth_obj))) <= 0.05


def test_naming_a_slow_assay_does_not_clear_a_gate_that_cuts_comets_off(easy) -> None:
    movie, _truth_obj = easy
    for assay in ("unknown", "in_vitro_tubulin"):
        result = cli.track(movie, max_distance_px=4.5, assay=assay)
        assert _codes(result)[0] == "linking_gate_truncates_growth", assay


def test_a_spurious_drift_on_a_sparse_movie_does_not_withhold_an_exact_rate() -> None:
    movie, truth_obj = synth.simulate_preset(
        "easy", n_frames=20, seed=7, drift_px_per_frame=(0.0, 0.0), drift_random_walk_px=0.0
    )
    result = cli.track(movie)
    codes = [f.code for f in result.flags]
    assert "drift_uncorrected" in codes, "the fixture no longer shows a spurious drift"
    growth = result.qc["trust"]["growth_rate"]
    # The movie holds 7 growth segments, under trust.GROWTH_MIN_SEGMENTS, so
    # the count withholds the rate; the drift must add no blocking reason.
    assert result.summary["growth_rate_um_min"]["n"] < trust.GROWTH_MIN_SEGMENTS
    assert [r["code"] for r in growth["blocking"]] == ["few_tracks"], growth["line"]
    caveat = next(r for r in growth["caveats"] if r["code"] == "drift_uncorrected")
    assert "drift correction on" not in caveat["reason"]
    assert abs(_error(result, _truth(truth_obj))) <= 0.05
    assert "--correct-drift" not in cli._summarise(result)


@pytest.mark.parametrize("n_spots, drift", [(19, 0.7), (20, 0.7), (20, 0.49)])
def test_static_spots_on_a_drifting_stage_give_no_usable_rate(n_spots, drift) -> None:
    # cx-trust B1: no microtubule grows; every track is stage motion.
    movie, _truth_obj = synth.simulate_preset(
        "easy", n_frames=40, n_microtubules=0, n_static_puncta=n_spots,
        static_punctum_brightness_spread=0.0, drift_px_per_frame=(0.0, drift))
    result = cli.track(movie)
    assert result.qc["fraction_tracks_moving_with_drift"] >= 0.9
    for quantity in trust.QUANTITIES:
        assert result.qc["trust"][quantity]["status"] not in USABLE, quantity
        assert "motion_explained_by_drift" in _codes(result, quantity)


def test_a_run_without_qc_gives_no_usable_number(easy) -> None:
    # cx-trust B2: shuffled frames with QC off were called usable.
    movie, _truth_obj = easy
    frames = np.asarray(movie.frames)
    order = np.random.default_rng(0).permutation(len(frames))
    result = cli.track(frames[order], axes="TYX", pixel_size_um=0.107,
                       frame_interval_s=2.0, run_qc=False)
    assert result.qc["partial"] is True
    block = trust.trust_for_result(result)
    for quantity in trust.QUANTITIES:
        assert block[quantity]["status"] == "withheld", block[quantity]["line"]
        # Shuffled frames can also leave too few growth segments of the track
        # minimum (few_tracks); qc_not_run must be among the reasons either way.
        assert "qc_not_run" in [r["code"] for r in block[quantity]["blocking"]]
    text = cli._summarise(result)
    assert "re-run with QC on" in text and "compare cells and experiments" not in text


def test_uniform_speed_near_the_gate_is_not_called_truncated() -> None:
    # cx-trust S1: 15 µm/min with no spread at 6 px read -0.4% and was withheld.
    movie, truth_obj = synth.simulate_preset(
        "easy", growth_rate_um_min=15.0, growth_rate_sd_um_min=0.0)
    result = cli.track(movie, max_distance_px=6.0)
    assert "linking_gate_truncates_growth" not in _codes(result)
    assert result.qc["trust"]["growth_rate"]["status"] in USABLE
    assert abs(_error(result, _truth(truth_obj))) <= 0.02

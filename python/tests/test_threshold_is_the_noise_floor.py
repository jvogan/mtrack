"""The automatic threshold is the simulated-noise floor (docs/SCIENCE.md §5.5).

The first tests pin what the floor claims on input whose answer is known. The
rest tie numbers docs/SCIENCE.md prints to the code: each test computes the
quantity by the route the document names, reads the number from the document,
and compares the two at the precision printed. The range of the
``realistic_tirf`` slope over seeds 11-15 takes five runs and is not tied.
"""
from __future__ import annotations

import re
import warnings
from pathlib import Path

import numpy as np
import pytest

import mtrack
from mtrack import detect as D
from mtrack import validate
from mtrack.synth import preset_params, simulate
from mtrack.trust import trust_for_result
from mtrack.types import Calibration, Movie


def test_floor_keeps_noise_only_detections_to_about_one_per_frame():
    # What the rule claims: on white noise, detections at the chosen threshold
    # are about one per frame or fewer.
    rng = np.random.default_rng(11)
    frames = rng.normal(100.0, 10.0, (12, 256, 256)).astype(np.float32)
    movie = Movie(frames=frames, calib=Calibration())
    s = D.suggest_params(movie)
    assert s["threshold_snr"] == s["threshold_floor"]
    det = D.detect_spots(
        movie, sigma_px=s["sigma_px"], threshold_snr=s["threshold_snr"],
        min_separation_px=s["min_separation_px"], edge_margin_px=s["edge_margin_px"],
    )
    assert len(det) / movie.n_frames <= 1.0, len(det) / movie.n_frames
    # At 0.6 of the floor noise gets through by the dozen, so the fixture can
    # tell a working floor from a missing one.
    det_low = D.detect_spots(
        movie, sigma_px=s["sigma_px"], threshold_snr=0.6 * s["threshold_snr"],
        min_separation_px=s["min_separation_px"], edge_margin_px=s["edge_margin_px"],
    )
    assert len(det_low) / movie.n_frames > 3.0


def test_static_puncta_do_not_raise_the_threshold_off_the_comets():
    # The puncta recur in the same place every frame; the floor does not move
    # with them, so the threshold stays where the comets are kept.
    movie, _ = simulate(
        preset_params("realistic_tirf"), n_frames=24, seed=2,
        snr=6.0, n_microtubules=40, n_static_puncta=300,
    )
    s = D.suggest_params(movie)
    assert s["threshold_snr"] == s["threshold_floor"]
    assert s["threshold_snr"] < 6.0
    assert s["threshold_source"] == "null_floor"
    assert s["threshold_knee"] is None
    assert s["knee_found"] is True


def test_textured_background_takes_the_floor():
    movie, _ = simulate(
        preset_params("realistic_tirf"), n_frames=24, seed=2,
        snr=6.0, n_microtubules=40, background_texture=0.5,
    )
    s = D.suggest_params(movie)
    assert s["threshold_snr"] == s["threshold_floor"] < 6.0


def test_use_knee_false_records_that_nothing_was_measured():
    movie, _ = simulate(preset_params("easy"), n_frames=12, seed=3)
    on = D.suggest_params(movie)
    off = D.suggest_params(movie, use_knee=False)
    assert on["threshold_snr"] == off["threshold_snr"] == off["threshold_floor"]
    assert on["knee_found"] is True
    assert off["knee_found"] is False
    assert "use_knee=False" in off["note"]
    assert "was not used to choose" in on["note"]


def test_quantized_noise_is_not_reported_as_a_measured_floor():
    # Rounding noise with SD 0.2 to integers leaves over half the pixels at one
    # value: the raw MAD is zero, the floor's white-noise model does not hold,
    # and the floor admits hundreds of noise peaks per frame. The suggestion
    # must not call that a measured threshold.
    rng = np.random.default_rng(12)
    frames = np.round(rng.normal(100.0, 0.2, (8, 128, 128))).astype(np.float32)
    movie = Movie(frames=frames, calib=Calibration())
    s = D.suggest_params(movie)
    assert s["noise_raw"] == 0.0
    assert s["knee_found"] is False
    assert "bounds nothing" in s["note"]


SCIENCE = Path(__file__).resolve().parents[2] / "docs" / "SCIENCE.md"


def _science() -> str:
    return " ".join(SCIENCE.read_text(encoding="utf-8").split())


def _printed(pattern: str) -> tuple[str, ...]:
    """The groups of the one match of ``pattern`` in SCIENCE.md, whitespace folded."""
    matches = re.findall(pattern, _science())
    assert len(matches) == 1, f"{pattern!r} matches {len(matches)} times in {SCIENCE.name}"
    found = matches[0]
    return found if isinstance(found, tuple) else (found,)


def _as_printed(value: float, printed: str) -> str:
    """``value`` written with as many decimals as ``printed`` has."""
    decimals = len(printed.split(".")[1]) if "." in printed else 0
    return f"{value:.{decimals}f}"


def _track(movie):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return mtrack.track(movie, compute_hash=False)


def _simulate(preset: str, **overrides):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return simulate(preset_params(preset), **overrides)


def _detection_scores(result, truth):
    return validate.score(result.detections[["frame", "y_px", "x_px"]], truth)["detection"]


@pytest.fixture(scope="module")
def tirf():
    return _simulate("realistic_tirf")


def test_the_frames_analysed_move_the_floor_through_the_fitted_spot_size(tirf):
    printed = _printed(
        r"tracked at defaults, frames 0–29 and 30–59 of the movie "
        r"`mtrack synth --preset realistic_tirf` writes fit sigma ([0-9.]+) and "
        r"([0-9.]+) px and give floors of ([0-9.]+) and ([0-9.]+)\."
    )
    movie, _ = tirf
    first, second = (
        _track(Movie(frames=movie.frames[a:b], calib=movie.calib)).params["detect_suggestion"]
        for a, b in ((0, 30), (30, 60))
    )
    measured = (first["sigma_px"], second["sigma_px"], first["threshold_floor"], second["threshold_floor"])
    assert tuple(_as_printed(v, p) for v, p in zip(measured, printed)) == printed
    for s in (first, second):
        assert s["threshold_floor"] == round(max(3.0, 1.15 * s["null_peak_snr"]), 1)
        assert s["plausible_range"] == [s["threshold_floor"], round(1.5 * s["threshold_floor"], 1)]
    assert "`[T_floor, round(1.5 × T_floor, 1)]`" in _science()


PRESETS = ["crowded", "drifting", "realistic_tirf", "easy", "bleaching", "low_snr"]


def _slope_table() -> dict[str, tuple[str, str]]:
    text = SCIENCE.read_text(encoding="utf-8")
    start = text.index("| preset | log-log slope | track-point recall |")
    rows = {}
    for line in text[start:].splitlines()[2:]:
        if not line.startswith("|"):
            break
        found = re.fullmatch(r"\| `(\w+)` \| ([0-9.]+)(?: \([^)]*\))? \| ([0-9.]+) \|", line)
        assert found, line
        rows[found[1]] = (found[2], found[3])
    return rows


def test_the_slope_table_lists_the_six_presets():
    assert sorted(_slope_table()) == sorted(PRESETS)


@pytest.mark.parametrize("preset", PRESETS)
def test_each_slope_table_row_is_what_track_measures(preset):
    # The slope from mtrack.track at defaults; the recall of the track points.
    slope_printed, recall_printed = _slope_table()[preset]
    movie, truth = _simulate(preset)
    result = _track(movie)
    recall = validate.score(result, truth)["detection"]["recall"]
    assert _as_printed(result.qc["detection_count_log_slope"], slope_printed) == slope_printed
    assert _as_printed(recall, recall_printed) == recall_printed


def test_the_slope_tables_recall_is_the_track_points_and_says_so(tirf):
    tracked_printed, detected_printed = _printed(
        r"on `realistic_tirf` the track points score ([0-9.]+) and the raw detections ([0-9.]+)\."
    )
    movie, truth = tirf
    result = _track(movie)
    tracked = validate.score(result, truth)["detection"]["recall"]
    detected = _detection_scores(result, truth)["recall"]
    assert _as_printed(tracked, tracked_printed) == tracked_printed
    assert _as_printed(detected, detected_printed) == detected_printed


def _puncta(n_puncta: int, seed: int):
    return _simulate("realistic_tirf", n_frames=60, seed=seed, snr=6.0,
                     n_microtubules=40, n_static_puncta=n_puncta)


@pytest.fixture(scope="module")
def puncta_300_seed_1():
    movie, truth = _puncta(300, 1)
    return _track(movie), truth


CLUTTER = (
    r"On `realistic_tirf` \(60 frames, SNR 6, 40 microtubules, seed 1\) the automatic "
    r"threshold is ([0-9.]+) with 300, 600 or 1,500 static puncta added\. The detections' "
    r"precision against the comets is ([0-9.]+), ([0-9.]+) and ([0-9.]+), and the slope "
    r"([0-9.]+), ([0-9.]+) and ([0-9.]+); with 1,500 puncta recall also falls to ([0-9.]+)\. "
    r"The flag fires in none of the three\."
)


@pytest.mark.parametrize("which", [0, 1, 2], ids=["300", "600", "1500"])
def test_dense_static_clutter_flattens_the_slope_and_the_flag_stays_off(which, puncta_300_seed_1):
    printed = _printed(CLUTTER)
    n_puncta = (300, 600, 1500)[which]
    if n_puncta == 300:
        result, truth = puncta_300_seed_1
    else:
        movie, truth = _puncta(n_puncta, 1)
        result = _track(movie)
    scores = _detection_scores(result, truth)
    codes = [flag["code"] if isinstance(flag, dict) else flag for flag in result.qc.get("flags") or []]
    threshold = result.params["detect_suggestion"]["threshold_snr"]
    assert _as_printed(threshold, printed[0]) == printed[0]
    assert _as_printed(scores["precision"], printed[1 + which]) == printed[1 + which]
    assert _as_printed(result.qc["detection_count_log_slope"], printed[4 + which]) == printed[4 + which]
    if n_puncta == 1500:
        assert _as_printed(scores["recall"], printed[7]) == printed[7]
    assert "detection_count_threshold_dependent" not in codes


def test_static_puncta_keep_the_comets_and_the_rate_is_withheld(puncta_300_seed_1):
    precision_printed, low_1, low_2, n_1, n_2 = _printed(
        r"precision against the comets is ([0-9.]+), and the median growth rate reads "
        r"([0-9]+)% and ([0-9]+)% low, from ([0-9]+) and ([0-9]+) growth segments; "
        r"mtrack withholds both rates for too few tracks\."
    )
    movie_2, truth_2 = _puncta(300, 2)
    runs = [(*puncta_300_seed_1, low_1, n_1), (_track(movie_2), truth_2, low_2, n_2)]
    for result, truth, low, n in runs:
        biology = validate.score(result, truth)["biology"]
        growth = trust_for_result(result)["growth_rate"]
        assert _as_printed(_detection_scores(result, truth)["precision"], precision_printed) == precision_printed
        assert _as_printed(-100 * biology["growth_rate_median_rel_err"], low) == low
        assert str(biology["growth_rate_est"]["n"]) == n
        assert growth["status"] == "withheld"
        assert "few_tracks" in [reason["code"] for reason in growth["blocking"]]

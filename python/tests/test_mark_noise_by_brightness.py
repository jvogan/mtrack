"""The noise share of marks by brightness, and the growth line that states it."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mtrack import trust
from mtrack.detect import brightness_strata, mark_noise_by_brightness
from mtrack.types import Calibration, Movie, SourceMeta

from test_trust_rules import _SPEED_FLAG, CALIBRATED, GROWTH, _speed_summary


def _movie(n: int = 30, size: int = 128) -> Movie:
    rng = np.random.default_rng(0)
    frames = np.full((n, size, size), 100.0)
    # The cell is the right half, brightening from 1000 to 1400 across it.
    frames[:, :, size // 2:] = 1000.0 + 400.0 * np.linspace(0.0, 1.0, size // 2)
    frames += rng.normal(0.0, 1.0, frames.shape)
    return Movie(
        frames=frames.astype(np.float32),
        calib=Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="metadata",
                          pixel_size_source="metadata", frame_interval_source="metadata"),
        meta=SourceMeta(n_frames=n, height_px=size, width_px=size),
    )


def _marks(n: int, n_comets: int, n_noise: int, size: int = 128, seed: int = 1) -> pd.DataFrame:
    """Comets moving 1 px per frame down the bright part, and noise marks scattered in it."""
    rng = np.random.default_rng(seed)
    rows = []
    x0 = rng.uniform(3 * size / 4 + 6, size - 4, n_comets)
    y0 = rng.uniform(4, size / 2, n_comets)
    for t in range(n):
        for c in range(n_comets):
            rows.append((t, y0[c] + t, x0[c]))
        for _ in range(n_noise):
            rows.append((t, rng.uniform(4, size - 4), rng.uniform(3 * size / 4 + 6, size - 2)))
    return pd.DataFrame(rows, columns=["frame", "y_px", "x_px"])


def test_strata_follow_the_brightness() -> None:
    strata = brightness_strata(_movie())
    assert strata[64, 10] == 0
    assert strata[64, 70] == 1
    assert strata[64, 120] == 2


def test_half_noise_in_the_bright_part_is_bounded_near_half() -> None:
    record = mark_noise_by_brightness(_movie(), _marks(30, 6, 6), radius_px=2.0)
    bright = record["strata"]["bright"]
    assert bright["n_marks"] == 29 * 12
    # The comets always persist and the noise only by chance, so the bound sits
    # at the true share (0.5) or just above it.
    assert 0.5 <= bright["noise_share_at_most"] <= 0.62, bright
    assert record["strata"]["dark"]["noise_share_at_most"] is None


def test_comets_alone_are_bounded_near_zero_and_noise_alone_near_one() -> None:
    comets = mark_noise_by_brightness(_movie(), _marks(30, 8, 0), radius_px=2.0)
    noise = mark_noise_by_brightness(_movie(), _marks(30, 0, 8), radius_px=2.0)
    assert comets["strata"]["bright"]["noise_share_at_most"] <= 0.05
    assert noise["strata"]["bright"]["noise_share_at_most"] >= 0.9


def test_too_few_frames_or_no_radius_measures_nothing() -> None:
    for record in (
        mark_noise_by_brightness(_movie(n=3), _marks(3, 4, 4), radius_px=2.0),
        mark_noise_by_brightness(_movie(), _marks(30, 4, 4), radius_px=None),
        mark_noise_by_brightness(_movie(), _marks(30, 0, 0).iloc[:0], radius_px=2.0),
    ):
        assert record["strata"] == {"dark": None, "dim": None, "bright": None}


def _params(share: float | None, marks: int = 400) -> dict:
    return {"detect": {"noise_by_brightness": {"strata": {
        "dark": None, "dim": None,
        "bright": {"noise_share_at_most": share, "n_marks": marks},
    }}}}


def test_the_clause_names_the_share_and_the_growth_line_leaves_it_out() -> None:
    # The rate moves 2.5% without those marks, so the clause changes
    # no action on the growth line; the comet density row carries it.
    assert trust.mark_noise_clause(_params(0.284)) == "up to 28% of bright-region marks are noise"
    block = trust.assess_trust(CALIBRATED, GROWTH, [], params=_params(0.284))
    line = block["growth_rate"]["line"]
    assert "bright-region" not in line, line
    assert block["growth_rate"]["status"] == "usable"
    assert "bright-region" not in block["event_rates"]["line"]


def test_a_small_share_or_few_marks_or_no_record_states_nothing() -> None:
    for params in (_params(0.05), _params(0.5, marks=10), _params(None), {}, None):
        assert trust.mark_noise_clause(params) == ""


def test_a_withheld_line_leaves_it_out_too() -> None:
    qc = {**CALIBRATED, "comet_mode": True, "n_tracks_analysed": 30, "assay": "unknown",
          "expected_step_px_at_20um_min": 40.0 / 68.0}
    growth = trust.assess_trust(qc, _speed_summary(68.0), [_SPEED_FLAG], params=_params(0.4))["growth_rate"]
    assert growth["status"] == "withheld", growth
    assert "bright-region" not in growth["line"], growth["line"]


def test_padding_does_not_move_the_strata_of_recorded_pixels() -> None:
    """Padding moves no recorded pixel's stratum; filled with the median it moved 1393."""
    movie = _movie()
    frames = np.zeros((30, 168, 168), np.float32)
    frames[:, 20:148, 20:148] = movie.frames
    padded = Movie(frames=frames, calib=movie.calib,
                   meta=SourceMeta(n_frames=30, height_px=168, width_px=168))
    inner = brightness_strata(padded)
    assert (inner[:20] == -1).all() and (inner[:, :20] == -1).all()
    changed = int((brightness_strata(movie) != inner[20:148, 20:148]).sum())
    assert changed <= 0.02 * 128 * 128, changed


def test_objects_that_stay_put_for_part_of_the_movie_count_as_comets() -> None:
    """The bound is for frame-independent noise only."""
    rows = [(t, 20 if t < 15 else 100, 98 + 3 * k) for t in range(30) for k in range(8)]
    record = mark_noise_by_brightness(
        _movie(), pd.DataFrame(rows, columns=["frame", "y_px", "x_px"]), radius_px=2.0
    )
    assert record["strata"]["bright"]["noise_share_at_most"] < 0.1


def test_the_clause_gives_way_before_the_line_passes_its_word_budget() -> None:
    from test_trust_expected_error import _qc, _summary

    for status_qc, summary, flags in (
        (_qc(7.0), _summary(2.0), []),
        ({**CALIBRATED, "comet_mode": True, "n_tracks_analysed": 30, "assay": "unknown",
          "expected_step_px_at_20um_min": 40.0 / 68.0}, _speed_summary(68.0), [_SPEED_FLAG]),
    ):
        line = trust.assess_trust(status_qc, summary, flags, params=_params(0.4))["growth_rate"]["line"]
        assert len(line.split()) <= trust.LINE_MAX_WORDS, line

"""Preserve a supplied detector's per-spot score in the result, points CSV and column
guide. A higher score indicates more confidence for detectors such as Spotiflow.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import cli, synth
from mtrack.io import write_csv


@pytest.fixture(scope="module")
def runs():
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        own = cli.track(movie, run_qc=False)
        spots = own.detections[["frame", "y_px", "x_px"]].copy()
        spots["score"] = np.round(np.linspace(0.3, 0.99, len(spots)), 3)
        scored = cli.track(
            movie, detections=spots, detector={"name": "spotiflow"}, run_qc=False,
        )
    return own, spots, scored


def test_the_score_reaches_detections_and_points(runs):
    _own, spots, scored = runs
    assert "score" in scored.params["detect"]["columns_used"]
    assert "score" not in scored.params["detect"]["ignored_columns"]
    by_id = scored.detections.set_index("det_id")["score"]
    assert by_id.to_numpy().tolist() == spots["score"].tolist()
    observed = scored.points[~scored.points["gap"].astype(bool)]
    assert np.allclose(observed["score"], by_id.loc[observed["det_id"]].to_numpy())
    assert scored.points.loc[scored.points["gap"].astype(bool), "score"].isna().all()
    # No filtering by default: every supplied spot is a detection.
    assert len(scored.detections) == len(spots)


def test_the_score_survives_the_result_file(runs, tmp_path):
    _own, _spots, scored = runs
    restored = mtrack.read_result(mtrack.write_result(scored, tmp_path / "r.json"))
    pd.testing.assert_series_equal(
        restored.detections["score"], scored.detections["score"], check_names=False
    )
    pd.testing.assert_series_equal(
        restored.points["score"].reset_index(drop=True),
        scored.points["score"].reset_index(drop=True),
        check_names=False,
    )


def test_the_points_csv_and_its_guide_carry_the_score_only_when_supplied(runs, tmp_path):
    own, _spots, scored = runs
    write_csv(scored, tmp_path / "scored")
    points = pd.read_csv(tmp_path / "scored_points.csv", comment="#")
    assert list(points.columns)[-1] == "score"
    observed = points[~points["gap"]]
    assert observed["score"].notna().all()
    guide = (tmp_path / "scored_columns.txt").read_text()
    assert "score" in guide and "higher is more confident" in guide

    write_csv(own, tmp_path / "own")
    own_points = pd.read_csv(tmp_path / "own_points.csv", comment="#")
    assert "score" not in own_points.columns
    assert "score" not in (tmp_path / "own_columns.txt").read_text()


def test_a_score_keeps_every_digit_in_the_result_and_the_csv(tmp_path):
    # 0.123456741 and 0.123456749 both read 0.1235, and a
    # tiny score read 0, so a threshold between them could not be applied.
    from mtrack.io import read_result, write_result

    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        own = cli.track(movie, run_qc=False)
        spots = own.detections[["frame", "y_px", "x_px"]].copy()
        given = [0.123456741, 0.123456749, 0.12346, 0.12354, 1e-7, -2.25]
        spots["score"] = (given * (len(spots) // len(given) + 1))[: len(spots)]
        scored = cli.track(
            movie, detections=spots, detector={"name": "spotiflow"}, run_qc=False,
        )
    loaded = read_result(write_result(
        scored, tmp_path / "scored.json", include_detections=True,
    ))
    assert set(loaded.detections["score"]) == set(given)
    observed = loaded.points.loc[~loaded.points["gap"].astype(bool), "score"]
    assert set(observed) <= set(given) and len(set(observed)) > 2
    write_csv(loaded, tmp_path / "scored")
    table = pd.read_csv(tmp_path / "scored_points.csv", comment="#")
    observed = table.loc[~table["gap"].astype(bool), "score"]
    assert set(observed) <= set(given) and len(set(observed)) > 2


def test_the_score_column_survives_a_table_with_no_rows(tmp_path):
    movie, _truth = synth.simulate_preset("easy", n_frames=12)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        own = cli.track(movie, run_qc=False)
        spots = own.detections[["frame", "y_px", "x_px"]].copy()
        spots["score"] = 0.75
        empty = cli.track(
            movie, detections=spots, detector={"name": "spotiflow"}, run_qc=False,
            min_track_length_frames=13,
        )
    assert empty.points.empty and "score" in empty.points
    write_csv(empty, tmp_path / "empty")
    header = [
        line for line in (tmp_path / "empty_points.csv").read_text().splitlines()
        if not line.startswith("#")
    ][0]
    assert header.split(",")[-1] == "score"
    assert "  score " in (tmp_path / "empty_columns.txt").read_text()

"""examples/external_detector.py as a new user runs it: as a program, then the three mtrack commands."""

from __future__ import annotations

import subprocess
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import tifffile

import mtrack
from mtrack import compare as cmp
from mtrack import synth

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "external_detector.py"


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


def _run(*args):
    return subprocess.run([sys.executable, str(EXAMPLE), *map(str, args)],
                          capture_output=True, text=True, timeout=300)


def test_the_example_writes_spots_that_track_and_compare(tmp_path):
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    tif = tmp_path / "movie.tif"
    tifffile.imwrite(tif, movie.frames, imagej=True, metadata={"axes": "TYX"})
    out = _run(tif, tmp_path / "spots.csv")
    assert out.returncode == 0, out.stderr
    spots = pd.read_csv(tmp_path / "spots.csv")
    assert list(spots.columns) == ["frame", "y_px", "x_px", "score"]
    assert spots["frame"].between(0, 29).all() and spots["score"].gt(0).all()
    own = mtrack.track(movie, compute_hash=False)
    assert 0.7 * len(own.detections) <= len(spots) <= 1.5 * len(own.detections)
    mine = mtrack.track(movie, detections=str(tmp_path / "spots.csv"),
                        detector={"name": "mydetector", "version": "1.0"}, compute_hash=False)
    assert mine.points["score"].notna().any()
    a, b = tmp_path / "mtrack.json", tmp_path / "mine.json"
    mtrack.write_result(own, a)
    mtrack.write_result(mine, b)
    doc = cmp.compare(a, b, out_dir=tmp_path / "c")
    assert doc["answer"].startswith("mydetector finds ")
    assert doc["spots"]["matched"] > 0.8 * len(own.detections)


def test_the_example_says_what_to_pass_and_what_movie_it_can_read(tmp_path):
    assert "usage: python examples/external_detector.py MOVIE.tif spots.csv" in _run().stderr
    stack = tmp_path / "stack.tif"
    tifffile.imwrite(stack, np.zeros((3, 4, 32, 32), dtype=np.uint16))
    out = _run(stack, tmp_path / "s.csv")
    assert out.returncode != 0 and "save one channel as frames x rows x columns" in out.stderr
    blank = tmp_path / "blank.tif"
    tifffile.imwrite(blank, np.zeros((3, 32, 32), dtype=np.uint16))
    assert _run(blank, tmp_path / "blank.csv").returncode == 0
    assert list(pd.read_csv(tmp_path / "blank.csv").columns) == ["frame", "y_px", "x_px", "score"]

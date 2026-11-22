"""A result names its movie but not its folder; commands that need the movie find it or say so.

A shared result holds no home-folder path, so `mtrack compare` and the export
for napari look for the named movie beside the result and in the working
folder, checking its checksum. When it is in neither place, the reply says so
in one line and how to name it, and the comparison picture holds no empty frame.
"""

from __future__ import annotations

import copy
import shutil
import warnings

import numpy as np
import pytest

import mtrack
from mtrack import app_tools, synth
from mtrack import compare as cmp
from mtrack.io import sha256_file


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """A movie in one folder and its result, naming it, in another."""
    import tifffile

    root = tmp_path_factory.mktemp("movie_found_again")
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    movies, results = root / "movies", root / "results"
    movies.mkdir()
    results.mkdir()
    tif = movies / "cell1.tif"
    tifffile.imwrite(tif, np.asarray(movie.frames).astype(np.float32), imagej=True,
                     metadata={"axes": "TYX"})
    res = copy.deepcopy(mtrack.track(movie, compute_hash=False))
    res.source.filename = "cell1.tif"
    res.source.sha256 = sha256_file(tif)
    path = results / "result.json"
    mtrack.write_result(res, path)
    assert str(movies) not in path.read_text()  # the shared result holds no folder
    return root, tif, path


def test_compare_with_the_movie_nowhere_says_where_it_looked_and_draws_no_empty_frame(made, tmp_path, monkeypatch):
    from PIL import Image

    root, _tif, result = made
    monkeypatch.chdir(root)
    doc = cmp.compare(result, result, out_dir=tmp_path / "c")
    assert doc["picture_movie"] is None
    line = next(x for x in doc["lines"] if "cell1.tif" in x)
    assert line == f"Picture: {tmp_path / 'c' / 'compare.png'} (cell1.tif not found; pass --movie)."
    # The picture is the spot counts alone, not a frame panel with no movie in it.
    assert Image.open(tmp_path / "c" / "compare.png").size[0] < 1100


def test_compare_finds_the_movie_in_the_working_folder(made, tmp_path, monkeypatch):
    _root, tif, result = made
    monkeypatch.chdir(tif.parent)
    doc = cmp.compare(result, result, out_dir=tmp_path / "c")
    assert doc["picture_movie"] == str(tif)
    assert doc["lines"][-2].startswith("Picture: ") and "not found" not in doc["lines"][-2]


def test_compare_finds_the_movie_beside_the_result_and_skips_a_namesake(made, tmp_path, monkeypatch):
    _root, tif, result = made
    beside = tmp_path / "shared"
    beside.mkdir()
    shutil.copy(result, beside / "result.json")
    shutil.copy(tif, beside / "cell1.tif")
    monkeypatch.chdir(tmp_path)
    doc = cmp.compare(beside / "result.json", beside / "result.json", out_dir=tmp_path / "c")
    assert doc["picture_movie"] == str((beside / "cell1.tif").resolve())
    # Another movie of the same name is not the one measured: not found.
    (beside / "cell1.tif").write_bytes(b"not this movie")
    doc = cmp.compare(beside / "result.json", beside / "result.json", out_dir=tmp_path / "d")
    assert doc["picture_movie"] is None


def test_the_export_for_napari_names_the_movie_it_found_or_the_one_it_did_not(made, tmp_path, monkeypatch):
    root, tif, result = made
    monkeypatch.chdir(root)
    report = app_tools.export({"result_path": str(result), "to": "napari",
                               "output_path": str(tmp_path / "a.csv")})
    assert report["movie_path"] is None
    assert report["movie_missing"] == ("cell1.tif is not beside the result or in the working folder; "
                                       "open it in the same viewer.")
    monkeypatch.chdir(tif.parent)
    report = app_tools.export({"result_path": str(result), "to": "napari",
                               "output_path": str(tmp_path / "b.csv")})
    assert report["movie_path"] == str(tif) and report["movie_missing"] is None


def test_the_command_line_export_for_napari_names_the_movie_or_the_miss(made, tmp_path, monkeypatch, capsys):
    from mtrack.cli import main as cli_main

    root, tif, result = made
    monkeypatch.chdir(root)
    assert cli_main(["export", str(result), "--to", "napari", "-o", str(tmp_path / "a.csv")]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("cell1.tif is not beside the result")
    monkeypatch.chdir(tif.parent)
    assert cli_main(["export", str(result), "--to", "napari", "-o", str(tmp_path / "b.csv")]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"movie: {tif}"


def test_two_mtrack_runs_are_named_by_their_detectors_and_trackmate_keeps_its_capitals(made, tmp_path):
    from mtrack.compare import side_name
    from mtrack.io import read_result

    _root, _tif, result = made
    res = read_result(result)
    log = copy.deepcopy(res)
    log.params.setdefault("measurement_contract", {})["detector_method"] = "log"
    res.params.setdefault("measurement_contract", {})["detector_method"] = "dog"
    mtrack.write_result(res, tmp_path / "dog.json")
    mtrack.write_result(log, tmp_path / "log.json")
    doc = cmp.compare(tmp_path / "dog.json", tmp_path / "log.json", out_dir=tmp_path / "c")
    assert (doc["a"]["label"], doc["b"]["label"]) == ("mtrack (dog)", "mtrack (log)")
    assert doc["answer"].startswith("mtrack (log) finds 100% of mtrack (dog)'s ")
    tm = copy.deepcopy(res)
    tm.params.setdefault("link", {})["tracker"] = {"name": "trackmate"}
    assert side_name(tm)[0] == "TrackMate"


def test_the_comparison_reply_stays_within_sixty_words_and_twenty_word_sentences(made, tmp_path, monkeypatch):
    import re

    root, _tif, result = made
    monkeypatch.chdir(root)
    doc = cmp.compare(result, result, out_dir=tmp_path / "c")
    reply = [line for line in doc["lines"] if not line.startswith("Files:")]
    assert sum(len(line.split()) for line in reply) <= 60, reply
    for sentence in re.split(r"(?<=[.;])\s+(?=[A-Z0-9])", " ".join(reply)):
        assert len(sentence.split()) <= 20, sentence

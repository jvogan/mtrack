"""compare and regions write only where they were told: a link in the place
of one of their files is refused, not followed, and compare leaves an
unrelated file alone (sY finding 15)."""
from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pytest
import tifffile
from PIL import Image

import mtrack
from mtrack import compare, regions
from _synthetic import moving_spots_movie


@pytest.fixture(scope="module")
def result_path(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("leaves")
    frames, _ = moving_spots_movie(n_frames=12, shape=(64, 96), seed=3)
    movie = folder / "movie.tif"
    tifffile.imwrite(movie, frames.astype(np.float32), imagej=True,
                     resolution=(10.0, 10.0), metadata={"axes": "TYX", "unit": "um", "finterval": 2.0})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        result = mtrack.track(movie, frame_range=(0, 10))
    path = folder / "run.mtrack.json"
    mtrack.write_result(result, path)
    return path


@pytest.fixture(autouse=True)
def _small_picture(monkeypatch):
    # The picture's drawing is not under test; its destination is.
    monkeypatch.setattr(compare, "draw_picture",
                        lambda path, *_a, **_k: Image.new("RGB", (2, 2)).save(path))


def _outside(tmp_path: Path, name: str) -> Path:
    target = tmp_path / "outside" / name
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b"CANARY")
    return target


def test_compare_refuses_a_link_in_place_of_its_record(tmp_path, result_path):
    out = tmp_path / "allowed"
    out.mkdir()
    target = _outside(tmp_path, "victim.json")
    (out / "compare.json").symlink_to(target)
    with pytest.raises(ValueError, match="symbolic link"):
        compare.compare(result_path, result_path, out_dir=out)
    assert target.read_bytes() == b"CANARY"


def test_compare_leaves_an_unrelated_file_alone(tmp_path, result_path):
    out = tmp_path / "allowed"
    out.mkdir()
    (out / "compare_tracks.csv").write_text("LAB NOTE: keep\n")
    with pytest.raises(ValueError, match="not from an earlier comparison"):
        compare.compare(result_path, result_path, out_dir=out)
    assert (out / "compare_tracks.csv").read_text() == "LAB NOTE: keep\n"


def test_compare_replaces_its_own_earlier_files(tmp_path, result_path):
    out = tmp_path / "allowed"
    first = compare.compare(result_path, result_path, out_dir=out)
    second = compare.compare(result_path, result_path, out_dir=out)
    assert first["files"] == second["files"]
    assert Path(second["files"]["json"]).parent == out.resolve()


def test_regions_refuses_a_link_in_place_of_its_label_image(tmp_path, result_path):
    target = _outside(tmp_path, "labels-victim.tif")
    (tmp_path / "regions-labels.tif").symlink_to(target)
    args = regions._build_parser().parse_args([
        "--result", str(result_path), "--output", str(tmp_path / "regions.json"),
        "--part", "left", "--overwrite"])
    with pytest.raises(ValueError, match="symbolic link"):
        regions._run(args)
    assert target.read_bytes() == b"CANARY"

"""Two images of one file share its SHA-256, so every same-movie check compares the image too.

Images 0 and 1 of the fixture have the same shape, calibration and frame
count, so only the image index can tell a result of one from the other. A
record with no series field counts as image 0 of a one-image file.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli
from mtrack.io import image_index, load_movie, movie_image_index, read_result, write_result


def _twin_images(path: Path) -> Path:
    rng = np.random.default_rng(7)
    with tifffile.TiffWriter(path, ome=True) as writer:
        for name in ("left", "right"):
            data = (rng.random((4, 24, 24)) * 50).astype(np.uint16)
            data[:, 8:10, 8:10] += 400
            writer.write(data, photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": 0.1,
                                   "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
    return path


@pytest.fixture(scope="module")
def twins(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("twins")
    movie = _twin_images(folder / "twins.ome.tif")
    out = {"movie": movie}
    for index in (0, 1):
        result = cli.track(str(movie), series=index)
        out[index] = Path(write_result(result, folder / f"image{index}.json"))
    return out


def test_a_record_without_a_series_field_is_image_0():
    assert image_index(None) == image_index({}) == image_index({"series": None}) == 0
    assert image_index({"series": {"index": 1, "name": "right", "count": 2}}) == 1


def test_the_two_images_share_one_file_hash(twins):
    first, second = read_result(twins[0]), read_result(twins[1])
    assert first.source.sha256 == second.source.sha256
    assert image_index(first.params["load"]) == 0 and image_index(second.params["load"]) == 1


def test_imported_tracks_refuse_another_images_result_as_reference(twins):
    from mtrack.interop import compare_with_mtrack

    first, second = read_result(twins[0]), read_result(twins[1])
    with pytest.raises(ValueError, match="mtrack's result measured image 0 of the file and "
                                         "these tracks are on image 1; run both on the same image"):
        compare_with_mtrack(second, first)


def test_a_kymograph_refuses_a_track_result_of_another_image(twins):
    from mtrack.kymograph import _assert_result_matches_movie

    movie = load_movie(twins["movie"], series=1)
    first = read_result(twins[0])
    with pytest.raises(ValueError, match="the track result measured image 0 of the file and the "
                                         "movie is image 1; load the movie with series 0"):
        _assert_result_matches_movie(movie, first.source, result_params=first.params)


def test_the_kymograph_command_refuses_image_0s_track_on_image_1(twins, capsys):
    code = cli.main(["kymograph", "--mode", "track", "--result", str(twins[0]),
                     "--track-id", "0", "--series", "1", "-o",
                     str(twins["movie"].with_name("k.json")), str(twins["movie"])])
    assert code == 2
    assert "the track result measured image 0 of the file and the movie is image 1" in capsys.readouterr().err


def _comet_twins(path: Path) -> Path:
    """Two images of one comet each, at different rows, long enough to give a track."""
    rng = np.random.default_rng(11)
    yy, xx = np.mgrid[0:64, 0:64]
    with tifffile.TiffWriter(path, ome=True) as writer:
        for name, row in (("left", 44), ("right", 18)):
            frames = rng.normal(100, 4, (14, 64, 64))
            for t in range(14):
                frames[t] += 600 * np.exp(-((yy - row) ** 2 + (xx - 8 - 2.0 * t) ** 2) / (2 * 1.3 ** 2))
            writer.write(np.clip(frames, 0, 65535).astype(np.uint16), photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": 0.1,
                                   "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
    return path


def test_a_kymograph_with_a_result_reopens_the_image_the_result_measured(tmp_path, capsys):
    """Given only --result, the kymograph samples the image the result measured."""
    movie = _comet_twins(tmp_path / "comets.ome.tif")
    result = Path(write_result(cli.track(str(movie), series=1), tmp_path / "image1.json"))
    track_id = json.loads(result.read_text())["tracks"][0]["id"]
    records = {}
    for name, extra in (("implied", []), ("explicit", ["--series", "1"])):
        out = tmp_path / f"k-{name}.json"
        code = cli.main(["kymograph", "--mode", "track", "--result", str(result), "--track-id",
                         str(track_id), *extra, "-o", str(out), str(movie)])
        assert code == 0, capsys.readouterr().err
        records[name] = json.loads(out.read_text())
    assert records["implied"]["source"]["series"]["index"] == 1
    # The same pixels: the kymograph image equals the one sampled from image 1 on request.
    assert records["implied"]["projection"]["sha256"] == records["explicit"]["projection"]["sha256"]
    # Auto mode reopens image 1 as well: it may find no ridge, but it never asks which image.
    code = cli.main(["kymograph", "--mode", "auto", "--result", str(result), "-o",
                     str(tmp_path / "k-auto.json"), str(movie)])
    err = capsys.readouterr().err
    assert code in (0, 2) and "holds 2 images" not in err, err


def test_the_viewer_and_gallery_refuse_a_movie_of_another_image(twins, tmp_path):
    from mtrack.gallery import _pair_movie
    from mtrack.viewer import write_bundle

    first = read_result(twins[0])
    movie = load_movie(twins["movie"], series=1)
    assert movie_image_index(movie) == 1
    with pytest.raises(ValueError, match=r"series 1 != 0 declared by the result"):
        write_bundle(first, tmp_path / "v.json", movie=movie)
    doc = json.loads(Path(twins[0]).read_text())
    with pytest.raises(ValueError, match=r"series 1 != 0 declared by the result"):
        _pair_movie(doc, movie)
    # The right image passes, for image 1 as for image 0.
    _pair_movie(doc, load_movie(twins["movie"], series=0))
    _pair_movie(json.loads(Path(twins[1]).read_text()), movie)
    write_bundle(read_result(twins[1]), tmp_path / "v1.json", movie=movie)


def test_the_saved_result_check_command_names_the_image(twins):
    from mtrack.cli import _check_command_for_result

    command = _check_command_for_result(read_result(twins[1]))(5.0)
    assert "--series=1" in command
    assert "--series=0" in _check_command_for_result(read_result(twins[0]))(5.0)


def test_a_check_of_another_image_is_named_as_the_difference(twins):
    from mtrack.app_tools import _check_mismatch_sentence, _check_same

    second = json.loads(Path(twins[1]).read_text())
    sweep = {"source_sha256": second["source"]["sha256"], "selection": {"series": 0}}
    assert not _check_same(second, sweep)
    assert "image" in _check_mismatch_sentence(second, sweep)


def test_compare_refuses_two_images_of_one_file(twins):
    from mtrack.compare import check_same_movie

    first, second = read_result(twins[0]), read_result(twins[1])
    with pytest.raises(ValueError, match="different images of one file .A: image 0, B: image 1."):
        check_same_movie(first, second, str(twins[0]), str(twins[1]))
    check_same_movie(second, read_result(twins[1]), str(twins[1]), str(twins[1]))


def test_biology_refuses_a_loaded_movie_of_another_image(twins):
    """A Movie of image 0 must not outline the cell for image 1's tracks."""
    from mtrack import biology

    second = read_result(twins[1])
    with pytest.raises(ValueError, match="the track result measured image 1 of the file and the "
                                         "movie is image 0; load the movie with series 1"):
        biology.measure(second, load_movie(twins["movie"], series=0), n_boot=10)
    # The measured image passes, and a bare array records no image to compare.
    right = load_movie(twins["movie"], series=1)
    assert biology.measure(second, right, n_boot=10)["cell_outline"]["source"] == "movie"
    assert biology.measure(second, right.frames, n_boot=10)["cell_outline"]["source"] == "movie"


def test_viewer_kymograph_lines_skip_a_kymograph_of_another_image(twins, tmp_path):
    from mtrack.viewer import kymograph_lines

    kymographs = {}
    for index in (0, 1):
        out = tmp_path / f"line{index}.json"
        code = cli.main(["kymograph", "--mode", "line", "--line-yx", "4,4;18,18", "--series",
                         str(index), "-o", str(out), str(twins["movie"])])
        assert code == 0
        kymographs[index] = json.loads(out.read_text())
    second = json.loads(Path(twins[1]).read_text())
    assert kymographs[0]["source"]["sha256"].removeprefix("sha256:") == second["source"]["sha256"]
    assert kymograph_lines(kymographs[0], second) is None
    assert kymograph_lines(kymographs[1], second)[0]["vertices_yx"] == [[4.0, 4.0], [18.0, 18.0]]
    assert kymograph_lines(kymographs[0], json.loads(Path(twins[0]).read_text())) is not None


def test_a_plane_track_passes_a_name_that_starts_with_a_dash_as_one_token(tmp_path, monkeypatch):
    from mtrack import planes

    seen: list[list[str]] = []

    def capture(argv):
        seen.append(list(argv))
        return 3

    monkeypatch.setattr(cli, "_main", capture)
    with pytest.raises(ValueError, match="stopped with exit code 3"):
        planes._track_one("movie.ome.tif", tmp_path / "z0", 0, axes=None, channel=0,
                          pixel_size_um=None, frame_interval_s=None, series="-left")
    assert "--series=name:-left" in seen[0] and "--series" not in seen[0]


def _unrecorded(twins: dict[str, Path], folder: Path) -> Path:
    """Image 0's result as a loader that took the first image wrote it: no params.load.series."""
    result = read_result(twins[0])
    del result.params["load"]["series"]
    return Path(write_result(result, folder / "unrecorded.json"))


def test_a_result_that_records_no_image_reopens_the_first_image_with_a_warning(twins, tmp_path):
    from mtrack import biology, gallery, regions
    from mtrack.io import MovieAnswer

    legacy = _unrecorded(twins, tmp_path)
    result = read_result(legacy)
    with tifffile.TiffFile(twins["movie"]) as tif:
        first = tif.series[0].asarray().astype(np.float32)
    warned = "twins.ome.tif holds 2 images and the result records none"
    for reopen in (
        lambda: biology._load_movie_for(result, twins["movie"]),
        lambda: regions._movie_for_result(twins["movie"], result),
        lambda: gallery._pair_movie(json.loads(legacy.read_text()), twins["movie"]),
    ):
        with pytest.warns(UserWarning, match=warned):
            movie = reopen()
        np.testing.assert_array_equal(movie.frames, first)
        assert movie_image_index(movie) == 0
    # A fresh load with no series still asks which image.
    with pytest.raises(MovieAnswer, match="holds 2 images, and mtrack opens one at a time"):
        load_movie(twins["movie"], compute_hash=False)


def test_the_commands_replay_a_result_that_records_no_image(twins, tmp_path, capsys):
    legacy = _unrecorded(twins, tmp_path)
    with pytest.warns(UserWarning, match="holds 2 images and the result records none"):
        code = cli.main(["biology", str(legacy), "--movie", str(twins["movie"])])
    err = capsys.readouterr().err
    assert code == 0, err
    with pytest.warns(UserWarning, match="holds 2 images and the result records none"):
        code = cli.main(["kymograph", "--mode", "auto", "--result", str(legacy), "-o",
                         str(tmp_path / "k.json"), str(twins["movie"])])
    err = capsys.readouterr().err
    assert code != 3 and "opens one at a time" not in err, err


def test_compare_reopens_the_first_image_for_results_that_record_none(twins, tmp_path, capsys):
    from mtrack.compare import _find_movie

    legacy = _unrecorded(twins, tmp_path)
    result = read_result(legacy)
    with tifffile.TiffFile(twins["movie"]) as tif:
        first = tif.series[0].asarray().astype(np.float32)
    warned = "twins.ome.tif holds 2 images and the result records none"
    with pytest.warns(UserWarning, match=warned):
        movie, found = _find_movie([(result, str(legacy)), (result, str(legacy))], str(twins["movie"]))
    np.testing.assert_array_equal(movie.frames, first)
    assert movie_image_index(movie) == 0 and found == str(twins["movie"])
    with pytest.warns(UserWarning, match=warned):
        code = cli.main(["compare", str(legacy), str(legacy), "--movie", str(twins["movie"]),
                         "--out-dir", str(tmp_path / "compare")])
    err = capsys.readouterr().err
    assert code == 0 and "opens one at a time" not in err, err


def test_an_app_check_with_a_result_sweeps_the_image_the_result_measured(twins, tmp_path):
    from mtrack import app_tools

    second = json.loads(Path(twins[1]).read_text())
    base = {"movie_path": str(twins["movie"]), "result_path": str(twins[1])}
    for request in (base, {**base, "series": 1}, {**base, "series": "index:1"},
                    {**base, "series": "right"}, {**base, "series": "name:right"}):
        report = app_tools.check(dict(request))
        assert report["selection"]["series"] == 1, request
        # The methods paragraph accepts the check as made on this result's image.
        _check, kept, left_out = app_tools._check_for_result(second, report)
        assert kept and not left_out, request
    for series in (0, "index:0", "left"):
        with pytest.raises(ValueError, match="the result measured image 1 of the file and series "
                                             r"(0|\"left\") is image 0; leave series out"):
            app_tools.check({**base, "series": series})


def test_an_app_check_with_a_result_that_records_no_image_sweeps_the_first(twins, tmp_path):
    from mtrack import app_tools

    legacy = _unrecorded(twins, tmp_path)
    with pytest.warns(UserWarning, match="holds 2 images and the result records none"):
        report = app_tools.check({"movie_path": str(twins["movie"]), "result_path": str(legacy)})
    assert "series" not in report["selection"] and "series" not in report["analysis_options"]
    app_tools._check_for_result(json.loads(legacy.read_text()), report)


def test_json_routes_read_a_number_as_an_index_and_a_string_as_a_name(tmp_path, monkeypatch):
    """The connector sends typed values: a JSON string of digits is a name, prefixed forms are read."""
    from mtrack import app_tools, gallery
    from mtrack import io as io_module

    path = tmp_path / "crossed.ome.tif"
    rng = np.random.default_rng(3)
    with tifffile.TiffWriter(path, ome=True) as writer:
        for name in ("1", "0"):
            data = (rng.random((4, 24, 24)) * 50).astype(np.uint16)
            data[:, 8:10, 8:10] += 400
            writer.write(data, photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": 0.1,
                                   "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
    opened = []
    real = io_module.load_movie

    def spy(*args, **kwargs):
        movie = real(*args, **kwargs)
        opened.append(movie_image_index(movie))
        return movie

    monkeypatch.setattr(io_module, "load_movie", spy)
    for value, image in ((1, 1), ("1", 0), ("index:1", 1), ("name:0", 1), ("0", 1)):
        request = json.loads(json.dumps({"movie_path": str(path), "series": value}))
        app_tools.suggest(request)
        assert opened[-1] == image, value
        assert gallery._axis_count(path, "T", None, value) == 4


def test_an_app_check_records_the_index_the_loader_chose_not_the_callers_text(twins):
    """A name (or a .lif bare-name alias) is recorded as the image's index, so methods matches it."""
    from mtrack import app_tools

    second = json.loads(Path(twins[1]).read_text())
    for series in ("right", "name:right", "index:1", 1):
        report = app_tools.check({"movie_path": str(twins["movie"]), "series": series})
        assert report["selection"]["series"] == 1, series
        assert report["analysis_options"]["series"] == 1, series
        _check, kept, _left_out = app_tools._check_for_result(second, report)
        assert kept, series

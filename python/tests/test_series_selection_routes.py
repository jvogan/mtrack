"""Every route that opens, prints or replays an image of a multi-image file opens the same image.

The two-image OME-TIFF fixture holds images of one shape and calibration, so
only the image index tells a result of one from the other.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli
from mtrack.io import load_movie, movie_image_index, series_text


def _two_images(path: Path, names: tuple[str, str] = ("left", "right")) -> Path:
    rng = np.random.default_rng(5)
    with tifffile.TiffWriter(path, ome=True) as writer:
        for name in names:
            data = (rng.random((4, 24, 24)) * 50).astype(np.uint16)
            data[:, 8:10, 8:10] += 400
            writer.write(data, photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": 0.1,
                                   "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
    return path


@pytest.fixture
def pair(tmp_path: Path) -> Path:
    return _two_images(tmp_path / "pair.ome.tif")


@pytest.mark.parametrize("selector", [
    "pair.ome.tif #2", "pair.ome.tif (series 2)", "Series 2",
    "#2", "(series 2)", "name:Series 2", "index:1", "1",
])
def test_a_series_selector_opens_the_same_pixels_and_reports_both_numbers(pair, selector, capsys):
    selected = cli._build_parser().parse_args(["suggest", f"--series={selector}", str(pair)]).series
    movie = load_movie(pair, series=selected, compute_hash=False)
    with tifffile.TiffFile(pair) as tif:
        np.testing.assert_array_equal(movie.frames, tif.series[1].asarray())
    assert movie_image_index(movie) == 1
    assert cli.main(["planes", "--describe", f"--series={selector}", str(pair)]) == 0
    assert "Opened mtrack index 1 (Fiji series 2)." in capsys.readouterr().out


def test_fiji_titles_keep_existing_names_and_require_a_valid_image(pair, tmp_path):
    from mtrack.io import MovieAnswer

    named = _two_images(tmp_path / "named.ome.tif", names=("Series 2", "right"))
    assert movie_image_index(load_movie(named, series="name:Series 2", compute_hash=False)) == 0
    for title in ("wrong.ome.tif #2", "Series 0", "Series 3", "pair.ome.tif (series 200)"):
        with pytest.raises(MovieAnswer, match="No image named"):
            load_movie(pair, series=title, compute_hash=False)


def test_plain_cli_series_number_stays_zero_based_and_reports_its_fiji_number(pair, capsys):
    assert cli.main(["track", "--series", "1", str(pair)]) == 0
    output = capsys.readouterr().out
    assert output.count("Opened mtrack index 1 (Fiji series 2).") == 1
    assert cli.main(["suggest", "--series", "1", str(pair)]) == 0
    assert "Opened mtrack index 1 (Fiji series 2)." in capsys.readouterr().out


def test_tracking_planes_reports_the_selected_image(tmp_path):
    from mtrack import planes

    path = tmp_path / "stacks.ome.tif"
    with tifffile.TiffWriter(path, ome=True) as writer:
        for count, name in ((4, "left"), (5, "right")):
            writer.write(np.zeros((count, 2, 24, 24), dtype=np.uint16), photometric="minisblack",
                         metadata={"axes": "TZYX", "Name": name, "TimeIncrement": 2.0,
                                   "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1})
    report = planes.run(path, tmp_path / "planes", series=1, planes=[0], gallery=False)
    assert report["n_frames"] == 5
    assert "Opened mtrack index 1 (Fiji series 2)." in report["reply"]


@pytest.mark.parametrize("value", [np.int64(1), np.int32(1), np.uint8(1), np.array(1)])
def test_a_numpy_integer_is_an_index_on_every_route(pair, tmp_path, monkeypatch, value):
    from mtrack import gallery, planes

    assert series_text(value) == "1"
    assert movie_image_index(load_movie(pair, series=value, compute_hash=False)) == 1
    assert gallery._axis_count(pair, "T", None, value) == 4
    # The plane runner hands the same image to mtrack track.
    seen: list[list[str]] = []

    def capture(argv):
        seen.append(list(argv))
        return 3

    monkeypatch.setattr(cli, "_main", capture)
    with pytest.raises(ValueError, match="stopped with exit code 3"):
        planes._track_one(str(pair), tmp_path / "z0", 0, axes=None, channel=0,
                          pixel_size_um=None, frame_interval_s=None, series=value)
    assert "--series=1" in seen[0]


@pytest.mark.parametrize("value", [True, np.bool_(True)])
def test_a_bool_is_not_an_index(pair, value):
    with pytest.raises(ValueError, match="series must be an image index counted from 0 or an image name"):
        load_movie(pair, series=value, compute_hash=False)


@pytest.mark.parametrize("given, image", [("name:1", 0), ("name:index:0", 1), ("index:2", 2), ("2", 2)])
def test_a_printed_command_opens_the_image_the_run_opened(tmp_path, given, image):
    """Pasting a printed check, verbose or calibration command reopens the same image."""
    import shlex

    movie = tmp_path / "named.ome.tif"
    rng = np.random.default_rng(9)
    with tifffile.TiffWriter(movie, ome=True) as writer:
        for name in ("1", "index:0", "other"):
            writer.write((rng.random((4, 24, 24)) * 50).astype(np.uint16), photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name})
    args = cli._build_parser().parse_args(["track", f"--series={given}", str(movie)])
    assert movie_image_index(load_movie(movie, series=args.series, compute_hash=False)) == image
    for text in (cli._check_command_text(args, 5.0), cli._verbose_command_text(args),
                 cli._calibrate_command_text(args, [("pixel_size_um", "--pixel-size-um")])):
        words = [word.replace("UM_PER_PIXEL", "0.1") for word in shlex.split(text)[1:]]
        again = cli._build_parser().parse_args(words)
        assert again.series == args.series and type(again.series) is type(args.series), text
        assert movie_image_index(load_movie(movie, series=again.series, compute_hash=False)) == image, text


def _two_plain_comet_stacks(path: Path) -> Path:
    """Two plain stacks with no axis labels (tifffile reads QYX), each a comet time lapse."""
    from mtrack.synth import simulate

    with tifffile.TiffWriter(path) as writer:
        for seed in (1, 2):
            movie, _ = simulate(snr=6.0, seed=seed, n_frames=12, n_microtubules=16,
                                height_px=128, width_px=128)
            writer.write(np.clip(movie.frames, 0, 65535).astype(np.uint16), photometric="minisblack")
    return path


def test_every_route_judges_the_chosen_plain_stack_as_time(tmp_path):
    """track infers TYX for image 1 of two QYX stacks; describe, suggest and check do the same."""
    from mtrack import app_tools, planes

    movie = _two_plain_comet_stacks(tmp_path / "stacks.tif")
    with tifffile.TiffFile(movie) as tif:
        assert [series.axes for series in tif.series] == ["QYX", "QYX"]
    for series in (1, "index:1"):
        report = planes.describe(movie, series=series)
        assert report["readable"] and report["axes"] == "TYX", report
        assert report["axes_judged_from_image"] is True
    app_tools.suggest({"movie_path": str(movie), "series": 1})
    for series in (1, "index:1"):
        check = app_tools.check({"movie_path": str(movie), "series": series})
        assert check["selection"] == {"axes_override": "TYX", "z_reduction": "max", "series": 1}


def _comet_pair(path: Path) -> Path:
    """Two images of one comet each, at different rows, long enough to give tracks."""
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


@pytest.fixture(scope="module")
def comets(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    from mtrack.io import write_result

    folder = tmp_path_factory.mktemp("comets")
    movie = _comet_pair(folder / "comets.ome.tif")
    out = {"movie": movie}
    for index in (0, 1):
        out[index] = Path(write_result(cli.track(str(movie), series=index), folder / f"image{index}.json"))
    return out


def _bridge(monkeypatch, capsys, action: str, request: dict, folder: Path) -> tuple[int, str]:
    import sys

    from mtrack import app_tools

    path = folder / f"{action}.request.json"
    path.write_text(json.dumps(request))
    monkeypatch.setattr(sys, "argv", ["mtrack.app_tools", action, "--request", str(path)])
    with pytest.raises(SystemExit) as stopped:
        app_tools.main()
    err = capsys.readouterr().err
    # A warning can be printed before the answer. The answer starts at the last
    # line that begins "error: ", which is also where the connector reads it.
    start = err.rfind("\nerror: ")
    return stopped.value.code, err[start + 1:] if start >= 0 else err


def test_the_app_bridge_answers_a_check_of_another_image(comets, tmp_path, monkeypatch, capsys):
    code, err = _bridge(monkeypatch, capsys, "check", {
        "movie_path": str(comets["movie"]), "result_path": str(comets[0]), "series": 1}, tmp_path)
    assert code == 3, err
    assert err.startswith("error: the result measured image 0 of the file and series 1 is image 1"), err
    assert "Traceback" not in err


def test_an_import_of_another_image_is_answered_before_any_file_is_written(comets, tmp_path, monkeypatch, capsys):
    from mtrack import interop
    from mtrack.io import read_result

    tracks = interop.write_tracks_csv(read_result(comets[1]), tmp_path / "tracks.csv")
    outputs = {"result_path": tmp_path / "r.json", "viewer_bundle_path": tmp_path / "v.json",
               "html_path": tmp_path / "p.html"}
    request = {"movie_path": str(comets["movie"]), "tracks_path": str(tracks), "tracker_name": "trackmate",
               "series": 1, "mtrack_result_path": str(comets[0]),
               **{key: str(value) for key, value in outputs.items()}}
    code, err = _bridge(monkeypatch, capsys, "import_tracks", request, tmp_path)
    assert code == 3, err
    assert err.startswith("error: mtrack's result measured image 0 of the file and these tracks are on image 1"), err
    assert not any(path.exists() for path in outputs.values())
    # Another refusal of the comparison also comes before the files.
    other = tmp_path / "other.json"
    result = read_result(comets[1])
    result.source.sha256 = "0" * 64
    from mtrack.io import write_result
    write_result(result, other)
    from mtrack import app_tools
    with pytest.raises(ValueError, match="another movie"):
        app_tools.import_tracks({**request, "mtrack_result_path": str(other)})
    assert not any(path.exists() for path in outputs.values())
    # The same image imports and writes its three files.
    report = app_tools.import_tracks({**request, "mtrack_result_path": str(comets[1])})
    assert report["comparison"] is not None
    assert all(path.exists() for path in outputs.values())


def test_a_check_with_the_result_of_a_one_image_file_records_no_image(tmp_path):
    """A one-image file's check reads the same with its result as without: no series."""
    from mtrack import app_tools
    from mtrack.io import read_result, write_result

    pair = _comet_pair(tmp_path / "pair.ome.tif")
    movie = tmp_path / "one.ome.tif"
    with tifffile.TiffFile(pair) as tif:
        tifffile.imwrite(movie, tif.series[0].asarray(), photometric="minisblack",
                         metadata={"axes": "TYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
    result = read_result(write_result(cli.track(str(movie)), tmp_path / "one.json"))
    # A one-image .czi or .nd2 records its only image, as this record says.
    result.params["load"]["series"] = {"index": 0, "name": "Scene 0", "count": 1}
    saved = write_result(result, tmp_path / "one.json")
    request = {"movie_path": str(movie), "only": "linking"}
    alone = app_tools.check(request)
    paired = app_tools.check({**request, "result_path": str(saved)})
    for key in (*app_tools.CHECK_IDENTITY_KEYS, "analysis_options"):
        assert paired.get(key) == alone.get(key), key
    assert "series" not in paired["selection"] and "series" not in paired["analysis_options"]
    assert paired["identities"] == alone["identities"]


def test_the_python_kymograph_builder_reopens_the_image_its_result_measured(comets):
    from mtrack.io import read_result
    from mtrack.kymograph import build_document

    saved = read_result(comets[1])
    line = [(18.0, 4.0), (18.0, 40.0)]
    for given in (comets[1], str(comets[1]), saved, json.loads(comets[1].read_text())):
        document = build_document(comets["movie"], mode="line", line_yx=line, result=given)
        assert document["source"]["series"]["index"] == 1, type(given)
    # A result that records no image reopens image 0, with the warning, instead of asking.
    first = read_result(comets[0])
    del first.params["load"]["series"]
    with pytest.warns(UserWarning, match="holds 2 images and the result records none"):
        document = build_document(comets["movie"], mode="line", line_yx=line, result=first)
    assert document["source"]["series"]["index"] == 0


def test_the_saved_result_check_command_names_the_image_a_result_without_a_record_replays(comets, tmp_path):
    import shlex

    from mtrack.cli import _check_command_for_result
    from mtrack.io import read_result

    legacy = read_result(comets[0])
    del legacy.params["load"]["series"]
    legacy.source.path = str(comets["movie"])
    command = _check_command_for_result(legacy)(5.0)
    assert "--series=0" in command, command
    again = cli._build_parser().parse_args(shlex.split(command)[1:])
    assert movie_image_index(load_movie(again.movie or again.input, series=again.series, compute_hash=False)) == 0
    # A one-image TIFF's command is unchanged: no series.
    plain = tmp_path / "plain.tif"
    tifffile.imwrite(plain, np.zeros((4, 16, 16), np.uint16), photometric="minisblack",
                     metadata={"axes": "TYX"})
    legacy.source.path = str(plain)
    assert "--series" not in _check_command_for_result(legacy)(5.0)


def test_a_one_image_plain_stack_takes_series_text_for_image_0(tmp_path):
    """series "index:0" on a one-image plain stack is judged as time, as 0 is."""
    from mtrack import app_tools, planes
    from mtrack.synth import simulate

    movie, _ = simulate(snr=6.0, seed=1, n_frames=12, n_microtubules=16, height_px=128, width_px=128)
    path = tmp_path / "one.tif"
    tifffile.imwrite(path, np.clip(movie.frames, 0, 65535).astype(np.uint16), photometric="minisblack")
    for series in (0, "index:0", np.int64(0)):
        report = planes.describe(path, series=series)
        assert report["readable"] and report["axes"] == "TYX", (series, report)
        app_tools.suggest({"movie_path": str(path), "series": series})


def _preview_first(path: Path, frames: np.ndarray) -> None:
    """A reduced-resolution preview (NewSubfileType 1) first, then the full image."""
    with tifffile.TiffWriter(path, ome=True) as writer:
        for name, data, subfiletype in (("Preview", frames[:, ::2, ::2].copy(), 1), ("Full image", frames, 0)):
            writer.write(data, photometric="minisblack", subfiletype=subfiletype,
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": 0.1,
                                   "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})


@pytest.fixture
def preview_result(tmp_path: Path) -> dict[str, Path]:
    """A result that records no image, made on a file whose first image was the preview.

    The preview is tracked as a file of its own (one image, so no series is
    recorded), then the file is rewritten as preview-then-full and the
    result's checksum is set to the new file's, as a result tracked when
    the preview was the first image the loader listed would read.
    """
    from mtrack.io import movie_sha256, read_result, write_result

    rng = np.random.default_rng(11)
    yy, xx = np.mgrid[0:64, 0:66]
    frames = rng.normal(100, 4, (14, 64, 66))
    for t in range(14):
        frames[t] += 600 * np.exp(-((yy - 30) ** 2 + (xx - 8 - 3.0 * t) ** 2) / (2 * 2.0 ** 2))
    frames = np.clip(frames, 0, 65535).astype(np.uint16)
    movie = tmp_path / "preview-first.ome.tif"
    with tifffile.TiffWriter(movie, ome=True) as writer:
        writer.write(frames[:, ::2, ::2].copy(), photometric="minisblack",
                     metadata={"axes": "TYX", "Name": "Preview", "PhysicalSizeX": 0.1,
                               "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
    result = cli.track(str(movie))
    assert "series" not in result.params["load"]
    _preview_first(movie, frames)
    result.source.sha256 = movie_sha256(movie)
    saved = Path(write_result(result, tmp_path / "preview.json"))
    assert (read_result(saved).source.height_px, read_result(saved).source.width_px) == (32, 33)
    return {"movie": movie, "result": saved}


def test_a_replay_that_opens_another_image_size_is_answered(preview_result, tmp_path, monkeypatch, capsys):
    import warnings

    from mtrack import app_tools, biology, gallery, regions
    from mtrack.io import MovieAnswer, read_result, replay_series
    from mtrack.kymograph import build_document

    movie, saved = preview_result["movie"], preview_result["result"]
    result = read_result(saved)
    with tifffile.TiffFile(movie) as tif:
        assert [series.shape for series in tif.series] == [(14, 32, 33), (14, 64, 66)]
    # The replay opens the full image, silently: the preview is not a choice.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        opened = load_movie(movie, series=replay_series(result.params["load"]), compute_hash=False)
    assert opened.frames.shape == (14, 64, 66)
    answer = "preview-first.ome.tif opens at 64 x 66 pixels, and the result measured 32 x 33"
    for _name, replay in (
        ("regions", lambda: regions._movie_for_result(movie, result)),
        ("biology", lambda: biology.measure(result, movie, n_boot=10)),
        ("gallery", lambda: gallery._pair_movie(json.loads(saved.read_text()), movie)),
        ("kymograph", lambda: build_document(movie, mode="line", line_yx=[(16, 4), (16, 40)], result=saved)),
        ("curated viewer", lambda: app_tools.curated_movie(result, str(movie))),
        ("check", lambda: app_tools.check({"movie_path": str(movie), "result_path": str(saved)})),
    ):
        with pytest.raises(MovieAnswer, match=answer):
            replay()
    code = cli.main(["kymograph", "--mode", "line", "--line-yx", "16,4;16,40", "--result", str(saved),
                     "-o", str(tmp_path / "k.json"), str(movie)])
    assert code == 3 and answer in capsys.readouterr().err
    # A result of the image the file opens now replays as before.
    current = cli.track(str(movie))
    assert regions._movie_for_result(movie, current).frames.shape == (14, 64, 66)


def test_an_explicit_series_is_held_to_the_size_a_result_measured(preview_result, tmp_path):
    """series 0 opens the full image: a result of the preview is refused by check and import."""
    from mtrack import app_tools, interop
    from mtrack.io import MovieAnswer

    movie, saved = preview_result["movie"], preview_result["result"]
    answer = "preview-first.ome.tif opens at 64 x 66 pixels, and the result measured 32 x 33"
    with pytest.raises(MovieAnswer, match=answer):
        app_tools.check({"movie_path": str(movie), "result_path": str(saved), "series": 0})
    # Tracks of the full image, which import reads before it compares them with the result.
    tracks = interop.write_tracks_csv(cli.track(str(movie), series=0), tmp_path / "tracks.csv")
    outputs = {"result_path": tmp_path / "r.json", "viewer_bundle_path": tmp_path / "v.json",
               "html_path": tmp_path / "p.html"}
    request = {"movie_path": str(movie), "tracks_path": str(tracks), "tracker_name": "trackmate", "series": 0,
               "mtrack_result_path": str(saved), **{key: str(value) for key, value in outputs.items()}}
    with pytest.raises(MovieAnswer, match=answer):
        app_tools.import_tracks(request)
    assert not any(path.exists() for path in outputs.values())


@pytest.mark.parametrize("action", ["suggest", "check"])
def test_the_app_bridge_answers_a_malformed_series(pair, tmp_path, monkeypatch, capsys, action):
    """A malformed selector is an answer in the command line's words, not a traceback."""
    from mtrack.io import parse_series_text

    with pytest.raises(ValueError) as cli_words:
        parse_series_text("index:-1")
    code, err = _bridge(monkeypatch, capsys, action, {"movie_path": str(pair), "series": "index:-1"}, tmp_path)
    assert code == 3, err
    assert err == f"error: {cli_words.value}\n", err


def test_the_saved_result_check_command_is_withheld_for_a_result_of_another_image_size(tmp_path):
    """A result of a preview: image 0 is a full field of another size, so no check command is printed."""
    from mtrack.cli import _check_command_for_result
    from mtrack.io import movie_sha256

    rng = np.random.default_rng(11)
    yy, xx = np.mgrid[0:64, 0:66]
    frames = rng.normal(100, 4, (14, 64, 66))
    for t in range(14):
        frames[t] += 600 * np.exp(-((yy - 30) ** 2 + (xx - 8 - 3.0 * t) ** 2) / (2 * 2.0 ** 2))
    frames = np.clip(frames, 0, 65535).astype(np.uint16)
    metadata = {"axes": "TYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1, "TimeIncrement": 2.0}
    movie = tmp_path / "preview-then-fields.ome.tif"
    with tifffile.TiffWriter(movie, ome=True) as writer:
        writer.write(frames[:, ::2, ::2].copy(), photometric="minisblack", metadata={**metadata, "Name": "Preview"})
    legacy = cli.track(str(movie))
    assert "series" not in legacy.params["load"]
    with tifffile.TiffWriter(movie, ome=True) as writer:
        for name, data, subfiletype in (("Preview", frames[:, ::2, ::2].copy(), 1), ("Field 1", frames, 0),
                                        ("Field 2", frames, 0)):
            writer.write(data, photometric="minisblack", subfiletype=subfiletype, metadata={**metadata, "Name": name})
    legacy.source.sha256 = movie_sha256(movie)
    legacy.source.path = str(movie)
    assert cli._asks_for_an_image(str(movie))
    step = _check_command_for_result(legacy)(5.0)
    assert "mtrack check" not in step and "--series" not in step, step
    assert step.startswith("preview-then-fields.ome.tif opens at 64 x 66 pixels, and the result measured 32 x 33"), step
    assert step.endswith("track the movie again."), step

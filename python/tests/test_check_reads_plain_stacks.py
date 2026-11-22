"""Track, check and suggest interpret unlabelled TIFF stacks consistently."""

from __future__ import annotations

import contextlib
import io
import warnings

import numpy as np
import pytest
import tifffile

from mtrack import cli, synth


@pytest.fixture(scope="module")
def plain_stack(tmp_path_factory):
    # The comet movie mtrack track judges as a time lapse (test_tool_decides_inputs).
    movie, _truth = synth.simulate(snr=6.0, seed=1, n_frames=12, n_microtubules=16,
                                   height_px=128, width_px=128)
    path = tmp_path_factory.mktemp("plain") / "crop.tif"
    tifffile.imwrite(path, np.asarray(movie.frames).astype(np.uint16))
    with tifffile.TiffFile(path) as handle:
        assert handle.series[0].axes == "QYX"
    return path


def _run(argv):
    out, err = io.StringIO(), io.StringIO()
    with warnings.catch_warnings(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        warnings.simplefilter("ignore")
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def test_check_reads_a_plain_stack_that_track_reads(tmp_path, plain_stack):
    code, out, _err = _run(["track", str(plain_stack), "-o", str(tmp_path / "r.json")])
    assert code == 0 and "planes read as time" in out, out
    code, out, err = _run(["check", str(plain_stack), "--only", "linking"])
    assert code == 0, err
    assert "Axes: planes read as time; pass --axes ZYX if they are z slices." in out, out


def test_check_still_applies_image_inference_to_other_tiff_axes(tmp_path, plain_stack):
    path = tmp_path / "positions.tif"
    tifffile.imwrite(path, tifffile.imread(plain_stack), metadata={"axes": "PYX"})
    code, out, err = _run(["check", str(path), "--only", "linking"])
    assert code == 0, err
    assert "Axes: planes read as time" in out


def test_the_app_check_reads_it_and_records_the_axes_the_result_has(tmp_path, plain_stack):
    """mt_check runs app_tools.check; its record must match the result for mt_methods."""
    from mtrack import app_tools
    from mtrack.io import read_result

    assert _run(["track", str(plain_stack), "-o", str(tmp_path / "r.json")])[0] == 0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        report = app_tools.check({"movie_path": str(plain_stack), "only": "linking"})
    assert report["selection"]["axes_override"] == "TYX"
    assert read_result(tmp_path / "r.json").source.axes_override == "TYX"


def test_the_app_suggest_reads_the_plain_stack_track_reads(plain_stack):
    """mt_suggest runs before folder tracking; refusing here stopped the folder."""
    from mtrack import app_tools

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        reply = app_tools.suggest({"movie_path": str(plain_stack)})
    assert reply["sourceNFrames"] == 12
    assert reply["suggestion"]


def test_check_still_refuses_what_track_refuses(tmp_path):
    """A stack that looks like z planes stays refused by both."""
    yy, xx = np.mgrid[0:64, 0:64]
    blob = np.exp(-((yy - 32) ** 2 + (xx - 32) ** 2) / 50.0)
    planes = np.stack([blob * (1000 * np.exp(-((z - 6) ** 2) / 8.0)) + 100 for z in range(13)])
    path = tmp_path / "zstack.tif"
    tifffile.imwrite(path, planes.astype(np.uint16))
    for command in (["track", str(path), "-o", str(tmp_path / "r.json")], ["check", str(path)]):
        code, _out, err = _run(command)
        assert code == 2, (command, err)
        assert err.splitlines()[0] == (
            "error: Axis 'Q' is ambiguous. Pass --axes TYX for time points "
            "or --axes ZYX for z planes."
        )

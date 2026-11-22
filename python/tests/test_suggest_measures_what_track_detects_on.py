"""``mtrack suggest`` and ``mtrack track`` derive their threshold from the same
preprocessed frames. A smooth background ramp distinguishes the raw frames from the
background-subtracted input.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import cli, detect, io, synth


@pytest.fixture(scope="module")
def movie_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    movie, _truth = synth.simulate(
        n_frames=12,
        height_px=96,
        width_px=96,
        n_microtubules=8,
        seed=5,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
    )
    frames = np.asarray(getattr(movie, "frames", movie), dtype=np.float32)
    yy, xx = np.mgrid[0:96, 0:96].astype(np.float32)
    ramp = (yy + xx) / 190.0 * float(frames.max()) * 3.0
    blob = float(frames.max()) * 2.0 * np.exp(-((yy - 30) ** 2 + (xx - 60) ** 2) / (2 * 9.0**2))
    path = tmp_path_factory.mktemp("suggest") / "ramp.ome.tif"
    tifffile.imwrite(path, frames + ramp + blob, ome=True, metadata={"axes": "TYX"})
    return path


def _printed(out: str, key: str) -> float:
    match = re.search(rf"^\s+{key} = ([0-9.]+)$", out, flags=re.MULTILINE)
    assert match, out
    return float(match.group(1))


def test_suggest_prints_the_threshold_track_records(
    movie_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["suggest", str(movie_path)]) == 0
    out = capsys.readouterr().out
    suggested = _printed(out, "threshold_snr")
    sigma = _printed(out, "sigma_px")

    result = cli.track(str(movie_path), compute_hash=False)
    recorded = result.params["detect_suggestion"]
    assert suggested == recorded["threshold_snr"]
    assert sigma == recorded["sigma_px"]
    assert out.startswith("measured      10 of 12 frames after --background gaussian;"), out

    # The raw frames yield a different threshold on this fixture.
    raw = detect.suggest_params(io.load_movie(str(movie_path), compute_hash=False))
    assert (raw["threshold_snr"], raw["sigma_px"]) != (
        recorded["threshold_snr"],
        recorded["sigma_px"],
    )


def test_suggest_follows_the_background_option(
    movie_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["suggest", str(movie_path), "--background", "none"]) == 0
    out = capsys.readouterr().out
    result = cli.track(str(movie_path), background="none", compute_hash=False)
    assert _printed(out, "threshold_snr") == result.params["detect_suggestion"]["threshold_snr"]
    assert "after --background none;" in out


def test_suggest_says_where_the_overlay_it_names_is(
    movie_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The default block names the overlay's place on its "check" row; the
    # note, printed whole by --verbose, gains the same pointer.
    assert cli.main(["suggest", str(movie_path)]) == 0
    assert "check         the Detections layer of mtrack track --html PAGE.html" in (
        capsys.readouterr().out
    )
    assert cli.main(["suggest", str(movie_path), "--verbose"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(
        "Measured on 10 of 12 frames after background subtraction (--background gaussian)"
    )
    pointer = (
        " (The overlay is the Detections layer of the review page that "
        "mtrack track --html PAGE.html writes.)"
    )
    note_line = next(line for line in out.splitlines() if line.startswith("Spot size measured"))
    assert "the overlay" in note_line
    assert note_line.endswith(pointer), note_line
    # Only the printed copy gains the location; the measured note is unchanged.
    processed, _record = cli._preprocess_movie(
        io.load_movie(str(movie_path), compute_hash=False),
        background="gaussian",
        background_radius_px=cli.inspect.signature(cli.track).parameters[
            "background_radius_px"
        ].default,
        bleach=cli.inspect.signature(cli.track).parameters["bleach"].default,
        correct_drift=False,
        denoise_method=cli.inspect.signature(cli.track).parameters["denoise"].default,
        denoise_sigma=cli.inspect.signature(cli.track).parameters["denoise_sigma"].default,
    )
    note = detect.suggest_params(processed)["note"]
    assert "Detections layer" not in note
    assert note_line == note + pointer


def test_suggest_names_the_noise_floor_in_words(
    movie_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The suggestion names the measured threshold in plain words."""
    assert cli.main(["suggest", str(movie_path)]) == 0
    row = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("threshold "))
    assert "(from the noise floor) →" in row and "null_floor" not in row, row
    assert row.count("noise floor") == 1, row

"""What mtrack prints about a plain TIFF of spots that move 4 px a frame.

An outside reader made this movie: 40 round spots, sigma 1.5 px, each moving
4 px a frame on a straight line, 60 frames, no axes in the file. The marker
statistic (bright pixels still bright 3 frames later) reads 0.03 on it, under
the 0.035 noise floor, because each spot moves 12 px in 3 frames. The lines
built from that statistic must not say that nothing moves or that the movie
is noise.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import shlex

import numpy as np
import pytest
import tifffile

from mtrack import cli
from mtrack.axis_guess import guess_stack_axis
from mtrack.marker_guess import guess_marker


def _fast_spots(
    frames: int = 30, side: int = 256, spots: int = 40, step_px: float = 4.0, truth: list | None = None
) -> np.ndarray:
    rng = np.random.default_rng(12345)
    margin = 7
    positions = rng.uniform(margin, side - margin, size=(spots, 2))
    angles = rng.uniform(0, 2 * np.pi, size=spots)
    velocity = step_px * np.column_stack((np.sin(angles), np.cos(angles)))
    yy, xx = np.mgrid[0:side, 0:side]
    movie = np.empty((frames, side, side), dtype=np.uint16)
    for frame in range(frames):
        image = rng.normal(100, 8, size=(side, side))
        for y, x in positions:
            if truth is not None:
                truth.append((frame, y, x))
            image += 180 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.5**2))
        movie[frame] = np.clip(np.rint(image), 0, 65535).astype(np.uint16)
        positions += velocity
        outside = ((positions < margin) | (positions >= side - margin)).any(axis=1)
        positions[outside] = rng.uniform(margin, side - margin, size=(int(outside.sum()), 2))
    return movie


def test_the_statistic_reads_like_noise_on_fast_spots() -> None:
    # The premise: the classifier cannot call these comets, so the words must carry it.
    judged = guess_marker(_fast_spots())
    assert judged["guess"] is None and judged["persistence"] < 0.035, judged


def test_axes_refusal_does_not_say_nothing_moves(tmp_path) -> None:
    movie = _fast_spots()
    assert "nothing moves" not in guess_stack_axis(movie)["basis"]
    path = tmp_path / "own.tif"
    tifffile.imwrite(path, movie, photometric="minisblack", metadata=None)
    from mtrack.io import load_movie

    with pytest.raises(ValueError) as refused:
        load_movie(path)
    with pytest.raises(ValueError) as raised:
        cli._plain_stack_axis(str(path), argparse.Namespace(axes=None), refused.value)
    text = str(raised.value)
    assert "nothing moves" not in text and "the image cannot tell: every plane is in focus." in text, text


def test_a_still_stack_still_says_nothing_moves() -> None:
    rng = np.random.default_rng(3)
    still = np.repeat(_fast_spots(frames=1), 12, axis=0).astype(np.float64)
    still += rng.normal(0, 2, still.shape)
    judged = guess_stack_axis(still)
    assert judged["axis"] is None and judged["persistence"] > 0.55, judged
    assert judged["basis"] == "every plane is in focus but nothing moves between planes"


@pytest.fixture(scope="module")
def tracked(tmp_path_factory) -> tuple[str, str]:
    """The reply of `mtrack track own.tif --axes TYX`, uncalibrated, and the movie's path."""
    folder = tmp_path_factory.mktemp("fast")
    path = folder / "own.tif"
    tifffile.imwrite(path, _fast_spots(), photometric="minisblack", metadata=None)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert cli.main(["track", str(path), "--axes", "TYX", "-o", str(folder / "r.json")]) == 0
    return buffer.getvalue(), str(path)


def test_an_inconclusive_marker_line_says_so_and_names_the_flag(tracked) -> None:
    out, _ = tracked
    marker = [line for line in out.splitlines() if line.startswith("Marker: ")]
    assert marker == [
        "Marker: EB comets assumed (image inconclusive); confirm with --marker-mode comet."
    ], out
    assert len(marker[0].split()) <= 12
    assert "noise" not in out, out


def test_an_uncalibrated_reply_says_what_is_withheld_and_what_is_given(tracked) -> None:
    out, _ = tracked
    lines = out.splitlines()
    assert lines[0].startswith("Track speed: ") and " px/frame " in lines[0], out
    assert "Pixels and frames only; µm and seconds need calibration." in lines, out
    assert "every distance" not in out, out


def test_a_reply_missing_only_the_pixel_size_keeps_seconds(tmp_path) -> None:
    path = tmp_path / "own.tif"
    tifffile.imwrite(path, _fast_spots(), photometric="minisblack", metadata=None)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert cli.main(["track", str(path), "--axes", "TYX", "--frame-interval-s", "2",
                         "-o", str(tmp_path / "r.json")]) == 0
    lines = buffer.getvalue().splitlines()
    assert "Distances in pixels only; µm needs calibration." in lines, lines


def test_an_import_whose_positions_passed_says_what_was_checked(tmp_path) -> None:
    truth: list = []
    path = tmp_path / "own.tif"
    tifffile.imwrite(path, _fast_spots(truth=truth), photometric="minisblack", metadata=None)
    spots = tmp_path / "spots.csv"
    spots.write_text("frame,y_px,x_px\n" + "".join(f"{f},{y:.3f},{x:.3f}\n" for f, y, x in truth))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert cli.main(["track", str(path), "--axes", "TYX", "--pixel-size-um", "0.1",
                         "--frame-interval-s", "2", "--detections", str(spots),
                         "--detector-name", "mydetector", "-o", str(tmp_path / "r.json")]) == 0
    first = buffer.getvalue().splitlines()[0]
    assert "Positions match the movie, but the detector's spot choices are unchecked" in first, first
    assert "cannot check" not in first, first


def test_the_next_line_after_tracking_is_a_command_with_the_movie(tracked) -> None:
    out, movie = tracked
    nxt = [line for line in out.splitlines() if line.startswith("Next: ")]
    assert len(nxt) == 1, out
    # The blanks are named before the command, so a person replaces them before pasting it.
    instruction, _, command = nxt[0].partition(" and run ")
    assert instruction == "Next: For µm/min, replace UM_PER_PIXEL and SECONDS_PER_FRAME with your microscope's values", nxt
    words = shlex.split(command)
    assert words[:2] == ["mtrack", "track"] and movie in words and words[-1] == "--verbose", nxt
    # Uncalibrated: one named blank per missing calibration value (here both), and no other blank.
    blanks = {f"{flag}={name}": f"{flag}=1" for flag, name in cli._CALIBRATION_BLANKS.items()}
    found = [word for word in words if re.fullmatch(r"(--[a-z-]+=)?[A-Z]+(_[A-Z]+)+", word)]
    assert sorted(found) == sorted(blanks), nxt
    parsed = cli._build_parser().parse_args([blanks.get(word, word) for word in words[1:]])
    assert parsed.axes is not None and parsed.output is None, parsed


def test_the_check_step_becomes_a_command_after_curation(tracked, tmp_path) -> None:
    from mtrack import io as mtrack_io

    _, movie = tracked
    result = mtrack_io.read_result(os.path.join(os.path.dirname(movie), "r.json"))
    step = "mtrack check on the movie with --max-distance-px {:.1f}".format(5.4)  # mtrack.trust's words
    command = cli._pasteable_check(step, cli._check_command_for_result(result))
    words = shlex.split(command)
    assert words[:2] == ["mtrack", "check"] and os.path.basename(words[2]) == "own.tif", command
    assert "--axes=TYX" in words and words[-1] == "--max-distance-px=5.4", command
    cli._build_parser().parse_args(words[1:])
    assert cli._pasteable_check("image faster (shorter frame interval).", cli._check_command_for_result(result)) is None

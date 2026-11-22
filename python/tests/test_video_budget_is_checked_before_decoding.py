"""A video's size is checked against the decode budget before it is decoded.

A 16,815-byte .mp4 of 300 black 1024 x 1024 frames reached 2.3 GB of memory
before the budget refused it, because every frame was decoded into a list and
then stacked into a second copy. Frame count times frame shape is now checked
first, and the frames go into one preallocated array.

The tests at the end build real videos with imageio-ffmpeg's own FFmpeg and
skip when it is missing. Each frame shows its source frame number in binary,
as eight dark or bright stripes, so a loaded frame can be identified after
lossy compression.

- A 22,795-byte video of three 8192 x 8192 frames reached 512 MB in Python and
  1.8 GB in FFmpeg against a 50 MB budget before mtrack refused it: imageio
  decoded frame 0 to report the frame size, twice, and FFmpeg decoded every
  frame to count them. The size and the frames the container holds are now
  read from its headers, and nothing decodes until the budget passes.
- imageio's FFmpeg pipe resampled a variable-rate video to a constant rate, so
  a 59-frame video decoded to 116 frames: a whole load was refused, and a
  frame range returned repeats of earlier frames under later frame numbers.
"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import warnings

import numpy as np
import pytest

from mtrack import io as mtrack_io

iio = pytest.importorskip("imageio.v3")

ENV = "MTRACK_MAX_DECODE_BYTES"


def _fake_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frames: list[np.ndarray],
                *, count: int | None, shape: tuple[int, ...] | None) -> list[int]:
    path = tmp_path / "movie.mp4"
    path.write_bytes(b"the fake backend replaces the container")
    pulled: list[int] = []

    def fake_iterator(_path, *, plugin, **_options):
        for index, frame in enumerate(frames):
            pulled.append(index)
            yield frame

    monkeypatch.setattr(iio, "imiter", fake_iterator)
    if count is None:
        def no_count(*_args):
            raise RuntimeError("no count")
        monkeypatch.setattr(mtrack_io, "_video_frame_count", no_count)
    else:
        monkeypatch.setattr(mtrack_io, "_video_frame_count", lambda *_args: count)
    monkeypatch.setattr(
        mtrack_io, "_video_header",
        lambda *_args: (count, None if shape is None else (shape, np.dtype(np.uint8))),
    )
    return pulled


def test_a_declared_frame_size_is_refused_before_any_frame_is_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = [np.zeros((1024, 1024, 3), np.uint8)] * 3
    pulled = _fake_video(tmp_path, monkeypatch, frames, count=300, shape=(1024, 1024, 3))
    monkeypatch.setenv(ENV, "50000000")
    with pytest.raises(ValueError) as refused:
        mtrack_io.load_movie(tmp_path / "movie.mp4", compute_hash=False)
    # 300 x 1024 x 1024 x 3 decoded bytes plus 300 x 1024 x 1024 x 4 of float32.
    assert "needs 2,202,009,600 bytes" in str(refused.value)
    assert pulled == []


def test_without_a_declared_size_the_first_frame_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = [np.zeros((64, 64, 3), np.uint8)] * 4
    pulled = _fake_video(tmp_path, monkeypatch, frames, count=1000, shape=None)
    monkeypatch.setenv(ENV, "1000000")
    with pytest.raises(ValueError, match="needs 28,672,000 bytes"):
        mtrack_io.load_movie(tmp_path / "movie.mp4", compute_hash=False)
    assert pulled == [0]


def test_frames_go_into_one_array_without_a_stacked_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = [np.full((6, 7), index, np.uint8) for index in range(5)]
    _fake_video(tmp_path, monkeypatch, frames, count=5, shape=(6, 7))

    def no_stack(*_args, **_kwargs):
        raise AssertionError("np.stack copied the decoded frames")

    monkeypatch.setattr(np, "stack", no_stack)
    with pytest.warns(UserWarning, match="lossily-compressed"):
        movie = mtrack_io.load_movie(tmp_path / "movie.mp4", compute_hash=False)
    assert [float(frame[0, 0]) for frame in movie.frames] == [0, 1, 2, 3, 4]


def test_a_video_with_more_frames_than_its_count_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = [np.zeros((6, 7), np.uint8)] * 5
    _fake_video(tmp_path, monkeypatch, frames, count=3, shape=(6, 7))
    with pytest.raises(ValueError, match="decoded to more frames than the 3 counted before decoding"):
        mtrack_io.load_movie(tmp_path / "movie.mp4", compute_hash=False)


def test_without_a_frame_count_decoding_stops_when_the_budget_is_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = [np.zeros((100, 100, 3), np.uint8)] * 50
    pulled = _fake_video(tmp_path, monkeypatch, frames, count=None, shape=None)
    # Each frame: 30,000 bytes held twice (list and stack) plus 40,000 of
    # float32, so five frames fit 500,000 bytes and the sixth does not.
    monkeypatch.setenv(ENV, "500000")
    with pytest.raises(ValueError, match="stopped after 6 frames"):
        mtrack_io.load_movie(tmp_path / "movie.mp4", compute_hash=False)
    assert pulled == [0, 1, 2, 3, 4, 5]


def test_colour_video_is_converted_frame_by_frame_into_float32(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    colour = np.zeros((4, 6, 7, 3), np.uint8)
    colour[..., 0], colour[..., 1], colour[..., 2] = 200, 50, 200
    _fake_video(tmp_path, monkeypatch, list(colour), count=4, shape=(6, 7, 3))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = mtrack_io.load_movie(tmp_path / "movie.mp4", compute_hash=False)
    assert any("colour video" in str(w.message) for w in caught)
    expected = np.float32(0.2125 * 200 + 0.7154 * 50 + 0.0721 * 200)
    assert movie.frames.dtype == np.float32
    np.testing.assert_array_equal(movie.frames, np.full((4, 6, 7), expected, np.float32))


def test_a_real_video_is_refused_before_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("imageio_ffmpeg")
    path = tmp_path / "black.mp4"
    try:
        iio.imwrite(path, np.zeros((30, 64, 64, 3), np.uint8), fps=10, codec="libx264")
    except Exception as exc:  # pragma: no cover - depends on the local encoder
        pytest.skip(f"no H.264 encoder here: {exc}")

    real_imiter = iio.imiter

    def must_not_decode(*_args, **_kwargs):
        raise AssertionError("the budget check ran after decoding started")

    monkeypatch.setattr(iio, "imiter", must_not_decode)
    monkeypatch.setenv(ENV, "100000")
    with pytest.raises(ValueError, match=r"black\.mp4: loading this movie needs 860,160 bytes"):
        mtrack_io.load_movie(path, compute_hash=False)
    monkeypatch.setattr(iio, "imiter", real_imiter)
    monkeypatch.setenv(ENV, "860160")
    with pytest.warns(UserWarning, match="lossily-compressed"):
        assert mtrack_io.load_movie(path, compute_hash=False).frames.shape == (30, 64, 64)


# ------------------------------------------------------- real containers

SIDE = 32


def _ffmpeg() -> str:
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover - depends on the install
        pytest.skip(f"imageio-ffmpeg has no FFmpeg here: {exc}")


def _frame(index: int) -> np.ndarray:
    """Stripe b (4 pixels wide) is bright when bit b of ``index`` is set."""
    bits = (index >> np.arange(8)) & 1
    return np.repeat(np.where(bits, 220, 30).astype(np.uint8), SIDE // 8)[None, :].repeat(SIDE, 0)


def _encode(path: Path, n: int, *, setpts: str | None = None, rate: int = 25) -> Path:
    """Encode ``n`` grey frames, each showing its index (:func:`_frame`).

    ``setpts`` gives the frames variable timestamps. libx264 is tried first,
    then FFmpeg's built-in MPEG-4 encoder.
    """
    exe = _ffmpeg()
    listing = subprocess.run(
        [exe, "-hide_banner", "-h", "long"], capture_output=True, check=False
    ).stdout.decode("utf-8", "replace")
    vfr = (["-fps_mode", "vfr"] if re.search(r"^\s*-fps_mode", listing, re.M)
           else ["-vsync", "vfr"])
    raw = np.stack([_frame(k) for k in range(n)]).tobytes()
    timing = (["-vf", f"setpts={setpts}", *vfr] if setpts else [])
    for codec in (["-c:v", "libx264", "-g", "1000"], ["-c:v", "mpeg4", "-q:v", "2"]):
        done = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-f", "rawvideo",
             "-pix_fmt", "gray", "-s", f"{SIDE}x{SIDE}", "-r", str(rate), "-i", "-",
             *timing, *codec, "-pix_fmt", "yuv420p", "-y", str(path)],
            input=raw, capture_output=True, check=False,
        )
        if done.returncode == 0 and path.stat().st_size > 0:
            return path
    pytest.skip("this FFmpeg cannot encode a test video")


def _source_frames(frames: np.ndarray) -> list[int]:
    """The source frame each loaded frame holds, read from its stripes."""
    found = []
    for frame in frames:
        stripes = frame.reshape(SIDE, 8, SIDE // 8).mean(axis=(0, 2))
        assert np.all((stripes < 70) | (stripes > 180)), stripes
        found.append(int(sum(1 << bit for bit in range(8) if stripes[bit] > 125)))
    return found


def _watch_decoding(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[list[str]]]:
    """Record every imageio and imageio-ffmpeg call that decodes, and every child.

    imageio's FFmpeg ``improps`` decodes frame 0, ``count_frames_and_secs``
    decodes every frame in FFmpeg, and ``imiter``, ``imread``, ``imopen`` and
    ``read_frames`` start a decode. The watchers record and pass through, so a
    caller that swallows exceptions cannot hide a call.
    """
    import imageio_ffmpeg

    called: list[str] = []
    for module, names in (
        (iio, ("imiter", "imread", "improps", "immeta", "imopen")),
        (imageio_ffmpeg, ("read_frames", "count_frames_and_secs")),
    ):
        for name in names:
            original = getattr(module, name)

            def watched(*args, _name=name, _original=original, **kwargs):
                called.append(_name)
                return _original(*args, **kwargs)

            monkeypatch.setattr(module, name, watched)
    children: list[list[str]] = []
    real_popen = subprocess.Popen

    class Recorded(real_popen):  # type: ignore[misc, valid-type]
        def __init__(self, args, *rest, **kwargs):
            children.append([str(arg) for arg in args] if isinstance(args, (list, tuple)) else [str(args)])
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    return called, children


def test_a_real_video_is_refused_before_anything_decodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _encode(tmp_path / "grey.mp4", 30)
    exe = _ffmpeg()
    called, children = _watch_decoding(monkeypatch)
    # 30 frames of 32 x 32 decode to RGB (3 bytes a pixel) and a float32 copy.
    needed = 30 * SIDE * SIDE * (3 + 4)
    monkeypatch.setenv(ENV, str(needed - 1))
    with pytest.raises(ValueError, match=rf"grey\.mp4: loading this movie needs {needed:,} bytes"):
        mtrack_io.load_movie(path, compute_hash=False)
    assert called == [], f"decoding started before the budget refused the video: {called}"
    ffmpeg_runs = [argv for argv in children if argv and argv[0] == exe]
    assert ffmpeg_runs, "the frame count and size come from FFmpeg"
    for argv in ffmpeg_runs:
        listing = argv[1:] == ["-hide_banner", "-h", "long"]
        stream_copy = (
            "-c" in argv and argv[argv.index("-c") + 1] == "copy"
            and "-nofind_stream_info" in argv
        )
        assert listing or stream_copy, f"FFmpeg ran a decoder before the refusal: {argv}"

    monkeypatch.setenv(ENV, str(needed))
    with pytest.warns(UserWarning, match="lossily-compressed"):
        movie = mtrack_io.load_movie(path, compute_hash=False)
    assert movie.frames.shape == (30, SIDE, SIDE)
    assert _source_frames(movie.frames) == list(range(30))


def test_the_header_bounds_the_frames_and_the_count_matches_the_decode(tmp_path: Path) -> None:
    """An edit list hides 15 of 50 packets: the header says 50, a decode gives 35.

    The header's count only bounds the budget check; the frames recorded are
    the 35 the video presents, source frames 15 to 49.
    """
    source = _encode(tmp_path / "source.mp4", 50)
    cut = tmp_path / "cut.mp4"
    done = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", "0.6", "-i", str(source),
         "-c", "copy", "-y", str(cut)],
        capture_output=True, check=False,
    )
    if done.returncode != 0:
        pytest.skip("this FFmpeg cannot cut a video without re-encoding it")
    held, declared = mtrack_io._video_header(cut, iio)
    presented = mtrack_io._video_frame_count(cut, iio)
    if held == presented:
        pytest.skip("this FFmpeg wrote no edit list")
    assert declared == ((SIDE, SIDE, 3), np.dtype(np.uint8))
    assert held == 50 and presented == 35
    with pytest.warns(UserWarning, match="lossily-compressed"):
        movie = mtrack_io.load_movie(cut, compute_hash=False)
    assert _source_frames(movie.frames) == list(range(15, 50))
    with pytest.warns(UserWarning, match="lossily-compressed"):
        tail = mtrack_io.load_movie(cut, frame_range=(-5, None), compute_hash=False)
    assert _source_frames(tail.frames) == list(range(45, 50))
    assert tail.meta.__dict__["_source_frame_indices"] == list(range(30, 35))


def test_a_variable_rate_video_gives_each_source_frame_once(tmp_path: Path) -> None:
    """Frames 0-9 are 1/30 s apart and later ones 3/30 s apart.

    Resampled to 30 fps, each later frame became three, and frames 12 to 19
    of the result were source frames 10 to 13 repeated.
    """
    path = _encode(
        tmp_path / "vfr.mp4", 30, rate=30,
        setpts="'if(lt(N,10),N/30/TB,(10+(N-10)*3)/30/TB)'",
    )
    with pytest.warns(UserWarning, match="lossily-compressed"):
        movie = mtrack_io.load_movie(path, compute_hash=False)
    held = _source_frames(movie.frames)
    # A muxer may leave the last frame out of the presentation.
    assert held == list(range(len(held))) and len(held) >= 28, held
    assert movie.meta.__dict__["_source_n_frames"] == len(held)
    with pytest.warns(UserWarning, match="lossily-compressed"):
        chosen = mtrack_io.load_movie(path, frame_range=(12, 20), compute_hash=False)
    assert chosen.meta.__dict__["_source_frame_indices"] == list(range(12, 20))
    assert _source_frames(chosen.frames) == list(range(12, 20))
    with pytest.warns(UserWarning, match="lossily-compressed"):
        strided = mtrack_io.load_movie(path, frame_range=(5, 25, 5), compute_hash=False)
    assert _source_frames(strided.frames) == [5, 10, 15, 20]


def test_a_frame_range_from_the_end_is_bounded_by_the_frames_it_can_select() -> None:
    """Frames -10 to 5 select 5 of 12 frames and none of 100."""
    for held in range(0, 40):
        for start, stop, step in [(-10, 5, None), (-3, 30, 2), (2, -4, 3), (None, 7, None),
                                  (-12, None, 4), (5, None, None), (-1, 0, None)]:
            bound = mtrack_io._most_frames_selected(held, slice(start, stop, step))
            assert bound >= max(len(range(n)[slice(start, stop, step)]) for n in range(held + 1))

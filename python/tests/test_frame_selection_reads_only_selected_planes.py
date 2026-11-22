"""Read only the planes selected by the frame range, channel and Z options. Use a decode
budget that admits the selection for each layout. One sparse TIFF is 4.6 GB in
apparent size and takes a few kilobytes on disk.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import struct
import tracemalloc
import warnings

import numpy as np
import pytest
import tifffile

from mtrack import io as mtrack_io

ENV = "MTRACK_MAX_DECODE_BYTES"


class DecodeReached(Exception):
    pass


def _watch_asarray(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []
    original = tifffile.TiffPageSeries.asarray

    def watched(series, *args, **kwargs):
        calls.append(kwargs.get("key", args[0] if args else None))
        return original(series, *args, **kwargs)

    monkeypatch.setattr(tifffile.TiffPageSeries, "asarray", watched)
    return calls


def _write_stk(path: Path, planes: np.ndarray, declared: int | None = None) -> Path:
    """A MetaMorph .stk: every plane in one IFD, timestamps marking time.

    ``declared`` states more planes than the file holds.
    """
    n, h, w = planes.shape
    data = planes.astype("<u2").tobytes()
    n = declared or n
    uic2 = np.zeros((n, 6), "<u4")
    uic2[:, 1] = 1  # ZDistance 0/1: no Z
    uic2[:, 2] = uic2[:, 4] = 2460000  # julian day
    uic2[:, 3] = np.arange(n) * 1000 + 1  # TimeCreated in ms: one per second
    uic2[:, 5] = 1
    uic1 = struct.pack("<4I", 0, 0, 1, 0)  # AutoScale=0, MinScale=0
    data_off = 8
    uic2_off = data_off + len(data)
    uic1_off = uic2_off + uic2.nbytes
    ifd_off = uic1_off + len(uic1)
    entries = [
        (256, 4, 1, w), (257, 4, 1, h), (258, 3, 1, 16), (259, 3, 1, 1),
        (262, 3, 1, 1), (273, 4, 1, data_off), (277, 3, 1, 1), (278, 4, 1, h),
        (279, 4, 1, h * w * 2), (33628, 4, 2, uic1_off), (33629, 5, n, uic2_off),
    ]
    ifd = struct.pack("<H", len(entries))
    for tag, kind, count, value in entries:
        if kind == 3:
            ifd += struct.pack("<HHIHH", tag, kind, count, value, 0)
        else:
            ifd += struct.pack("<HHII", tag, kind, count, value)
    ifd += struct.pack("<I", 0)
    path.write_bytes(b"II*\x00" + struct.pack("<I", ifd_off) + data + uic2.tobytes() + uic1 + ifd)
    return path


def _frames(n: int = 12, h: int = 16, w: int = 20) -> np.ndarray:
    return np.random.default_rng(5).integers(0, 4000, (n, h, w), dtype=np.uint16)


@pytest.mark.parametrize("byteorder", ["<", ">"])
def test_a_fiji_stack_stored_in_one_block_loads_a_frame_range_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, byteorder: str
) -> None:
    """Fiji writes a stack over 4 GiB as one IFD with every plane after it.

    Fiji writes big-endian TIFFs, so the memory map must read the file's byte
    order: mapped in the machine's order, the pixels come back byte-swapped.
    """
    frames = _frames()
    path = tmp_path / "fiji_big.tif"
    tifffile.imwrite(path, frames, imagej=True, truncate=True, byteorder=byteorder,
                     metadata={"axes": "TYX"})
    with tifffile.TiffFile(path) as tif:
        series = tif.series[0]
        assert len(series.pages) == 1 and series.dataoffset is not None
        assert tif.byteorder == byteorder
    calls = _watch_asarray(monkeypatch)
    # Three 16 x 20 frames: 1,920 bytes mapped plus 3,840 bytes of float32.
    monkeypatch.setenv(ENV, str(1_920 + 3_840))
    movie = mtrack_io.load_movie(path, frame_range=(3, 12, 3), compute_hash=False)
    np.testing.assert_array_equal(movie.frames, frames[3:12:3].astype(np.float32))
    assert movie.meta.__dict__["_source_n_frames"] == 12
    assert movie.meta.__dict__["_source_frame_indices"] == [3, 6, 9]
    assert movie.frames.flags.writeable and not isinstance(movie.frames, np.memmap)
    assert calls == [], "the stack is memory-mapped and sliced, not decoded"
    with pytest.raises(ValueError, match=r"needs 23,040 bytes: 7,680 bytes of decoded"):
        mtrack_io.load_movie(path, compute_hash=False)


def test_a_metamorph_stk_loads_a_frame_range_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = _frames(n=9)
    path = _write_stk(tmp_path / "movie.stk", frames)
    with tifffile.TiffFile(path) as tif:
        assert tif.is_stk and tif.series[0].axes == "TYX"
        assert tif.series[0].shape == frames.shape
    monkeypatch.setenv(ENV, str(2 * 640 + 2 * 1_280))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        movie = mtrack_io.load_movie(path, frame_range=(7, 9), compute_hash=False)
    np.testing.assert_array_equal(movie.frames, frames[7:9].astype(np.float32))
    assert movie.meta.__dict__["_source_frame_indices"] == [7, 8]


def test_a_hyperstack_reads_only_the_pages_of_the_chosen_frames_channel_and_plane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TZCYX pages run t, then z, then c: page = t*6 + z*2 + c here."""
    array = np.random.default_rng(6).integers(0, 4000, (5, 3, 2, 8, 9), dtype=np.uint16)
    path = tmp_path / "hyper.tif"
    tifffile.imwrite(path, array, imagej=True, metadata={"axes": "TZCYX"})
    calls = _watch_asarray(monkeypatch)
    # Two pages of 8 x 9 uint16 (288 bytes) and two float32 frames (576 bytes).
    monkeypatch.setenv(ENV, "864")
    movie = mtrack_io.load_movie(path, frame_range=(1, 4, 2), channel=1, z=2, compute_hash=False)
    assert calls == [[11, 23]]
    np.testing.assert_array_equal(movie.frames, array[1:4:2, 2, 1].astype(np.float32))
    movie = mtrack_io.load_movie(path, frame_range=(4, 5), channel=0, z="middle", compute_hash=False)
    assert calls[-1] == [26]
    np.testing.assert_array_equal(movie.frames, array[4:5, 1, 0].astype(np.float32))
    monkeypatch.setenv(ENV, "863")
    with pytest.raises(ValueError, match="needs 864 bytes"):
        mtrack_io.load_movie(path, frame_range=(1, 4, 2), channel=1, z=2, compute_hash=False)
    with pytest.raises(ValueError, match=r"No channel 2: this file has 2, counted from 0\. Choose channel 0 or 1\."):
        mtrack_io.load_movie(path, channel=2, compute_hash=False)


@pytest.mark.parametrize("byteorder", ["<", ">"])
def test_a_hyperstack_stored_in_one_block_projects_only_the_chosen_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, byteorder: str
) -> None:
    array = np.random.default_rng(7).integers(0, 4000, (6, 3, 2, 8, 9), dtype=np.uint16)
    path = tmp_path / "hyper_block.tif"
    tifffile.imwrite(path, array, imagej=True, truncate=True, byteorder=byteorder,
                     metadata={"axes": "TZCYX"})
    with tifffile.TiffFile(path) as tif:
        assert len(tif.series[0].pages) == 1 and tif.byteorder == byteorder
    # Two frames x 3 Z x 1 channel mapped (864 bytes), the float32 copy (576
    # bytes) and one 8 x 9 plane of the projection at 8 bytes a pixel (576):
    # Z is projected one time point at a time.
    monkeypatch.setenv(ENV, str(864 + 576 + 576))
    for z in ("max", "mean"):
        movie = mtrack_io.load_movie(
            path, frame_range=(2, 4), channel=1, z=z, compute_hash=False
        )
        reduce = np.max if z == "max" else np.mean
        np.testing.assert_array_equal(
            movie.frames, reduce(array[2:4, :, 1], axis=1).astype(np.float32)
        )
    monkeypatch.setenv(ENV, str(864 + 576 + 576 - 1))
    with pytest.raises(ValueError, match="needs 2,016 bytes: 864 bytes of decoded pixels"):
        mtrack_io.load_movie(path, frame_range=(2, 4), channel=1, z="mean", compute_hash=False)


def test_a_block_stack_shorter_than_its_header_is_refused_plainly(tmp_path: Path) -> None:
    path = _write_stk(tmp_path / "cut.stk", _frames(n=2), declared=9)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match=r"cut\.stk: the TIFF header says its pixels end at byte"):
            mtrack_io.load_movie(path, frame_range=(0, 2), compute_hash=False)


def _sparse_files_supported(folder: Path) -> bool:
    probe = folder / "sparse.probe"
    with open(probe, "wb") as handle:
        handle.seek(64 << 20)
        handle.write(b"\0")
    try:
        blocks = getattr(probe.stat(), "st_blocks", None)
        return blocks is not None and blocks * 512 < (1 << 20)
    finally:
        probe.unlink()


def test_a_frame_range_of_a_4_6_gb_fiji_stack_loads_without_reading_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read from a Fiji TIFF with one IFD for 1,100 x 1,024 x 2,048 uint16 pixels.

    The file is sparse, so it takes a few kilobytes on disk. The base refused
    any frame range of it ("safety limit 512 MiB"); 50 frames need 629 MB.
    """
    if not _sparse_files_supported(tmp_path):
        pytest.skip("this file system does not store sparse files")
    path = tmp_path / "fiji_4g.tif"
    shape = (1100, 1024, 2048)
    tifffile.imwrite(path, shape=shape, dtype=np.uint16, imagej=True, truncate=True,
                     metadata={"axes": "TYX"})
    marker = np.arange(1024 * 2048, dtype=np.uint16).reshape(1024, 2048)
    with tifffile.TiffFile(path) as tif:
        offset = tif.series[0].dataoffset
    plane = 1024 * 2048 * 2
    with open(path, "r+b") as handle:
        handle.seek(offset + 40 * plane)
        handle.write(marker.astype(np.dtype(tif.byteorder + "u2")).tobytes())
    assert path.stat().st_size > 4 << 30
    assert path.stat().st_blocks * 512 < 50 << 20
    monkeypatch.setenv(ENV, str(1 << 30))
    movie = mtrack_io.load_movie(path, frame_range=(0, 50), compute_hash=False)
    assert movie.frames.shape == (50, 1024, 2048)
    np.testing.assert_array_equal(movie.frames[40], marker.astype(np.float32))
    assert not movie.frames[39].any()
    with pytest.raises(ValueError, match="decode budget is 1,073,741,824 bytes"):
        mtrack_io.load_movie(path, compute_hash=False)


def test_a_compressed_stack_in_one_block_says_a_frame_range_will_not_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A zlib volume in one tiled page can only be decoded whole.

    The budget counts every plane and the float32 copy of the frames chosen;
    the refusal says a frame range will not lower it, and the frames chosen
    are a view of the decoded planes, not a copy.
    """
    planes = np.random.default_rng(9).integers(0, 4000, (6, 16, 16), dtype=np.uint16)
    path = tmp_path / "block_zlib.tif"
    tifffile.imwrite(path, planes, volumetric=True, tile=(6, 16, 16), compression="zlib",
                     metadata={"axes": "ZYX"})
    with tifffile.TiffFile(path) as tif:
        series = tif.series[0]
        assert len(series.pages) == 1 and series.dataoffset is None
    calls = _watch_asarray(monkeypatch)
    # Six 16 x 16 uint16 planes decoded (3,072 bytes) and two float32 frames.
    monkeypatch.setenv(ENV, str(3_072 + 2_048 - 1))
    with pytest.raises(ValueError) as refused:
        mtrack_io.load_movie(path, axes="TYX", frame_range=(1, 5, 2), compute_hash=False)
    message = str(refused.value)
    assert "needs 5,120 bytes: 3,072 bytes of decoded pixels" in message
    assert message.endswith(
        "This TIFF stores its planes compressed in one block, which can only be "
        "decoded whole, so a frame range does not lower this. Save the movie "
        "again with one page per plane (Fiji: File > Save As > Tiff) and load a "
        "frame range of that, or raise MTRACK_MAX_DECODE_BYTES on a machine "
        "with more memory."
    )
    assert calls == []
    monkeypatch.setenv(ENV, str(3_072 + 2_048))
    movie = mtrack_io.load_movie(path, axes="TYX", frame_range=(1, 5, 2), compute_hash=False)
    assert calls == [None], "the block is decoded once, whole"
    np.testing.assert_array_equal(movie.frames, planes[1:5:2].astype(np.float32))
    assert movie.meta.__dict__["_source_frame_indices"] == [1, 3]


def test_one_sample_of_a_page_per_frame_colour_stack_reads_only_the_chosen_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decode only the chosen zlib RGB pages, then take the selected colour sample from
    each decoded page.
    """
    rgb = np.random.default_rng(10).integers(0, 255, (5, 16, 20, 3), dtype=np.uint8)
    path = tmp_path / "rgb_pages.tif"
    tifffile.imwrite(path, rgb, photometric="rgb", compression="zlib",
                     metadata={"axes": "TYXS"})
    calls = _watch_asarray(monkeypatch)
    # Three 16 x 20 x 3 pages (2,880 bytes) and three float32 frames (3,840).
    monkeypatch.setenv(ENV, str(2_880 + 3_840))
    movie = mtrack_io.load_movie(path, axes="TYXC", channel=1, frame_range=(1, 4),
                                 compute_hash=False)
    assert calls == [[1, 2, 3]]
    np.testing.assert_array_equal(movie.frames, rgb[1:4, ..., 1].astype(np.float32))
    monkeypatch.setenv(ENV, str(2_880 + 3_840 - 1))
    with pytest.raises(ValueError) as refused:
        mtrack_io.load_movie(path, axes="TYXC", channel=1, frame_range=(1, 4),
                             compute_hash=False)
    assert "needs 6,720 bytes: 2,880 bytes of decoded pixels" in str(refused.value)
    assert "one block" not in str(refused.value)


def test_one_sample_of_an_interleaved_block_is_charged_every_sample_it_maps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading sample 1 of interleaved RGB through a memory map reads every byte.

    The three samples of a pixel are adjacent, so every mapped page becomes
    resident; one-block RGB was charged one sample in three.
    """
    rgb = np.random.default_rng(11).integers(0, 255, (5, 16, 20, 3), dtype=np.uint8)
    path = tmp_path / "rgb_block.tif"
    tifffile.imwrite(path, rgb, imagej=True, truncate=True, photometric="rgb",
                     metadata={"axes": "TYXS"})
    with tifffile.TiffFile(path) as tif:
        assert len(tif.series[0].pages) == 1 and tif.series[0].dataoffset is not None
    # Two frames of 16 x 20 x 3 mapped (1,920 bytes) and two float32 frames.
    monkeypatch.setenv(ENV, str(1_920 + 2_560 - 1))
    with pytest.raises(ValueError, match="needs 4,480 bytes: 1,920 bytes of decoded pixels"):
        mtrack_io.load_movie(path, axes="TYXC", channel=1, frame_range=(2, 4),
                             compute_hash=False)
    monkeypatch.setenv(ENV, str(1_920 + 2_560))
    movie = mtrack_io.load_movie(path, axes="TYXC", channel=1, frame_range=(2, 4),
                                 compute_hash=False)
    np.testing.assert_array_equal(movie.frames, rgb[2:4, ..., 1].astype(np.float32))


@pytest.mark.skipif(os.name == "nt", reason="memory maps hold Windows files open")
def test_selected_frames_from_a_block_stack_are_a_private_float32_copy(tmp_path: Path) -> None:
    frames = _frames(n=4).astype(np.float32)
    path = tmp_path / "float_block.tif"
    tifffile.imwrite(path, frames, imagej=True, truncate=True, metadata={"axes": "TYX"})
    movie = mtrack_io.load_movie(path, frame_range=(1, 3), compute_hash=False)
    assert movie.frames.flags.writeable and movie.frames.flags.c_contiguous
    assert not mtrack_io._is_memory_mapped(movie.frames)
    movie.frames[0, 0, 0] = -1.0
    np.testing.assert_array_equal(
        mtrack_io.load_movie(path, frame_range=(1, 3), compute_hash=False).frames, frames[1:3]
    )


# ------------------------------------------ Z projection charge, measured
#
# A Z projection of a page-per-plane hyperstack was a whole second movie (a
# float64 mean, 8 bytes a pixel) that the charge omitted: an 8-bit
# 200 x 2 x 1024 x 1024 stack charged 1.26 GB peaked at 3.3 GB. Z is now
# projected one time point at a time. The test reads the charge from the
# refusal one byte below it, loads at exactly that budget under tracemalloc,
# which sees numpy's allocations, and holds the traced peak to the charge.

#: Python objects a load makes besides its arrays: headers, metadata, records.
SLACK = 256 << 10


def _charge(monkeypatch: pytest.MonkeyPatch, load) -> int:
    monkeypatch.setenv(ENV, "1")
    with pytest.raises(ValueError) as refused:
        load()
    match = re.search(r"needs ([\d,]+) bytes", str(refused.value))
    assert match, str(refused.value)
    return int(match.group(1).replace(",", ""))


def _traced_peak(load) -> tuple[object, int]:
    tracemalloc.start()
    try:
        value = load()
        return value, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("z", ["mean", "max"])
def test_a_z_projection_of_a_hyperstack_stays_within_its_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, z: str
) -> None:
    """40 frames x 3 Z of 128 x 128 uint8, one zlib page per plane."""
    stack = np.random.default_rng(12).integers(0, 255, (40, 3, 128, 128), dtype=np.uint8)
    path = tmp_path / "tzyx.tif"
    tifffile.imwrite(path, stack, imagej=True, compression="zlib", metadata={"axes": "TZYX"})

    def load():
        return mtrack_io.load_movie(path, z=z, compute_hash=False)

    charge = _charge(monkeypatch, load)
    # The planes, the float32 movie and one float64 plane of the projection.
    assert charge == stack.nbytes + 40 * 128 * 128 * 4 + 128 * 128 * 8
    monkeypatch.setenv(ENV, str(charge))
    movie, peak = _traced_peak(load)
    assert peak <= charge + SLACK, f"traced {peak:,} bytes against a {charge:,}-byte charge"
    reduce = np.mean if z == "mean" else np.max
    np.testing.assert_array_equal(movie.frames, reduce(stack, axis=1).astype(np.float32))


def _whole_array_projection(array: np.ndarray, axes: str, z: str) -> np.ndarray:
    """``_reduce_to_tyx``'s Z projection as it was: the whole array at once."""
    projected = array.max(axis=axes.index("Z")) if z == "max" else array.mean(axis=axes.index("Z"))
    rest = axes.replace("Z", "")
    return np.transpose(projected, [rest.index(axis) for axis in "TYX"]).astype(np.float32)


@pytest.mark.parametrize("axes", ["TZYX", "ZTYX", "TYXZ", "YXZT", "ZYXT"])
@pytest.mark.parametrize("dtype", ["u1", "<u2", ">u2", "<f4", ">f4", "f2", "<i2", "f8"])
@pytest.mark.parametrize("z", ["max", "mean"])
def test_projecting_one_time_point_at_a_time_gives_the_same_values(axes, dtype, z) -> None:
    rng = np.random.default_rng(14)
    shape = {"T": 5, "Z": 9, "Y": 6, "X": 7}
    array = (rng.random([shape[axis] for axis in axes]) * 1000).astype(dtype)
    projected = mtrack_io._reduce_to_tyx(array, axes, 0, z)
    expected = _whole_array_projection(array, axes, z)
    np.testing.assert_array_equal(np.asarray(projected, dtype=np.float32), expected)


def test_a_channel_or_z_refusal_names_the_axes_in_the_file(tmp_path: Path) -> None:
    """A CTYX file asked for a Z slice was told its axes were 'TYX'."""
    path = tmp_path / "ctyx.tif"
    tifffile.imwrite(path, np.zeros((2, 3, 8, 9), np.uint16), photometric="minisblack",
                     metadata={"axes": "CTYX"})
    with pytest.raises(ValueError, match=r"This file has no z axis \(axes CTYX\), so z=1 does not apply"):
        mtrack_io.load_movie(path, z=1, compute_hash=False)
    path = tmp_path / "ztyx.tif"
    tifffile.imwrite(path, np.zeros((2, 3, 8, 9), np.uint16), photometric="minisblack",
                     metadata={"axes": "ZTYX"})
    with pytest.raises(ValueError, match=r"No channel 1: this file has one channel \(axes ZTYX\)"):
        mtrack_io.load_movie(path, channel=1, compute_hash=False)

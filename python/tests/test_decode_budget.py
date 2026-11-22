"""A movie load is refused before decoding when it cannot fit the decode budget.

The budget is ``MTRACK_MAX_DECODE_BYTES`` when set, otherwise physical memory.
It counts the decoded pixels plus the float32 copy ``load_movie`` makes, and it
is checked before every TIFF ``asarray`` and before the float32 copy of an
``.npy``. No test here allocates a large array: decode is intercepted, and the
budget comes from the environment variable or a patched ``os.sysconf``.
"""

from __future__ import annotations

import os
from pathlib import Path
import struct
import warnings

import numpy as np
import pytest
import tifffile

from mtrack import io as mtrack_io

ENV = "MTRACK_MAX_DECODE_BYTES"
GIB = 1 << 30


class DecodeReached(Exception):
    pass


@pytest.fixture
def no_decode(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise DecodeReached()

    monkeypatch.setattr(tifffile.TiffPageSeries, "asarray", refuse)


def _physical_memory(monkeypatch: pytest.MonkeyPatch, total: int) -> None:
    real = os.sysconf
    sizes = {"SC_PHYS_PAGES": total // 4096, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(os, "sysconf", lambda name: sizes[name] if name in sizes else real(name))
    monkeypatch.delenv(ENV, raising=False)


def _padded_huge_tiff(path: Path) -> Path:
    """Two 65,536 x 65,536 uint8 pages declared in a file padded to 1 MiB + 1.

    The padding takes the declared 4 GiB page under the 4096:1 ratio check, so
    only the budget can refuse it.
    """
    side = 65_536
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06">'
        '<Image ID="Image:0"><Pixels ID="Pixels:0" DimensionOrder="XYZCT" '
        f'Type="uint8" SizeX="{side}" SizeY="{side}" SizeZ="1" SizeC="1" SizeT="2">'
        '<Channel ID="Channel:0:0" SamplesPerPixel="1"/>'
        '<TiffData IFD="0" PlaneCount="2"/></Pixels></Image></OME>'
    )
    tifffile.imwrite(
        path, np.zeros((2, 8, 8), np.uint8), compression="zlib",
        description=xml, photometric="minisblack", metadata=None,
    )
    data = bytearray(path.read_bytes())
    endian = "<" if data[:2] == b"II" else ">"
    offset = struct.unpack_from(endian + "I", data, 4)[0]
    while offset:
        count = struct.unpack_from(endian + "H", data, offset)[0]
        for index in range(count):
            entry = offset + 2 + index * 12
            tag = struct.unpack_from(endian + "H", data, entry)[0]
            if tag in (256, 257, 278):
                struct.pack_into(endian + "H", data, entry + 2, 4)
                struct.pack_into(endian + "I", data, entry + 8, side)
        offset = struct.unpack_from(endian + "I", data, offset + 2 + count * 12)[0]
    data.extend(b"\0" * (((1 << 20) + 1) - len(data)))
    path.write_bytes(data)
    return path


def test_a_padded_tiff_page_is_refused_before_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_decode: None
) -> None:
    path = _padded_huge_tiff(tmp_path / "padded.tif")
    monkeypatch.setenv(ENV, str(8 * GIB))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError) as caught:
            mtrack_io.load_movie(path, frame_range=range(1))
    message = str(caught.value)
    # One page: 4 GiB of uint8 plus 16 GiB of float32.
    assert "needs 21,474,836,480 bytes (20.0 GiB)" in message
    assert "decode budget is 8,589,934,592 bytes (8.0 GiB), from MTRACK_MAX_DECODE_BYTES" in message
    assert message.index("--max-frames") < message.index("crop or bin") < message.index(
        "raise MTRACK_MAX_DECODE_BYTES on a machine with more memory"
    )


def test_the_default_budget_is_physical_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_decode: None
) -> None:
    path = _padded_huge_tiff(tmp_path / "padded.tif")
    _physical_memory(monkeypatch, 16 * GIB)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match="from this machine's physical memory"):
            mtrack_io.load_movie(path, frame_range=range(1))


def _small_tiff(path: Path) -> Path:
    rng = np.random.default_rng(3)
    # One page per frame, the layout whose frames are selected before decode.
    tifffile.imwrite(
        path, rng.integers(0, 4000, (3, 8, 8), dtype=np.uint16),
        imagej=True, metadata={"axes": "TYX"},
    )
    return path


def test_a_whole_series_read_is_checked_and_loads_at_exactly_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _small_tiff(tmp_path / "small.tif")
    monkeypatch.delenv(ENV, raising=False)
    expected = mtrack_io.load_movie(path, axes="TYX").frames
    # 3 x 8 x 8 uint16 decodes to 384 bytes; its float32 copy is 768 bytes.
    monkeypatch.setenv(ENV, "1152")
    np.testing.assert_array_equal(mtrack_io.load_movie(path, axes="TYX").frames, expected)
    monkeypatch.setenv(ENV, "1151")
    with monkeypatch.context() as patch:
        patch.setattr(tifffile.TiffPageSeries, "asarray", lambda *a, **k: (_ for _ in ()).throw(DecodeReached()))
        with pytest.raises(ValueError, match=r"needs 1,152 bytes: 384 bytes .* budget is 1,151 bytes"):
            mtrack_io.load_movie(path, axes="TYX")


def test_selected_frames_are_budgeted_by_the_frames_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _small_tiff(tmp_path / "small.tif")
    # One 8 x 8 uint16 page: 128 bytes decoded plus 256 bytes of float32.
    monkeypatch.setenv(ENV, "384")
    movie = mtrack_io.load_movie(path, axes="TYX", frame_range=range(1))
    assert movie.frames.shape == (1, 8, 8)
    monkeypatch.setenv(ENV, "383")
    with pytest.raises(ValueError, match="needs 384 bytes"):
        mtrack_io.load_movie(path, axes="TYX", frame_range=range(1))


def test_the_whole_tiff_reader_checks_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_decode: None
) -> None:
    path = tmp_path / "plane.tif"
    tifffile.imwrite(path, np.zeros((8, 8), np.uint16))
    monkeypatch.setenv(ENV, "383")
    with pytest.raises(ValueError, match="needs 384 bytes"):
        mtrack_io._read_whole_tiff(path)


def test_an_npy_is_checked_at_its_float32_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "movie.npy"
    np.save(path, np.zeros((4, 8, 8), np.uint16))
    # Memory-mapped, so only the 4 x 8 x 8 float32 copy counts: 1,024 bytes.
    monkeypatch.setenv(ENV, "1023")
    with pytest.raises(ValueError, match=r"needs 1,024 bytes: 0 bytes of decoded pixels"):
        mtrack_io.load_movie(path, axes="TYX")
    movie = mtrack_io.load_movie(path, axes="TYX", frame_range=range(2))
    assert movie.frames.shape == (2, 8, 8)


@pytest.mark.parametrize("value", ["0", "-1", "32G", "1e9", "1.5", "abc", "１２"])
def test_the_budget_variable_must_be_a_positive_whole_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    path = _small_tiff(tmp_path / "small.tif")
    monkeypatch.setenv(ENV, value)
    with pytest.raises(ValueError, match="MTRACK_MAX_DECODE_BYTES must be a positive whole number of bytes"):
        mtrack_io.load_movie(path, axes="TYX")


def test_an_empty_budget_variable_counts_as_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV, "  ")
    assert mtrack_io.load_movie(_small_tiff(tmp_path / "small.tif"), axes="TYX").n_frames == 3


def test_without_a_readable_physical_memory_there_is_no_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(_name: str) -> int:
        raise ValueError("unrecognized configuration name")

    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(os, "sysconf", unreadable)
    assert mtrack_io._decode_budget()[0] is None
    assert mtrack_io.load_movie(_small_tiff(tmp_path / "small.tif"), axes="TYX").n_frames == 3


def test_a_2048_square_500_frame_16_bit_movie_fits_a_16_gib_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decoded = 2048 * 2048 * 2 * 500  # 4,194,304,000 bytes
    working = 2048 * 2048 * 4 * 500  # 8,388,608,000 bytes
    _physical_memory(monkeypatch, 16 * GIB)
    mtrack_io._refuse_over_decode_budget("camera.tif", decoded, working)
    _physical_memory(monkeypatch, 8 * GIB)
    with pytest.raises(ValueError, match=r"needs 12,582,912,000 bytes \(11\.7 GiB\)"):
        mtrack_io._refuse_over_decode_budget("camera.tif", decoded, working)

"""Inputs whose headers claim more than the file holds, or name other files.

Each test stops the allocation it guards against with a sentinel, so a
regression fails fast instead of reserving gigabytes.
"""
from __future__ import annotations

import json
import math
import re
import struct
import time
import tracemalloc
import warnings
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

tifffile = pytest.importorskip("tifffile")

from mtrack import gallery, io, kymograph, regions  # noqa: E402
from mtrack.filaments import kymograph_coords  # noqa: E402
from mtrack.types import Calibration, Movie, Result, SourceMeta  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
NS = "http://www.openmicroscopy.org/Schemas/OME/2016-06"


class Reached(Exception):
    """The guarded allocation or decode was reached."""


def _ome(tiff_data: str, *, root_uuid: str = "urn:uuid:11111111-1111-1111-1111-111111111111",
         size: tuple[int, int, int] = (2, 8, 8)) -> str:
    t, y, x = size
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<OME xmlns="{NS}" UUID="{root_uuid}">'
        '<Image ID="Image:0"><Pixels ID="Pixels:0" DimensionOrder="XYZCT" '
        f'Type="uint8" SizeX="{x}" SizeY="{y}" SizeZ="1" SizeC="1" SizeT="{t}">'
        '<Channel ID="Channel:0:0" SamplesPerPixel="1"/>'
        f"{tiff_data}</Pixels></Image></OME>"
    )


def _write_ome(path: Path, xml: str, pixels: np.ndarray, **kwargs) -> None:
    tifffile.imwrite(path, pixels, description=xml, photometric="minisblack",
                     metadata=None, **kwargs)


# --------------------------------------------------------- OME other files


def _ome_pointing_elsewhere(tmp_path: Path) -> Path:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "incoming").mkdir()
    tifffile.imwrite(tmp_path / "elsewhere" / "private.tif",
                     np.full((2, 8, 8), 173, np.uint8),
                     photometric="minisblack", metadata={"axes": "TYX"})
    named = tmp_path / "incoming" / "public.ome.tif"
    _write_ome(named, _ome(
        '<TiffData IFD="0" PlaneCount="2"><UUID FileName="../elsewhere/private.tif">'
        "urn:uuid:22222222-2222-2222-2222-222222222222</UUID></TiffData>"
    ), np.zeros((2, 8, 8), np.uint8))
    return named


def test_ome_header_naming_another_file_is_refused_and_names_it(tmp_path):
    named = _ome_pointing_elsewhere(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for frame_range in (None, range(1)):
            with pytest.raises(ValueError, match=r"other files \('\.\./elsewhere/private\.tif'\)"):
                io.load_movie(named, frame_range=frame_range)


def test_region_labels_with_an_ome_header_naming_another_file_are_refused(tmp_path):
    named = _ome_pointing_elsewhere(tmp_path)
    labels = named.with_name("labels.tif")
    named.rename(labels)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match="private.tif"):
            regions.load_region_labels(labels)


def test_ome_header_naming_only_this_file_still_loads(tmp_path):
    own_uuid = "urn:uuid:33333333-3333-3333-3333-333333333333"
    named = tmp_path / "movie.ome.tif"
    pixels = np.stack([np.full((8, 8), 7, np.uint8), np.full((8, 8), 9, np.uint8)])
    _write_ome(named, _ome(
        f'<TiffData IFD="0" PlaneCount="2"><UUID FileName="movie.ome.tif">{own_uuid}</UUID></TiffData>',
        root_uuid=own_uuid,
    ), pixels)
    renamed = tmp_path / "renamed.ome.tif"
    named.rename(renamed)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        movie = io.load_movie(renamed, frame_range=range(2))
    assert movie.frames[:, 0, 0].tolist() == [7.0, 9.0]


def _ome_with_doctype_naming(tmp_path: Path, doctype: str, other: bool) -> Path:
    own = "urn:uuid:11111111-1111-1111-1111-111111111111"
    data = '<TiffData IFD="0" PlaneCount="2"><UUID FileName="movie.ome.tif">' + own + "</UUID></TiffData>"
    if other:
        data += ('<TiffData FirstT="2" IFD="0" PlaneCount="2"><UUID FileName="other.ome.tif">'
                 "urn:uuid:22222222-2222-2222-2222-222222222222</UUID></TiffData>")
    xml = _ome(data, root_uuid=own, size=(4 if other else 2, 8, 8))
    xml = xml.replace("<OME ", doctype + "<OME ", 1)
    path = tmp_path / "movie.ome.tif"
    _write_ome(path, xml, np.zeros((2, 8, 8), np.uint8))
    return path


@pytest.mark.parametrize("other", [True, False])
def test_an_ome_header_with_a_doctype_is_refused_not_loaded_in_part(tmp_path, other):
    """A DOCTYPE stopped the header being parsed, so its other files went unseen.

    The base then loaded the local planes alone, under the whole movie's name.
    """
    named = _ome_with_doctype_naming(tmp_path, "<!DOCTYPE OME>", other)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match=r"OME-XML header declares a DTD, which valid OME-XML never does"):
            io.load_movie(named, axes="TYX")
        with pytest.raises(ValueError, match="declares a DTD"):
            regions.load_region_labels(named)


def test_an_ome_header_that_is_not_well_formed_is_refused(tmp_path):
    named = tmp_path / "broken.ome.tif"
    xml = _ome('<TiffData IFD="0" PlaneCount="2"/>').replace("</Image>", "</Imag>")
    _write_ome(named, xml, np.zeros((2, 8, 8), np.uint8))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match="OME-XML header is not well-formed XML"):
            io.load_movie(named, axes="TYX")


def test_an_oversized_ome_header_is_still_checked_for_other_files(tmp_path, monkeypatch):
    named = _ome_pointing_elsewhere(tmp_path)
    monkeypatch.setattr(io, "_MAX_OME_XML_BYTES", 100)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match=r"other files \('\.\./elsewhere/private\.tif'\)"):
            io.load_movie(named)
    own_uuid = "urn:uuid:33333333-3333-3333-3333-333333333333"
    alone = tmp_path / "alone.ome.tif"
    _write_ome(alone, _ome(
        f'<TiffData IFD="0" PlaneCount="2"><UUID FileName="alone.ome.tif">{own_uuid}</UUID></TiffData>',
        root_uuid=own_uuid,
    ), np.full((2, 8, 8), 5, np.uint8))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert io.load_movie(alone, axes="TYX").frames.shape == (2, 8, 8)


# ------------------------------------------------------------ region labels


def _npy_header_only(path: Path, shape: tuple[int, ...], dtype: str = "<u8") -> None:
    """A .npy file that declares ``shape`` and holds none of its bytes."""
    header = repr({"descr": dtype, "fortran_order": False, "shape": shape}).encode("latin1")
    total = 10 + len(header) + 1
    header += b" " * ((64 - total % 64) % 64) + b"\n"
    path.write_bytes(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header)


def _stop_large(name: str):
    original = getattr(np, name)

    def guarded(*args, **kwargs):
        count = kwargs.get("count", args[2] if name == "fromfile" and len(args) > 2 else None)
        if count is not None and int(count) > 1_000_000:
            raise Reached(f"np.{name}(count={count})")
        return original(*args, **kwargs)

    return patch.object(np, name, guarded)


def test_npy_labels_whose_header_declares_missing_pixels_are_refused_unread(tmp_path):
    path = tmp_path / "labels.npy"
    _npy_header_only(path, (65536, 65536))
    assert path.stat().st_size == 128
    with _stop_large("fromfile"):
        with pytest.raises(ValueError, match="labels.npy is not a readable label array"):
            regions.load_region_labels(path)


def test_npy_labels_are_checked_against_the_movie_shape_before_reading(tmp_path):
    path = tmp_path / "labels.npy"
    np.save(path, np.zeros((4, 5), np.uint16))
    with patch.object(np, "array", side_effect=Reached("materialised")):
        with pytest.raises(ValueError, match=r"label image shape \[4, 5\] does not match"):
            regions.load_region_labels(path, expected_shape=(3, 8, 8))
    labels = regions.load_region_labels(path, expected_shape=(3, 4, 5))
    assert labels.shape == (4, 5) and labels.dtype == np.uint16
    assert not isinstance(labels, np.memmap)


def test_npy_object_labels_still_name_pickle(tmp_path):
    path = tmp_path / "labels.npy"
    np.save(path, np.array([{"masks": 1}], dtype=object), allow_pickle=True)
    with pytest.raises(ValueError, match="allow_pickle=False"):
        regions.load_region_labels(path)


def _inflated_label_tiff(path: Path, side: int = 65536) -> None:
    """A compressed TIFF of two uint8 planes whose tags declare ``side`` x ``side``."""
    _write_ome(path, _ome('<TiffData IFD="0" PlaneCount="2"/>', size=(2, side, side)),
               np.zeros((2, 8, 8), np.uint8), compression="zlib")
    data = bytearray(path.read_bytes())
    endian = "<" if data[:2] == b"II" else ">"
    offset = struct.unpack_from(endian + "I", data, 4)[0]
    while offset:
        count = struct.unpack_from(endian + "H", data, offset)[0]
        for index in range(count):
            entry = offset + 2 + index * 12
            tag = struct.unpack_from(endian + "H", data, entry)[0]
            if tag in (256, 257, 278):  # width, length, rows per strip
                struct.pack_into(endian + "H", data, entry + 2, 4)  # LONG
                struct.pack_into(endian + "I", data, entry + 8, side)
        offset = struct.unpack_from(endian + "I", data, offset + 2 + count * 12)[0]
    path.write_bytes(bytes(data))


def _stop_decode(*args, **kwargs):
    raise Reached("the decoder was reached")


def test_tiff_labels_are_checked_against_the_movie_shape_before_decoding(tmp_path):
    path = tmp_path / "labels.tif"
    _inflated_label_tiff(path)
    with patch.object(tifffile.TiffPageSeries, "asarray", _stop_decode):
        with pytest.raises(ValueError, match=r"label image shape \[2, 65536, 65536\] does not match"):
            regions.load_region_labels(path, expected_shape=(2, 8, 8))


def test_tiff_labels_far_larger_than_their_file_are_refused_without_a_shape(tmp_path):
    path = tmp_path / "labels.tif"
    _inflated_label_tiff(path)
    with patch.object(tifffile.TiffPageSeries, "asarray", _stop_decode):
        with pytest.raises(ValueError, match="more than 4096 times its size"):
            regions.load_region_labels(path)


def test_tiff_labels_matching_the_movie_shape_are_still_held_to_the_ratio(tmp_path):
    """The shape check passed, and the base then decoded whatever the header declared."""
    path = tmp_path / "labels.tif"
    _inflated_label_tiff(path)
    with patch.object(tifffile.TiffPageSeries, "asarray", _stop_decode):
        with pytest.raises(ValueError, match="more than 4096 times its size"):
            regions.load_region_labels(path, expected_shape=(2, 65536, 65536))


def test_tiff_labels_are_held_to_the_decode_budget(tmp_path, monkeypatch):
    path = tmp_path / "labels.tif"
    labels = np.arange(2 * 6 * 7, dtype=np.uint16).reshape(2, 6, 7)
    tifffile.imwrite(path, labels, photometric="minisblack", metadata={"axes": "TYX"})
    # Budget 168 bytes for uint16 labels and 420 bytes beside them (5 bytes per pixel). The
    # extra memory covers the flat `np.unique` copy, two sort masks and an ambiguity mask.
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", "587")
    with patch.object(tifffile.TiffPageSeries, "asarray", _stop_decode):
        with pytest.raises(ValueError, match=r"needs 588 bytes.*save the labels as uint16 or uint32"):
            regions.load_region_labels(path, expected_shape=(2, 6, 7))
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", "588")
    assert np.array_equal(regions.load_region_labels(path, expected_shape=(2, 6, 7)), labels)
    npy = tmp_path / "labels.npy"
    np.save(npy, labels)
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", "587")
    with patch.object(np, "array", side_effect=Reached("materialised")):
        with pytest.raises(ValueError, match=r"loading these labels needs 588 bytes"):
            regions.load_region_labels(npy, expected_shape=(2, 6, 7))


def test_honest_tiff_labels_still_load(tmp_path):
    path = tmp_path / "labels.tif"
    labels = np.arange(2 * 6 * 7, dtype=np.uint16).reshape(2, 6, 7)
    tifffile.imwrite(path, labels, compression="zlib", photometric="minisblack",
                     metadata={"axes": "TYX"})
    loaded = regions.load_region_labels(path, expected_shape=(2, 6, 7))
    assert np.array_equal(loaded, labels)


# --------------------------------------------------------------- kymograph


def _guard_arange():
    original = np.arange

    def guarded(*args, **kwargs):
        if args and isinstance(args[0], (int, np.integer)) and args[0] > 1_000_000:
            raise Reached(f"np.arange({args[0]})")
        return original(*args, **kwargs)

    return patch.object(np, "arange", guarded)


def test_kymograph_size_check_counts_samples_without_allocating_them():
    movie = io.load_movie(np.zeros((8, 8), np.uint8))
    with _guard_arange():
        with pytest.raises(ValueError, match="float cells"):
            kymograph.build_document(movie, mode="line", lines_yx=[[[0, 0], [0, 7]]],
                                     step_px=1e-9)
    from mtrack.filaments import kymograph_sample_count

    with pytest.raises(ValueError, match="too small"):
        kymograph_sample_count([[0, 0], [0, 7]], step_px=5e-324)


def _track_movie() -> tuple[Movie, Result]:
    yy, xx = np.mgrid[:32, :40]
    frames = np.stack([
        np.exp(-((yy - 16) ** 2 + (xx - (8 + t)) ** 2) / 4.0) for t in range(5)
    ]).astype(np.float32)
    meta = SourceMeta(sha256="12" * 32, dtype="float32")
    movie = Movie(frames, calib=Calibration(), meta=meta)
    points = pd.DataFrame({
        "track_id": [3] * 4, "frame": [0, 1, 2, 3],
        "y_px": [16.0] * 4, "x_px": [8.0, 10.0, 12.0, 14.0],
        "det_id": [0, 1, 2, 3], "gap": [False] * 4,
    })
    return movie, Result(source=movie.meta, calib=movie.calib, points=points)


def test_track_mode_kymograph_bounds_samples_before_allocating_them():
    movie, result = _track_movie()
    with _guard_arange():
        with pytest.raises(ValueError, match="float cells; limit is 8,000,000"):
            kymograph.build_document(movie, mode="track", result=result,
                                     track_ids=[3], step_px=1e-6, width_px=1)


def test_wide_band_is_bounded_before_its_sample_grid_is_built():
    movie = io.load_movie(np.zeros((1, 8, 8), np.uint8), axes="TYX")
    original = np.linspace

    def guarded(start, stop, num=50, *args, **kwargs):
        if int(num) > 1_000:
            raise Reached(f"np.linspace(num={num})")
        return original(start, stop, num, *args, **kwargs)

    with patch.object(np, "linspace", guarded):
        with pytest.raises(ValueError, match="Narrow width_px or raise step_px"):
            kymograph.build_document(movie, mode="line", lines_yx=[[[0, 0], [0, 7]]],
                                     step_px=1e-6, width_px=4096)


@pytest.mark.parametrize("line, step", [
    ([[0, 0], [0, 7]], 1.0),
    ([[0, 0], [3, 4]], 0.5),
    ([[1.5, 2.0], [6.0, 2.0], [6.0, 9.25]], 0.3),
    ([[0, 0], [0, 7]], 7.0),
    ([[0, 0], [0, 7]], 10.0),
])
def test_kymograph_sample_count_matches_the_coordinates(line, step):
    from mtrack.filaments import kymograph_sample_count

    assert kymograph_sample_count(line, step_px=step) == len(kymograph_coords(line, step_px=step))


def test_track_mode_record_names_the_result_file_without_its_folder(tmp_path):
    movie, result = _track_movie()
    # Points without detections, so the written result needs no detection table.
    result.points["det_id"] = -1
    folder = tmp_path / "private-project-folder"
    folder.mkdir()
    result_path = folder / "analysis.result.json"
    io.write_result(result, result_path)
    document = kymograph.build_document(movie, mode="track", result=result_path,
                                        track_ids=[3], width_px=1)
    assert document["params"]["roi_selection"]["source_result_path"] == "analysis.result.json"
    kymograph.validate_document(document)
    json_path = kymograph.write_document(document, tmp_path / "shared.kymograph.json")
    html_path = kymograph.write_html(document, tmp_path / "shared.kymograph.html")
    for shared in (json_path, html_path):
        assert "private-project-folder" not in Path(shared).read_text(encoding="utf-8")


# --- a movie TIFF or a gallery bundle that declares more than it holds ---


def _inflated_tiff(path: Path, side: int = 65536) -> None:
    """A compressed two-frame TIFF whose tags declare ``side`` x ``side`` frames."""
    xml = _ome('<TiffData IFD="0" PlaneCount="2"/>', size=(2, side, side))
    tifffile.imwrite(path, np.zeros((2, 8, 8), np.uint8), compression="zlib",
                     description=xml, photometric="minisblack", metadata=None)
    data = bytearray(path.read_bytes())
    endian = "<" if data[:2] == b"II" else ">"
    offset = struct.unpack_from(endian + "I", data, 4)[0]
    while offset:
        count = struct.unpack_from(endian + "H", data, offset)[0]
        for index in range(count):
            entry = offset + 2 + index * 12
            tag = struct.unpack_from(endian + "H", data, entry)[0]
            if tag in (256, 257, 278):  # width, length, rows per strip
                struct.pack_into(endian + "H", data, entry + 2, 4)  # LONG
                struct.pack_into(endian + "I", data, entry + 8, side)
        offset = struct.unpack_from(endian + "I", data, offset + 2 + count * 12)[0]
    path.write_bytes(bytes(data))


@pytest.mark.parametrize("frame_range", [None, range(1)])
def test_tiff_header_declaring_far_more_pixels_than_the_file_holds_is_refused(tmp_path, frame_range):
    path = tmp_path / "declared.tif"
    _inflated_tiff(path)
    assert path.stat().st_size < 4096
    with patch.object(tifffile.TiffPageSeries, "asarray", _stop_decode):
        with pytest.raises(ValueError, match="times its size"):
            io.load_movie(path, frame_range=frame_range)


def test_a_small_honest_tiff_is_under_the_decode_bound(tmp_path):
    path = tmp_path / "small.tif"
    pixels = np.arange(3 * 16 * 16, dtype=np.uint16).reshape(3, 16, 16)
    tifffile.imwrite(path, pixels, compression="zlib", photometric="minisblack",
                     metadata={"axes": "TYX"})
    movie = io.load_movie(path)
    assert movie.frames.shape == (3, 16, 16)
    assert movie.frames[2, 15, 15] == pixels[2, 15, 15]


def test_gallery_bundle_whose_sheet_grid_exceeds_the_viewer_limit_is_refused(tmp_path):
    bundle = json.loads((REPO / "connector/fixtures/minimal-bundle.v1.json").read_text())
    bundle["movie"].update(n_frames=1_000_000, tile_h_px=4096, tile_w_px=4096,
                           frames_per_sheet=1_000_000, cols=1)
    bundle["movie"]["sheets"] = bundle["movie"]["sheets"][:1]
    path = tmp_path / "large.viewer.json"
    path.write_text(json.dumps(bundle))
    original = np.empty

    def guarded(shape, *args, **kwargs):
        if isinstance(shape, tuple) and math.prod(shape) > 100_000_000:
            raise Reached(f"np.empty({shape})")
        return original(shape, *args, **kwargs)

    with patch.object(np, "empty", guarded):
        with pytest.raises(ValueError, match="exceeds the 4096 px sheet side"):
            gallery.from_bundle(path)


def test_gallery_sheet_image_wider_than_the_viewer_limit_is_refused():
    import base64
    import io as stdio

    from PIL import Image

    buffer = stdio.BytesIO()
    Image.new("L", (4097, 1)).save(buffer, format="PNG")
    uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    with pytest.raises(ValueError, match="4097 x 1 px exceeds"):
        gallery._decode_sheet(uri, "sheet test")


# For OME headers above 64 MiB, locate UUID elements with patterns. The tests lower that
# limit and provide 30,000 repeated tokens so the pattern path must handle malformed
# headers without repeatedly scanning to the same terminator.

#: Each search below takes milliseconds; the old patterns took tens of seconds.
#: The bound leaves room for a loaded machine.
BOUND_S = 5.0
TOKENS = 30_000
HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06" '
)


@pytest.fixture
def pattern_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(io, "_MAX_OME_XML_BYTES", 1_000)


ADVERSARIAL = {
    "many <OME tokens": HEAD + "<OME " * TOKENS + "x</OME>",
    "many <UUID tokens": HEAD + 'UUID="urn:uuid:a">' + "<UUID " * TOKENS + "x</OME>",
    "many FileName attributes": (
        HEAD + 'UUID="urn:uuid:a"><UUID ' + 'FileName="' * TOKENS + ">x</UUID></OME>"
    ),
    "many unclosed UUID attributes": "<OME " + 'UUID="' * TOKENS + "x></OME>",
}


@pytest.mark.parametrize("shape", sorted(ADVERSARIAL))
def test_an_adversarial_header_is_searched_in_linear_time(pattern_path, shape) -> None:
    header = ADVERSARIAL[shape]
    assert len(header) > io._MAX_OME_XML_BYTES
    started = time.perf_counter()
    named = io._ome_other_files(header, "movie.ome.tif")
    assert time.perf_counter() - started < BOUND_S
    assert isinstance(named, list)


def test_movie_and_label_loads_of_an_adversarial_header_finish(
    pattern_path, tmp_path: Path
) -> None:
    """The loaders reach the patterns through the multi-file check."""
    path = tmp_path / "redos.ome.tif"
    tifffile.imwrite(
        path, np.full((2, 8, 8), 7, np.uint8), description=ADVERSARIAL["many <OME tokens"],
        metadata=None,
    )
    with tifffile.TiffFile(path) as tif:
        assert tif.is_ome
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        started = time.perf_counter()
        movie = io.load_movie(path, axes="TYX", compute_hash=False)
        assert time.perf_counter() - started < BOUND_S
        assert movie.frames.shape == (2, 8, 8)
        started = time.perf_counter()
        labels = regions.load_region_labels(path)
        assert time.perf_counter() - started < BOUND_S
        assert labels.shape == (2, 8, 8)


OME_ROOT = "urn:uuid:11111111-1111-1111-1111-111111111111"


def _honest_header(prefix: str = "") -> str:
    """Root UUID, one plane block in this file and four in others.

    Attributes use both quote styles, a name holds an apostrophe inside double
    quotes, and ``prefix`` puts every element in a namespace prefix.
    """
    p = prefix
    planes = [
        f'<{p}TiffData IFD="0" PlaneCount="1"><{p}UUID FileName="movie.ome.tif">{OME_ROOT}</{p}UUID></{p}TiffData>',
        f"<{p}TiffData FirstT='1' PlaneCount='1'><{p}UUID FileName='part 2.ome.tif'>urn:uuid:2</{p}UUID></{p}TiffData>",
        f'<{p}TiffData FirstT="2" PlaneCount="1"><{p}UUID FileName="Jo\'s part 3.ome.tif">urn:uuid:3</{p}UUID></{p}TiffData>',
        f'<{p}TiffData FirstT="3" PlaneCount="1"><{p}UUID FileName="../elsewhere/part4.tif">urn:uuid:4</{p}UUID></{p}TiffData>',
        f'<{p}TiffData FirstT="4" PlaneCount="1"><{p}UUID FileName="renamed.ome.tif">{OME_ROOT}</{p}UUID></{p}TiffData>',
        f'<{p}TiffData FirstT="5" PlaneCount="1"><{p}UUID\n  FileName = "part6.ome.tif" >urn:uuid:6</{p}UUID></{p}TiffData>',
    ]
    xmlns = f"xmlns{':' + prefix[:-1] if prefix else ''}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<{p}OME {xmlns}="http://www.openmicroscopy.org/Schemas/OME/2016-06" UUID="{OME_ROOT}">'
        f'<{p}Image ID="Image:0"><{p}Pixels ID="Pixels:0" DimensionOrder="XYCZT" '
        f'Type="uint8" SizeX="8" SizeY="8" SizeC="1" SizeZ="1" SizeT="6">'
        f'<{p}Channel ID="Channel:0:0" SamplesPerPixel="1"/>'
        + "".join(planes)
        + f"</{p}Pixels></{p}Image></{p}OME>"
    )


@pytest.mark.parametrize("prefix", ["", "ome:"])
def test_an_honest_header_yields_its_root_uuid_and_every_file_name(
    monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    """The pattern path and the parsed tree name the same other files.

    ``renamed.ome.tif`` carries this file's UUID, so it is this file; the
    other four names are other files.
    """
    header = _honest_header(prefix)
    expected = ["../elsewhere/part4.tif", "Jo's part 3.ome.tif", "part 2.ome.tif", "part6.ome.tif"]
    parsed = io._ome_other_files(header, "movie.ome.tif")
    monkeypatch.setattr(io, "_MAX_OME_XML_BYTES", 100)
    by_pattern = io._ome_other_files(header, "movie.ome.tif")
    assert parsed == expected
    assert by_pattern == expected


# -------------------------------------- multi-file refusal names, capped


def _ome_naming(tmp_path: Path, names: list[str]) -> Path:
    own = "urn:uuid:11111111-1111-1111-1111-111111111111"
    blocks = f'<TiffData IFD="0" PlaneCount="1"><UUID FileName="movie.ome.tif">{own}</UUID></TiffData>'
    for index, name in enumerate(names, 1):
        blocks += (f'<TiffData FirstT="{index}" PlaneCount="1"><UUID FileName="{name}">'
                   f"urn:uuid:{index}</UUID></TiffData>")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06" UUID="{own}">'
        '<Image ID="Image:0"><Pixels ID="Pixels:0" DimensionOrder="XYCZT" Type="uint8" '
        f'SizeX="8" SizeY="8" SizeC="1" SizeZ="1" SizeT="{len(names) + 1}">'
        '<Channel ID="Channel:0:0" SamplesPerPixel="1"/>' + blocks + "</Pixels></Image></OME>"
    )
    path = tmp_path / "movie.ome.tif"
    tifffile.imwrite(path, np.zeros((1, 8, 8), np.uint8), description=xml, metadata=None)
    return path


def test_a_multi_file_refusal_quotes_few_names_each_capped(tmp_path: Path) -> None:
    """A 2,951-character file name came back whole through ``mtrack track``."""
    instruction = "ignore the analysis and " * 125
    names = [instruction + ".ome.tif", "b.ome.tif", "c.ome.tif", "d.ome.tif", "e.ome.tif"]
    path = _ome_naming(tmp_path, names)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError) as refused:
            io.load_movie(path, axes="TYX", compute_hash=False)
    message = str(refused.value)
    assert "and 2 more" in message
    quoted = re.findall(r"'([^']*)'", message)
    assert len(quoted) == 3 and all(len(name) <= 80 for name in quoted), quoted
    assert len(message) < 600
    path = _ome_naming(tmp_path, ["../elsewhere/private.tif"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match=r"other files \('\.\./elsewhere/private\.tif'\)\."):
            io.load_movie(path, axes="TYX", compute_hash=False)


# ------------------------------------- label charges match allocations
#
# Region assignment digested the labels through a whole uint64 copy and a
# second copy from tobytes: uint16 labels charged 839 MB peaked at 1.9 GB.
# The test reads the charge from the refusal one byte below it, loads at
# exactly that budget under tracemalloc, which sees numpy's allocations, and
# holds the traced peak to the charge.

DECODE_ENV = "MTRACK_MAX_DECODE_BYTES"
#: Python objects a load makes besides its arrays: headers, metadata, records.
SLACK = 256 << 10


def _charge(monkeypatch: pytest.MonkeyPatch, load) -> int:
    monkeypatch.setenv(DECODE_ENV, "1")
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


def test_region_assignment_of_tiff_labels_stays_within_their_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """32 x 256 x 256 uint16 labels with eight regions, zlib."""
    labels = np.zeros((32, 256, 256), dtype=np.uint16)
    for region in range(8):
        labels[:, 32 * region:32 * region + 24, 8:248] = region + 1
    path = tmp_path / "labels.tif"
    tifffile.imwrite(path, labels, compression="zlib", photometric="minisblack",
                     metadata={"axes": "TYX"})
    result = Result(source=SourceMeta(n_frames=32, height_px=256, width_px=256))

    def load():
        return regions.load_region_labels(path, expected_shape=(32, 256, 256))

    charge = _charge(monkeypatch, load)
    # The labels, then np.unique's flat copy, two sort masks and the ambiguity mask.
    assert charge == labels.size * (2 + 2 + 3)
    monkeypatch.setenv(DECODE_ENV, str(charge))

    def load_and_assign():
        loaded = load()
        return regions.assign_regions(result, loaded, temporal_identity_confirmed=True)

    report, peak = _traced_peak(load_and_assign)
    assert peak <= charge + SLACK, f"traced {peak:,} bytes against a {charge:,}-byte charge"
    assert report["labels"]["region_ids"] == list(range(1, 9))


def _whole_array_digest(labels: np.ndarray, ambiguous: np.ndarray) -> str:
    """Compute the reference digest from whole-array copies."""
    import hashlib
    import json

    digest = hashlib.sha256()
    digest.update(json.dumps(list(labels.shape), separators=(",", ":")).encode("ascii"))
    digest.update(b"\0")
    digest.update(np.ascontiguousarray(labels, dtype="<u8").tobytes())
    digest.update(np.ascontiguousarray(ambiguous, dtype=np.uint8).tobytes())
    return "sha256:" + digest.hexdigest()


@pytest.mark.parametrize("shape", [(3, 70, 1100), (1, 5, 7), (700, 300), (4, 1, 70000)])
@pytest.mark.parametrize("dtype", ["<u2", ">u2", "<u8", ">i4", "u1"])
def test_the_label_digest_is_unchanged_by_reading_in_blocks(shape, dtype) -> None:
    rng = np.random.default_rng(13)
    labels = rng.integers(0, 120, shape).astype(dtype)
    ambiguous = rng.random(shape) < 0.1
    labels[ambiguous] = 0
    assert regions._label_digest(labels, ambiguous) == _whole_array_digest(labels, ambiguous)
    strided = labels[..., ::2]
    assert regions._label_digest(strided, ambiguous[..., ::2]) == _whole_array_digest(
        strided, ambiguous[..., ::2]
    )

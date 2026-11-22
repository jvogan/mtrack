"""A viewer bundle's geometry and sheet headers are checked before any decode.

An earlier 512 MiB cap also counted every sheet and so refused an ordinary
viewer page; here the frame array alone is capped, at 2 GiB.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from mtrack import gallery, viewer

FIXTURE = Path(__file__).resolve().parents[2] / "connector" / "fixtures" / "minimal-bundle.v1.json"
JUNK_SHEET = "data:image/png;base64,AA=="


def _bundle() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _no_allocation(*args, **kwargs):
    pytest.fail("the frame array was allocated before the bundle was checked")


def _block_frame_allocation(monkeypatch) -> None:
    monkeypatch.setattr(gallery, "np", SimpleNamespace(**{**vars(np), "empty": _no_allocation}))


def _png_uri(array: np.ndarray) -> str:
    buffer = io.BytesIO()
    Image.fromarray(array).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _png_claiming(width: int, height: int) -> str:
    """A one-pixel PNG whose header claims another size, with a valid CRC."""
    buffer = io.BytesIO()
    Image.new("L", (1, 1)).save(buffer, format="PNG")
    png = bytearray(buffer.getvalue())
    png[16:24] = struct.pack(">II", width, height)
    png[29:33] = struct.pack(">I", zlib.crc32(png[12:29]))
    return "data:image/png;base64," + base64.b64encode(bytes(png)).decode("ascii")


def _block(n: int, tile: int, cols: int, rows: int, sheets: list[str] | None = None) -> dict:
    per_sheet = cols * rows
    count = -(-n // per_sheet)
    return {
        "n_frames": n, "tile_w_px": tile, "tile_h_px": tile, "cols": cols,
        "rows": rows, "frames_per_sheet": per_sheet,
        "sheets": sheets if sheets is not None else [JUNK_SHEET] * count,
    }


def test_a_frame_array_above_2_gib_is_refused_before_allocation(monkeypatch):
    # 2049 frames of 1024 x 1024 px: one frame more than 2 GiB.
    block = _block(2049, 1024, 4, 4)
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match=r"big\.viewer\.json: 2049 frames of 1024 x 1024 px "
                       r"would decode to 2,148,532,224 bytes, more than the "
                       r"2,147,483,648.*fewer frames \(max_frames\)"):
        gallery._bundle_frames(block, "big.viewer.json")


def test_a_frame_array_of_exactly_2_gib_passes_the_cap(monkeypatch):
    """2048 frames of 1024 x 1024 px reach the sheet headers; junk ones fail there."""
    block = _block(2048, 1024, 4, 4)
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError) as caught:
        gallery._bundle_frames(block, "edge.viewer.json")
    assert "sheet 0: a sprite sheet could not be decoded" in str(caught.value)
    assert "would decode to" not in str(caught.value)


@pytest.mark.parametrize(
    "changes, field",
    [
        ({"n_frames": True}, "n_frames"),
        ({"tile_h_px": 8.5}, "tile_h_px"),
        ({"tile_w_px": -1}, "tile_w_px"),
        ({"cols": 0}, "cols"),
        ({"frames_per_sheet": "8"}, "frames_per_sheet"),
        ({"rows": 0}, "rows"),
        ({"rows": False}, "rows"),
    ],
)
def test_geometry_must_be_positive_whole_numbers(monkeypatch, changes, field):
    bundle = _bundle()
    bundle["movie"].update(changes)
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match=rf"movie block's {field} must be a positive whole "
                       r"number.*Export the bundle again"):
        gallery.from_bundle(bundle)


def test_a_missing_geometry_field_is_named(monkeypatch):
    bundle = _bundle()
    del bundle["movie"]["tile_w_px"]
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match=r"tile_w_px must be a positive whole number, not None"):
        gallery.from_bundle(bundle)


def test_rows_must_agree_with_frames_per_sheet(monkeypatch):
    bundle = _bundle()
    bundle["movie"]["rows"] = 3
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match="declares 4 columns by 3 rows but 8 frames per sheet"):
        gallery.from_bundle(bundle)


def test_the_sheet_count_must_hold_the_frames(monkeypatch):
    bundle = _bundle()
    bundle["movie"]["sheets"] *= 2
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match="2 sheets cannot hold 8 frames of 8 per sheet"):
        gallery.from_bundle(bundle)


def test_a_later_sheet_is_checked_before_allocation(monkeypatch):
    bundle = _bundle()
    bundle["movie"].update(frames_per_sheet=4, rows=1, cols=4)
    bundle["movie"]["sheets"] = [bundle["movie"]["sheets"][0], JUNK_SHEET]
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match="sheet 1: a sprite sheet could not be decoded"):
        gallery.from_bundle(bundle)


def test_a_sheet_smaller_than_its_grid_is_refused_before_allocation(monkeypatch):
    bundle = _bundle()
    bundle["movie"].update(frames_per_sheet=4, rows=1, cols=4)
    bundle["movie"]["sheets"] = [bundle["movie"]["sheets"][0], _png_claiming(127, 32)]
    _block_frame_allocation(monkeypatch)
    with pytest.raises(ValueError, match=r"sheet 1 is 127 x 32 px, smaller than the "
                       r"128 x 32 px grid of its 4 frames"):
        gallery.from_bundle(bundle)


def test_a_sheet_header_beyond_the_viewer_side_is_refused_before_decode(monkeypatch):
    block = _block(8, 1000, 4, 2, sheets=[_png_claiming(10000, 8000)])
    _block_frame_allocation(monkeypatch)
    monkeypatch.setattr(Image.Image, "convert", _no_allocation)
    with pytest.raises(ValueError, match=r"10000 x 8000 px exceeds the 4096 px sheet side"):
        gallery._bundle_frames(block, "claims.viewer.json")


def test_a_partial_last_sheet_keeps_its_pixels():
    bundle = _bundle()
    original = gallery.from_bundle(copy.deepcopy(bundle)).frames
    block = bundle["movie"]
    tile_h, tile_w = block["tile_h_px"], block["tile_w_px"]
    block.update(cols=3, rows=1, frames_per_sheet=3, sheets=[])
    for start in range(0, 8, 3):
        chunk = original[start:start + 3]
        # The viewer pads the last sheet to full width; a narrower last sheet
        # that still holds its two frames was accepted before and still is.
        width = 3 if start < 6 else len(chunk)
        sheet = np.zeros((tile_h, width * tile_w), dtype=np.uint8)
        for column, frame in enumerate(chunk):
            sheet[:, column * tile_w:(column + 1) * tile_w] = frame
        block["sheets"].append(_png_uri(sheet))
    np.testing.assert_array_equal(gallery.from_bundle(bundle).frames, original)


def test_an_ordinary_viewer_page_of_70_full_size_frames_decodes():
    """The page the 512 MiB frames-plus-sheets cap refused."""
    y, x = np.mgrid[0:1024, 0:1024]
    movie = np.stack([((y + x + 9 * t) % 256).astype(np.uint8) for t in range(70)])
    block, report = viewer.encode_movie_with_report(movie)
    assert (block["n_frames"], block["tile_h_px"], block["tile_w_px"]) == (70, 1024, 1024)
    assert report["byte_budget_mb"] == 24.0 and block["bytes"] <= 24 * 1024 * 1024
    frames = gallery._bundle_frames(block, "ordinary.viewer.json")
    assert frames.shape == (70, 1024, 1024)
    assert abs(int(frames[5, 100, 200]) - int(movie[5, 100, 200])) <= 8

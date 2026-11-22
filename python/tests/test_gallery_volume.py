"""The 3D view of a plane gallery: the stack's planes at the tiles' frames,
the file's z step, the tiles' display rule, a byte budget, and a page that
carries the view only when it is given one."""

from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path

import numpy as np
import pytest
import tifffile
from PIL import Image

from mtrack import gallery, planes, volume
from mtrack.viewer import _stack_percentiles

from _zstack import comet_stack, write_ome


def _block(page: str) -> dict:
    found = re.search(r'<script id="mtrack-volume-data" type="application/json"[^>]*>(.*?)</script>', page, re.S)
    assert found, "the page carries no 3D data"
    return json.loads(found.group(1))


def _planes_of(block: dict, i: int) -> np.ndarray:
    sheet = np.asarray(Image.open(io.BytesIO(base64.b64decode(block["sheets"][i]))).convert("L"))
    h, w, cols = block["height"], block["width"], block["cols"]
    return np.stack([sheet[(k // cols) * h:(k // cols + 1) * h, (k % cols) * w:(k % cols + 1) * w]
                     for k in range(block["n_z"])])


def test_the_z_step_comes_from_the_file_or_is_none(tmp_path):
    data = np.zeros((2, 3, 8, 8), np.uint16)
    ome = tmp_path / "a.ome.tif"
    write_ome(ome, data, dz_um=0.216)
    assert volume.z_step_um(ome) == pytest.approx(0.216)
    nm = tmp_path / "nm.ome.tif"
    tifffile.imwrite(nm, data, ome=True, metadata={"axes": "TZYX", "PhysicalSizeZ": 500,
                                                    "PhysicalSizeZUnit": "nm"})
    assert volume.z_step_um(nm) == pytest.approx(0.5)
    none = tmp_path / "none.ome.tif"
    tifffile.imwrite(none, data, ome=True, metadata={"axes": "TZYX"})
    assert volume.z_step_um(none) is None
    absurd = tmp_path / "absurd.ome.tif"
    tifffile.imwrite(absurd, data, ome=True, metadata={"axes": "TZYX", "PhysicalSizeZ": 5000})
    assert volume.z_step_um(absurd) is None
    ij = tmp_path / "ij.tif"
    tifffile.imwrite(ij, data, imagej=True, metadata={"axes": "TZYX", "spacing": 0.25, "unit": "micron"})
    assert volume.z_step_um(ij) == pytest.approx(0.25)
    assert volume.z_step_um(tmp_path / "movie.npy") is None


def test_the_block_holds_every_plane_at_the_tiles_frames_with_the_tiles_display_rule(tmp_path):
    # A bright square on plane k at frame t sits at column 4 * k, row 2 * t:
    # each plane and time point is told apart by where its square is.
    n_t, n_z, size = 6, 5, 40
    stack = np.full((n_t, n_z, size, size), 100, np.uint16)
    for t in range(n_t):
        for k in range(n_z):
            stack[t, k, 2 * t:2 * t + 4, 4 * k:4 * k + 4] = 1000 + 100 * k
    path = tmp_path / "squares.ome.tif"
    write_ome(path, stack, px_um=0.1, dz_um=0.3)
    block = volume.build(path, n_z=n_z, n_frames=n_t, height_px=size, width_px=size, best_plane=2,
                         pixel_size_um=0.1)
    assert block["schema"] == "mtrack.gallery.volume.v1"
    assert block["frames"] == list(range(n_t)) and len(block["sheets"]) == n_t
    assert (block["width"], block["height"], block["factor"]) == (size, size, 1)
    assert block["z_step_um"] == pytest.approx(0.3) and block["pixel_size_um"] == 0.1
    assert block["best_plane"] == 2 and block["display"]["plane"] == 2
    lo, _ = _stack_percentiles(stack[:, 2].astype(np.float32), 1.0, 99.7)
    read = np.stack([volume._plane_frames(str(path), None, 0, k, list(range(n_t)), None, 1) for k in range(n_z)], axis=1)
    assert (block["display"]["black"], block["display"]["white"]) == volume.levels(read, lo)
    assert block["display"]["floor"] == lo
    for t in (0, 3, 5):
        found = _planes_of(block, t)
        for k in range(n_z):
            rows, cols = np.nonzero(found[k] > 128)
            assert abs(rows.mean() - (2 * t + 1.5)) < 1 and abs(cols.mean() - (4 * k + 1.5)) < 1


def test_long_movies_take_the_tiles_frames_and_large_planes_shrink(tmp_path):
    stack = np.random.default_rng(0).integers(90, 110, (130, 2, 400, 360)).astype(np.uint16)
    path = tmp_path / "big.ome.tif"
    write_ome(path, stack)
    block = volume.build(path, n_z=2, n_frames=130, height_px=400, width_px=360, best_plane=0,
                         pixel_size_um=0.1, budget=10**9)
    # More than 60 frames: the tiles show every 3rd (130 / 60, rounded up), and so does 3D.
    assert block["frames"] == list(range(0, 130, 3))
    assert block["factor"] == 3 and (block["height"], block["width"]) == (133, 120)


def test_3d_brightness_comes_from_the_brightest_point_picture():
    # The rule: black and white are the 5th and 99.7th percentiles of the
    # brightest point down each column; a power of 0.6 lifts dim values.
    rng = np.random.default_rng(4)
    stack = rng.normal(100, 2, (3, 4, 30, 30)).astype(np.float32)
    stack[:, 1, :, :3] = 0  # a padded edge: the black stays at the floor given
    top = stack.max(axis=1)
    black, white = volume.levels(stack, 90.0)
    assert black == pytest.approx(max(90.0, np.percentile(top, 5))) and white == pytest.approx(np.percentile(top, 99.7))
    assert volume.levels(np.zeros((1, 2, 4, 4), np.float32), 0.0) == (0.0, 1.0)
    shares = np.array([-1.0, 0.0, 0.1, 0.5, 1.0, 2.0, np.nan], np.float32)
    assert volume.tone(black + shares * (white - black), black, white).tolist() == [0, 0, 64, 168, 255, 255, 0]


def test_3d_keeps_structure_in_a_bright_pole_and_dim_comets_at_the_edge(tmp_path):
    # A pole on plane 3 three to five times as bright as the dim comets near the
    # edge of the best plane (1), as in the demo stack. Under the tiles' range
    # (the best plane's 1st to 99.7th percentile) the whole pole was one flat white.
    n_t, n_z, size = 3, 5, 64
    stack = np.full((n_t, n_z, size, size), 100, np.uint16)
    cy = cx = 32
    yy, xx = np.mgrid[:size, :size]
    r = np.hypot(yy - cy, xx - cx)
    stack[:, 3][:, r < 8] = 250
    stack[:, 3][:, r < 5.5] = 350
    stack[:, 3][:, r < 3] = 500
    for y, x in [(6, 6), (6, 56), (56, 8), (58, 50)]:
        stack[:, 1, y:y + 3, x:x + 3] = 180
    path = tmp_path / "pole.ome.tif"
    write_ome(path, stack, px_um=0.1, dz_um=0.3)
    block = volume.build(path, n_z=n_z, n_frames=n_t, height_px=size, width_px=size, best_plane=1,
                         pixel_size_um=0.1)
    found = _planes_of(block, 0).astype(int)
    halo, ring, core = found[3][cy, cx + 7], found[3][cy, cx + 4], found[3][cy, cx]
    assert halo < ring < core and ring < 240, (halo, ring, core)
    comets = [found[1][y + 1, x + 1] for y, x in [(6, 6), (6, 56), (56, 8), (58, 50)]]
    assert min(comets) >= 60 and found[1][20, 20] <= 8, (comets, found[1][20, 20])


def test_over_budget_the_view_keeps_every_nth_time_point_or_the_first():
    assert volume._keep([10] * 20, 1000) == list(range(20))
    assert volume._keep([10] * 20, 100) == list(range(0, 20, 2))
    # Fewer than eight time points are not worth playing: the first one alone.
    assert volume._keep([10] * 20, 30) == [0]
    assert volume._keep([500], 100) == [0]


def _items(path: Path):
    return gallery.z_planes(path, planes=[1, 2])


def test_a_page_carries_the_3d_view_only_when_given_one(tmp_path):
    stack, _ = comet_stack(n_t=6, n_z=4, size=48, n_comets=4, seed=1)
    path = tmp_path / "cells.ome.tif"
    write_ome(path, stack)
    block = volume.build(path, n_z=4, n_frames=6, height_px=48, width_px=48, best_plane=1,
                         pixel_size_um=0.1)
    payload = gallery.build_payload(_items(path), title="cells", generated_at="2026-11-21T00:00:00Z")
    plain = gallery._render(payload, "light", best_plane=1)
    with_3d = gallery._render(payload, "light", best_plane=1, volume=block)
    # Without a block the page is the template's, byte for byte; with one, the
    # view goes in just before </body> and the rest is unchanged.
    assert "mtrack-volume-data" not in plain and "vol-switch" not in plain
    cut = plain.rindex("</body>")
    assert with_3d.startswith(plain[:cut]) and with_3d.endswith(plain[cut:])
    assert _block(with_3d) == json.loads(json.dumps(block))
    assert with_3d.count("<script") == plain.count("<script") + 2
    sha = re.search(r'data-template-sha256="([0-9a-f]{64})"', with_3d).group(1)
    import hashlib
    assert sha == hashlib.sha256(Path(gallery.__file__).with_name("_gallery_3d.html").read_bytes()).hexdigest()


def test_data_in_the_block_cannot_close_its_script(tmp_path):
    payload = gallery.build_payload(_items(_stack(tmp_path)), title="cells", generated_at="2026-11-21T00:00:00Z")
    block = {"schema": "mtrack.gallery.volume.v1", "sheets": ["</script><script>alert(1)</script>"], "frames": [0]}
    page = gallery._render(payload, "light", volume=block)
    assert "</script><script>alert(1)" not in page
    assert _block(page)["sheets"][0] == block["sheets"][0]


def _stack(tmp_path: Path) -> Path:
    stack, _ = comet_stack(n_t=4, n_z=3, size=32, n_comets=2, seed=2)
    path = tmp_path / "small.ome.tif"
    write_ome(path, stack)
    return path


def test_mtrack_planes_writes_the_3d_view_into_its_gallery(tmp_path):
    stack, _ = comet_stack(n_t=10, n_z=4, size=56, n_comets=8, seed=3, z_centre_plane=2, z_spread_planes=0.4)
    path = tmp_path / "cells.ome.tif"
    write_ome(path, stack, dz_um=0.3)
    report = planes.run(path, tmp_path / "out", n_best=1, survey_frames=4, workers=1)
    page = Path(report["gallery_html"]).read_text(encoding="utf-8")
    block = _block(page)
    assert block["best_plane"] == report["best_plane"] and block["n_z"] == 4
    assert block["frames"] == list(range(10)) and block["z_step_um"] == pytest.approx(0.3)
    assert volume.sheet_bytes(block) <= volume.VOLUME_MAX_BYTES
    # The reply names the view and the button that opens it; the view adds pictures, no number.
    assert report["reply"][-1] == "The page's 3D button shows the stack in 3D."
    assert sum("3D" in line for line in report["reply"]) == 1 and report["reply"][-1] == planes.VIEW_3D_LINE
    assert "text: '3D'" in page and "text: 'Drag to turn'" in page


def _tiles_bytes(path: Path) -> int:
    """Bytes of the page the tiles make on their own (no 3D view)."""
    payload = gallery.build_payload(_items(path), title="cells", generated_at="2026-11-21T00:00:00Z")
    return len(gallery._render(payload, "light", best_plane=1).encode("utf-8"))


def test_the_3d_view_has_room_on_top_of_the_tiles_ceiling(tmp_path):
    stack, _ = comet_stack(n_t=6, n_z=4, size=48, n_comets=4, seed=1)
    path = tmp_path / "cells.ome.tif"
    write_ome(path, stack)
    block = volume.build(path, n_z=4, n_frames=6, height_px=48, width_px=48, best_plane=1,
                         pixel_size_um=0.1)
    tiles = _tiles_bytes(path)
    ceiling_mb = (tiles + 1000) / 1e6  # the tiles are just under their ceiling
    left_out: list[str] = []
    out, size = gallery.write_html(_items(path), tmp_path / "page.html", title="cells", best_plane=1,
                                   max_bytes_mb=ceiling_mb, volume=block,
                                   volume_room_mb=planes.GALLERY_3D_ROOM_MB, volume_left_out=left_out.append)
    page = out.read_text(encoding="utf-8")
    assert size > ceiling_mb * 1e6 and size == out.stat().st_size
    assert _block(page)["sheets"] == block["sheets"] and "vol-switch" in page
    assert left_out == []


def test_a_3d_view_that_cannot_fit_is_left_out_and_said_so(tmp_path):
    stack, _ = comet_stack(n_t=6, n_z=4, size=48, n_comets=4, seed=1)
    path = tmp_path / "cells.ome.tif"
    write_ome(path, stack)
    block = volume.build(path, n_z=4, n_frames=6, height_px=48, width_px=48, best_plane=1,
                         pixel_size_um=0.1)
    tiles = _tiles_bytes(path)
    ceiling_mb = (tiles + 1000) / 1e6
    left_out: list[str] = []
    out, size = gallery.write_html(_items(path), tmp_path / "page.html", title="cells", best_plane=1,
                                   max_bytes_mb=ceiling_mb, volume=block, volume_left_out=left_out.append)
    page = out.read_text(encoding="utf-8")
    assert size <= ceiling_mb * 1e6
    assert "mtrack-volume-data" not in page and "vol-switch" not in page
    assert len(left_out) == 1
    assert left_out[0].startswith("The gallery page was written without its 3D view: with it the page would be ")
    assert f"over the {ceiling_mb:.1f} MB ceiling ({ceiling_mb:.1f} MB for the tiles and 0.0 MB for the 3D view)." in left_out[0]


def test_tiles_over_their_ceiling_still_fail_with_their_own_size(tmp_path):
    stack, _ = comet_stack(n_t=6, n_z=4, size=48, n_comets=4, seed=1)
    path = tmp_path / "cells.ome.tif"
    write_ome(path, stack)
    block = volume.build(path, n_z=4, n_frames=6, height_px=48, width_px=48, best_plane=1,
                         pixel_size_um=0.1)
    tiles = _tiles_bytes(path)
    ceiling_mb = (tiles - 5000) / 1e6
    with pytest.raises(ValueError) as caught:
        gallery.write_html(_items(path), tmp_path / "page.html", title="cells", best_plane=1,
                           max_bytes_mb=ceiling_mb, volume=block, volume_room_mb=planes.GALLERY_3D_ROOM_MB)
    # The size named is the tiles' page, measured against the tiles' ceiling.
    assert f"the gallery page would be {tiles / 1e6:.1f} MB, over the {ceiling_mb:.1f} MB ceiling" in str(caught.value)
    assert not (tmp_path / "page.html").exists()


def test_mtrack_planes_writes_its_gallery_when_the_3d_view_cannot_fit(tmp_path, monkeypatch):
    stack, _ = comet_stack(n_t=10, n_z=4, size=56, n_comets=8, seed=3, z_centre_plane=2, z_spread_planes=0.4)
    path = tmp_path / "cells.ome.tif"
    write_ome(path, stack, dz_um=0.3)
    room = planes.GALLERY_3D_ROOM_MB
    huge = {"schema": "mtrack.gallery.volume.v1", "sheets": ["A" * int((gallery.DEFAULT_MAX_BYTES_MB + room) * 1e6)],
            "frames": [0]}
    monkeypatch.setattr(planes, "_volume", lambda *args, **kwargs: huge)
    report = planes.run(path, tmp_path / "out", n_best=1, survey_frames=4, workers=1)
    assert report["done"] is True
    page = Path(report["gallery_html"]).read_text(encoding="utf-8")
    assert "mtrack-volume-data" not in page and "vol-switch" not in page
    fact = report["gallery_3d_left_out"]
    assert fact.startswith("The gallery page was written without its 3D view: with it the page would be ")
    assert f"MB ceiling ({gallery.DEFAULT_MAX_BYTES_MB:.1f} MB for the tiles and {room:.1f} MB for the 3D view)." in fact
    assert report["reply"][-1] == fact
    assert json.loads((tmp_path / "out" / "planes.json").read_text())["gallery_3d_left_out"] == fact

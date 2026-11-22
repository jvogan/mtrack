"""Fiji ROI geometry, Results conversion and the one-folder exchange."""

import hashlib
import json
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import tifffile

from mtrack.cli import main
from mtrack.events import polygon_mask
from mtrack.imagej import (
    Roi, _track_area_roi, decode_roi, encode_roi, mask_roi, read_rois, roi_mask, roi_polygon,
    resolve_point_position, write_roi_set,
)
from mtrack.interop import observed_points, read_tracks
from mtrack.io import load_movie, read_result
from mtrack.kymograph import _decode_sampling, build_document, read_document, write_document
from mtrack.regions import main as regions_main
from mtrack.types import AnalysisRegion


FIJI = Path(__file__).with_name("data") / "imagej"


def _roi_positions(data):
    position, header2 = struct.unpack_from(">ii", data, 56)
    return (position, *struct.unpack_from(">iii", data, header2 + 4))


def test_positions_match_fiji_roi_manager_stack_and_hyperstack():
    for stem, names, positions in [
        ("rm_areas", ("rect.roi", "polygon.roi", "oval.roi", "subpixel_polygon.roi", "freehand.roi"),
         (11, 11, 21, 21, 21)),
        ("rm_lines", ("line.roi", "segmented.roi"), (16, 16)),
    ]:
        with zipfile.ZipFile(FIJI / f"{stem}.zip") as archive:
            for name, position in zip(names, positions):
                original = archive.read(name)
                roi = decode_roi(original)
                assert roi.frame == position - 1
                assert _roi_positions(encode_roi(roi)) == _roi_positions(original) == (position, 0, 0, 0)
    original = (FIJI / "rect_hyperpos.roi").read_bytes()
    roi = decode_roi(original)
    assert (roi.channel, roi.z_slice, roi.frame) == (0, 0, 10)
    assert _roi_positions(encode_roi(roi)) == _roi_positions(original) == (0, 1, 1, 11)


@pytest.mark.parametrize("area,count", [
    (Roi("rectangle", ((50, 60), (200, 250)), "analysis region 1"), 28_841),
    (Roi("polygon", ((300, 300), (300, 450), (450, 470), (440, 320)), "analysis region 2"), 21_746),
    (Roi("rectangle", ((60, 40), (300, 220)), "mark m3", frame=30), 43_621),
    (Roi("polygon", ((300, 300), (320, 420), (420, 440), (450, 330), (380, 310)), "mark m4"), 14_986),
])
def test_referee_area_outlines_cover_exact_tracking_pixels(area, count):
    shape = (512, 512)
    region = AnalysisRegion.from_spec(roi_polygon(area))
    y, x = np.indices(shape)
    expected = region.contains(y.ravel(), x.ravel()).reshape(shape)
    assert expected.sum() == count
    raw = encode_roi(_track_area_roi(area, shape))
    assert _roi_positions(raw) == (0 if area.frame is None else area.frame + 1, 0, 0, 0)
    np.testing.assert_array_equal(_rasterize_roi(raw, shape), expected)


def _rasterize_roi(raw, shape):
    count, = struct.unpack_from(">I", raw, 36)
    if not count:
        points = roi_polygon(decode_roi(raw))
        assert np.all(np.asarray(points) % 1 == 0.5)
        return polygon_mask(points, *shape)
    assert raw[6] == 1
    actual = np.zeros(shape, dtype=bool)
    current = []
    offset = 0
    payload = np.frombuffer(raw, dtype=">f4", offset=64, count=count)
    while offset < count:
        operation = payload[offset]
        if operation == 4:
            actual ^= polygon_mask(current, *shape)
            current = []
            offset += 1
        else:
            assert operation == (1 if current else 0)
            x, y = payload[offset + 1:offset + 3]
            assert x % 1 == y % 1 == 0
            current.append((y - 0.5, x - 0.5))
            offset += 3
    return actual


def test_pixel_outline_keeps_holes_and_corner_touching_parts():
    mask = np.zeros((6, 6), dtype=bool)
    mask[:4, :4] = True
    mask[1, 1:3] = False
    mask[4, 4] = True
    raw = encode_roi(mask_roi(mask, name="Pixel mask", frame=3))
    assert _roi_positions(raw) == (4, 0, 0, 0)
    np.testing.assert_array_equal(_rasterize_roi(raw, mask.shape), mask)
    np.testing.assert_array_equal(roi_mask(decode_roi(raw), mask.shape), mask)


def test_referee_m4_matches_the_real_fiji_mask():
    roi, = read_rois(FIJI / "mark_m4.roi")
    assert roi.kind == "composite"
    assert roi.name == "mark m4"
    assert len(roi.outline_paths) == 2
    mask = roi_mask(roi, (512, 512))
    assert mask.sum() == 14_986
    # SHA-256 of the boolean raster from fiji_stable/h/mask_full_mark_m4.tif.
    assert hashlib.sha256(mask.tobytes()).hexdigest() == (
        "2e42a5bea0ccfa9973629890c96527170964a210dd6770489a6fe8886295fcc3"
    )


def _straight_composite(paths):
    """Build a ShapeRoi payload from absolute Fiji x,y coordinates."""
    segments = []
    for path in paths:
        for i, (x, y) in enumerate(path):
            segments.extend((float(i > 0), x, y))
        segments.append(4)
    header = bytearray(64)
    header[:4] = b"Iout"
    struct.pack_into(">HB", header, 4, 228, 1)
    struct.pack_into(">I", header, 36, len(segments))
    return bytes(header) + struct.pack(f">{len(segments)}f", *segments)


def test_straight_composites_use_even_odd_fill_and_fiji_pixel_ties():
    outer = ((0.5, 0.5), (6.5, 0.5), (6.5, 5.5), (0.5, 5.5))
    hole = ((2.5, 1.5), (4.5, 1.5), (4.5, 3.5), (2.5, 3.5))
    second = ((8, 2), (11, 2), (11, 5), (8, 5))
    outside = ((-8, 1), (-4, 1), (-4, 5), (-8, 5))
    shape = (8, 10)
    expected = np.zeros(shape, dtype=bool)
    expected[1:6, 1:7] = True
    expected[2:4, 3:5] = False
    expected[2:5, 8:10] = True
    # Equal winding in the outer and inner paths still creates the hole.
    roi = decode_roi(_straight_composite([outer, hole, second, outside]))
    np.testing.assert_array_equal(roi_mask(roi, shape), expected)
    assert decode_roi(encode_roi(roi)) == roi


def test_random_polygon_masks_roundtrip_through_zip_and_regions(tmp_path, monkeypatch):
    from mtrack.io import write_result
    from mtrack.types import Result, SourceMeta

    shape = (44, 48)
    result = tmp_path / "result.json"
    write_result(Result(source=SourceMeta(n_frames=2, height_px=shape[0], width_px=shape[1])), result)
    # Skip the unrelated plot and endings CSV for the 200 CLI invocations.
    monkeypatch.setattr("mtrack.regions.write_event_files", lambda *args, **kwargs: {})
    rng = np.random.default_rng(20261120)
    yy, xx = np.indices(shape)
    exported, masks = [], []
    concave = 0
    for i in range(200):
        n = int(rng.integers(6, 12))
        angle = np.linspace(0, 2 * np.pi, n, endpoint=False) + rng.uniform(-0.10, 0.10, n)
        radii = rng.uniform(5, 18, n)
        points = np.column_stack((np.sin(angle), np.cos(angle))) * radii[:, None] + [22, 24]
        if i < 100:
            points = np.rint(points)
        edge = np.roll(points, -1, axis=0) - points
        next_edge = np.roll(edge, -1, axis=0)
        concave += bool(np.any(edge[:, 0] * next_edge[:, 1] - edge[:, 1] * next_edge[:, 0] > 0))
        region = AnalysisRegion.from_spec(points)
        mask = region.contains(yy.ravel(), xx.ravel()).reshape(shape)
        exported.append(_track_area_roi(Roi("polygon", tuple(map(tuple, points)), name=f"Area {i}"), shape))
        masks.append(mask)
    assert concave > 0
    assert 0 < sum(roi.kind == "composite" for roi in exported) < 200
    archive = write_roi_set(tmp_path / "areas.zip", exported)
    rois = read_rois(archive)
    assert len(rois) == 200
    with zipfile.ZipFile(archive) as zip_file:
        for roi, original, mask in zip(rois, exported, masks):
            assert roi == original
            np.testing.assert_array_equal(roi_mask(roi, shape), mask, err_msg=roi.name)
            roi_file = tmp_path / roi.entry
            roi_file.write_bytes(zip_file.read(roi.entry))
            output = roi_file.with_suffix(".json")
            assert regions_main(["--result", str(result), "--roi-file", str(roi_file),
                                 "--output", str(output)]) == 0
            labels = tifffile.imread(output.with_name(output.stem + "-labels.tif"))
            np.testing.assert_array_equal(labels, mask, err_msg=roi.name)


def test_regions_export_uses_its_own_referee_rectangle_count(tmp_path):
    from mtrack.events import part_labels
    from mtrack.imagej import write_region_roi_set

    corners = ((50, 60), (50, 250), (200, 250), (200, 60))
    labels, names = part_labels((512, 512), polygons=[("referee rectangle", corners)])
    assert np.count_nonzero(labels) == 28_650
    output = tmp_path / "regions.zip"
    write_region_roi_set(output, labels, names)
    with zipfile.ZipFile(output) as archive:
        raw = archive.read("referee rectangle.roi")
    np.testing.assert_array_equal(_rasterize_roi(raw, labels.shape), labels != 0)


def test_fiji_points_read_their_own_pixels_and_frames():
    roi, = read_rois(FIJI / "user_points.roi")
    assert roi.kind == "point"
    assert roi.frame is None
    assert roi.points_yx == ((263, 331), (267, 354), (269, 383))
    assert roi.point_positions == (11, 21, 31)
    frames = [resolve_point_position(p, channels=1, planes=1, frames=31)[2]
              for p in roi.point_positions]
    assert frames == [10, 20, 30]
    movie = np.zeros((31, 300, 400), dtype=np.uint8)
    for frame, (y, x) in zip(frames, roi.points_yx):
        movie[frame, round(y), round(x)] = frame + 1
    frames = np.asarray(frames)
    y, x = np.asarray(roi.points_yx, dtype=int).T
    np.testing.assert_array_equal(movie[frames, y, x], [11, 21, 31])
    encoded = encode_roi(roi)
    assert struct.unpack_from(">i", encoded, 56)[0] == -2
    assert decode_roi(encoded) == roi


def test_fiji_straight_and_segmented_lines_swap_axes_without_an_offset():
    line, = read_rois(FIJI / "user_line_A.roi")
    segmented, = read_rois(FIJI / "user_segmented.roi")
    assert line.kind == "line"
    assert line.points_yx == ((264, 315), (267, 455))
    assert segmented.kind == "polyline"
    np.testing.assert_allclose(segmented.points_yx,
                               [(191.9, 190.1), (127.3, 151.2), (97.8, 116.2)])
    assert decode_roi(encode_roi(line)) == line
    assert decode_roi(encode_roi(segmented)) == segmented


def test_fiji_polygon_uses_pixel_corners_and_its_measured_mask_area():
    area, = read_rois(FIJI / "user_area.roi")
    assert area.points_yx == ((239.5, 299.5), (234.5, 469.5), (299.5, 474.5),
                              (319.5, 379.5), (299.5, 299.5))
    assert polygon_mask(area.points_yx, 512, 512).sum() == 12_540
    assert decode_roi(encode_roi(area)) == area
    # A whole-pixel Fiji polygon keeps its count in both area import paths.
    from mtrack.imagej import tracking_region

    imported = roi_mask(area, (512, 512))
    assert imported.sum() == 12_540
    y, x = np.indices((512, 512))
    tracked = tracking_region([area], (512, 512), channel=0).contains(y.ravel(), x.ravel())
    np.testing.assert_array_equal(tracked.reshape(512, 512), imported)


@pytest.mark.parametrize("kind", ["rectangle", "polygon"])
def test_ten_by_ten_square_is_one_hundred_pixels_in_both_directions(kind):
    box = ((2.5, 4.5), (12.5, 14.5))
    corners = ((2.5, 4.5), (2.5, 14.5), (12.5, 14.5), (12.5, 4.5))
    raw = encode_roi(Roi(kind, box if kind == "rectangle" else corners))
    if kind == "rectangle":
        assert struct.unpack_from(">4f", raw, 18) == (5, 3, 10, 10)
    else:
        assert struct.unpack_from(">8f", raw, 80) == (5, 15, 15, 5, 3, 3, 13, 13)
    shape = roi_polygon(decode_roi(raw))
    assert polygon_mask(shape, 18, 20).sum() == 100
    assert AnalysisRegion.from_spec(shape).area_px2((18, 20)) == 100


@pytest.mark.parametrize("kind", ["rectangle", "oval"])
def test_subpixel_area_bounds_roundtrip(kind):
    roi = Roi(kind, ((2.125, 8.25), (19.5, 17.75)), "ROI \u03bc", frame=0)
    encoded = encode_roi(roi)
    assert struct.unpack_from(">4f", encoded, 18) == (8.75, 2.625, 9.5, 17.375)
    assert struct.unpack_from(">i", encoded, 56)[0] == 1
    assert decode_roi(encoded) == roi


def test_fiji_roi_zip_read_and_write(tmp_path):
    rois = read_rois(FIJI / "RoiSet.zip")
    assert [roi.kind for roi in rois] == ["polygon", "line", "polyline", "point"]
    assert read_rois(write_roi_set(tmp_path / "copy.zip", rois)) == rois
    with pytest.raises(ValueError, match="truncated"):
        decode_roi((FIJI / "user_segmented.roi").read_bytes()[:85])


@pytest.mark.parametrize("limit", ["_MAX_ROI_BYTES", "_MAX_ROI_SET_BYTES", "_MAX_ROI_DIRECTORY_BYTES"])
def test_roi_archive_size_limits_precede_decoding(tmp_path, monkeypatch, limit):
    path = tmp_path / "sizes.zip"
    payload = (FIJI / "plane1.roi").read_bytes()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("first.roi", payload)
        archive.writestr("second-with-a-very-long-description-in-the-name.roi", payload + b"x" * 300)
    bound = 128 if limit == "_MAX_ROI_DIRECTORY_BYTES" else len(payload) + 1
    monkeypatch.setattr("mtrack.imagej." + limit, bound)

    def unexpected(*args, **kwargs):
        pytest.fail("read an entry before checking sizes in the directory")

    monkeypatch.setattr(zipfile.ZipFile, "read", unexpected)
    if limit == "_MAX_ROI_DIRECTORY_BYTES":
        monkeypatch.setattr(zipfile.ZipFile, "infolist", unexpected)
        with pytest.raises(ValueError, match="directory is too large"):
            read_rois(path, max_entries=500)
    else:
        with pytest.raises(ValueError, match="too large"):
            read_rois(path)


def test_roi_bytes_match_independent_roifile_reader():
    roifile = pytest.importorskip("roifile", reason="roifile is optional for independent ImageJ checks")
    for roi in read_rois(FIJI / "RoiSet.zip"):
        decoded = roifile.ImagejRoi.frombytes(encode_roi(roi))
        original = roifile.ImagejRoi.fromfile(FIJI / {
            "point": "user_points.roi", "line": "user_line_A.roi",
            "polygon": "user_area.roi", "polyline": "user_segmented.roi",
        }[roi.kind])
        np.testing.assert_allclose(decoded.coordinates(), original.coordinates())
        if roi.point_positions:
            np.testing.assert_array_equal(decoded.counter_positions, [11, 21, 31])


def _stack(tmp_path, *, pixel=0.147):
    path = tmp_path / "movie.tif"
    frames = np.zeros((32, 24, 34), dtype=np.uint16)
    for frame in range(len(frames)):
        frames[frame, 6, 8 + frame // 2] = 1000
    meta = {"axes": "TYX", "finterval": 2}
    if pixel:
        meta.update(unit="um")
    tifffile.imwrite(path, frames, imagej=True, metadata=meta,
                     resolution=(1 / pixel, 1 / pixel) if pixel else None)
    return path, frames


def test_real_fiji_results_convert_calibrated_xy_and_slice(tmp_path, capsys):
    csv = FIJI / "fiji_multipoint_results.csv"
    movie = tmp_path / "results_movie.tif"
    frames = np.zeros((32, 280, 390), dtype=np.uint8)
    frames[[10, 20, 30], [263, 267, 269], [331, 354, 383]] = 100
    tifffile.imwrite(movie, frames, imagej=True, resolution=(1 / 0.147, 1 / 0.147),
                     metadata={"axes": "TYX", "unit": "um", "finterval": 1})
    out = tmp_path / "result.json"
    assert main(["track", str(movie), "--detections", str(csv), "--detector-name", "fiji",
                 "--marker-mode", "comet", "--pixel-size-um", "0.147",
                 "--fiji-results-units", "um", "-o", str(out)]) == 0
    res = read_result(out)
    pts = res.detections.sort_values("frame")
    np.testing.assert_array_equal(pts.frame, [10, 20, 30])
    np.testing.assert_allclose(pts[["y_px", "x_px"]], [(263, 331), (267, 354), (269, 383)])
    assert "Converted X and Y from µm to pixels at 0.147 µm/px and subtracted 1 from Slice" in capsys.readouterr().out


@pytest.mark.parametrize("fixture,units", [
    ("results_rownumbers_off.csv", "um"), ("results_uncalibrated.csv", "px"),
])
def test_referee_results_require_units_and_link_the_same_pixel(tmp_path, capsys, fixture, units):
    csv = FIJI / fixture
    movie = tmp_path / "results_movie.tif"
    tifffile.imwrite(movie, np.zeros((12, 360, 300), dtype=np.uint8), imagej=True,
                     metadata={"axes": "TYX", "unit": "um", "finterval": 1},
                     resolution=(1 / 0.147, 1 / 0.147))
    out = tmp_path / "result.json"
    args = ["track", str(movie), "--detections", str(csv), "--detector-name", "fiji",
            "--marker-mode", "comet", "-o", str(out)]
    assert main(args) == 2
    error = capsys.readouterr().err
    assert "--fiji-results-units px" in error
    assert "For other tables, name the columns frame, y_px, x_px." in error
    assert main([*args, "--fiji-results-units", units]) == 0
    pts = read_result(out).detections
    np.testing.assert_array_equal(pts.frame, [10])
    np.testing.assert_allclose(pts[["y_px", "x_px"]], [(332, 264)], atol=1e-4)
    stdout = capsys.readouterr().out
    assert ("Kept X and Y in pixels" if units == "px" else "Converted X and Y from µm") in stdout
    assert "subtracted 1 from Slice" in stdout


def test_fiji_results_wrong_units_warn_for_px_and_refuse_for_um(tmp_path, capsys):
    movie = tmp_path / "movie.tif"
    tifffile.imwrite(movie, np.zeros((2, 80, 100), dtype=np.uint8), imagej=True,
                     metadata={"axes": "TYX", "unit": "um", "finterval": 1},
                     resolution=(4, 4))
    csv = tmp_path / "results.csv"
    output = tmp_path / "result.json"
    args = ["track", str(movie), "--detections", str(csv), "--detector-name", "fiji",
            "--marker-mode", "comet", "-o", str(output), "--fiji-results-units"]
    csv.write_text("Area,X,Y,Slice\n0,22,16,1\n")
    assert main([*args, "px"]) == 0
    stdout = capsys.readouterr().out
    assert "ImageJ Results looks calibrated" in stdout.splitlines()[0]
    assert "--fiji-results-units um" in stdout.splitlines()[0]
    assert "Kept X and Y in pixels" in stdout
    np.testing.assert_array_equal(read_result(output).detections[["y_px", "x_px"]], [[16, 22]])

    csv.write_text("Area,X,Y,Slice\n0,22,16,1\n0,24,40,2\n")
    assert main([*args, "px"]) == 0
    assert "looks calibrated" not in capsys.readouterr().out
    with_px = output.read_bytes()
    assert main([*args, "um"]) == 2
    error = capsys.readouterr().err
    assert "ImageJ Results row 1 lies outside the image in µm" in error
    assert "--fiji-results-units px" in error
    assert output.read_bytes() == with_px


@pytest.mark.parametrize("name,contents", [
    ("decimal.csv", 'Area,X,Y,Slice\n0,"8,5","6,5",1\n'),
    ("implicit_index.csv", "Area,X,Y,Slice\n0,8,5,6,5,1\n"),
    ("tab.csv", "Area\tX\tY\tSlice\n0\t8\t6\t1\n"),
    ("tab.tsv", "Area\tX\tY\tSlice\n0\t8\t6\t1\n"),
    ("semicolon.csv", "Area;X;Y;Slice\n0;8,5;6,5;1\n"),
])
def test_fiji_results_localized_tables_say_how_to_save(tmp_path, capsys, name, contents):
    movie, _ = _stack(tmp_path)
    table = tmp_path / name
    table.write_text(contents)
    assert main(["track", str(movie), "--detections", str(table), "--detector-name", "fiji",
                 "--marker-mode", "comet", "--fiji-results-units", "px"]) == 2
    error = capsys.readouterr().err
    assert f"ImageJ Results '{name}'" in error
    assert "re-save it as a comma-separated CSV with a decimal point" in error


def test_fiji_results_refuse_unknown_scale_and_ambiguous_frames(tmp_path, capsys):
    movie, _ = _stack(tmp_path, pixel=None)
    csv = tmp_path / "fiji.csv"
    csv.write_text(",X,Y,Frame\n1,8,6,1\n", encoding="ascii")
    args = ["track", str(movie), "--detections", str(csv), "--detector-name", "fiji",
            "--marker-mode", "comet", "--fiji-results-units", "um"]
    assert main(args) == 2
    error = capsys.readouterr().err
    assert "confirmed pixel size" in error
    assert "For other tables, name the columns frame, y_px, x_px." in error
    csv.write_text(",X,Y,Frame,Slice\n1,8,6,1,1\n", encoding="ascii")
    assert main(args) == 2
    assert "exactly one Slice or Frame" in capsys.readouterr().err
    csv.write_text(",X,Y,Frame\n1,8,6,0\n", encoding="ascii")
    assert main([*args, "--pixel-size-um", "1"]) == 2
    assert "Frame" in capsys.readouterr().err


def test_track_and_regions_accept_fiji_areas(tmp_path, capsys):
    movie, frames = _stack(tmp_path)
    roi = write_roi_set(tmp_path / "areas.zip", [
        Roi("rectangle", ((1.5, 3.5), (11.5, 13.5)), name="Test area")])
    result_path = tmp_path / "result.json"
    assert main(["track", str(movie), "--marker-mode", "comet", "--roi-file", str(roi),
                 "-o", str(result_path)]) == 0
    assert "Read ImageJ areas.zip (1 rectangle)" in capsys.readouterr().out
    result = read_result(result_path)
    region = AnalysisRegion.from_record(result.params["roi"])
    assert region.area_px2(frames.shape[1:]) == 100
    assert region.shapes == ("rectangle",)
    output = tmp_path / "regions.json"
    exported = tmp_path / "regions.zip"
    assert regions_main(["--result", str(result_path), "--roi-file", str(roi),
                         "--imagej-rois", str(exported),
                         "--output", str(output)]) == 0
    assert "Read ImageJ areas.zip (1 rectangle)" in capsys.readouterr().out
    report = json.loads(output.read_text())
    assert report["provenance"]["model"] == "ImageJ ROI Manager"
    assert report["provenance"]["review_status"] == "manual"
    assert np.count_nonzero(tifffile.imread(tmp_path / "regions-labels.tif")) == 100
    area, = read_rois(exported)
    np.testing.assert_array_equal(polygon_mask(roi_polygon(area), *frames.shape[1:]),
                                  tifffile.imread(tmp_path / "regions-labels.tif") != 0)
    assert regions_main(["--result", str(result_path), "--roi-file", str(FIJI / "user_line_A.roi"),
                         "--output", str(tmp_path / "bad.json")]) == 2
    assert "contains 1 line ROI" in capsys.readouterr().err


def test_kymograph_accepts_straight_and_segmented_fiji_lines(tmp_path, capsys):
    movie, _ = _stack(tmp_path)
    roi = write_roi_set(tmp_path / "lines.zip", [
        Roi("line", ((6.0, 8.0), (6.0, 22.0))),
        Roi("polyline", ((4.125, 6.25), (6.0, 9.5), (6.0, 22.0))),
    ])
    output = tmp_path / "kymographs.json"
    assert main(["kymograph", str(movie), "--mode", "line", "--marker-mode", "comet",
                 "--roi-file", str(roi), "-o", str(output)]) == 0
    assert "Read ImageJ lines.zip (1 line, 1 polyline)" in capsys.readouterr().out
    doc = read_document(output)
    assert [entry["vertices_yx"] for entry in doc["rois"]] == [
        [[6, 8], [6, 22]], [[4.125, 6.25], [6, 9.5], [6, 22]],
    ]


def test_fiji_line_width_is_used_unless_explicitly_overridden(tmp_path, capsys):
    movie = tmp_path / "movie.tif"
    tifffile.imwrite(movie, np.zeros((2, 512, 512), dtype=np.uint8),
                     imagej=True, metadata={"axes": "TYX"})
    line, = read_rois(FIJI / "line_w5.roi")
    assert line.stroke_width_px == 5
    args = ["kymograph", str(movie), "--mode", "line", "--marker-mode", "comet",
            "--roi-file", str(FIJI / "line_w5.roi")]
    for width, override in [(5, []), (2.5, ["--width-px", "2.5"])]:
        output = tmp_path / f"kymo-{width}.json"
        assert main([*args, *override, "-o", str(output)]) == 0
        doc = read_document(output)
        assert doc["params"]["width_px"] == doc["rois"][0]["width_px"] == width
        assert ("Using the Fiji stroke width of 5 px" in capsys.readouterr().out) == (width == 5)


@pytest.mark.parametrize("fixture,count", [("ellipse.roi", 3492), ("rotrect.roi", 3400)])
def test_fiji_ellipse_and_rotated_rectangle_use_their_stored_outline(fixture, count):
    area, = read_rois(FIJI / fixture)
    assert len(area.points_yx) >= 4
    assert polygon_mask(roi_polygon(area), 512, 512).sum() == count


def test_fiji_saved_composite_has_straight_segments():
    roi, = read_rois(FIJI / "composite.roi")
    assert roi.kind == "composite"
    assert roi_mask(roi, (128, 128))[15, 15]
    assert roi_mask(roi, (128, 128))[65, 65]


@pytest.mark.parametrize("fixture,shape,curve", [
    ("quadratic.roi", "composite selection", (2, 1, 0, 2, 1)),
    ("cubic.roi", "composite selection", (3, 1, 0, 2, 1, 3, 2)),
    ("rounded_rect.roi", "rounded rectangle", ()),
])
def test_fiji_mask_route_names_shape_and_archive_entry(tmp_path, fixture, shape, curve):
    archive = tmp_path / "areas.zip"
    with zipfile.ZipFile(archive, "w") as z:
        if curve:
            raw = bytearray(_straight_composite([((0, 0), (2, 1), (0, 3))])[:64])
            segments = (0, 0, 0, *curve, 1, 0, 3, 4)
            struct.pack_into(">I", raw, 36, len(segments))
            z.writestr(f"folder/{fixture}", bytes(raw) + struct.pack(f">{len(segments)}f", *segments))
        else:
            z.write(FIJI / fixture, f"folder/{fixture}")
    with pytest.raises(ValueError, match=f"folder/{fixture}.*{shape}.*Edit > Selection > Create Mask.*--roi-mask"):
        read_rois(archive)


def test_roi_input_refuses_wrong_kind_and_names_it(tmp_path, capsys):
    movie, _ = _stack(tmp_path)
    area = FIJI / "user_area.roi"
    line = FIJI / "user_line_A.roi"
    assert main(["track", str(movie), "--roi-file", str(line)]) == 2
    assert "contains 1 line ROI" in capsys.readouterr().err
    assert main(["kymograph", str(movie), "--mode", "line", "--roi-file", str(area),
                 "-o", str(tmp_path / "kymo.json")]) == 2
    assert "contains 1 polygon ROI" in capsys.readouterr().err


def test_fiji_folder_exports_overlay_tracks_kymograph_marks_table_and_macro(tmp_path, capsys):
    movie, frames = _stack(tmp_path)
    result_path = tmp_path / "result.json"
    assert main(["track", str(movie), "--marker-mode", "comet", "--frames", "2:10",
                 "--roi=1.5,3.5;11.5,23.5", "-o", str(result_path)]) == 0
    result = read_result(result_path)
    original_points = observed_points(result)
    assert len(original_points) >= 2
    record = tmp_path / "kymo.json"
    kymo = build_document(
        load_movie(movie), mode="line", lines_yx=[[(6, 8), (6, 23)]],
        marker_mode="comet", step_px=0.5, frame_indices=[2, 4, 6],
    )
    write_document(kymo, record)
    marks = tmp_path / "marks.json"
    document = {
        "schema": "mtrack.marks.v1", "movie": {"name": movie.name, "sha256": result.source.sha256},
        "result_id": result.result_id,
        "marks": [
            {"id": "m1", "kind": "point", "frame": 4, "time_s": 8.0,
             "points_yx": [[6, 10]], "note": "Comet", "track_ids": [17, 29]},
            {"id": "m2", "kind": "line", "frame": None, "length_um": 2.205,
             "points_yx": [[6, 8], [6, 23]]},
            {"id": "m3", "kind": "area", "shape": "rectangle", "frame": 7,
             "points_yx": [[3, 3], [3, 6], [6, 6], [6, 3]]},
            {"id": "m4", "kind": "area", "shape": "rectangle", "frame": None,
             "points_yx": [[3, 3], [3, 6], [6, 6], [6, 3]]},
        ],
    }
    marks.write_text(json.dumps(document))
    folder = tmp_path / "bundle"
    assert main(["export", str(result_path), "--to", "imagej", "-o", str(folder),
                 "--kymograph", str(record), "--marks", str(marks)]) == 0
    assert "open_in_fiji.ijm" in capsys.readouterr().out
    overlay_file = folder / "movie_tracks.tif"
    with tifffile.TiffFile(overlay_file) as tiff:
        np.testing.assert_array_equal(tiff.asarray(), frames)
        assert tiff.asarray().dtype == np.uint16
        assert tiff.imagej_metadata["frames"] == len(frames)
        assert tiff.imagej_metadata["unit"] == "um"
        assert tiff.imagej_metadata["finterval"] == 2
        a, b = tiff.pages[0].tags["XResolution"].value
        assert b / a == pytest.approx(0.147)
        overlay = tiff.imagej_metadata["Overlays"]
    with zipfile.ZipFile(folder / "movie_RoiSet.zip") as archive:
        assert overlay == [archive.read(name) for name in archive.namelist()]
        assert _roi_positions(archive.read("mark m4.roi")) == (0, 0, 0, 0)
    rois = {roi.name: roi for roi in read_rois(folder / "movie_RoiSet.zip")}
    assert any(name.startswith("track ") and roi.kind == "polyline" for name, roi in rois.items())
    assert rois["comets frame 2"].frame == 2
    assert rois["comets frame 2"].points_yx[0] == pytest.approx((6, 9), abs=0.1)
    assert rois["analysis region 1"].kind == "rectangle"
    kymo_id = kymo["rois"][0]["id"]
    assert rois[f"kymograph {kymo_id}"].points_yx == ((6, 8), (6, 23))
    assert rois[f"kymograph {kymo_id}"].stroke_width_px == 3
    for name, roi in rois.items():
        assert roi.properties.startswith("mtrack_roi: " + ("mark" if name.startswith("mark ") else "overlay"))
    assert rois["mark m1"].frame == 4
    assert rois["mark m1"].properties == "mtrack_roi: mark\nnote: Comet\ntrack_ids: 17, 29\n"
    assert rois["mark m2"].frame is None
    assert rois["mark m2"].points_yx == ((6, 8), (6, 23))
    assert rois["mark m3"].frame == 7
    assert (rois["mark m4"].frame, rois["mark m4"].channel, rois["mark m4"].z_slice) == (None, None, None)
    with tifffile.TiffFile(folder / f"kymo_{kymo_id}.tif") as tiff:
        assert tiff.asarray().dtype == np.float32
        np.testing.assert_array_equal(tiff.asarray(), _decode_sampling(kymo["rois"][0]))
        assert tiff.imagej_metadata["unit"] == "um"
        assert tiff.imagej_metadata["yunit"] == "sec"
        assert tiff.imagej_metadata["yorigin"] == -1
        a, b = tiff.pages[0].tags["XResolution"].value
        assert b / a == pytest.approx(0.147 / 2)
        a, b = tiff.pages[0].tags["YResolution"].value
        assert b / a == 4
    csv = folder / "movie_tracks.csv"
    assert csv.read_text().startswith("track_id,frame,y_px,x_px")
    pd.testing.assert_frame_equal(pd.read_csv(csv).iloc[:, :4], original_points.iloc[:, :4],
                                  check_dtype=False)
    assert (folder / "open_in_fiji.ijm").read_text().splitlines() == [
        'dir = File.getDirectory(getInfo("macro.filepath"));',
        'open(dir + "movie_tracks.tif");',
        'movie = getImageID();',
        f'open(dir + "kymo_{kymo_id}.tif");',
        'selectImage(movie);',
    ]

    roundtrip = tmp_path / "roundtrip.json"
    assert main(["import-tracks", str(movie), str(folder / "movie_tracks.xml"),
                 "--marker-mode", "comet", "--tracker-name", "trackmate",
                 "-o", str(roundtrip)]) == 0
    pd.testing.assert_frame_equal(observed_points(read_result(roundtrip)).iloc[:, :4],
                                  original_points.iloc[:, :4])

    # The connector calls the same writer through its private Python entry point.
    from mtrack.app_tools import export

    # A saved clipboard paste carries only the 12-digit result prefix.
    document["result_id"] = result.result_id.removeprefix("sha256:")[:12]
    marks.write_text(json.dumps(document))
    other = tmp_path / "connector-bundle"
    report = export({"result_path": str(result_path), "to": "imagej", "output_path": str(other),
                     "movie_path": str(movie), "no_movie": True, "marks_path": str(marks),
                     "kymograph_paths": [str(record)]})
    assert report["n_points"] == len(original_points)
    assert str(other / "open_in_fiji.ijm") in report["files"]
    macro = (other / "open_in_fiji.ijm").read_text()
    assert 'path = dir + "../movie.tif"' in macro
    assert 'run("From ROI Manager")' in macro
    assert 'track_ids' not in macro and 'Comet' not in macro
    assert not (other / "movie_tracks.tif").exists()


def test_imagej_export_applies_shared_marks_validation(tmp_path):
    from mtrack.interop import export_tracks
    from mtrack.types import Result, SourceMeta

    marks = tmp_path / "marks.json"
    marks.write_text(json.dumps({
        "schema": "mtrack.marks.v1", "movie": {"name": "movie.tif"},
        "marks": [
            {"id": "m1", "kind": "point", "frame": None, "points_yx": [[1, 2]], "time_s": 0.0},
        ],
    }))
    result = Result(source=SourceMeta(filename="movie.tif", n_frames=2, height_px=8, width_px=8))
    with pytest.raises(ValueError, match=r"marks\[0\]\.time_s is only for marks on a single frame"):
        export_tracks(result, "imagej", tmp_path / "bundle", no_movie=True, marks=marks)


def test_fiji_macro_quotes_every_path():
    from mtrack.imagej import _fiji_macro

    name = 'cél l"\\name'
    macro = _fiji_macro(name + ".tif", None, None, [name + " kymo.tif"], (2, 8, 8))
    assert macro.splitlines() == [
        'dir = File.getDirectory(getInfo("macro.filepath"));',
        r'open(dir + "cél l\"\\name.tif");',
        'movie = getImageID();',
        r'open(dir + "cél l\"\\name kymo.tif");',
        'selectImage(movie);',
    ]
    macro = _fiji_macro(None, "../" + name + ".tif", name + ".zip", [], (2, 8, 8))
    assert r'path = dir + "../cél l\"\\name.tif";' in macro.splitlines()
    assert macro.splitlines()[-3:] == [
        r'roiManager("Open", dir + "cél l\"\\name.zip");',
        'run("From ROI Manager");',
        'print("Opened the original movie and loaded mtrack ROIs.");',
    ]


def test_fiji_macro_refuses_controls_in_every_path():
    from mtrack.imagej import _fiji_macro

    for char in "".join(map(chr, range(32))) + "".join(map(chr, range(127, 160))) + "\u2028\u2029":
        name = f"a{char}b.tif"
        for names in [(name, None, None, []), (None, name, None, []),
                      (None, "movie.tif", name, []), ("movie.tif", None, None, [name])]:
            with pytest.raises(ValueError, match="cannot contain control or line-break.*Rename the file"):
                _fiji_macro(*names, (2, 8, 8))


def test_fiji_bundle_replaces_unsafe_characters_in_generated_names(tmp_path):
    from mtrack.imagej import write_bundle
    from mtrack.types import Result

    movie, _ = _stack(tmp_path)
    loaded = load_movie(movie)
    loaded.meta.filename = 'cél l"\\\nser.ome.tif'
    result = Result(source=loaded.meta, calib=loaded.calib)
    folder = write_bundle(result, tmp_path / "bundle", movie_path=movie)
    assert (folder / "cél l___ser_tracks.tif").is_file()
    assert not (folder / "cél l___ser_RoiSet.zip").exists()
    assert "RoiSet.zip" not in (folder / "README.txt").read_text()
    assert (folder / "open_in_fiji.ijm").read_text().splitlines() == [
        'dir = File.getDirectory(getInfo("macro.filepath"));',
        'open(dir + "cél l___ser_tracks.tif");',
    ]
    with pytest.raises(ValueError, match="cannot contain control or line-break.*Rename the file"):
        write_bundle(result, tmp_path / "no-movie", no_movie=True)
    assert not (tmp_path / "no-movie").exists()


def test_empty_no_movie_bundle_omits_roi_zip_and_instructions(tmp_path):
    from mtrack.imagej import write_bundle
    from mtrack.types import Result, SourceMeta

    result = Result(source=SourceMeta(filename="movie.tif", n_frames=2, height_px=8, width_px=8))
    folder = write_bundle(result, tmp_path / "bundle", no_movie=True)
    assert not list(folder.glob("*.zip"))
    macro = (folder / "open_in_fiji.ijm").read_text()
    assert "RoiSet.zip" not in macro and "roiManager" not in macro
    assert 'print("Opened the original movie.");' in macro
    readme = (folder / "README.txt").read_text()
    assert "Use desktop Fiji" in readme
    assert "RoiSet.zip" not in readme


def test_no_movie_export_skips_pixels_and_keeps_single_point_track_ids(tmp_path):
    from mtrack.types import Result, SourceMeta

    from mtrack.interop import export_tracks

    result = Result(source=SourceMeta(filename="lost.tif", n_frames=2, height_px=8, width_px=8))
    result.points = pd.DataFrame({"track_id": [10], "frame": [1], "y_px": [3.5], "x_px": [4.25]})
    folder = tmp_path / "bundle"
    folder.mkdir()
    assert export_tracks(result, "imagej", folder, no_movie=True) == folder
    assert not list(folder.glob("*.tif"))
    macro = (folder / "open_in_fiji.ijm").read_text()
    assert "File.openDialog" in macro and "roiManager(\"Open\"" in macro
    assert "lost_RoiSet.zip" in (folder / "README.txt").read_text()
    table, record = read_tracks(folder / "lost_tracks.xml", shape_tyx=(2, 8, 8))
    assert table.to_dict("records") == [{"track_id": 10, "frame": 1, "y_px": 3.5, "x_px": 4.25}]
    assert record["coordinates"] == "pixels"
    xml = folder / "lost_tracks.xml"
    tree = ET.parse(xml)
    del tree.getroot().attrib["mtrack_export"]
    tree.write(xml)
    resaved, _ = read_tracks(xml, shape_tyx=(2, 8, 8))
    pd.testing.assert_frame_equal(table, resaved)
    with pytest.raises(FileExistsError, match="new or empty"):
        export_tracks(result, "imagej", folder, no_movie=True)


def test_resaved_trackmate_feature_requires_all_spots_and_matching_chains(tmp_path):
    from mtrack.imagej import _write_trackmate

    points = pd.DataFrame({"track_id": [10, 10, 29], "frame": [0, 1, 1],
                           "y_px": [3, 4, 5], "x_px": [4, 5, 6]})
    path = tmp_path / "tracks.xml"
    _write_trackmate(path, points, "movie.tif", (2, 8, 8), 1, 1, False, False)
    tree = ET.parse(path)
    del tree.getroot().attrib["mtrack_export"]
    tree.write(path)
    table, _ = read_tracks(path, shape_tyx=(2, 8, 8))
    assert list(table.track_id) == [10, 10, 29]
    spot = tree.find(".//Spot[@ID='1']")
    spot.set("MTRACK_TRACK_ID", "30")
    tree.write(path)
    table, _ = read_tracks(path, shape_tyx=(2, 8, 8))
    assert list(table.track_id) == [0, 0, 1]
    del spot.attrib["MTRACK_TRACK_ID"]
    tree.write(path)
    table, _ = read_tracks(path, shape_tyx=(2, 8, 8))
    assert list(table.track_id) == [0, 0, 1]


@pytest.mark.parametrize("z,expected_dtype", [(1, np.uint16), ("max", np.uint16), ("mean", np.float32)])
def test_imagej_movie_keeps_integer_planes_and_fractional_projections(tmp_path, z, expected_dtype):
    from mtrack.imagej import write_bundle
    from mtrack.types import Result

    raw = np.zeros((2, 2, 2, 8, 8), dtype=np.uint16)
    raw[:, 1, 1] = 101
    path = tmp_path / "movie.tif"
    tifffile.imwrite(path, raw, imagej=True, metadata={"axes": "TZCYX"})
    movie = load_movie(path, channel=1, z=z)
    result = Result(source=movie.meta, calib=movie.calib)
    out = write_bundle(result, tmp_path / "out", movie_path=path)
    pixels = tifffile.imread(out / "movie_tracks.tif")
    assert pixels.dtype == expected_dtype
    np.testing.assert_array_equal(pixels, movie.frames)
    with tifffile.TiffFile(out / "movie_stack.tif") as tif:
        assert tif.series[0].axes == "TZCYX"
        assert tif.series[0].dtype == np.uint16
        np.testing.assert_array_equal(tif.asarray(), raw)


@pytest.mark.parametrize("z", ["1", "max"])
def test_fiji_hyperstack_keeps_z_time_and_selections_on_their_planes(tmp_path, z):
    movie, frames = _stack(tmp_path)
    stack = np.empty((len(frames), 2, 3, *frames.shape[-2:]), dtype=np.uint16)
    for c in range(2):
        for plane in range(3):
            stack[:, c, plane] = 10 * c + plane
    stack[:, 1, 1] += frames
    path = movie.with_name("stack.ome.tif")
    tifffile.imwrite(path, stack, ome=True, metadata={
        "axes": "TCZYX", "PhysicalSizeX": 0.147, "PhysicalSizeY": 0.147,
        "PhysicalSizeZ": 216, "PhysicalSizeZUnit": "nm", "TimeIncrement": 2,
    })
    result_path = tmp_path / "result.json"
    assert main(["track", str(path), "--channel", "1", "--z", z, "--frames", "2:24",
                 "--roi=1.5,3.5;11.5,23.5", "-o", str(result_path)]) == 0
    result = read_result(result_path)
    points = observed_points(result)
    assert len(points) >= 2
    marks_path = tmp_path / "marks.json"
    marks_path.write_text(json.dumps({
        "schema": "mtrack.marks.v1", "movie": {"name": path.name},
        "marks": [
            {"id": "m1", "kind": "point", "frame": None, "points_yx": [[6, 8]]},
            {"id": "m2", "kind": "area", "shape": "polygon", "frame": 4, "z_index": 2,
             "points_yx": [[2, 2], [2, 8], [6, 8], [6, 2]]},
        ],
    }))
    output = tmp_path / "fiji"
    assert main(["export", str(result_path), "--to", "imagej", "-o", str(output),
                 "--movie", str(path), "--marks", str(marks_path)]) == 0
    with tifffile.TiffFile(output / "stack_stack.tif") as tif:
        assert tif.is_imagej
        assert tif.series[0].axes == "TZCYX"
        np.testing.assert_array_equal(tif.asarray(), stack.transpose(0, 2, 1, 3, 4))
        meta = tif.imagej_metadata
        assert (meta["channels"], meta["slices"], meta["frames"]) == (2, 3, 32)
        assert (meta["unit"], meta["tunit"], meta["finterval"]) == ("um", "sec", 2)
        assert meta["spacing"] == pytest.approx(0.216)
        a, b = tif.pages[0].tags["XResolution"].value
        assert b / a == pytest.approx(0.147)
        encoded = meta["Overlays"]
        if isinstance(encoded, bytes):
            encoded = [encoded]
    stack_zip = "stack_RoiSet.zip" if z == "1" else "stack_stack_selections.zip"
    with zipfile.ZipFile(output / stack_zip) as archive:
        assert encoded == [archive.read(name) for name in archive.namelist()]
    rois = {roi.name: roi for roi in map(decode_roi, encoded)}
    assert (rois["mark m2"].channel, rois["mark m2"].z_slice, rois["mark m2"].frame) == (1, 2, 4)
    macro = (output / "open_in_fiji.ijm").read_text()
    assert 'open(dir + "stack_stack.tif");' in macro
    with tifffile.TiffFile(output / "stack_tracks.tif") as tif:
        if z == "1":
            np.testing.assert_array_equal(tif.asarray(), stack[:, 1, 1])
            assert "Overlays" not in tif.imagej_metadata
        else:
            np.testing.assert_array_equal(tif.asarray(), stack[:, 1].max(axis=1))
            assert all(roi.z_slice is None for roi in map(decode_roi, tif.imagej_metadata["Overlays"]))
    if z == "1":
        assert (rois["mark m1"].channel, rois["mark m1"].z_slice, rois["mark m1"].frame) == (1, 1, None)
        paths = [roi for name, roi in rois.items() if name.startswith("track ")]
        assert paths
        assert all((roi.channel, roi.z_slice) == (1, 1) and roi.frame in set(points.frame) for roi in paths)
        assert (rois["comets frame 2"].channel, rois["comets frame 2"].z_slice, rois["comets frame 2"].frame) == (1, 1, 2)
        assert (rois["analysis region 1"].z_slice, rois["analysis region 1"].frame) == (1, None)
        assert "Stack.setPosition(2, 2, 1);" in macro
    else:
        assert list(rois) == ["mark m2"]
        assert 'open(dir + "stack_tracks.tif");' in macro
    tracks, _ = read_tracks(output / "stack_tracks.xml", shape_tyx=frames.shape)
    pd.testing.assert_frame_equal(tracks.iloc[:, :4], points.iloc[:, :4], check_dtype=False)
    rotation = (output / "Rotate the stack in 3D.ijm").read_text()
    assert rotation.splitlines()[1] == (
        'headless = (call("java.lang.System.getProperty", "java.awt.headless", "false") == "true");'
    )
    assert 'getVoxelSize(x, y, depth, unit);' in rotation
    assert 'axis=Y-Axis slice=" + depth' in rotation
    assert 'projection=[Brightest Point]' in rotation
    assert 'frames=1' in rotation
    assert 'saveAs("Tiff", dir + "3D rotation.tif")' in rotation
    # Black and white come from Auto contrast on the maximum projection, not
    # from the volume's full range, and only the working copy is converted.
    lines = rotation.splitlines()
    brightness = lines.index('run("Z Project...", "projection=[Max Intensity]");')
    assert lines[brightness:brightness + 5] == [
        'run("Z Project...", "projection=[Max Intensity]");',
        'run("Enhance Contrast", "saturated=1");',
        'getMinAndMax(black, white);',
        'close();',
        'selectImage(volume);',
    ]
    assert 'saturated=0 use' not in rotation
    project = next(i for i, line in enumerate(lines) if line.startswith('run("3D Project..."'))
    assert lines[project - 2:project] == ['setMinAndMax(black, white);', 'run("8-bit");']
    assert lines.index('selectImage(source);') < lines.index('if (bitDepth == 8) run("16-bit");')
    # The helper "First volume" window closes before the rotation is saved.
    assert lines[project + 1:project + 6] == [
        'rotation = getImageID();',
        'if (rotation == volume) exit("Fiji did not make a 3D rotation.");',
        'selectImage(volume);',
        'close();',
        'selectImage(rotation);',
    ]


def test_no_movie_macro_replays_recorded_channel_plane_or_projection():
    from mtrack.imagej import _fiji_macro

    names = (None, "../Original movie.ome.tif", "RoiSet.zip", [])
    plane = _fiji_macro(*names, (2, 8, 8), channel=1, z_reduction="middle",
                        load={"source_z_index": 3, "source_n_z_planes": 7})
    assert 'run("Bio-Formats Importer", "open=[" + path + "] color_mode=Default' in plane
    assert "view=Hyperstack stack_order=XYCZT series_1" in plane
    assert plane.index('call("java.lang.System.getProperty", "java.awt.headless", "false") == "true"') < plane.index("File.openDialog")
    assert 'print("Open this macro in desktop Fiji or use the full mtrack bundle.");\n    exit();' in plane
    assert plane.index('open(path);') < plane.index("if (nImages <= imagesBefore)") < plane.index("getDimensions")
    assert 'print("Fiji could not open the original movie. Check the file and try again.");\n    exit();' in plane
    assert plane.index("duplicate channels=2") < plane.index("duplicate slices=") < plane.index("w != 8")
    assert "plane = 4;" in plane
    for how, method in [("max", "Max Intensity"), ("mean", "Average Intensity")]:
        projection = _fiji_macro(*names, (2, 8, 8), channel=1, z_reduction=how)
        assert f"projection=[{method}] all" in projection
        assert ('run("32-bit")' in projection) == (how == "mean")


def test_no_movie_explicit_movie_must_match_sha256(tmp_path):
    from mtrack.imagej import write_bundle
    from mtrack.types import Result

    path, _ = _stack(tmp_path)
    movie = load_movie(path)
    result = Result(source=movie.meta, calib=movie.calib)
    copy = tmp_path / "same-size.tif"
    data = path.read_bytes()
    copy.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        write_bundle(result, tmp_path / "refused", movie_path=copy, no_movie=True)
    assert not (tmp_path / "refused").exists()


@pytest.mark.parametrize("heading", ["Slice", "Frame"])
def test_minimal_results_need_declared_units(tmp_path, capsys, heading):
    movie, _ = _stack(tmp_path, pixel=0.5)
    table, out = tmp_path / "minimal.csv", tmp_path / "result.json"
    table.write_text(f"X,Y,{heading}\n7.000,4.500,2\n")
    args = ["track", str(movie), "--detections", str(table), "--detector-name", "fiji", "-o", str(out)]
    assert main(args) == 2
    assert "--fiji-results-units" in capsys.readouterr().err
    assert not out.exists()
    assert main([*args, "--fiji-results-units", "um"]) == 0
    np.testing.assert_array_equal(read_result(out).detections[["frame", "y_px", "x_px"]], [[1, 9, 14]])
    assert f"subtracted 1 from {heading}" in capsys.readouterr().out


@pytest.mark.parametrize("y_origin", [4, None, "unreadable"])
@pytest.mark.parametrize("units", ["um", "px"])
def test_results_apply_or_refuse_the_recorded_origin(tmp_path, capsys, y_origin, units):
    movie, out, table = (tmp_path / name for name in ("movie.tif", "result.json", "origin.csv"))
    meta = {"axes": "TYX", "unit": "um", "finterval": 2, "xorigin": 6}
    if y_origin is not None:
        meta["yorigin"] = y_origin
    tifffile.imwrite(movie, np.zeros((4, 24, 32), np.uint8), imagej=True, metadata=meta, resolution=(2, 2))
    table.write_text(",X,Y,Slice\n" + ("1,4.000,2.500,2\n2,-2.500,1.000,3\n" if units == "um"
                                      else "1,8.000,5.000,2\n2,-5.000,2.000,3\n"))
    code = main(["track", str(movie), "--detections", str(table), "--detector-name", "fiji",
                 "--fiji-results-units", units, "-o", str(out)])
    if y_origin != "unreadable":
        # ImageJ reads a missing yorigin as 0, so Fiji measured from y 0.
        y = y_origin or 0
        assert code == 0
        np.testing.assert_array_equal(read_result(out).detections[["frame", "y_px", "x_px"]],
                                      [[1, 5 + y, 14], [2, 2 + y, 1]])
        reply = capsys.readouterr().out
        assert f"using Fiji origin (x 6, y {y}) and subtracted 1 from Slice" in reply
        assert ("from µm to pixels" if units == "um" else "from Fiji pixels to source pixels") in reply
    else:
        assert code == 2
        assert "Reset the origin in Fiji (Image > Properties) and measure again" in capsys.readouterr().err
        assert not out.exists()


def test_results_and_rois_require_the_right_channel(tmp_path, capsys):
    movie, out, table = (tmp_path / name for name in ("channels.tif", "result.json", "channels.csv"))
    pixels = np.full((4, 2, 24, 32), 12, np.uint8)
    pixels[:, 1] = 200
    tifffile.imwrite(movie, pixels, imagej=True, metadata={"axes": "TCYX"})
    table.write_text("X,Y,Ch,Frame\n14,9,2,3\n14,9,,4\n")
    args = ["track", str(movie), "--detections", str(table), "--detector-name", "fiji",
            "--fiji-results-units", "px", "-o", str(out)]
    message = "Fiji channel 2, but mtrack is using channel 0 (zero-based). Select mtrack channel 1 with"
    assert main(args) == 2
    assert message + " --channel" in capsys.readouterr().err
    assert main([*args, "--channel", "1"]) == 0
    np.testing.assert_array_equal(read_result(out).detections["frame"], [2, 3])
    capsys.readouterr()

    record = tmp_path / "line.json"
    line_args = ["kymograph", str(movie), "--mode", "line", "--roi-file", str(FIJI / "channel2.roi"),
                 "-o", str(record)]
    assert main(line_args) == 2
    assert message in capsys.readouterr().err
    assert main([*line_args, "--channel", "1", "--width-px", "1"]) == 0
    np.testing.assert_array_equal(_decode_sampling(read_document(record)["rois"][0]), 200)
    capsys.readouterr()

    area = tmp_path / "area.roi"
    area.write_bytes(encode_roi(Roi("rectangle", ((1.5, 1.5), (10.5, 10.5)), channel=1)))
    area_args = ["track", str(movie), "--roi-file", str(area), "-o", str(out)]
    assert main(area_args) == 2
    assert message in capsys.readouterr().err
    assert main([*area_args, "--channel", "1"]) == 0
    assert regions_main(["--result", str(out), "--roi-file", str(area),
                         "--output", str(tmp_path / "regions.json")]) == 0
    assert main(["track", str(movie), "-o", str(out)]) == 0
    assert regions_main(["--result", str(out), "--roi-file", str(area),
                         "--output", str(tmp_path / "wrong-regions.json")]) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("stem,count", [
    ("fractional-oval", 80), ("half-pixel-polygon", 72), ("thin-oval", 22),
    ("clipped-oval", 103), ("edge-rotated", 76),
])
def test_both_area_imports_match_the_pixels_counted_by_fiji(tmp_path, stem, count):
    from mtrack.marks import import_rois, parse_text

    movie, result, output = (tmp_path / name for name in ("movie.tif", "result.json", "regions.json"))
    shape = (24, 32)
    tifffile.imwrite(movie, np.zeros((4, *shape), np.uint8), imagej=True, metadata={"axes": "TYX"})
    roi = FIJI / f"{stem}.roi"
    expected = np.zeros(shape, bool)
    expected[tuple(np.loadtxt(FIJI / f"{stem}.pixels", delimiter=",", dtype=int).T)] = True
    assert expected.sum() == count
    assert main(["track", str(movie), "--roi-file", str(roi), "-o", str(result)]) == 0
    tracked = read_result(result)
    assert tracked.summary["analysis_region"]["area_px2"] == count
    y, x = np.indices(shape)
    region = AnalysisRegion.from_record(tracked.params["roi"])
    np.testing.assert_array_equal(region.contains(y, x), expected)
    assert regions_main(["--result", str(result), "--roi-file", str(roi), "--output", str(output)]) == 0
    np.testing.assert_array_equal(tifffile.imread(tmp_path / "regions-labels.tif") > 0, expected)
    imported = import_rois(roi, movie={"name": movie.name}, height=shape[0], width=shape[1], frames=4)
    for label, document in [("imported", imported["document"]), ("pasted", parse_text(imported["text"]))]:
        [mark] = document["marks"]
        assert mark["shape"] == "polygon"
        polygon = ";".join(f"{y},{x}" for y, x in mark["points_yx"])
        assert regions_main(["--result", str(result), f"--region={polygon}",
                             "--output", str(tmp_path / f"{label}.json")]) == 0
        np.testing.assert_array_equal(tifffile.imread(tmp_path / f"{label}-labels.tif") > 0, expected)


def test_regions_stop_rasterizing_at_first_overlapping_roi(tmp_path, capsys, monkeypatch):
    from mtrack.io import write_result
    from mtrack.types import Result, SourceMeta

    result = tmp_path / "result.json"
    write_result(Result(source=SourceMeta(n_frames=2, height_px=24, width_px=32)), result)
    archive = tmp_path / "overlap.zip"
    outline = (FIJI / "fractional-oval.roi").read_bytes()
    with zipfile.ZipFile(archive, "w") as bundle:
        for index in range(100):
            bundle.writestr(f"area{index}.roi", outline)
    rasterized = []

    def counted(roi, shape):
        rasterized.append(roi.entry)
        return roi_mask(roi, shape)

    monkeypatch.setattr("mtrack.imagej.roi_mask", counted)
    assert regions_main(["--result", str(result), "--roi-file", str(archive),
                         "--output", str(tmp_path / "regions.json")]) == 2
    assert "overlaps" in capsys.readouterr().err
    assert rasterized == ["area0.roi", "area1.roi"]
    assert not (tmp_path / "regions-labels.tif").exists()


def test_large_fiji_oval_keeps_its_exact_mask_within_tracking_polygon_limits():
    from mtrack.imagej import tracking_region
    from mtrack.types import MAX_ROI_VERTICES

    roi = Roi("oval", ((-0.5, -0.5), (599.5, 599.5)))
    shape = (600, 600)
    expected = roi_mask(roi, shape)
    region = tracking_region([roi], shape, channel=0)
    assert 1 < len(region.polygons)
    assert all(len(polygon) <= MAX_ROI_VERTICES for polygon in region.polygons)
    assert region.area_px2(shape) == expected.sum()
    # Around the outline, each included pixel and its neighbour are decisive.
    from scipy.ndimage import binary_dilation, binary_erosion

    y, x = np.where(binary_dilation(expected) != binary_erosion(expected))
    np.testing.assert_array_equal(region.contains(y, x), expected[y, x])


def test_no_movie_refuses_transpose_and_applies_trackmate_calibration(tmp_path):
    from mtrack.cli import track
    from mtrack.imagej import write_bundle

    movie = tmp_path / "square.tif"
    pixels = np.zeros((3, 24, 24), np.uint8)
    pixels[:, 8, 15] = 231
    tifffile.imwrite(movie, pixels, imagej=True, metadata={"axes": "TYX", "unit": "um", "finterval": 2},
                     resolution=(2, 2))
    transposed = track(movie, axes="TXY")
    with pytest.raises(ValueError, match="cannot replay the TXY axis override.*full bundle"):
        write_bundle(transposed, tmp_path / "refused", movie_path=movie, no_movie=True)
    assert not (tmp_path / "refused").exists()
    full = write_bundle(transposed, tmp_path / "full", movie_path=movie)
    assert tifffile.imread(full / "square_tracks.tif")[0, 15, 8] == 231

    tracked = track(movie, axes="TYX", pixel_size_um=0.25, frame_interval_s=3, frame_range=(0, 3, 2))
    bundle = write_bundle(tracked, tmp_path / "calibrated", movie_path=movie, no_movie=True)
    macro = (bundle / "open_in_fiji.ijm").read_text()
    assert 'setVoxelSize(0.25, 0.25, depth, "um");' in macro
    assert 'Stack.setFrameInterval(3.0);' in macro
    assert 'Stack.setTUnit("sec");' in macro
    xml = ET.parse(bundle / "square_tracks.xml").find("./Settings/ImageData").attrib
    assert [float(xml[name]) for name in ("pixelwidth", "pixelheight", "timeinterval")] == [0.25, 0.25, 3]


@pytest.mark.parametrize("selection,reason", [
    ({"axes": "TZCXY", "z": 0}, "axis interpretation"),
    ({"channel": 1, "z": 0}, "channel"),
    ({"z": 1}, "Z plane"),
])
def test_imagej_bundle_refuses_kymograph_from_a_different_acquisition_view(tmp_path, selection, reason):
    from mtrack.cli import track
    from mtrack.imagej import write_bundle

    movie, kymo = tmp_path / "movie.tif", tmp_path / "kymo.json"
    tifffile.imwrite(movie, np.zeros((3, 2, 2, 24, 24), np.uint8), imagej=True,
                     metadata={"axes": "TZCYX"})
    result = track(movie, z=0)
    doc = build_document(load_movie(movie, **selection), mode="line", lines_yx=[[(7, 4), (7, 12)]])
    write_document(doc, kymo)
    with pytest.raises(ValueError, match=f"kymograph 'kymo.json' uses a different {reason}"):
        write_bundle(result, tmp_path / "out", movie_path=movie, kymographs=[kymo])
    assert not (tmp_path / "out").exists()


def test_unset_fiji_line_width_is_reported_near_the_start(tmp_path, capsys):
    movie = tmp_path / "movie.tif"
    pixels = np.zeros((4, 2, 24, 32), np.uint8)
    line, = read_rois(FIJI / "channel2.roi")
    y = int(line.points_yx[0][0])
    pixels[:, 1, y] = 210
    tifffile.imwrite(movie, pixels, imagej=True, metadata={"axes": "TCYX"})
    dest = tmp_path / "kymo.json"
    args = ["kymograph", str(movie), "--mode", "line", "--channel", "1", "--roi-file",
            str(FIJI / "channel2.roi"), "-o", str(dest)]
    for explicit, intensity in [(False, 70), (True, 210)]:
        assert main([*args, *(["--width-px", "1", "--overwrite"] if explicit else [])]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert ("Sampled 3 px wide. For one pixel, pass --width-px 1." in lines[:3]) == (not explicit)
        np.testing.assert_array_equal(_decode_sampling(read_document(dest)["rois"][0]), intensity)


def test_look_refuses_rectangular_source_pixels(tmp_path, capsys):
    movie, result, crop = (tmp_path / name for name in ("movie.tif", "result.json", "crop.png"))
    tifffile.imwrite(movie, np.zeros((3, 24, 24), np.uint8), imagej=True, resolution=(2, 4),
                     metadata={"axes": "TYX", "unit": "um", "finterval": 2})
    assert main(["track", str(movie), "-o", str(result)]) == 0
    assert main(["look", str(result), "--movie", str(movie), "--frame", "0",
                 "--x", "30", "--y", "8", "-o", str(crop)]) == 2
    assert "look requires square source pixels" in capsys.readouterr().err
    assert not crop.exists()

"""The sidecar and clipboard agree with the viewer's shared cases."""

import json
from io import StringIO
import math
import re
from pathlib import Path
import sys
from zipfile import ZipFile, ZipInfo

import numpy as np
import pytest

from mtrack.events import polygon_mask
from mtrack.imagej import Roi, decode_roi, encode_roi, read_rois, roi_mask, write_bundle
from mtrack.marks import format_text, import_rois, load, load_for_movie, parse_text, save, validate
from mtrack.types import Result, SourceMeta


CASES = json.loads(
    (Path(__file__).resolve().parents[2] / "viewer/fixtures/marks-text-cases.json")
    .read_text(encoding="utf-8")
)
# A committed JSON file may not hold a lone surrogate, so a case that needs one
# spells it as the text \udXXX and sets "unescape_surrogates".
for _case in CASES:
    if _case.get("unescape_surrogates"):
        _case["paste"] = re.sub(r"\\u(d[89a-f][0-9a-f]{2})", lambda m: chr(int(m.group(1), 16)),
                                _case["paste"], flags=re.IGNORECASE)
POINT = "mtrack mark p · movie.tif\nframe 0 (Fiji 1) · point x 10.0, y 20.0 px"
CONTROLS = "".join(map(chr, range(32))) + "\x7f\x85\u2028\u2029"
FIJI = Path(__file__).with_name("data") / "imagej"
ROI_MOVIE = dict(movie={"name": "cells.ome.tif"}, height=512, width=512, frames=32,
                 stack_channels=1, stack_planes=1)


def test_normalized_sidecar_name_binds_to_the_exact_result(tmp_path):
    path = tmp_path / "marks.json"
    result_id = "sha256:" + "a" * 64
    document = parse_text(POINT.replace("movie.tif", "cell A.tif"))
    document["result_id"] = result_id
    save(document, path)
    assert load_for_movie(path, name="cell  A.tif", sha256=None,
                          result_ids=[result_id], label="The marks file") == document
    for result_ids in (["sha256:" + "b" * 64], []):
        with pytest.raises(ValueError, match="names a different movie"):
            load_for_movie(path, name="cell  A.tif", sha256=None,
                           result_ids=result_ids, label="The marks file")


def test_fiji_hyperstack_import_matches_the_shared_paste():
    case = next(case for case in CASES if case["name"] == "fiji_hyperstack_import")
    imported = import_rois(FIJI / "rm_hyperstack.zip", **ROI_MOVIE)
    assert imported["document"] == case["parsed"]
    assert f"```text\n{imported['text']}\n```" == case["paste"]
    assert imported["notices"] == []


@pytest.mark.parametrize("right, bottom", [(200, 190), (100, 190), (100, 110)])
def test_fiji_rectangle_mark_round_trip_preserves_text_and_roi_bytes(tmp_path, right, bottom):
    text = ("mtrack mark m7 · cells.ome.tif · result 0123456789ab\n"
            f"all frames · rectangle x 100.0 to {right:.1f}, y 110.0 to {bottom:.1f} px · track 17\n"
            "note: Where the comets start")
    result_id = "sha256:0123456789ab" + "0" * 52
    result = Result(source=SourceMeta(filename="cells.ome.tif", n_frames=32,
                                      height_px=512, width_px=512), result_id=result_id)
    marks = tmp_path / "marks.json"
    save(parse_text(text), marks)
    first = write_bundle(result, tmp_path / "first", marks=marks, no_movie=True)
    imported = import_rois(first / "cells_RoiSet.zip", result_id=result_id, **ROI_MOVIE)
    assert imported["text"] == text
    other = import_rois(first / "cells_RoiSet.zip", result_id="sha256:" + "c" * 64, **ROI_MOVIE)
    assert "track_ids" not in other["document"]["marks"][0]
    save(imported["document"], marks)
    second = write_bundle(result, tmp_path / "second", marks=marks, no_movie=True)
    with ZipFile(first / "cells_RoiSet.zip") as before, ZipFile(second / "cells_RoiSet.zip") as after:
        assert before.read("mark m7.roi") == after.read("mark m7.roi")


@pytest.mark.parametrize("metadata", ["", " · track 17\nnote: Cell edge"])
def test_fiji_polygon_mark_m4_round_trip_preserves_pixels_and_roi_bytes(tmp_path, metadata):
    result_id = "sha256:0123456789ab" + "0" * 52
    result = Result(source=SourceMeta(filename="cells.ome.tif", n_frames=32,
                                      height_px=512, width_px=512), result_id=result_id)
    document = parse_text(
        "mtrack mark m4 · cells.ome.tif · result 0123456789ab\n"
        "frame 30 (Fiji 31) · polygon x 300.0, y 300.0; x 380.0, y 320.0; "
        "x 360.0, y 400.0; x 310.0, y 380.0 px" + metadata
    )
    [original] = document["marks"]
    marks = tmp_path / "marks.json"
    save(document, marks)
    first = write_bundle(result, tmp_path / "first", marks=marks, no_movie=True) / "cells_RoiSet.zip"
    [roi] = read_rois(first)
    shape = (512, 512)
    expected = polygon_mask(original["points_yx"], *shape)
    assert expected.sum() == 5330
    np.testing.assert_array_equal(roi_mask(roi, shape), expected)
    assert roi.kind == "polygon" and not roi.outline_paths

    imported = import_rois(first, result_id=result_id, **ROI_MOVIE)
    [mark] = imported["document"]["marks"]
    assert imported["notices"] == []
    assert (mark["id"], mark["shape"], mark["frame"]) == ("m4", "polygon", 30)
    np.testing.assert_array_equal(polygon_mask(mark["points_yx"], *shape), expected)
    if metadata:
        other = import_rois(first, result_id="sha256:" + "c" * 64, **ROI_MOVIE)
        assert "track_ids" not in other["document"]["marks"][0]
    save(imported["document"], marks)
    second = write_bundle(result, tmp_path / "second", marks=marks, no_movie=True) / "cells_RoiSet.zip"
    assert second.read_bytes() == first.read_bytes()


def test_imagej_export_binds_rectangle_to_the_identity_as_written(tmp_path):
    import pandas as pd
    from mtrack.app_tools import export
    from mtrack.io import read_result, write_result
    from mtrack.types import POINT_COLUMNS

    result = Result(source=SourceMeta(filename="cells.ome.tif", n_frames=32,
                                      height_px=512, width_px=512),
                    points=pd.DataFrame([(17, 0, 110, 100, -1, False)], columns=POINT_COLUMNS))
    result_path = write_result(result, tmp_path / "result.json")
    original_id = result.result_id
    assert read_result(result_path).result_id != original_id
    marks = tmp_path / "marks.json"
    text = (
        f"mtrack mark m7 · cells.ome.tif · result {original_id[7:19]}\n"
        "all frames · rectangle x 100.0 to 200.0, y 110.0 to 190.0 px · track 17"
    )
    save(parse_text(text), marks)
    output = tmp_path / "export"
    export(dict(result_path=str(result_path), to="imagej", output_path=str(output),
                no_movie=True, marks_path=str(marks)))
    imported = import_rois(output / "cells_RoiSet.zip", result_id=original_id, **ROI_MOVIE)
    [rectangle] = [mark for mark in imported["document"]["marks"] if mark["id"] == "m7"]
    assert rectangle["track_ids"] == [17]


def test_fiji_fractional_rectangle_keeps_fijis_counted_pixels():
    path = FIJI / "rect-fractional.roi"
    shape = (32, 48)
    roi, = read_rois(path)
    expected = np.zeros(shape, bool)
    # Fiji rounds the saved width of 6.46 up to 7 pixels, at origin (2, 2).
    expected[2:6, 2:9] = True
    np.testing.assert_array_equal(roi_mask(roi, shape), expected)
    imported = import_rois(path, **(ROI_MOVIE | dict(height=32, width=48)))
    for document in (imported["document"], parse_text(imported["text"])):
        [mark] = document["marks"]
        assert mark["shape"] == "polygon"
        np.testing.assert_array_equal(polygon_mask(mark["points_yx"], *shape), expected)


def test_fiji_whole_rectangle_uses_centres_of_its_visible_pixels(tmp_path):
    path = tmp_path / "clipped.roi"
    path.write_bytes(encode_roi(Roi("rectangle", ((-2.5, -0.5), (3.5, 2.5)))))
    [mark] = import_rois(path, **ROI_MOVIE)["document"]["marks"]
    assert mark["shape"] == "rectangle"
    assert mark["points_yx"] == [[0, 0], [0, 2], [3, 2], [3, 0]]


@pytest.mark.parametrize(("filename", "kinds", "shapes", "frames"), [
    ("rm_areas.zip", ["area"] * 5, ["rectangle"] + ["polygon"] * 4, [10, 10, 20, 20, 20]),
    ("rm_lines.zip", ["line", "line"], [None, None], [15, 15]),
    ("traced.roi", ["area"], ["polygon"], [None]),
    ("ellipse.roi", ["area"], ["polygon"], [None]),
    ("rotrect.roi", ["area"], ["polygon"], [None]),
])
def test_fiji_outlines_and_lines_use_the_reader_geometry(filename, kinds, shapes, frames):
    path = FIJI / filename
    imported = import_rois(path, **ROI_MOVIE)
    marks = imported["document"]["marks"]
    assert parse_text(imported["text"])["marks"] == marks
    assert [mark["kind"] for mark in marks] == kinds
    assert [mark.get("shape") for mark in marks] == shapes
    assert [mark["frame"] for mark in marks] == frames
    for roi, mark in zip(read_rois(path), marks):
        if roi.kind == "rectangle":
            (top, left), (bottom, right) = roi.points_yx
            vertices = [(top + 0.5, left + 0.5), (top + 0.5, right - 0.5),
                        (bottom - 0.5, right - 0.5), (bottom - 0.5, left + 0.5)]
            assert mark["points_yx"] == [list(point) for point in vertices]
        elif mark["kind"] == "area":
            shape_yx = (ROI_MOVIE["height"], ROI_MOVIE["width"])
            assert (np.asarray(mark["points_yx"]) % 1 == 0.5).all()
            np.testing.assert_array_equal(
                polygon_mask(mark["points_yx"], *shape_yx), roi_mask(roi, shape_yx),
            )
        else:
            assert mark["points_yx"] == [[round(y, 1), round(x, 1)] for y, x in roi.points_yx]
        assert mark["id"] == roi.name
        assert "note" not in mark


def test_fiji_lines_use_coordinates_that_survive_paste_and_can_be_sampled(tmp_path):
    from mtrack.filaments import kymograph_sample_count

    path = tmp_path / "lines.zip"
    with ZipFile(path, "w") as archive:
        archive.write(FIJI / "line-fractional.roi", "tiny.roi")
        archive.writestr("edge.roi", encode_roi(Roi("line", ((-0.06, 2), (7, 7)), name="Edge")))
        archive.writestr("long.roi", encode_roi(Roi("line", ((1, 1), (1, 300_000)), name="Long")))
        archive.writestr("ok.roi", encode_roi(Roi(
            "polyline", ((1.23, 2.34), (1.24, 2.34), (3.14, 4.36), (1.22, 2.33)), name="Good",
        )))
    imported = import_rois(path, **(ROI_MOVIE | {"width": 300_001}))
    [line] = imported["document"]["marks"]
    assert parse_text(imported["text"])["marks"] == [line]
    assert line["points_yx"] == [[1.2, 2.3], [3.1, 4.4], [1.2, 2.3]]
    assert kymograph_sample_count(line["points_yx"]) == 6
    reasons = dict(imported["notices"])
    assert "same point" in reasons["Subpixel line"]
    assert "pixel centres" in reasons["Edge"]
    assert "kymograph size limit" in reasons["Long"]


@pytest.mark.parametrize("outline_kind", ["too many corners", "separate pieces", "hole"])
def test_fiji_refuses_outlines_a_mark_cannot_represent(tmp_path, monkeypatch, outline_kind):
    mask = np.ones((10, 10), bool)
    if outline_kind == "too many corners":
        mask = np.ones((3, 2200), bool)
        mask[0, ::2] = False
    elif outline_kind == "separate pieces":
        mask[:, 4] = False
    else:
        mask[4, 4] = False
    path = tmp_path / "area.roi"
    path.write_bytes(encode_roi(Roi("polygon", ((1, 1), (9, 0), (9, 9)), name="Area")))
    monkeypatch.setattr("mtrack.imagej.roi_mask", lambda roi, shape: mask)
    imported = import_rois(path, **ROI_MOVIE)
    assert not imported["document"]["marks"]
    [[name, reason]] = imported["notices"]
    assert name == "Area"
    assert "use mt_regions with the Fiji selection file, which counts Fiji's pixels directly" in reason


def test_single_detailed_fiji_outline_is_redirected_before_rasterizing(tmp_path, monkeypatch):
    from mtrack.marks import FijiOutlineTooDetailed

    path = tmp_path / "detailed.roi"
    theta = np.linspace(0, 2 * np.pi, 1600, endpoint=False)
    outline = tuple(zip(16 + 7 * np.sin(theta), 20 + 12 * np.cos(theta)))
    path.write_bytes(encode_roi(Roi("polygon", outline)))

    def unexpected(*args, **kwargs):
        pytest.fail("rasterized a Fiji outline that should be counted directly")

    monkeypatch.setattr("mtrack.imagej.roi_mask", unexpected)
    with pytest.raises(FijiOutlineTooDetailed, match="one outline is too detailed.*mt_regions"):
        import_rois(path, **ROI_MOVIE)


def test_fiji_multipoint_import_uses_each_points_frame_and_keeps_file_order():
    marks = import_rois(FIJI / "RoiSet.zip", **ROI_MOVIE)["document"]["marks"]
    assert [mark["id"] for mark in marks] == ["area", "fiji1", "segmented", "points", "fiji2", "fiji3"]
    assert [mark["kind"] for mark in marks] == ["area", "line", "line", "point", "point", "point"]
    assert [(mark["frame"], mark["points_yx"]) for mark in marks[3:]] == [
        (10, [[263, 331]]), (20, [[267, 354]]), (30, [[269, 383]]),
    ]


@pytest.mark.parametrize("layout, channels", [("plain", 1), ("zstack", 1), ("hyper", 2)])
def test_fiji_manager_points_inherit_the_selection_frame(layout, channels):
    # The referee opened the same 61 timepoints as T, as Z slices, and as C/T.
    imported = import_rois(FIJI / f"drawn_{layout}.zip", **(ROI_MOVIE | {
        "frames": 61, "stack_channels": channels,
    }))
    points = [mark for mark in imported["document"]["marks"] if mark["kind"] == "point"]
    assert [(mark["frame"], mark["points_yx"]) for mark in points] == [
        (30, [[233, 140]]), (30, [[233, 140]]), (30, [[240.5, 150.5]]), (30, [[250, 160]]),
    ]
    assert imported["text"].count("frame 30 (Fiji 31) · point") == 4
    assert imported["notices"] == []


def test_fiji_manager_point_inherits_the_selection_channel_and_frame():
    path = FIJI / "ch2_point.roi"
    movie = ROI_MOVIE | {"height": 64, "width": 64, "frames": 4, "stack_channels": 2}
    refused = import_rois(path, channel=0, **movie)
    assert not refused["document"]["marks"]
    assert "Select mtrack channel 1" in refused["notices"][0][1]
    imported = import_rois(path, channel=1, **movie)
    [point] = imported["document"]["marks"]
    assert point["frame"] == 2
    assert "frame 2 (Fiji 3) · point x 20.0, y 31.0 px" in imported["text"]
    assert imported["notices"] == []


def test_fiji_hyperstack_resolves_each_point_then_checks_its_channel():
    path = FIJI / "hyper-multipoint.roi"
    roi, = read_rois(path)
    assert roi.point_positions == (6, 7)
    assert decode_roi(encode_roi(roi)).point_positions == (6, 7)
    for channel, frame in [(0, 3), (1, 2)]:
        imported = import_rois(path, **(ROI_MOVIE | {"stack_channels": 2, "channel": channel}))
        assert [mark["frame"] for mark in imported["document"]["marks"]] == [frame]
        assert len(imported["notices"]) == 1
        assert f"Fiji channel {2 - channel}" in imported["notices"][0][1]
        assert f"using channel {channel} (zero-based)" in imported["notices"][0][1]
    unresolved = import_rois(path, **(ROI_MOVIE | {"stack_channels": None}))
    assert not unresolved["document"]["marks"]
    assert all("needs the source channel and Z plane counts" in line for _, line in unresolved["notices"])


@pytest.mark.parametrize("name, frame", [
    ("plane2.roi", 2), ("plane2-pointwise.roi", 2), ("plane2-only.roi", None),
])
def test_fiji_marks_preserve_the_saved_plane_and_frame(name, frame):
    path = FIJI / name
    movie = ROI_MOVIE | {"stack_channels": 2, "stack_planes": 2, "frames": 8}
    for z in (0, 1, "middle", "max", "mean", None):
        accepted = import_rois(path, z=z, **movie)
        [mark] = accepted["document"]["marks"]
        assert (mark["z_index"], mark["frame"]) == (1, frame)
        assert ", Fiji Z plane 2 · " in accepted["text"]
        assert parse_text(accepted["text"])["marks"] == [mark]
        if z in ("max", "mean"):
            assert "projection of all Z planes" in accepted["notices"][0][1]
        else:
            assert not accepted["notices"]


def test_fiji_plane_position_is_optional_but_must_fit_the_stack(tmp_path):
    path = tmp_path / "selection.roi"
    movie = ROI_MOVIE | {"stack_planes": 2, "frames": 8}
    path.write_bytes(encode_roi(Roi("point", ((6, 7),), frame=2, hyperstack=True)))
    [mark] = import_rois(path, z=0, **movie)["document"]["marks"]
    assert mark["frame"] == 2 and "z_index" not in mark
    path.write_bytes(encode_roi(Roi("point", ((6, 7),), frame=2, z_slice=2)))
    out = import_rois(path, z=0, **movie)
    assert not out["document"]["marks"]
    assert out["notices"][0][1] == "Skipped: Fiji Z plane 3 is outside this movie's 2 Z planes"


def test_fiji_legacy_stack_position_decodes_c_then_z_then_t(tmp_path):
    path = FIJI / "result-A-plain.roi"
    movie = ROI_MOVIE | {"stack_channels": 2, "stack_planes": 2, "frames": 8}
    imported = import_rois(path, z=0, **movie)
    [line] = imported["document"]["marks"]
    assert (line["z_index"], line["frame"]) == (0, 2)
    assert "frame 2 (Fiji 3), Fiji Z plane 1" in imported["text"]
    imported = import_rois(path, z=0, **(movie | {"channel": 1}))
    assert not imported["document"]["marks"]
    assert "Fiji channel 1" in imported["notices"][0][1]
    [other_plane] = import_rois(path, z=1, **movie)["document"]["marks"]
    assert other_plane == line

    # A T-only hyperstack position is already a time index.
    explicit = tmp_path / "explicit.roi"
    explicit.write_bytes(encode_roi(Roi("point", ((6, 7),), frame=2, hyperstack=True)))
    [mark] = import_rois(explicit, z=0, **movie)["document"]["marks"]
    assert mark["frame"] == 2


def test_fiji_point_position_overrides_the_legacy_selection_position(tmp_path):
    path = tmp_path / "mixed.roi"
    # The legacy selection position 8 is C2/Z2/T2. Point position 9 is C1/Z1/T3.
    path.write_bytes(encode_roi(Roi("point", ((6, 7), (8, 9)), frame=7, point_positions=(0, 9))))
    movie = ROI_MOVIE | {"stack_channels": 2, "stack_planes": 2, "frames": 8}
    for channel, z, frame, coordinates in [(1, 1, 1, [[6, 7]]), (0, 0, 2, [[8, 9]])]:
        imported = import_rois(path, channel=channel, z=z, **movie)
        [point] = imported["document"]["marks"]
        assert (point["frame"], point["points_yx"]) == (frame, coordinates)
        [[_, reason]] = imported["notices"]
        assert f"Fiji channel {2 - channel}" in reason
    other_plane = import_rois(path, channel=1, z=0, **movie)
    [point] = other_plane["document"]["marks"]
    assert (point["z_index"], point["frame"]) == (1, 1)
    assert "Fiji channel 1" in other_plane["notices"][0][1]


def test_zip_entry_limit_is_checked_before_decoding_any_selection(tmp_path, monkeypatch):
    path = tmp_path / "501entries.zip"
    with ZipFile(path, "w") as archive:
        payload = (FIJI / "plane1.roi").read_bytes()
        for index in range(501):
            archive.writestr(f"entry{index}.roi", payload)

    def unexpected(*args, **kwargs):
        pytest.fail("decoded a selection before checking the archive entry limit")

    monkeypatch.setattr("mtrack.imagej.decode_roi", unexpected)
    with pytest.raises(ValueError, match="at most 500 selections"):
        import_rois(path, **ROI_MOVIE)


def test_fiji_marks_refuse_rectangular_pixels_at_the_connector_entry_point(monkeypatch, capsys):
    from mtrack.marks import main

    arguments = ROI_MOVIE | {"rectangular_pixels": True}
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(arguments)))
    monkeypatch.setattr(sys, "argv", ["mtrack.marks", "--roi-file", str(FIJI / "plane1.roi")])
    assert main() == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "error: This movie has rectangular pixels, so Fiji's coordinates and mtrack's differ. "
        "Marks from Fiji are not supported for it yet.\n"
    )


def test_fiji_marks_use_the_source_frame_stamp_and_keep_paste_readable(tmp_path):
    import tifffile
    from mtrack.io import load_movie

    movie_path = tmp_path / "stamps.ome.tif"
    stamps = [0.0, 10.4, 20.0, 30.4, 40.0, 50.4, 60.0, 70.4, 80.0]
    tifffile.imwrite(
        movie_path, np.zeros((9, 16, 16), dtype=np.uint8), ome=True,
        metadata={"axes": "TYX", "TimeIncrement": 10,
                  "Plane": {"DeltaT": stamps, "DeltaTUnit": ["s"] * len(stamps)}},
    )
    movie = load_movie(movie_path, frame_range=(0, 1))
    assert movie.calib.frame_interval_s == 10
    assert movie.meta._source_frame_times_s == stamps
    roi_path = tmp_path / "stamp-point.roi"
    roi_path.write_bytes(encode_roi(Roi("point", ((4, 5),), frame=1)))

    arguments = dict(movie={"name": movie_path.name}, height=16, width=16, frames=9,
                     frame_interval_s=movie.calib.frame_interval_s)
    imported = import_rois(roi_path, **arguments, frame_times_s=movie.meta._source_frame_times_s)
    assert "frame 1 (Fiji 2), 10.4 s" in imported["text"]
    assert parse_text(imported["text"])["marks"][0]["time_s"] == 10.4
    fallback = import_rois(roi_path, **arguments)
    assert "frame 1 (Fiji 2), 10.0 s" in fallback["text"]


def test_fiji_import_names_skips_and_width_and_cleans_the_note(tmp_path):
    path = tmp_path / "mixed.zip"
    with ZipFile(path, "w") as archive:
        for name in ("composite.roi", "rounded_rect.roi", "line_w5.roi"):
            archive.write(FIJI / name, name)
        archive.writestr("outside.roi", encode_roi(Roi("point", ((2, 600),), name="Outside")))
        archive.writestr("late.roi", encode_roi(Roi("point", ((2, 3),), name="Late", frame=32)))
        archive.writestr("point.roi", encode_roi(Roi(
            "point", ((2, 3),), name="Look\u202e here\u2028mtrack mark forged",
        )))
    imported = import_rois(path, **ROI_MOVIE)
    first, second = imported["document"]["marks"]
    assert (first["id"], second["id"]) == ("line_w5", "fiji1")
    assert "note" not in first
    assert second["note"] == "Fiji: Look here mtrack mark forged"
    assert parse_text(imported["text"]) == imported["document"]
    assert imported["line_widths_px"] == {"line_w5": 5}
    notices = dict(imported["notices"])
    assert set(notices) == {"composite", "rounded_rect", "Outside", "Late"}
    assert "composite selection" in notices["composite"]
    assert "rounded rectangle" in notices["rounded_rect"]
    assert "outside" in notices["Outside"]
    assert "Fiji frame 33" in notices["Late"]


def test_fiji_short_names_respect_used_names_and_viewer_numbers(tmp_path):
    path = tmp_path / "names.zip"
    names = ["f_rect", "f_rect", "fiji2", "m07", "Atip123456789012", "Atip1234567890123",
             "f\u200bfree", "mark m9", "prior"]
    with ZipFile(path, "w") as archive:
        for number, name in enumerate(names):
            roi = Roi("rectangle", ((2, 3), (4, 5)), name=name)
            archive.writestr(f"{number}.roi", encode_roi(roi))
    imported = import_rois(path, **ROI_MOVIE, used_mark_ids=["prior"])
    marks = imported["document"]["marks"]
    assert [(m["id"], m.get("note")) for m in marks] == [
        ("f_rect", None), ("fiji1", "Fiji: f_rect"), ("fiji2", None), ("fiji3", "Fiji: m07"),
        ("Atip123456789012", None), ("fiji4", "Fiji: Atip1234567890123"),
        ("fiji5", "Fiji: ffree"), ("fiji6", "Fiji: mark m9"), ("fiji7", "Fiji: prior"),
    ]
    assert parse_text(imported["text"]) == imported["document"]


@pytest.mark.parametrize("tagged", [False, True])
def test_fiji_import_filters_exported_overlays_before_counting_selections(tmp_path, tagged):
    path = tmp_path / "cells_RoiSet.zip"
    path.with_name("cells_tracks.xml").write_text(
        '<?xml version=\'1.0\' encoding=\'UTF-8\'?>\n<TrackMate version="7.14.0" mtrack_export="imagej"/>',
        encoding="utf-8",
    )
    overlay = "mtrack_roi: overlay\n" if tagged else ""
    user_name = "track 601"
    with ZipFile(path, "w") as archive:
        for i in range(501):
            track = Roi("polyline", ((1, 2), (3, 4)), name=f"track {i}", properties=overlay)
            archive.writestr(ZipInfo(f"{track.name}.roi"), encode_roi(track))
        for roi in (
            Roi("point", ((1, 2),), name="comets frame 1", properties=overlay),
            Roi("rectangle", ((1, 2), (3, 4)), name="analysis region 1", properties=overlay),
            Roi("line", ((1, 2), (3, 4)), name="kymograph 2_1", properties=overlay),
            Roi("point", ((1, 2),), name="Renamed overlay" if tagged else "comets frame 2", properties=overlay),
        ):
            archive.writestr(ZipInfo(f"{roi.name}.roi"), encode_roi(roi))
        for roi in (
            Roi("polyline", ((2, 3), (5, 6)), name=user_name),
            Roi("point", ((2, 3),), name="My point"),
            Roi("rectangle", ((3, 4), (6, 7)), name="My area"),
        ):
            # Put a new selection beside the old export entries. In a tagged
            # set it stays even if its ZIP metadata matches the export.
            leaf = f"{roi.name}.roi"
            archive.writestr(ZipInfo(leaf) if tagged else leaf, encode_roi(roi))
    imported = import_rois(path, **ROI_MOVIE)
    assert imported["skipped_overlays"] == 505
    assert [m["note"] for m in imported["document"]["marks"]] == [
        f"Fiji: {user_name}", "Fiji: My point", "Fiji: My area",
    ]
    with ZipFile(path, "a") as archive:
        for i in range(498):
            archive.writestr(f"Point {i}.roi", encode_roi(Roi("point", ((1, 2),))))
    with pytest.raises(ValueError, match="Import at most 500 selections at a time"):
        import_rois(path, **ROI_MOVIE)


@pytest.mark.parametrize("kind,name", [("polyline", "track 7"), ("rectangle", "analysis region 1")])
@pytest.mark.parametrize("zipped", [False, True])
def test_fiji_keeps_persons_selection_named_like_an_overlay(tmp_path, kind, name, zipped):
    data = encode_roi(Roi(kind, ((1, 2), (8, 9)), name=name))
    if zipped:
        path = tmp_path / "cells_RoiSet.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(f"{name}.roi", data)
    else:
        path = tmp_path / "selection.roi"
        path.write_bytes(data)
    imported = import_rois(path, **ROI_MOVIE)
    assert imported["skipped_overlays"] == 0
    [mark] = imported["document"]["marks"]
    assert mark["note"] == f"Fiji: {name}"


@pytest.mark.parametrize("unit,limit", [("x", 2000), ("🔬", 1000)])
def test_note_limit_matches_the_viewers_one_line_note(unit, limit):
    text = f"{POINT}\nnote: {unit * limit}"
    document = parse_text(text)
    assert format_text(document) == text
    with pytest.raises(ValueError, match="Mark 1's note exceeds 2,000 characters"):
        validate(parse_text(text + unit))


@pytest.mark.parametrize("case", [c for c in CASES if "text" in c], ids=lambda case: case["name"])
def test_shared_viewer_text_round_trips_with_surrounding_chat_and_crlf(case, tmp_path):
    document = case["marks_document"]
    text = case["text"]
    paste = f"Look at these.\n\n{text}\n\nThanks!"
    parsed = parse_text(paste.replace("\n", "\r\n"))
    assert format_text(document) == text
    assert format_text(parsed) == text
    expected_marks = [
        dict(mark, note=mark["note"].replace("\n", " ")) if "note" in mark else mark
        for mark in document["marks"]
    ]
    assert parsed["marks"] == expected_marks
    assert parsed["movie"] == {"name": document["movie"]["name"]}
    assert parsed.get("result_id") == (
        document["result_id"].removeprefix("sha256:")[:12] if "result_id" in document else None
    )
    assert validate(document) is document
    path = tmp_path / "movie.marks.json"
    assert load(save(document, path)) == document
    assert format_text(load(path)) == text
    assert load(save(parsed, path)) == parsed
    assert format_text(load(path)) == text


@pytest.mark.parametrize("case", [c for c in CASES if "paste" in c], ids=lambda case: case["name"])
def test_paste_matches_the_shared_reader_cases(case):
    if "parsed" in case:
        assert parse_text(case["paste"]) == case["parsed"]
    else:
        with pytest.raises(ValueError, match=r"Copy the mark again from the viewer and paste it unchanged\."):
            parse_text(case["paste"])


@pytest.mark.parametrize("case", [c for c in CASES if "marks_document" in c and "refusal" in c],
                         ids=lambda case: case["name"])
def test_invalid_shared_marks_sidecar_is_refused(case, tmp_path):
    path = tmp_path / "invalid.marks.json"
    path.write_text(json.dumps(case["marks_document"]), encoding="utf-8")
    with pytest.raises(ValueError, match=case["refusal"]):
        load(path)


@pytest.mark.parametrize("case", [c for c in CASES if "paste_limit" in c], ids=lambda case: case["name"])
def test_shared_paste_and_sidecar_size_limits(case, tmp_path):
    field, limit = case["paste_limit"], case["limit"]
    head = "mtrack mark m1 · cell.tif\n"
    frame = "frame 3 (Fiji 4) · "
    point = frame + "point x 1.0, y 2.0 px"

    def paste(n):
        if field == "marks":
            return "\n\n".join(f"mtrack mark m{i + 1} · cell.tif\n{point}" for i in range(n))
        if field == "points":
            corners = "; ".join(f"x {i % 100}.0, y {i // 100}.0" for i in range(n))
            return f"{head}{frame}polygon {corners} px"
        return f"{head}{point} · tracks " + ", ".join(map(str, range(n)))

    doc = parse_text(paste(limit))
    path = tmp_path / "limit.marks.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert load(path) == doc
    with pytest.raises(ValueError, match=case["refusal"]):
        parse_text(paste(limit + 1))
    if field == "marks":
        doc["marks"].append(dict(doc["marks"][-1], id=f"m{limit + 1}"))
    elif field == "points":
        doc["marks"][0]["points_yx"].append([limit // 100, limit % 100])
    else:
        doc["marks"][0]["track_ids"].append(limit)
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match=case["refusal"]):
        load(path)


def test_line_text_recomputes_pixels_from_all_segments():
    raw = ("mtrack mark l · movie.tif\n"
           "frame 1 (Fiji 2), 0.0 s · line x 0.0, y 0.0 to x 3.0, y 4.0 "
           "to x 9.0, y 4.0 px (42.0 px, 1.0 µm)")
    assert format_text(parse_text(raw)) == raw.replace("42.0 px", "11.0 px")


def test_text_rounds_calibration_labels_to_one_decimal():
    document = parse_text("mtrack mark l · movie.tif\n"
                          "frame 1 (Fiji 2) · line x 0.0, y 0.0 to x 3.0, y 4.0 px (5.0 px)")
    document["marks"][0].update(time_s=1.25, length_um=0.031)
    text = format_text(document)
    assert "(Fiji 2), 1.3 s" in text
    assert "(5.0 px, 0.1 µm)" in text
    assert format_text(parse_text(text)) == text


@pytest.mark.parametrize(("bad", "reason"), [
    ("mtrack mark q · movie.tif", "missing frame and shape"),
    ("mtrack mark q: movie.tif", "expected 'mtrack mark"),
    (POINT.replace("movie.tif", "folder/movie.tif"), "movie.name must be a file name"),
    (POINT.replace(" · movie.tif", " · movie.tif · result 123"), "12-digit hex prefix"),
    (POINT.replace("(Fiji 1)", "(Fiji 2)"), "source frame plus one"),
    (POINT.replace("frame 0 (Fiji 1)", "all frames, 0.0 s"), "expected 'all frames'"),
    (POINT.replace("point x 10.0, y 20.0 px", "line x 0.0, y 0.0 to x 3.0, y 4.0 px (5.0 px, 0.0 µm)"),
     "length_um must be positive"),
    (POINT.replace("10.0", "10"), "one decimal place"),
    (POINT.replace("10.0", "NaN"), "one decimal place"),
    (POINT.replace("10.0", "9" * 320 + ".0"), "must be a finite number"),
    (POINT + " · tracks 1", "use 'track' for one ID"),
    (POINT + "\nnote:no space", "expected 'note: TEXT'"),
    (POINT.replace("point x 10.0, y 20.0 px", "polygon x 1.0, y 2.0; x 3.0, y 4.0 px"),
     "at least 3 vertices"),
])
def test_paste_refuses_a_malformed_block_with_its_location(bad, reason):
    paste = POINT.replace("mark p", "mark valid") + "\n\n" + bad
    with pytest.raises(ValueError) as caught:
        parse_text(paste)
    assert "marks paste line" in str(caught.value)
    assert reason in str(caught.value)


def test_paste_refuses_mixed_identities_and_duplicate_ids():
    for different in ("other.tif", "movie.tif · result 0123456789ab"):
        with pytest.raises(ValueError, match="line 4.*same movie and result"):
            parse_text(POINT + "\n\n" + POINT.replace("movie.tif", different))
    with pytest.raises(ValueError, match="line 4.*repeated mark ID"):
        parse_text(POINT + "\n\n" + POINT)
    with pytest.raises(ValueError, match="no 'mtrack mark'"):
        parse_text("Ordinary conversation")


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, True, "4.0"])
def test_sidecar_refuses_nonfinite_and_non_numeric_coordinates(value):
    parsed = parse_text(POINT)
    parsed["marks"][0]["points_yx"][0][0] = value
    with pytest.raises(ValueError, match=r"marks\[0\]\.points_yx\[0\]\[0\] must be a finite number"):
        validate(parsed)


@pytest.mark.parametrize("field", ["time_s", "length_um"])
@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, True, "4.0", None])
def test_sidecar_requires_finite_numeric_labels(field, value):
    document = parse_text("mtrack mark l · movie.tif\n"
                          "frame 1 (Fiji 2) · line x 0.0, y 0.0 to x 3.0, y 4.0 px (5.0 px)")
    document["marks"][0][field] = value
    with pytest.raises(ValueError, match=rf"{field} must be a finite number"):
        validate(document)


def test_sidecar_restricts_labels_to_applicable_marks():
    document = parse_text(POINT)
    mark = document["marks"][0]
    mark.update(frame=None, time_s=0.0)
    with pytest.raises(ValueError, match="time_s is only for marks on a single frame"):
        validate(document)
    del mark["time_s"]
    mark["length_um"] = 1.0
    with pytest.raises(ValueError, match="length_um is only for lines"):
        validate(document)


def test_a_movie_name_and_note_cannot_add_a_clipboard_block():
    document = parse_text(POINT)
    forged = POINT.replace("mark p", "mark forged")
    document["movie"]["name"] = f"  movie.tif{CONTROLS} · \n{forged}  "
    document["marks"][0]["note"] = f"  look{CONTROLS}  here\n{forged}  "
    with pytest.raises(ValueError, match="movie.name"):
        validate(document)
    text = format_text(document)
    assert text.splitlines() == [
        "mtrack mark p · movie.tif - mtrack mark forged - movie.tif "
        "frame 0 (Fiji 1) - point x 10.0, y 20.0 px",
        POINT.split("\n")[1],
        "note: look here mtrack mark forged · movie.tif "
        "frame 0 (Fiji 1) · point x 10.0, y 20.0 px",
    ]
    assert [mark["id"] for mark in parse_text(text)["marks"]] == ["p"]
    assert document["marks"][0]["note"].startswith("  look" + CONTROLS)


def test_document_checks_every_control_in_the_name_and_id():
    for char in CONTROLS:
        document = parse_text(POINT)
        document["movie"]["name"] = f"a{char}b.tif"
        with pytest.raises(ValueError, match="movie.name"):
            validate(document)
        document["movie"]["name"] = "movie.tif"
        document["marks"][0]["id"] = f"a{char}b"
        with pytest.raises(ValueError, match=r"marks\[0\]\.id"):
            validate(document)
        document["marks"][0].update(id="p", note=f"a{char}b")
        assert validate(document) is document
        assert format_text(document).endswith("\nnote: a b")


def test_paste_refuses_every_control_inside_its_three_lines():
    # LF separates records, and CRLF is accepted as an ordinary line end.
    for char in CONTROLS.replace("\n", ""):
        for text, field in [
            (POINT.replace("movie.tif", f"mov{char}ie.tif"), "header"),
            (POINT.replace("0 (Fiji", f"0{char} (Fiji"), "frame and shape"),
            (POINT + f"\nnote: a{char}b", "note"),
        ]:
            with pytest.raises(ValueError, match=f"control or line-break character in {field}"):
                parse_text(text)
    with pytest.raises(ValueError, match="frame and shape|expected"):
        parse_text(POINT.replace("movie.tif", "mov\nie.tif"))


def test_a_note_ends_at_its_line_break():
    pasted = POINT + "\r\nnote: first\r\nnote: extra chat\nsome other text\n\n"
    pasted += POINT.replace("mark p ", "mark q ")
    first, second = parse_text(pasted)["marks"]
    assert first["note"] == "first"
    assert "note" not in second


def test_sidecar_load_refuses_repeated_json_keys(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"schema":"mtrack.marks.v1","schema":"mtrack.marks.v1"}')
    with pytest.raises(ValueError, match="repeats the key 'schema'"):
        load(path)

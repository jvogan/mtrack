"""Calibration and kymograph geometry.

Each test has a hand-computed expected value.
"""

from __future__ import annotations

import math
import os
import sys
import warnings
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
import tifffile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mtrack  # noqa: E402
from mtrack import filaments as fil  # noqa: E402
from mtrack.io import load_movie, write_csv  # noqa: E402
from mtrack.link import link, track_statistics  # noqa: E402
from mtrack.types import Calibration, Flag, Movie, Result, SourceMeta  # noqa: E402

from _synthetic import detections_from_truth, moving_spots_movie  # noqa: E402

PX, DT = 0.107, 2.0
CSV_CALIBRATION_LINES = 3  # comment lines before the table header


def _user_calib(px: float = PX, dt: float = DT) -> Calibration:
    return Calibration(pixel_size_um=px, frame_interval_s=dt, source="user")


# A2-1 --------------------------------------------------------------------- #


def test_track_roi_reaching_the_edge_keeps_the_track_axis():
    # A track along (dy, dx) = (1, 2)/sqrt(5) ending 1 px from the right edge.
    h = w = 64
    t = np.arange(12, dtype=float)
    x = 40.0 + 2.0 * t * 0.97  # last x = 61.34, within 2 px of w - 1 = 63
    y = 20.0 + 1.0 * t * 0.97
    points = pd.DataFrame({"track_id": 1, "frame": t.astype(int), "y_px": y, "x_px": x})
    movie = Movie(frames=np.zeros((12, h, w), np.float32), calib=_user_calib())
    ky = fil.track_kymograph(movie, points, 1, extend_px=8.0)
    a, b = ky.vertices_yx[0], ky.vertices_yx[-1]
    roi = (b - a) / np.linalg.norm(b - a)
    axis = np.array([1.0, 2.0]) / math.sqrt(5.0)
    # Clamping x alone at 63 rotated the ROI by about 4.5 degrees.
    assert abs(float(np.dot(roi, axis))) == pytest.approx(1.0, abs=1e-9)
    # The extended end stops where the axis meets x = 63: y = 20 + 23/2 = 31.5.
    assert b[1] == pytest.approx(63.0)
    assert b[0] == pytest.approx(31.5)
    # Every track point stays on the ROI's centreline.
    normal = np.array([-roi[1], roi[0]])
    offsets = (np.column_stack([y, x]) - a) @ normal
    assert np.max(np.abs(offsets)) < 1e-9


def test_track_roi_inside_the_image_is_unchanged():
    out = fil._clip_to_image(np.array([[3.3, 4.1], [20.7, 50.2]]), 64, 64)
    assert out.tolist() == [[3.3, 4.1], [20.7, 50.2]]


# A2-2 --------------------------------------------------------------------- #


def _line_document():
    t_n, h, w = 20, 96, 96
    yy, xx = np.mgrid[0:h, 0:w]
    movie = np.zeros((t_n, h, w), np.float32)
    for k in range(t_n):
        movie[k] = 10 + 200 * np.exp(
            -((yy - 40) ** 2 + (xx - (10 + 3.74 * k)) ** 2) / (2 * 1.3 ** 2)
        )
    doc = mtrack.build_kymograph_document(
        Movie(frames=movie, calib=_user_calib()), mode="line",
        lines_yx=[[[40, 2], [40, 93]]], line_review_status="accepted",
        marker_mode="comet", growth_direction="start_to_end",
        direction_source="reviewer",
    )
    return doc


def _review(doc, start, end):
    roi = doc["rois"][0]

    def ep(row, col):
        return {"row": row, "column": col, "frame": row, "distance_px": col,
                "distance_um": col * PX, "time_s": row * DT}

    return {
        "schema": mtrack.SCHEMA_KYMOGRAPH_REVIEW,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "kymograph_id": doc["kymograph_id"],
        "source_sha256": doc["source"].get("sha256"),
        "projection_sha256": doc["projection"]["sha256"],
        "roi_intensity_digests": [
            {"roi_id": roi["id"], "intensity_sha256": roi["sampling"]["intensity_sha256"]}
        ],
        "roi_reviews": [{"roi_id": roi["id"], "review_status": "accepted",
                         "growth_direction": "start_to_end",
                         "direction_source": "reviewer"}],
        "measurements": [{"id": "m1", "roi_id": roi["id"], "source": "reviewer",
                          "classification": "growth", "classification_note": "",
                          "start": ep(*start), "end": ep(*end)}],
        "authority": {"measurements": "python_recomputes_from_endpoints"},
    }


def test_review_refuses_a_segment_shorter_than_one_frame():
    doc = _line_document()
    with pytest.raises(ValueError, match="less than one frame"):
        mtrack.apply_kymograph_review(doc, _review(doc, (5.0, 26.0), (5.1, 31.0)))
    # Two whole frames at 3.74 px/frame: 3.74 * 0.107 um * 60 / 2 s = 12.0054.
    out = mtrack.apply_kymograph_review(doc, _review(doc, (5.0, 26.0), (7.0, 33.48)))
    assert out["measurements"][0]["rate"]["value"] == pytest.approx(12.0054, abs=1e-3)


# A2-3 --------------------------------------------------------------------- #


def _write_aniso(path, frames, px_x, px_y, dt=DT):
    tifffile.imwrite(
        path, frames, ome=True,
        metadata={"axes": "TYX", "PhysicalSizeX": px_x, "PhysicalSizeY": px_y,
                  "PhysicalSizeXUnit": "µm", "PhysicalSizeYUnit": "µm",
                  "TimeIncrement": dt, "TimeIncrementUnit": "s"},
    )


def _centroid(frame):
    yy, xx = np.mgrid[0:frame.shape[0], 0:frame.shape[1]]
    w = np.clip(frame - np.median(frame), 0, None)
    return float((w * yy).sum() / w.sum()), float((w * xx).sum() / w.sum())


def test_non_square_pixels_resample_to_square_and_keep_both_speeds(tmp_path):
    # X 0.1 um, Y 0.2 um. Spot A moves 1 px/frame along Y (0.2 um), spot B
    # 2 px/frame along X (0.2 um): both 0.2 um / 2 s = 6.0 um/min.
    n, h, w = 6, 40, 80
    yy, xx = np.mgrid[0:h, 0:w]
    a = np.zeros((n, h, w), np.float32)
    b = np.zeros((n, h, w), np.float32)
    for k in range(n):
        # A Gaussian 2.4 px wide in X and 1.2 px in Y is round in microns.
        a[k] = 1000 * np.exp(-((yy - (10 + k)) ** 2 / (2 * 1.2 ** 2)
                               + (xx - 20) ** 2 / (2 * 2.4 ** 2)))
        b[k] = 1000 * np.exp(-((yy - 30) ** 2 / (2 * 1.2 ** 2)
                               + (xx - (30 + 2 * k)) ** 2 / (2 * 2.4 ** 2)))
    for name, frames in (("a", a), ("b", b)):
        _write_aniso(tmp_path / f"{name}.ome.tif", (frames + 10).astype(np.uint16), 0.1, 0.2)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie_a = load_movie(tmp_path / "a.ome.tif")
        movie_b = load_movie(tmp_path / "b.ome.tif")
    assert any("resampled Y by 2x" in str(item.message) for item in caught)
    assert movie_a.calib.pixel_size_um == pytest.approx(0.1)
    assert movie_a.calib.pixel_size_source == "metadata"
    assert movie_a.frames.shape == (n, 2 * h - 1, w)
    record = movie_a.meta._pixel_resample
    assert record["axis"] == "Y" and record["factor"] == pytest.approx(2.0)
    assert record["method"] == "linear interpolation along Y"
    for movie, axis in ((movie_a, 0), (movie_b, 1)):
        c = [_centroid(f)[axis] for f in movie.frames]
        speed = np.polyfit(np.arange(n), c, 1)[0] * movie.calib.pixel_size_um * 60 / DT
        assert speed == pytest.approx(6.0, rel=0.01)


def test_resample_interpolates_linearly_on_the_finer_grid(tmp_path):
    # Row r of the 0.2 um axis holds 10 r; on the 0.1 um grid row j sits at
    # source row j / 2, so it holds 5 j, and the grid stops at source row 4.
    frames = np.repeat((np.arange(5) * 10.0)[None, :, None], 6, axis=2)
    frames = np.repeat(frames, 2, axis=0).astype(np.uint16)
    _write_aniso(tmp_path / "ramp.ome.tif", frames, 0.1, 0.2)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        movie = load_movie(tmp_path / "ramp.ome.tif")
    assert movie.frames.shape == (2, 9, 6)
    assert movie.frames[0, :, 0].tolist() == [5.0 * j for j in range(9)]


# A2-4 --------------------------------------------------------------------- #


@pytest.mark.parametrize("y_um", [12.0, 0.005])
def test_implausible_y_withholds_rather_than_using_x(tmp_path, y_um):
    _write_aniso(tmp_path / "f.ome.tif", np.zeros((2, 8, 8), np.uint16) + 5, 0.1, y_um)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(tmp_path / "f.ome.tif")
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.meta._pixel_size_axes == {
        "x_um": 0.1, "x_source": "metadata", "y_um": y_um, "y_source": "implausible",
    }
    assert any("contradicts itself" in str(item.message) for item in caught)


def test_x_only_file_records_y_as_assumed(tmp_path):
    tifffile.imwrite(
        tmp_path / "x.ome.tif", np.zeros((2, 8, 8), np.uint16) + 5, ome=True,
        metadata={"axes": "TYX", "PhysicalSizeX": 0.1, "PhysicalSizeXUnit": "µm",
                  "TimeIncrement": 1.0, "TimeIncrementUnit": "s"},
    )
    movie = load_movie(tmp_path / "x.ome.tif")
    assert movie.calib.pixel_size_um == pytest.approx(0.1)
    assert movie.meta._pixel_size_axes["y_source"] == "assumed_equal_to_x"


# A2-5 --------------------------------------------------------------------- #


def _write_zstack(path):
    # Two volumes of two planes: planes at 0 and 9 s, then 10 and 19 s.
    frames = np.zeros((2, 2, 16, 16), np.uint16) + 5
    planes = [
        {"TheT": t, "TheZ": z, "TheC": 0, "DeltaT": 10.0 * t + 9.0 * z,
         "DeltaTUnit": "s"}
        for t in range(2) for z in range(2)
    ]
    tifffile.imwrite(
        path, frames, ome=True,
        metadata={"axes": "TZYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1,
                  "TimeIncrement": 10.0, "TimeIncrementUnit": "s",
                  "Plane": {"TheT": [p["TheT"] for p in planes],
                            "TheZ": [p["TheZ"] for p in planes],
                            "TheC": [p["TheC"] for p in planes],
                            "DeltaT": [p["DeltaT"] for p in planes],
                            "DeltaTUnit": ["s"] * 4}},
    )


def test_projection_carries_the_volume_scan_time(tmp_path):
    path = tmp_path / "z.ome.tif"
    _write_zstack(path)
    movie = load_movie(path, z="max")
    assert movie.calib.frame_interval_s == pytest.approx(10.0)
    assert movie.meta._volume_scan_s == pytest.approx(9.0)
    doc = mtrack.build_kymograph_document(
        movie, mode="line", lines_yx=[[[8, 1], [8, 14]]],
    )
    assert doc["source"]["volume_scan_s"] == pytest.approx(9.0)
    mtrack.kymograph.validate_document(doc)
    # A single plane has its own clock: no scan time is carried.
    assert getattr(load_movie(path, z=1).meta, "_volume_scan_s", None) is None


def _flagged(load, z_reduction, axes):
    from types import SimpleNamespace

    from mtrack import cli

    result = SimpleNamespace(
        params={"load": load},
        calib=Calibration(pixel_size_um=0.1, frame_interval_s=10.0, source="metadata"),
        source=SimpleNamespace(z_reduction=z_reduction, effective_axes=axes,
                               axes_override=None),
        flags=[], qc={},
    )
    result.add_flag = lambda level, code, message: result.flags.append(
        Flag(level, code, message)
    )
    original = cli._refresh_trust
    cli._refresh_trust = lambda _result: None
    try:
        cli._add_calibration_geometry_flags(result)
    finally:
        cli._refresh_trust = original
    return {flag.code: flag.message for flag in result.flags}


def test_z_flags_name_the_scan_time_and_the_single_plane():
    # 9 s of a 10 s interval is 90%, above the 10% line.
    projected = _flagged({"volume_scan_s": 9.0}, "max", "TZYX")
    assert set(projected) == {"z_scan_time"}
    assert projected["z_scan_time"].startswith("Volumes took 90% of the interval")
    assert "9 s of 10 s" in projected["z_scan_time"]
    # 0.5 s of 10 s is 5%: no flag.
    assert _flagged({"volume_scan_s": 0.5}, "max", "TZYX") == {}
    assert set(_flagged({}, 25, "TZYX")) == {"z_plane_2d"}
    assert _flagged({}, "max", "TYX") == {}


def test_calibration_flag_messages_follow_the_opening_rule():
    from test_flag_messages_open_with_one_plain_sentence import (
        MAX_MESSAGE_WORDS,
        assert_plain_opening,
    )

    load = {
        "volume_scan_s": 9.0,
        "pixel_resample": {"axis": "Y", "factor": 2.0, "from_x_um": 0.1,
                           "from_y_um": 0.2, "to_um": 0.1,
                           "method": "linear interpolation along Y"},
        "pixel_size_axes": {"x_um": 0.1, "x_source": "metadata", "y_um": 0.1,
                            "y_source": "assumed_equal_to_x"},
    }
    messages = {**_flagged(load, "max", "TZYX"), **_flagged({}, 25, "TZYX")}
    assert set(messages) == {"z_scan_time", "pixels_resampled", "pixel_y_assumed", "z_plane_2d"}
    for code, message in messages.items():
        assert_plain_opening(Flag("warn" if code.startswith("z_") else "info", code, message))
        assert len(message.split()) <= MAX_MESSAGE_WORDS, (code, message)


# A2-6 --------------------------------------------------------------------- #


def test_every_track_csv_states_its_calibration(tmp_path):
    frames, truth = moving_spots_movie(n_frames=10, seed=3)
    calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="metadata")
    det = detections_from_truth(truth)
    points, params = link(det, calib, max_distance_px=6.0, return_params=True)
    result = Result(
        source=SourceMeta(filename="s.tif", path=None, sha256="a" * 64,
                                 n_frames=10, height_px=128, width_px=128,
                                 dtype="uint16", channel=0),
        calib=calib, params={"link": params}, detections=det, points=points,
        track_stats=track_statistics(points, calib),
        summary={"n_detections": len(det), "n_tracks": int(points["track_id"].nunique())},
        qc={"linking_distance_px": 6.0, "mean_snr": 10.0},
    )
    for path in write_csv(result, tmp_path / "run"):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert lines[:CSV_CALIBRATION_LINES] == [
            "# mtrack calibration: skip these 3 lines to read the table "
            "(pandas: skiprows=3; R: skip=3)",
            "# pixel_size_um: 0.107 µm (metadata)",
            "# frame_interval_s: 2 s (metadata)",
        ]
        table = pd.read_csv(path, skiprows=CSV_CALIBRATION_LINES)
        assert "track_id" in table.columns


def test_kymograph_measurements_csv_states_its_calibration(tmp_path):
    doc = _line_document()
    reviewed = mtrack.apply_kymograph_review(doc, _review(doc, (5.0, 26.0), (7.0, 33.48)))
    path = mtrack.kymograph.write_measurements_csv(reviewed, tmp_path / "m.csv")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[1:3] == ["# pixel_size_um: 0.107 µm (user)", "# frame_interval_s: 2 s (user)"]
    table = pd.read_csv(path, skiprows=CSV_CALIBRATION_LINES)
    assert table["rate_value"].iloc[0] == pytest.approx(12.0054, abs=1e-3)


# A2-7 --------------------------------------------------------------------- #


def test_extent_gives_image_edges_from_the_first_frame():
    # 5 rows (frames 1..5, 2 s), 80 columns of 0.107 um: edges half a cell out.
    ky = fil.Kymograph(
        image=np.zeros((5, 80), np.float32),
        coords_yx=np.column_stack([np.zeros(80), np.arange(80.0)]),
        vertices_yx=np.array([[0.0, 0.0], [0.0, 79.0]]),
        width_px=3.0, step_px=1.0, calib=_user_calib(),
        frame_indices=np.arange(1, 6),
    )
    left, right, bottom, top = ky.extent()
    assert left == pytest.approx(-0.0535)
    assert right == pytest.approx(79.5 * 0.107)
    assert bottom == pytest.approx(11.0)
    assert top == pytest.approx(1.0)
    # A slope read off that plot: 3.74 columns per row is 12.0054 um/min.
    um_per_col = (right - left) / 80
    s_per_row = (bottom - top) / 5
    assert 3.74 * um_per_col / s_per_row * 60 == pytest.approx(12.0054, abs=1e-4)


def test_extent_refuses_uneven_rows():
    ky = fil.Kymograph(
        image=np.zeros((3, 4), np.float32),
        coords_yx=np.column_stack([np.zeros(4), np.arange(4.0)]),
        vertices_yx=np.array([[0.0, 0.0], [0.0, 3.0]]),
        width_px=3.0, step_px=1.0, calib=_user_calib(),
        frame_indices=np.array([0, 1, 5]),
    )
    with pytest.raises(ValueError, match="evenly spaced"):
        ky.extent()


# A2-8 --------------------------------------------------------------------- #


def test_integer_arrays_are_sampled_in_float():
    # One bright column at x = 4: a sample at x = 3.5 is half of it.
    frame = np.zeros((1, 9, 9), np.uint8)
    frame[0, :, 4] = 1
    line = [[4.0, 3.5], [4.0, 4.5]]
    ky = fil.kymograph(frame, line, width_px=1, step_px=0.5)
    assert ky[0].tolist() == [0.5, 1.0, 0.5]


def test_a_region_in_file_pixels_is_refused_on_a_resampled_movie(tmp_path):
    from mtrack import cli

    frames = np.zeros((4, 20, 24), np.uint16) + 5
    _write_aniso(tmp_path / "r.ome.tif", frames, 0.1, 0.2)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ValueError, match="Multiply its y coordinates by 2"):
            cli.track(str(tmp_path / "r.ome.tif"), roi=(2, 2, 10, 10))


def test_square_file_carries_no_new_load_records(tmp_path):
    # Square pixels from metadata on both axes: nothing new reaches the result.
    _write_aniso(tmp_path / "sq.ome.tif", np.zeros((2, 8, 10), np.uint16) + 5, 0.1, 0.1)
    movie = load_movie(tmp_path / "sq.ome.tif")
    assert movie.frames.shape == (2, 8, 10)
    for key in ("_pixel_size_axes", "_pixel_resample", "_volume_scan_s"):
        assert getattr(movie.meta, key, None) is None, key


def test_a_detections_csv_with_calibration_lines_is_read(tmp_path):
    from mtrack import cli

    path = tmp_path / "det.csv"
    path.write_text(
        "# mtrack calibration: skip these 3 lines to read the table (pandas: skiprows=3; R: skip=3)\n"
        "# pixel_size_um: 0.1 µm (metadata)\n# frame_interval_s: 2 s (metadata)\n"
        "frame,y_px,x_px\n0,1.5,2.5\n1,2.5,3.5\n",
        encoding="utf-8",
    )
    table, _record = cli._read_external_detections(str(path))
    assert table["y_px"].tolist() == [1.5, 2.5]


def test_napari_export_maps_a_resampled_axis_back_to_file_pixels():
    from mtrack.io import to_napari

    frames, truth = moving_spots_movie(n_frames=10, seed=3)
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=DT, source="metadata")
    det = detections_from_truth(truth)
    points, params = link(det, calib, max_distance_px=6.0, return_params=True)
    resample = {"axis": "Y", "factor": 2.0, "from_x_um": 0.1, "from_y_um": 0.2,
                "to_um": 0.1, "method": "linear interpolation along Y"}
    result = Result(
        source=SourceMeta(filename="s.tif", path=None, sha256="a" * 64, n_frames=10,
                          height_px=128, width_px=128, dtype="uint16", channel=0),
        calib=calib, params={"link": params, "load": {"pixel_resample": resample}},
        detections=det, points=points, track_stats=track_statistics(points, calib),
        summary={"n_detections": len(det), "n_tracks": int(points["track_id"].nunique())},
        qc={"linking_distance_px": 6.0, "mean_snr": 10.0},
    )
    layer = to_napari(result)
    ordered = points.sort_values(["track_id", "frame"])
    # Resampled row j is file row j / 2; columns are untouched.
    assert np.allclose(layer[:, 2], ordered["y_px"].to_numpy() / 2.0)
    assert np.array_equal(layer[:, 3], ordered["x_px"].to_numpy(dtype=float))

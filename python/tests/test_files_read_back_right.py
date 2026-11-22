"""Exported files read back with the speeds and frames they were written with.

Each case was a failure: a TrackMate CSV of a movie with non-square
pixels read 12.0 for 6.0 µm/min; a points CSV of an every-other-frame run read
6.0 for 3.0 (frames 0-7 for 10-24); a CTC chain 99 -> 10 -> 1 came back as two
tracks; segments.csv called a backward interval "pause".
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest
import tifffile

from mtrack import cli, interop, io, synth
from mtrack.link import track_statistics
from mtrack.types import Calibration, Result, SourceMeta


def _points(frames, y, x):
    n = len(frames)
    return pd.DataFrame({
        "track_id": np.zeros(n, dtype=np.int64),
        "frame": np.asarray(frames, dtype=np.int64),
        "y_px": np.asarray(y, dtype=float),
        "x_px": np.asarray(x, dtype=float),
        "det_id": np.full(n, -1, dtype=np.int64),
        "gap": np.zeros(n, dtype=bool),
    })


def _result(points, calib, load):
    result = Result(
        source=SourceMeta(filename="synthetic.tif", n_frames=30, height_px=80, width_px=80),
        calib=calib, points=points, params={"load": load, "marker_mode": "comet"},
    )
    result.track_stats = track_statistics(points, calib)
    return result


def _speed(table, calib):
    table = table.copy()
    table["det_id"] = -1
    table["gap"] = False
    return track_statistics(table, calib)["mean_speed_um_min"].tolist()


def test_a_trackmate_csv_of_non_square_pixels_keeps_its_speed(tmp_path):
    calib = Calibration(0.1, 1.0, "user")
    resample = {"axis": "Y", "factor": 2.0, "from_x_um": 0.1, "from_y_um": 0.2,
                "source_shape_yx": [40, 80], "method": "linear"}
    f = np.arange(8)
    result = _result(_points(f, 20 + f, np.full(8, 20.0)), calib, {"pixel_resample": resample})
    path = interop.export_tracks(result, "trackmate-csv", tmp_path / "tm.csv")
    table, record = interop.read_tracks(
        path, shape_tyx=(30, 80, 80), pixel_size_um=0.1, frame_interval_s=1.0,
        pixel_resample=resample,
    )
    assert table["y_px"].tolist() == pytest.approx((20 + f).tolist())
    assert _speed(table, calib) == pytest.approx([6.0])
    assert "file_pixels_mapped_to_square" not in record


@pytest.mark.parametrize("start, step, speed", [(10, 2, 3.0), (10, 1, 6.0)])
def test_a_points_csv_of_a_frame_selection_reads_back_on_file_frames(
    tmp_path, start, step, speed
):
    f = np.arange(8)
    calib = Calibration(0.1, float(step), "user")
    load = {"source_frame_indices": (start + step * f).tolist(), "source_n_frames": 30}
    result = _result(_points(f, 20 + f, np.full(8, 20.0)), calib, load)
    io.write_csv(result, tmp_path / "run")
    head = (tmp_path / "run_points.csv").read_text().splitlines()[2]
    assert f"file frame = {start} + {step} x frame" in head
    table, record = interop.read_tracks(
        tmp_path / "run_points.csv", shape_tyx=(30, 80, 80),
        pixel_size_um=0.1, frame_interval_s=1.0,
    )
    assert table["frame"].tolist() == (start + step * f).tolist()
    assert record["frames_mapped_to_file"] == {"start": start, "step": step}
    assert _speed(table, Calibration(0.1, 1.0, "user")) == pytest.approx([speed])


def test_a_whole_movie_points_csv_has_no_frame_note(tmp_path):
    f = np.arange(8)
    calib = Calibration(0.1, 1.0, "user")
    load = {"source_frame_indices": f.tolist(), "source_n_frames": 8}
    io.write_csv(_result(_points(f, 20 + f, np.full(8, 20.0)), calib, load), tmp_path / "run")
    assert "file frame" not in (tmp_path / "run_points.csv").read_text()


def _ctc_folder(tmp_path, lines, label_at):
    folder = tmp_path / "chain"
    folder.mkdir()
    (folder / "res_track.txt").write_text(lines)
    for f in range(9):
        mask = np.zeros((48, 48), np.uint16)
        mask[20, 10 + f] = label_at(f)
        tifffile.imwrite(folder / f"mask{f:03d}.tif", mask)
    return folder


def test_a_ctc_chain_numbered_downward_is_one_track(tmp_path):
    folder = _ctc_folder(
        tmp_path, "99 0 2 0\n10 3 5 99\n1 6 8 10\n",
        lambda f: 99 if f < 3 else 10 if f < 6 else 1,
    )
    table, _record = interop.read_tracks(
        folder, shape_tyx=(9, 48, 48), pixel_size_um=0.1, frame_interval_s=1.0,
    )
    assert table["track_id"].unique().tolist() == [99]
    assert table["frame"].tolist() == list(range(9))


def test_a_ctc_parent_loop_is_refused(tmp_path):
    folder = _ctc_folder(tmp_path, "5 0 4 6\n6 5 8 5\n", lambda f: 5 if f < 5 else 6)
    with pytest.raises(ValueError, match="its own ancestor"):
        interop.read_tracks(
            folder, shape_tyx=(9, 48, 48), pixel_size_um=0.1, frame_interval_s=1.0,
        )


def test_segments_csv_names_a_backward_interval_and_keeps_the_growth_median(tmp_path):
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        result = cli.track(movie, pixel_size_um=0.1, frame_interval_s=1.0, run_qc=False)
    segments = result.segments.copy()
    pause = segments.index[segments["kind"] == "pause"]
    if len(pause) == 0:
        pause = segments.index[segments["kind"] != "growth"]
    if len(pause) == 0:
        # Make one, so the test does not depend on the simulated movie.
        segments = pd.concat([segments, segments.iloc[[0]]], ignore_index=True)
        segments.loc[segments.index[-1], ["kind", "segment_index"]] = ["pause", 99]
        pause = segments.index[-1:]
    segments.loc[pause[0], "backward"] = True
    result.segments = segments
    growth_before = segments.loc[segments["kind"] == "growth", "speed_um_min"].median()
    io.write_csv(result, tmp_path / "run")
    table = pd.read_csv(tmp_path / "run_segments.csv", comment="#")
    backward = table[table["backward"]]
    assert set(backward["kind"]) == {"backward"}
    assert "pause" not in set(table.loc[table["backward"], "kind"])
    growth_after = table.loc[table["kind"] == "growth", "speed_um_min"].median()
    assert growth_after == pytest.approx(growth_before, rel=1e-5)
    guide = (tmp_path / "run_columns.txt").read_text()
    assert "kind backward" in guide

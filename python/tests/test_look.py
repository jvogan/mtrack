"""Spot inspection uses the original pixels and the saved source-frame map."""

import json
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd
from PIL import Image, ImageFont
import pytest

from mtrack.cli import main
from mtrack.io import load_movie, read_result, write_result
from mtrack.look import _metric_scale_label, _track_window, describe, look
from mtrack.marks import import_rois
from mtrack.types import POINT_COLUMNS, SEGMENT_COLUMNS, Result


@pytest.fixture
def files(tmp_path):
    path = tmp_path / "asymmetric.npy"
    cube = np.zeros((9, 42, 90), dtype=np.float32)
    cube[:, 12:20, 48:62] = 10
    cube[4, :5, 60:] = 20
    np.save(path, cube)
    frames = [2, 4, 6]
    movie = load_movie(path, axes="TYX", frame_range=(2, 7, 2), pixel_size_um=0.2)
    points = pd.DataFrame([
        (17, 0, 12.0, 51.0, 0, False),
        (17, 1, 13.0, 53.0, 1, False),
        (17, 2, 14.0, 55.0, 2, False),
        (12, 1, 12.0, 56.0, -1, True),
        (2, 1, 12.0, 72.0, 3, False),
    ], columns=POINT_COLUMNS)
    result = Result(
        source=movie.meta, calib=movie.calib, points=points,
        params={"load": {"source_frame_indices": frames, "source_n_frames": len(cube)}},
    )
    result_path = tmp_path / "saved.result.json"
    write_result(result, result_path, include_detections=False)
    return path, result_path, result


def test_source_frame_crop_overlay_and_nearest_tracks(files, tmp_path, capsys):
    movie, saved, _ = files
    out = tmp_path / "crop.png"
    report = look(saved, movie=movie, frame=4, x=54, y=13, output=out)
    assert report["tracked_frame"]
    assert [{key: value for key, value in track.items() if key != "evidence"}
            for track in report["tracks"]] == [
        {"track_id": 17, "distance_px": 1.0, "growth_rate_um_min": None,
         "first_frame": 2, "last_frame": 6, "interpolated": False},
        {"track_id": 12, "distance_px": np.sqrt(5), "growth_rate_um_min": None,
         "first_frame": 4, "last_frame": 4, "interpolated": True},
    ]
    with Image.open(out) as png:
        assert png.size == (390, 252)
        rgb = np.asarray(png)
        assert np.any(rgb[:, :, 0] != rgb[:, :, 1])  # coloured tracks on greyscale
        assert np.all(rgb[-8, 8:12] == 255)  # the scale bar
    assert main(["look", str(saved), "--movie", str(movie), "--frame", "4",
                 "--x", "54", "--y", "13"]) == 0
    reply = capsys.readouterr().out
    assert "Frame 4 (Fiji 5)" in reply
    assert "Track 17: 1.0 px away, frames 2–6" in reply
    assert "- Track 12: 2.2 px, frames 4–4, interpolated." in reply
    assert "interpolated" in reply
    assert saved.with_suffix(".look.png").is_file()


def test_track_evidence_matches_saved_rows_and_excludes_rejected_tracks_from_medians(files):
    movie, saved, result = files
    result.calib.frame_interval_source = "user"
    result.calib.source = "user"
    result.track_stats = pd.DataFrame([
        dict(track_id=17, straightness=0.92, msd_alpha=1.8, status="verified"),
        dict(track_id=12, straightness=0.1, msd_alpha=0.3, status="rejected"),
        dict(track_id=2, straightness=0.72, msd_alpha=1.4),
    ])
    result.points.loc[len(result.points)] = (12, 0, 12.0, 54.0, 4, False)
    result.detections = result.points.loc[~result.points["gap"], ["frame", "det_id", "y_px", "x_px"]].assign(
        snr=[2.0, 4.0, None, 7.0, 99.0],
    )
    result.qc.update(path_speed_unreliable_track_ids=[17], high_path_inflation_track_ids=[17, 12])
    result.segments = pd.DataFrame([
        (17, 0, "pause", 0, 2, 2.0, 0.6, -18.0, 0.99),
    ], columns=SEGMENT_COLUMNS).assign(backward=True)
    write_result(result, saved)

    document = json.loads(saved.read_text())
    snr_by_id = {row["id"]: row["snr"] for row in document["detections"]}
    measurements = {}
    for row in document["tracks"]:
        observed = [point for point in row["points"] if not point["gap"]]
        snr = [snr_by_id[point["det_id"]] for point in observed if snr_by_id[point["det_id"]] is not None]
        measurements[row["id"]] = dict(
            n_points=len(observed), n_gaps=len(row["points"]) - len(observed),
            straightness=row["straightness"], msd_alpha=row["msd_alpha"], median_snr=median(snr),
        )
    kept = [measurements[row["id"]] for row in document["tracks"] if row.get("status") != "rejected"]
    expected_medians = {key: median([track[key] for track in kept]) for key in kept[0]}

    report = look(saved, movie=movie, frame=4, x=54, y=13)
    assert report["movie_medians"] == expected_medians
    assert report["tracks"][0]["evidence"] == {
        **measurements[17], "review_status": "verified", "path_speed_unreliable": True,
        "high_path_inflation": True, "has_backward_segments": True,
    }
    assert report["tracks"][1]["evidence"] == {
        **measurements[12], "review_status": "rejected", "path_speed_unreliable": False,
        "high_path_inflation": True, "has_backward_segments": False,
    }
    text = describe(report)
    assert "(3 observed, 0 filled, movie medians 2/0)" in text
    assert "straightness 0.92 (movie 0.82)" in text
    assert "MSD slope 1.80 (movie 1.60" in text
    assert "median signal-to-noise 3.0 (movie 5.0)" in text
    assert "Verified, unreliable path speed, high path inflation, backward segments" in text
    assert "- Track 12: 2.2 px, frames 2–4, interpolated." in text

    focused = describe(report, track_id=12, limit=1)
    assert "Track 12: 2.2 px away, frames 2–4 (1 observed, 1 filled, movie medians 2/0)" in focused
    assert "Rejected, high path inflation, interpolated" in focused
    assert "1 more in the track list." in focused
    assert describe(report, track_id=2) == text  # the named track is outside the spot


def test_missing_track_measures_stay_missing(files):
    movie, saved, _ = files
    report = look(saved, movie=movie, frame=4, x=54, y=13)
    evidence = report["tracks"][0]["evidence"]
    for key in ("straightness", "msd_alpha", "median_snr"):
        assert evidence[key] is None
        assert report["movie_medians"][key] is None
    assert evidence["path_speed_unreliable"] is None
    assert evidence["high_path_inflation"] is None
    text = describe(report)
    assert "straightness missing (movie missing)" in text
    assert "MSD slope missing (movie missing" in text
    assert "median signal-to-noise missing (movie missing)" in text
    assert "quality flags missing" in text


def test_metric_scale_label_uses_a_supported_glyph(monkeypatch):
    class FontWithMicro:
        def getmask(self, character):
            return Image.new("L", (4, 8), 255 if character == "µ" else 0).im

    available = FontWithMicro()
    monkeypatch.setattr(ImageFont, "truetype", lambda name, size: available)
    label, font = _metric_scale_label(2)
    assert label == "2 µm"
    assert font is available


def test_metric_scale_label_falls_back_when_the_glyph_is_missing(monkeypatch):
    class FontWithoutMicro:
        def getmask(self, _character):
            return Image.new("L", (4, 8), 255).im

    missing = FontWithoutMicro()
    monkeypatch.setattr(ImageFont, "truetype", lambda name, size: missing)
    monkeypatch.setattr(ImageFont, "load_default", lambda *, size: missing)
    assert _metric_scale_label(2) == ("2 um", None)


def test_untracked_source_frame_still_returns_image(files):
    movie, saved, _ = files
    report = look(saved, movie=movie, frame=5, x=-0.5, y=0)
    assert not report["tracked_frame"]
    assert report["tracks"] == []


def test_overlay_inverts_the_recorded_drift_shift(files):
    movie, saved, result = files
    result.params["preprocess"] = {"drift": {
        "applied": True, "cumulative_shift_yx_px": [[0, 0], [5, 10], [5, 10]],
    }}
    write_result(result, saved, include_detections=False)
    report = look(saved, movie=movie, frame=4, x=63, y=18)
    assert report["tracks"][0]["track_id"] == 17
    assert report["tracks"][0]["distance_px"] == 0.0


@pytest.fixture
def moving_track(tmp_path):
    movie = tmp_path / "moving.npy"
    np.save(movie, np.zeros((73, 42, 240), dtype=np.float32))
    frames = list(range(2, 73, 2))
    source = load_movie(movie, axes="TYX", frame_range=(2, 73, 2))
    points = pd.DataFrame([
        (276, frame, 13.0, 40.0 + 4 * frame, frame, False)
        for frame in range(len(frames))
    ] + [(7, 0, 13.0, 41.0, len(frames), False)], columns=POINT_COLUMNS)
    result = Result(source=source.meta, calib=source.calib, points=points, params={
        "load": {"source_frame_indices": frames, "source_n_frames": 73},
        "preprocess": {"drift": {"applied": True, "cumulative_shift_yx_px": [[2, 5]] * len(frames)}},
    })
    saved = tmp_path / "moving.result.json"
    write_result(result, saved, include_detections=False)
    return movie, saved, result


def test_spot_cross_stays_at_requested_position(moving_track):
    movie, saved, _ = moving_track
    report = look(saved, movie=movie, frame=4, x=52, y=15)
    assert [(track["track_id"], track["distance_px"]) for track in report["tracks"]] == [(276, 3.0)]
    with Image.open(report["picture_path"]) as picture:
        rgb = np.asarray(picture)
        # At 6x zoom, the spot is at (195, 93) and the track head is 18 px left.
        arm_rows = [93 - 8, 93 + 8]
        assert np.all(rgb[arm_rows, 195] == 255)
        assert np.all(rgb[arm_rows, 177] == 0)


def test_a_track_lookup_follows_the_comet_on_source_frames(moving_track, capsys):
    movie, saved, _ = moving_track
    assert main(["look", str(saved), "--movie", str(movie), "--track-id", "276", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["crop_frames"] == [2, 16, 30, 44, 58, 72]
    assert (report["frame"], report["x"], report["y"]) == (2, 45.0, 15.0)
    assert [track["track_id"] for track in report["tracks"]] == [276]
    assert report["tracks"][0]["evidence"]["n_points"] == 36
    assert "36 observed, 0 filled, movie medians 18.5/0" in report["summary"]
    with Image.open(report["picture_path"]) as sheet:
        # The 140 px path needs a wider crop at 2x, fixed across all six panels.
        assert sheet.size == (3 * 304, 2 * (84 + 22))
        rgb = np.asarray(sheet)
        for i, frame in enumerate(report["crop_frames"]):
            row, col = divmod(i, 3)
            y = row * (84 + 22) + 22 + 31
            x = col * 304 + 13 + 4 * (frame - 2)
            np.testing.assert_array_equal(rgb[y, x], [0, 0, 0])  # open center
            np.testing.assert_array_equal(rgb[y - 7, x], [255, 255, 255])
        # The other track would have added a colored ring to the first panel.
        first_panel = rgb[22:106, :304]
        assert np.array_equal(first_panel[:, :, 0], first_panel[:, :, 1])


def test_follow_prefers_observed_frames_and_includes_the_marked_frame(moving_track):
    movie, saved, result = moving_track
    # Frame 30 is filled. Skip it when sampling observed positions, and use
    # exactly that filled position when the person marks it.
    result.points.loc[result.points["frame"].eq(14), ["det_id", "gap"]] = (-1, True)
    write_result(result, saved, include_detections=False)
    assert 30 not in look(saved, movie=movie, track_id=276)["crop_frames"]
    marked = look(saved, movie=movie, track_id=276, frame=30, x=45, y=15)
    assert len(marked["crop_frames"]) == 6 and 30 in marked["crop_frames"]
    assert (marked["frame"], marked["x"], marked["y"]) == (30, 101.0, 15.0)
    assert marked["tracks"][0]["interpolated"]
    observed = look(saved, movie=movie, track_id=276, frame=32)
    assert len(observed["crop_frames"]) == 6 and 32 in observed["crop_frames"]
    assert 30 not in observed["crop_frames"]
    with pytest.raises(ValueError, match="Track 276 has no position on source frame 43"):
        look(saved, movie=movie, track_id=276, frame=43)
    with pytest.raises(ValueError, match="Track 999 is missing"):
        look(saved, movie=movie, track_id=999)


def test_a_track_that_just_fits_uses_the_shared_window():
    path = pd.DataFrame({"x_px": [40, 234], "y_px": [100, 130]})
    assert _track_window((400, 400), path) == (40, 18, 195)
    path.loc[1, "x_px"] = 235
    assert _track_window((400, 400), path) is None


def test_follow_clips_the_drawing_and_keeps_the_saved_edge_position(files):
    movie, saved, result = files
    result.points.loc[result.points["track_id"].eq(17), "x_px"] = [86.0, 89.7, 88.0]
    write_result(result, saved, include_detections=False)

    followed = look(saved, movie=movie, track_id=17)
    assert followed["crop_frames"] == [2, 4, 6]
    marked = look(saved, movie=movie, track_id=17, frame=4)
    assert (marked["x"], marked["y"], marked["frame"]) == (89.7, 13.0, 4)
    assert marked["tracks"][0]["distance_px"] == 0
    assert "Frame 4 at x 89.7, y 13.0 px." in describe(marked)
    with Image.open(marked["picture_path"]) as picture:
        assert picture.format == "PNG"


def test_spot_rate_comes_from_a_reportable_growth_segment(files):
    movie, saved, result = files
    result.calib.frame_interval_source = "user"
    result.calib.source = "user"
    result.segments = pd.DataFrame([
        (17, 0, "growth", 0, 2, 2.0, 0.6, 18.0, 0.99),
    ], columns=SEGMENT_COLUMNS)
    result.summary["growth_rate_um_min"] = {"median": 18.0, "n": 1, "n_tracks_contributing": 1}
    result.summary["n_tracks_analysed"] = 1
    write_result(result, saved, include_detections=False)
    report = look(saved, movie=movie, frame=4, x=54, y=13)
    assert report["tracks"][0]["growth_rate_um_min"] == 18.0
    assert "18.0 µm/min (descriptive track fit)" in describe(report)
    result.qc["partial"] = True
    write_result(result, saved, include_detections=False)
    assert look(saved, movie=movie, frame=4, x=54, y=13)["tracks"][0]["growth_rate_um_min"] is None


@pytest.mark.parametrize(("frame", "x", "y", "error"), [
    (-1, 0, 0, "outside the movie"),
    (9, 0, 0, "outside the movie"),
    (4, 89.5, 0, "outside the 90 by 42 px movie"),
    (4, 0, 42, "outside the 90 by 42 px movie"),
    (4, -0.6, 0, "outside the 90 by 42 px movie"),
    (4, float("nan"), 0, "x must be a finite"),
])
def test_outside_or_nonfinite_spot_is_refused(files, frame, x, y, error):
    movie, saved, _ = files
    with pytest.raises(ValueError, match=error):
        look(saved, movie=movie, frame=frame, x=x, y=y)
    assert not saved.with_suffix(".look.png").exists()


def test_same_name_and_size_with_other_pixels_is_refused(files):
    movie, saved, _ = files
    data = np.load(movie)
    data[0, 0, 0] = 42
    np.save(movie, data)
    with pytest.raises(ValueError, match="movie checksum differs"):
        look(saved, movie=movie, frame=4, x=54, y=13)


def test_result_identity_is_checked_before_writing_the_crop(files):
    movie, saved, result = files
    assert look(saved, movie=movie, frame=4, x=54, y=13,
                result_id=result.result_id)["tracks"]
    saved.with_suffix(".look.png").unlink()
    old_id = result.result_id
    result.points["track_id"] += 20
    write_result(result, saved, include_detections=False)
    with pytest.raises(ValueError, match="paste the mark again"):
        look(saved, movie=movie, frame=4, x=54, y=13, result_id=old_id)
    assert not saved.with_suffix(".look.png").exists()


def test_marks_and_look_use_the_identity_as_written(files):
    movie, saved, result = files
    result.points[["x_px", "y_px"]] = result.points[["x_px", "y_px"]].astype(int)
    write_result(result, saved, include_detections=False)
    saved_id = json.loads(saved.read_text())["result_id"]
    assert read_result(saved).result_id != saved_id

    roi = Path(__file__).with_name("data") / "imagej" / "plane1.roi"
    imported = import_rois(roi, movie={"name": movie.name}, height=42, width=90, frames=9,
                           result_id=saved_id, stack_planes=1)
    document = imported["document"]
    [mark] = document["marks"]
    y, x = mark["points_yx"][0]
    report = look(saved, result_id=document["result_id"], movie=movie, frame=mark["frame"], x=x, y=y)
    assert report["tracked_frame"]
    assert report["x"] == x

    result.points["x_px"] += 1
    write_result(result, saved, include_detections=False)
    with pytest.raises(ValueError, match="The tracking result changed"):
        look(saved, result_id=saved_id, movie=movie, frame=mark["frame"], x=x, y=y)


def test_movie_without_a_checksum_still_answers_with_a_first_line_warning(files, capsys):
    movie, saved, result = files
    result.source.sha256 = None
    write_result(result, saved, include_detections=False)
    assert main(["look", str(saved), "--movie", str(movie), "--frame", "4",
                 "--x", "54", "--y", "13"]) == 0
    reply = capsys.readouterr().out.splitlines()
    assert reply[0] == "Source unverified (checksum missing)."
    assert "Track 17: 1.0 px" in "\n".join(reply[1:])
    assert saved.with_suffix(".look.png").is_file()

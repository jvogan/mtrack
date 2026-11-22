"""Two supplied analysis inputs: detections from another tool, and a region.

``mtrack.track(detections=..., detector=...)`` links a detection table made by
another tool through the standard pipeline; ``mtrack.track(roi=...)`` restricts
an analysis to part of the field. The evidence here is what the project rules
ask for: the external path reproduces a built-in run exactly when fed that
run's own detections, every refusal is exercised, and a region-restricted run is
scored against the simulator's ground truth inside the region, so a comet
leaving the region is shown not to be counted as a comet ending.
"""

from __future__ import annotations

import hashlib
import json
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import cli, dynamics, qc, synth
from mtrack.io import result_to_dict
from mtrack.types import (
    DEFAULT_ROI_EXIT_EXTRAPOLATION_FRAMES,
    QC_FLAG_LEVELS,
    AnalysisRegion,
    Calibration,
    Movie,
    SourceMeta,
)

#: Fields that are provenance of the detection stage, and so legitimately
#: differ between a built-in run and the same detections fed back.
_DETECTION_QC_KEYS = {
    "detection_checks",
    "detection_threshold_snr",
    # Which branch of the automatic threshold sweep chose the value; a
    # supplied table has no sweep, so it is None there.
    "detection_threshold_source",
    "detections_per_frame_at_threshold",
    "detection_count_log_slope",
    "detection_count_log_slope_bracket_snr",
    "detection_count_log_slope_bracket_detections_per_frame",
    "flags",
    "verdict",
    # Built from the flags, as the verdict is: detection_quality_unassessed is
    # a caveat on a replay and absent from the built-in run.
    "trust",
}
_DETECTION_FLAG_CODES = {
    "detection_count_threshold_dependent",
    "detection_quality_unassessed",
}


@pytest.fixture(autouse=True)
def _quiet_pipeline_warnings():
    # Detector and drift warnings are the pipeline's normal speech on
    # synthetic movies; they are not what these tests examine.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def easy_movie() -> Movie:
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    return movie


@pytest.fixture(scope="module")
def easy_run(easy_movie: Movie) -> mtrack.Result:
    return cli.track(easy_movie)


def _replay(movie: Any, detections: Any, **kwargs: Any) -> mtrack.Result:
    return cli.track(
        movie,
        detections=detections,
        detector={"name": "mtrack-dog-replay", "version": mtrack.__version__},
        **kwargs,
    )


def _without(record: dict, keys: set[str]) -> dict:
    return {k: v for k, v in record.items() if k not in keys}


def _assert_same_science(builtin: mtrack.Result, replay: mtrack.Result) -> None:
    """Everything after detection is identical; only detection provenance differs."""
    pd.testing.assert_frame_equal(builtin.points, replay.points)
    pd.testing.assert_frame_equal(builtin.track_stats, replay.track_stats)
    pd.testing.assert_frame_equal(builtin.segments, replay.segments)
    assert builtin.summary == replay.summary
    assert _without(builtin.qc, _DETECTION_QC_KEYS) == _without(
        replay.qc, _DETECTION_QC_KEYS
    )
    a = {f.code: f for f in builtin.flags if f.code not in _DETECTION_FLAG_CODES}
    b = {f.code: f for f in replay.flags if f.code not in _DETECTION_FLAG_CODES}
    assert a == b
    params_a = _without(builtin.params, {"detect", "detect_suggestion", "measurement_contract"})
    params_b = _without(replay.params, {"detect", "detect_suggestion", "measurement_contract"})
    assert params_a == params_b
    assert _without(builtin.params["measurement_contract"], {"detector_method"}) == _without(
        replay.params["measurement_contract"], {"detector_method"}
    )
    doc_a, doc_b = result_to_dict(builtin), result_to_dict(replay)
    assert doc_a["tracks"] == doc_b["tracks"]
    assert doc_a["summary"] == doc_b["summary"]


def _comparable_document(result: mtrack.Result) -> str:
    doc = result_to_dict(result)
    doc.pop("generated_at", None)
    return json.dumps(doc, sort_keys=True)


# --------------------------------------------------------------------------
# detections from another tool: equivalence
# --------------------------------------------------------------------------


@pytest.mark.parametrize("preset", ["easy", "realistic_tirf"])
def test_builtin_detections_fed_back_reproduce_the_builtin_run(preset: str) -> None:
    """The external path changes provenance and nothing else."""
    movie, _truth = synth.simulate_preset(preset, n_frames=40)
    builtin = cli.track(movie)
    assert builtin.n_tracks > 0 and len(builtin.segments) > 0
    replay = _replay(movie, builtin.detections)
    _assert_same_science(builtin, replay)
    # The identity covers params, so recording the source changes it.
    assert result_to_dict(replay)["result_id"] != result_to_dict(builtin)["result_id"]
    assert replay.params["detect"]["source"] == "external"
    assert "detect_suggestion" not in replay.params


def test_replay_through_a_csv_file_is_the_same_as_the_dataframe(
    tmp_path: Path, easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    path = tmp_path / "spots.csv"
    easy_run.detections.to_csv(path, index=False)
    from_file = _replay(easy_movie, path)
    from_frame = _replay(easy_movie, easy_run.detections)
    _assert_same_science(easy_run, from_file)
    pd.testing.assert_frame_equal(from_file.points, from_frame.points)
    record = from_file.params["detect"]["detections_file"]
    assert record == {
        "filename": "spots.csv",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "bytes": path.stat().st_size,
    }
    # Only the basename is recorded: a local directory is not provenance.
    assert str(tmp_path) not in json.dumps(result_to_dict(from_file))
    assert from_frame.params["detect"]["detections_file"] is None


def test_steerable_tip_columns_pass_through_to_tip_dynamics() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    builtin = cli.track(movie, method="steerable", coordinate_source="tip")
    assert {"tip_y_px", "tip_x_px"} <= set(builtin.detections.columns)
    replay = _replay(movie, builtin.detections, coordinate_source="tip")
    _assert_same_science(builtin, replay)
    assert replay.params["measurement_contract"]["coordinate_source_used"] == "tip"


def test_external_provenance_survives_the_json_round_trip(
    tmp_path: Path, easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    detector = {
        "name": "spotiflow",
        "version": "0.6.0",
        "checkpoint": "general@0.6.0",
        "inference": {"prob_thresh": None, "normalizer": "auto", "percentiles": [1.0, 99.8]},
    }
    result = cli.track(
        easy_movie, detections=easy_run.detections[["frame", "y_px", "x_px"]],
        detector=detector,
    )
    detect = result.params["detect"]
    assert detect["method"] == "spotiflow"
    assert detect["source"] == "external"
    assert detect["detector"] == {
        "name": "spotiflow",
        "version": "0.6.0",
        "checkpoint": "general@0.6.0",
        "inference": {"normalizer": "auto", "percentiles": [1.0, 99.8], "prob_thresh": None},
    }
    assert detect["det_id_source"] == "assigned_in_row_order"
    assert detect["n_rows_supplied"] == len(easy_run.detections)
    assert result.params["measurement_contract"]["detector_method"] == "spotiflow"
    # Measurement columns not supplied are missing, never invented.
    assert result.detections[["intensity", "snr", "sigma_px"]].isna().all().all()
    restored = mtrack.read_result(mtrack.write_result(result, tmp_path / "r.json"))
    assert restored.params["detect"] == json.loads(json.dumps(detect))
    assert restored.result_id == result_to_dict(result)["result_id"]


def test_external_detection_path_is_deterministic(
    tmp_path: Path, easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    path = tmp_path / "spots.csv"
    easy_run.detections.to_csv(path, index=False)
    first = _replay(easy_movie, path, roi=(20, 20, 140, 140))
    second = _replay(easy_movie, path, roi=(20, 20, 140, 140))
    assert _comparable_document(first) == _comparable_document(second)


# --------------------------------------------------------------------------
# detections from another tool: QC
# --------------------------------------------------------------------------


def test_external_detections_never_grade_better_than_builtin(
    easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    replay = _replay(easy_movie, easy_run.detections)
    flag = next(f for f in replay.flags if f.code == "detection_quality_unassessed")
    assert flag.level == "warn" == QC_FLAG_LEVELS[flag.code]
    assert "mtrack-dog-replay" in flag.message
    assert "Supplied SNR must mean peak over local background noise" in flag.message
    assert replay.qc["detection_checks"] == {
        "source": "external",
        "detector": "mtrack-dog-replay",
        "detector_version": mtrack.__version__,
        "mean_snr": "computed_from_supplied_snr",
        "threshold_sensitivity": "not_assessable",
        "positions_on_movie": "passed",
    }
    # The threshold-sensitivity check cannot run on a table, and must not
    # quote the built-in run's sweep.
    assert replay.qc["detection_count_log_slope"] is None
    assert not any(f.code == "detection_count_threshold_dependent" for f in replay.flags)
    assert "safe to report" not in replay.qc["verdict"]
    assert "detection_quality_unassessed" in replay.qc["verdict"]
    assert "detection_checks" not in easy_run.qc
    assert not any(f.code == "detection_quality_unassessed" for f in easy_run.flags)


def test_snr_is_not_assessable_without_a_column_and_checked_with_one(
    easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    positions = easy_run.detections[["frame", "y_px", "x_px"]]
    bare = _replay(easy_movie, positions)
    assert bare.qc["mean_snr"] is None
    assert bare.qc["detection_checks"]["mean_snr"] == "not_assessable"
    flag = next(f for f in bare.flags if f.code == "detection_quality_unassessed")
    assert "SNR unavailable: no snr column" in flag.message
    assert not any(f.code == "low_snr" for f in bare.flags)

    dim = positions.assign(snr=1.5)
    checked = _replay(easy_movie, dim)
    assert checked.qc["mean_snr"] == pytest.approx(1.5)
    assert any(f.code == "low_snr" for f in checked.flags)


def test_an_empty_external_table_is_a_valid_zero_result_with_external_advice(
    easy_movie: Movie,
) -> None:
    empty = pd.DataFrame({"frame": [], "y_px": [], "x_px": []})
    result = _replay(easy_movie, empty)
    assert result.n_tracks == 0
    flag = next(f for f in result.flags if f.code == "no_detections")
    assert "mtrack-dog-replay" in flag.message
    assert "mtrack suggest" not in flag.message
    assert "threshold_snr" not in flag.message
    # The verdict opens with the trust lines, then names the empty table.
    assert result.qc["verdict"].startswith("Growth rate not measured: the supplied detection table")
    assert "The detections supplied by mtrack-dog-replay" in result.qc["verdict"]


def test_qc_disabled_still_carries_the_supplied_input_findings(
    easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    result = _replay(easy_movie, easy_run.detections, run_qc=False, roi=(20, 20, 140, 140))
    codes = {f.code: f.level for f in result.flags}
    assert codes["detection_quality_unassessed"] == "warn"
    assert codes["roi_restricted"] == "info"
    assert result.qc["partial"] is True


# --------------------------------------------------------------------------
# detections from another tool: refusals
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"method": "dog"}, "method='dog' selects mtrack's own detector"),
        ({"method": "steerable"}, "method='steerable' selects mtrack's own detector"),
        ({"threshold_snr": 4.0}, "threshold_snr configures mtrack's own detector"),
        ({"sigma_px": 1.5, "edge_margin_px": 2.0}, "sigma_px, edge_margin_px configure"),
        ({"auto_params": False}, "auto_params configures"),
        ({"elongation": 2.0}, "elongation configures"),
        ({"correct_drift": True}, "correct_drift=True resamples every frame"),
    ],
)
def test_detector_only_arguments_are_refused_with_detections(
    easy_movie: Movie, easy_run: mtrack.Result, kwargs: dict, message: str
) -> None:
    with pytest.raises(ValueError, match=message.replace("(", r"\(")):
        _replay(easy_movie, easy_run.detections, **kwargs)


@pytest.mark.parametrize(
    "detector, message",
    [
        (None, "needs detector="),
        ({"version": "1"}, "must be a lowercase identifier"),
        ({"name": "Spotiflow"}, "must be a lowercase identifier"),
        ({"name": "dog"}, "one of mtrack's own detectors"),
        ({"name": "steerable"}, "one of mtrack's own detectors"),
        ({"name": "x", "version": 6}, "must be a non-empty string"),
        ({"name": "x", "checkpoint": ""}, "must be a non-empty string"),
        ({"name": "x", "weights": object()}, "must be JSON-compatible"),
        ({"name": "x", "score": float("nan")}, "must be finite"),
        ({"name": "x", "blob": "a" * 70_000}, "bytes of JSON"),
    ],
)
def test_detector_provenance_is_validated(
    easy_movie: Movie, easy_run: mtrack.Result, detector: Any, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        cli.track(easy_movie, detections=easy_run.detections, detector=detector)


def test_detector_without_detections_is_refused(easy_movie: Movie) -> None:
    with pytest.raises(ValueError, match="detector= describes supplied detections"):
        cli.track(easy_movie, detector={"name": "spotiflow"})


def _table(**columns: Any) -> pd.DataFrame:
    base = {"frame": [0, 1, 2], "y_px": [10.0, 11.0, 12.0], "x_px": [20.0, 21.0, 22.0]}
    base.update(columns)
    return pd.DataFrame({k: v for k, v in base.items() if v is not None})


@pytest.mark.parametrize(
    "table, message",
    [
        (_table(x_px=None), "The spots table has no x column; name it x or x_px"),
        (_table(frame=[0, 1.5, 2]), "must hold whole numbers; row 1"),
        (_table(frame=[0, -1, 2]), "must be a whole number from 0 to .*; row 1 is outside"),
        (_table(frame=[0, 1, 30]), "row 2 has a frame past the end of the movie, which has 30 frames"),
        (_table(frame=[0, None, 2]), "'frame' is missing or not a number in row 1"),
        (_table(frame=[True, False, True]), "holds booleans"),
        (_table(y_px=[10.0, float("nan"), 12.0]), "'y_px' is missing or not a number in row 1"),
        (_table(x_px=[20.0, float("inf"), 22.0]), "'x_px' is infinite in row 1"),
        (_table(y_px=["10", "a", "12"]), "'y_px' must hold numbers; row 0"),
        (_table(y_px=[10.0, 159.6, 12.0]), "row 1 has y_px outside this 160 x 160"),
        (_table(x_px=[20.0, -0.6, 22.0]), "row 1 has x_px outside"),
        (_table(frame=[0, 0, 2], y_px=[10.0, 10.0, 12.0], x_px=[20.0, 20.0, 22.0]),
         "row 1 repeats the frame, y_px and x_px of row 0"),
        (_table(det_id=[1, 1, 2]), "row 1 repeats the det_id of row 0"),
        (_table(det_id=[0, -3, 2]), "'det_id' must be a whole number from 0 to"),
        (_table(tip_y_px=[1.0, 2.0, 3.0]), "tip_y_px without its partner"),
        (_table(snr=["high", "low", "low"]), "'snr' must hold numbers"),
    ],
)
def test_malformed_detection_tables_are_refused_with_the_failing_row(
    easy_movie: Movie, table: pd.DataFrame, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _replay(easy_movie, table)


def test_swapped_axes_are_named_not_fixed() -> None:
    movie = Movie(
        np.zeros((3, 40, 200), np.float32),
        calib=Calibration(pixel_size_um=0.1, frame_interval_s=2.0, source="user"),
        meta=SourceMeta(filename="wide.npy"),
    )
    swapped = pd.DataFrame({"frame": [0, 1], "y_px": [150.0, 151.0], "x_px": [5.0, 6.0]})
    with pytest.raises(ValueError, match="would fit if y_px and x_px were swapped"):
        _replay(movie, swapped)


def test_a_pixel_map_is_not_a_detection_table(easy_movie: Movie) -> None:
    yy, xx = np.mgrid[0:160, 0:160]
    every_pixel = pd.DataFrame(
        {"frame": 0, "y_px": yy.ravel().astype(float), "x_px": xx.ravel().astype(float)}
    )
    with pytest.raises(ValueError, match="25600 rows on one frame \\(the frame of row 0\\).*not a point-detection"):
        _replay(easy_movie, every_pixel)


def test_tip_coordinates_need_tip_columns(easy_movie: Movie, easy_run: mtrack.Result) -> None:
    with pytest.raises(ValueError, match="no tip_y_px/tip_x_px columns"):
        _replay(easy_movie, easy_run.detections, coordinate_source="tip")


@pytest.mark.parametrize(
    "name, content, message",
    [
        ("spots.tsv", "frame\ty_px\tx_px\n", "must be a .csv table"),
        ("missing.csv", None, "detections file not found"),
        ("broken.csv", 'frame,y_px,x_px\n0,"1,2\n', "could not be read as CSV"),
    ],
)
def test_detection_files_are_refused_when_unreadable(
    tmp_path: Path, easy_movie: Movie, name: str, content: Any, message: str
) -> None:
    path = tmp_path / name
    if content is not None:
        path.write_text(content)
    with pytest.raises(ValueError, match=message):
        _replay(easy_movie, path)


def test_detections_type_is_checked(easy_movie: Movie) -> None:
    with pytest.raises(ValueError, match="pandas DataFrame or a path"):
        _replay(easy_movie, [[0, 1.0, 2.0]])


# --------------------------------------------------------------------------
# detections from another tool: frame numbering
# --------------------------------------------------------------------------


def test_rows_outside_the_frame_selection_are_refused_not_dropped(
    easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    with pytest.raises(ValueError, match="lie on source frames this run does not analyse"):
        _replay(easy_movie, easy_run.detections, frame_range=(5, 20))


def test_a_frame_selection_maps_source_frames_to_analysed_frames(
    easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    builtin = cli.track(easy_movie, frame_range=(5, 20))
    # The built-in run's table is in analysed-frame numbers; shifting it back
    # to source-file numbers is the documented convention for supplied tables.
    source_numbered = builtin.detections.assign(frame=builtin.detections["frame"] + 5)
    replay = _replay(easy_movie, source_numbered, frame_range=(5, 20))
    _assert_same_science(builtin, replay)
    assert replay.detections["frame"].tolist() == builtin.detections["frame"].tolist()
    # Numbered from 0 on the selection: refused, because those numbers name
    # frames this run does not read.
    with pytest.raises(ValueError, match="renumber it to source frames first"):
        _replay(easy_movie, builtin.detections, frame_range=(5, 20))


# --------------------------------------------------------------------------
# AnalysisRegion
# --------------------------------------------------------------------------


def test_region_forms_and_geometry() -> None:
    rect = AnalysisRegion.from_spec((10, 20, 50, 80))
    assert rect.shapes == ("rectangle",)
    assert rect.polygons == (((10.0, 20.0), (10.0, 80.0), (50.0, 80.0), (50.0, 20.0)),)
    assert rect.area_px2() == 2400.0
    # Clipped to the continuous extent of a 30 x 50 field: y 10..29.5, x 20..49.5.
    assert rect.area_px2((30, 50)) == pytest.approx(19.5 * 29.5)
    assert rect.contains([10, 30, 50, 9.99, 30], [20, 50, 80, 50, 80.01]).tolist() == [
        True, True, True, False, False,
    ]
    poly = AnalysisRegion.from_spec([(0, 0), (0, 10), (10, 0), (0, 0)])
    assert poly.shapes == ("polygon",) and len(poly.polygons[0]) == 3
    assert poly.area_px2() == 50.0
    union = AnalysisRegion.from_spec([(0, 0, 10, 10), [(10, 0), (20, 0), (20, 10), (10, 10)]])
    assert union.shapes == ("rectangle", "polygon") and union.area_px2() == 200.0
    concave = AnalysisRegion.from_spec([(0, 0), (0, 10), (5, 10), (5, 5), (10, 5), (10, 0)])
    assert concave.area_px2() == 75.0
    assert concave.contains([2, 7, 7], [7, 7, 2]).tolist() == [True, False, True]
    assert AnalysisRegion.from_spec(np.array([10, 20, 50, 80])) == rect
    assert AnalysisRegion.from_spec(rect) is rect


def test_region_record_round_trips_exactly() -> None:
    region = AnalysisRegion.from_spec([(1.23456789, 2.0), (3.0, 40.5), (30.25, 8.0)])
    assert region.polygons[0][0] == (1.234568, 2.0)
    record = json.loads(json.dumps(region.to_record()))
    assert AnalysisRegion.from_record(record) == region
    assert AnalysisRegion.from_spec(record) == region
    assert record["exit_extrapolation_frames"] == DEFAULT_ROI_EXIT_EXTRAPOLATION_FRAMES == 1


@pytest.mark.parametrize(
    "spec, message",
    [
        ("0,0,10,10", "roi must be"),
        ([], "roi must be"),
        ((10, 0, 0, 10), "needs y0 < y1 and x0 < x1"),
        ((0, 10, 10, 0), "needs y0 < y1 and x0 < x1"),
        ([(0, 0), (5, 5)], "a polygon needs at least three"),
        ([(0, 0), (0, 5), (0, 10)], "encloses no area"),
        ([(0, 0), (10, 10), (0, 10), (10, 0)], "crosses or touches itself"),
        ([(0, 0), (0, 0), (5, 5), (0, 5)], "repeats a vertex"),
        ([(0, 0), (0, float("nan")), (5, 5)], "must be a finite number"),
        ([(True, 0), (0, 5), (5, 5)], "must be a"),
        ([(0, 0, 10, 10), (5, 5, 15, 15)], r"roi\[0\] and roi\[1\] overlap"),
        ([(0, 0, 10, 10), (0, 0, 10, 10)], "overlap"),
        ([(0, 0, 10, 10), [(2, 2), (2, 8), (8, 8), (8, 2)]], "overlap"),
        ([(0, 0, 1, 1)] * 65, "at most 64"),
        ([(0, i) for i in range(1025)], "at most 1024"),
    ],
)
def test_region_refusals(spec: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        AnalysisRegion.from_spec(spec)


def test_left_region_reads_distance_and_final_velocity() -> None:
    region = AnalysisRegion.from_spec((0, 0, 100, 100))
    assert region.left_region(50, 96)  # within 5 px of the edge
    assert not region.left_region(50, 90)
    assert region.left_region(50, 90, (0.0, 11.0))  # next frame is outside
    assert not region.left_region(50, 90, (0.0, -11.0))  # heading inward
    assert region.left_region_mask([50, 50], [90, 90], [0, 0], [11, np.nan]).tolist() == [
        True, False,
    ]


# --------------------------------------------------------------------------
# track(roi=...)
# --------------------------------------------------------------------------


def test_region_run_records_scope_and_flags_it(easy_movie: Movie, easy_run: mtrack.Result) -> None:
    roi = (40, 40, 120, 120)
    result = cli.track(easy_movie, roi=roi)
    region = AnalysisRegion.from_spec(roi)
    assert region.contains(result.detections["y_px"], result.detections["x_px"]).all()
    assert region.contains(result.points["y_px"], result.points["x_px"]).all()
    record = result.params["roi"]
    assert record["n_detections_before_roi"] == len(easy_run.detections)
    assert record["n_detections_outside_roi"] == len(easy_run.detections) - len(result.detections)
    assert AnalysisRegion.from_record(record) == region
    assert result.summary["n_detections"] == len(result.detections)
    area = result.summary["analysis_region"]
    px = easy_movie.calib.pixel_size_um
    assert area == {
        "kind": "roi",
        "n_polygons": 1,
        "area_px2": 6400.0,
        "area_um2": pytest.approx(6400.0 * px * px),
        "field_area_px2": 160.0 * 160.0,
        "fraction_of_field": 0.25,
    }
    flag = next(f for f in result.flags if f.code == "roi_restricted")
    assert flag.level == "info" == QC_FLAG_LEVELS["roi_restricted"]
    first, rest = flag.message.split(". ", 1)
    assert first == (
        "Region of interest only; divide per-area values by its area"
    )
    assert rest.startswith("1 rectangle, covering 25.0% of the field")
    # A comet leaving the region is censored, not counted as an ending, and its
    # boundary-band growth leaves the termination denominators.
    assert "2 endings near the boundary are censored" in flag.message
    assert "the termination estimates lose that band's growth time" in flag.message
    assert result.qc["analysis_region"]["fraction_of_field"] == 0.25
    assert "covering 25.0% of the field" in result.qc["verdict"]
    terminations = result.summary["dynamics"]["catastrophe"]["terminations"]
    assert list(terminations) == ["movie_end", "border", "region_boundary", "interior_cause_unknown"]
    # A whole-field run carries none of it, so existing documents are unchanged.
    assert "roi" not in easy_run.params
    assert "analysis_region" not in easy_run.summary and "analysis_region" not in easy_run.qc
    assert "region_boundary" not in easy_run.summary["dynamics"]["catastrophe"]["terminations"]
    assert not any(f.code == "roi_restricted" for f in easy_run.flags)


def test_uncalibrated_region_reports_no_physical_area() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    result = cli.track(movie.frames, axes="TYX", roi=(40, 40, 120, 120))
    assert result.summary["analysis_region"]["area_px2"] == 6400.0
    assert result.summary["analysis_region"]["area_um2"] is None
    flag = next(f for f in result.flags if f.code == "roi_restricted")
    assert "µm" not in flag.message
    assert "comet ending" not in flag.message  # no dynamics, so no censoring claim


def test_a_region_that_excludes_every_detection_says_so(easy_movie: Movie) -> None:
    # A corner square inside the detector's edge margin holds no detection.
    result = cli.track(easy_movie, roi=(0, 0, 2, 2))
    assert result.summary["n_detections"] == 0
    flag = next(f for f in result.flags if f.code == "no_detections")
    assert flag.message.split(". ", 1)[1].startswith("None of the")
    assert "lay inside the region" in flag.message
    assert "threshold" not in flag.message
    few = next(f for f in result.flags if f.code == "few_tracks")
    assert "no detection inside the region" in few.message
    assert "lay inside the region of interest" in result.qc["verdict"]
    assert "Fix the region first" in result.qc["verdict"]


def test_a_region_outside_the_field_is_refused(easy_movie: Movie) -> None:
    with pytest.raises(ValueError, match="roi lies entirely outside this 160 x 160 px movie"):
        cli.track(easy_movie, roi=(200, 200, 300, 300))


def test_region_and_external_detections_compose(
    easy_movie: Movie, easy_run: mtrack.Result
) -> None:
    roi = [(20, 20, 80, 150), [(90, 20), (150, 20), (150, 150)]]
    builtin = cli.track(easy_movie, roi=roi)
    replay = _replay(easy_movie, easy_run.detections, roi=roi)
    _assert_same_science(builtin, replay)
    assert replay.params["roi"] == builtin.params["roi"]


def test_region_run_is_deterministic(easy_movie: Movie) -> None:
    first = cli.track(easy_movie, roi=[(30, 30), (30, 130), (130, 80)])
    second = cli.track(easy_movie, roi=[(30, 30), (30, 130), (130, 80)])
    assert _comparable_document(first) == _comparable_document(second)


def test_region_result_round_trips_and_feeds_the_writers(
    tmp_path: Path, easy_movie: Movie
) -> None:
    result = cli.track(easy_movie, roi=(30, 30, 130, 130), keep_movie=True)
    path = mtrack.write_result(result, tmp_path / "roi.result.json")
    restored = mtrack.read_result(path)
    assert restored.summary["analysis_region"] == json.loads(
        json.dumps(result_to_dict(result)["summary"]["analysis_region"])
    )
    flags_before = [(f.level, f.code, f.message) for f in restored.flags]
    reassessed = qc.assess(restored)
    assert [(f.level, f.code, f.message) for f in restored.flags] == flags_before
    assert reassessed["analysis_region"]["fraction_of_field"] == result.qc[
        "analysis_region"
    ]["fraction_of_field"]
    csvs = mtrack.write_csv(result, tmp_path / "roi")
    assert {p.name for p in csvs} >= {"roi_tracks.csv", "roi_points.csv"}
    from mtrack import viewer

    bundle_path, n_bytes = viewer.write_bundle(result, tmp_path / "roi.bundle.json", movie=result.movie)
    bundle = json.loads(Path(bundle_path).read_text())
    assert n_bytes > 0
    assert bundle["result"]["summary"]["analysis_region"]["fraction_of_field"] == pytest.approx(
        result.summary["analysis_region"]["fraction_of_field"]
    )


def test_compute_summary_censors_region_exits_and_their_exposure() -> None:
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    roi = (40, 40, 120, 120)
    result = cli.track(movie, roi=roi)
    args = (result.points, result.track_stats, result.segments, result.calib)
    common = dict(comet_mode=True, n_frames=movie.n_frames, shape_yx=movie.shape_yx)
    with_region = dynamics.compute_summary(*args, **common, analysis_region=result.params["roi"])
    naive = dynamics.compute_summary(*args, **common)
    cat = with_region["dynamics"]["catastrophe"]
    assert with_region["catastrophe_freq_per_min"] == result.summary["catastrophe_freq_per_min"]
    assert cat["terminations"]["region_boundary"] > 0
    band = with_region["dynamics"]["time_growth_region_boundary_band_min"]
    assert band > 0
    assert with_region["dynamics"]["time_growth_for_fcat_min"] == pytest.approx(
        with_region["dynamics"]["time_growth_min"] - band
    )
    assert cat["n_events_upper"] == naive["dynamics"]["catastrophe"]["n_events_upper"] - (
        cat["terminations"]["region_boundary"]
    )
    assert "region_boundary_rule" in cat and "region_boundary_rule" not in naive["dynamics"]["catastrophe"]
    assert "analysis_region" in with_region and "analysis_region" not in naive


# --------------------------------------------------------------------------
# region versus whole field, against ground truth
# --------------------------------------------------------------------------


def _true_interior_rate(truth: Any, movie: Movie, region: AnalysisRegion | None) -> tuple[int, float]:
    """Ground-truth comet endings and growth minutes inside ``region``.

    An ending counts when the episode stops before the last frame, away from
    the field edge, at a point inside the region; growth time counts frame
    intervals whose two ends are both inside. This is the in-region rate an
    unbiased region estimator should recover.
    """
    height, width = movie.shape_yx
    n_events, frames = 0, 0
    for _tid, episode in truth.points.sort_values("frame").groupby("track_id"):
        y = episode["y_px"].to_numpy(float)
        x = episode["x_px"].to_numpy(float)
        f = episode["frame"].to_numpy(int)
        inside = np.ones(len(f), bool) if region is None else region.contains(y, x)
        frames += int((inside[:-1] & inside[1:] & (np.diff(f) == 1)).sum())
        at_edge = y[-1] <= 5 or x[-1] <= 5 or y[-1] >= height - 6 or x[-1] >= width - 6
        if f[-1] < movie.n_frames - 1 and not at_edge and inside[-1]:
            n_events += 1
    return n_events, frames * movie.calib.frame_interval_s / 60.0


def test_a_comet_leaving_the_region_is_not_a_comet_ending() -> None:
    """Region estimates match in-region truth; charging exits as events would not.

    Two presets, two seeds each, 80 frames, a central half-width region. The
    whole-field run's border-excluded estimate is the reference accuracy of
    the same tracker on the same movies; the region estimate may not read
    higher than it does, and growth-rate medians must agree within sampling.
    The counterfactual that ignores the region boundary shows the check has
    the power to fail. Measured when written (estimate / in-region truth, mean
    of four movies): whole field 1.08, region 0.85 (pooled 0.86), boundary
    ignored 1.62; largest growth-median shift 0.16 of the whole-field IQR. The
    region reads somewhat low because a comet entering the region late is
    truncated and, below the 5-frame minimum, dropped with its ending.
    """
    ratios: dict[str, list[float]] = {"whole": [], "region": [], "naive": []}
    growth_shift: list[float] = []
    totals = {"region_events": 0, "region_minutes": 0.0, "est_events": 0, "est_minutes": 0.0}
    for preset in ("realistic_tirf", "crowded"):
        for seed in (31, 32):
            movie, truth = synth.simulate_preset(preset, seed=seed, n_frames=80)
            height, width = movie.shape_yx
            roi = (height * 0.25, width * 0.25, height * 0.75, width * 0.75)
            region = AnalysisRegion.from_spec(roi)
            whole = cli.track(movie)
            part = cli.track(movie, roi=roi)
            n_whole, t_whole = _true_interior_rate(truth, movie, None)
            n_region, t_region = _true_interior_rate(truth, movie, region)
            true_whole, true_region = n_whole / t_whole, n_region / t_region
            ratios["whole"].append(
                whole.summary["catastrophe_freq_per_min"]["excluding_border_terminations"]
                / true_whole
            )
            ratios["region"].append(part.summary["catastrophe_freq_per_min"]["upper"] / true_region)
            naive = dynamics.compute_summary(
                part.points, part.track_stats, part.segments, part.calib,
                comet_mode=True, n_frames=movie.n_frames, shape_yx=movie.shape_yx,
            )
            ratios["naive"].append(naive["catastrophe_freq_per_min"]["upper"] / true_region)
            growth_whole = whole.summary["growth_rate_um_min"]
            growth_part = part.summary["growth_rate_um_min"]
            growth_shift.append(
                abs(growth_part["median"] - growth_whole["median"])
                / (growth_whole["iqr"][1] - growth_whole["iqr"][0])
            )
            cat = part.summary["dynamics"]["catastrophe"]
            totals["est_events"] += cat["n_events_upper"]
            totals["est_minutes"] += cat["growth_time_min"]
            totals["region_events"] += n_region
            totals["region_minutes"] += t_region
    mean = {key: float(np.mean(values)) for key, values in ratios.items()}
    # Not inflated by the boundary: no higher than the whole-field estimator.
    assert mean["region"] <= mean["whole"] * 1.05, mean
    # Not collapsed either. The left-truncated rate (SCIENCE §2.8) reads high
    # on these presets: their catastrophe clock ages (gamma, shape 3) and the
    # tracker adds endings. Mean ratios to truth on these four movies: whole
    # 1.53, region 1.25, boundary ignored 2.11.
    assert 0.6 <= mean["region"] <= 1.45, mean
    # Ignoring the boundary charges every exit as an event.
    assert mean["naive"] >= 1.4 * mean["region"], mean
    pooled_estimate = totals["est_events"] / totals["est_minutes"]
    pooled_truth = totals["region_events"] / totals["region_minutes"]
    assert 0.6 <= pooled_estimate / pooled_truth <= 1.15, (pooled_estimate, pooled_truth)
    # Growth-rate medians agree within a fraction of the whole-field IQR.
    assert max(growth_shift) < 0.5, growth_shift


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def movie_and_table(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    directory = tmp_path_factory.mktemp("cli")
    movie, _truth = synth.simulate_preset("easy", n_frames=20)
    movie_path = synth.write_movie(movie, directory / "easy.tif")
    table = directory / "spots.csv"
    cli.track(str(movie_path)).detections.to_csv(table, index=False)
    return Path(movie_path), table


def test_cli_links_a_detection_file_with_provenance(
    tmp_path: Path, movie_and_table: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    movie_path, table = movie_and_table
    out = tmp_path / "ext.json"
    code = cli.main([
        "track", str(movie_path), "--detections", str(table),
        "--detector-name", "trackmate-log", "--detector-version", "7.11.1",
        "--detector-checkpoint", "radius=3", "--roi", "20,20;140,140",
        "--roi", "0,150;0,159;9,159", "-o", str(out),
    ])
    assert code == 0
    printed = capsys.readouterr().out
    assert printed.splitlines()[1] == "Spots from trackmate-log, not mtrack's detector."  # the default short reply
    assert "Region: 2 shape(s)" in printed
    result = mtrack.read_result(out)
    detect = result.params["detect"]
    assert detect["detector"] == {
        "name": "trackmate-log", "version": "7.11.1", "checkpoint": "radius=3",
    }
    assert detect["detections_file"]["sha256"] == hashlib.sha256(table.read_bytes()).hexdigest()
    assert result.params["roi"]["shapes"] == ["rectangle", "polygon"]


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--detector-name", "x"], "--detector-name describes --detections"),
        (["--detector-version", "1", "--detector-checkpoint", "c"],
         "--detector-version, --detector-checkpoint describe --detections"),
        (["--detections", "{table}"], "--detections needs --detector-name"),
        (["--detections", "{table}", "--detector-name", "x", "--method", "dog"],
         "method='dog' selects mtrack's own detector"),
        (["--detections", "{table}", "--detector-name", "x", "--threshold-snr", "5"],
         "threshold_snr configures"),
        (["--roi", "10,10"], "--roi needs two corners"),
        (["--roi", "10,10;a,5"], "--roi vertex 2 must contain numbers"),
        (["--roi", "50,50;10,10"], "needs y0 < y1 and x0 < x1"),
        (["--roi", "0,0;10,10;0,10;10,0"], "crosses or touches itself"),
    ],
)
def test_cli_refusals_exit_2_with_a_message(
    movie_and_table: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
    message: str,
) -> None:
    movie_path, table = movie_and_table
    argv = ["track", str(movie_path)] + [arg.format(table=table) for arg in extra]
    assert cli.main(argv) == 2
    error = capsys.readouterr().err
    assert message in error
    assert "Traceback" not in error


def test_cli_refuses_an_output_that_would_overwrite_the_detections(
    movie_and_table: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    movie_path, table = movie_and_table
    copy = tmp_path / "spots.csv"
    copy.write_bytes(table.read_bytes())
    code = cli.main([
        "track", str(movie_path), "--detections", str(copy), "--detector-name", "x",
        "-o", str(copy),
    ])
    assert code == 2
    assert "detections input" in capsys.readouterr().err
    assert copy.read_bytes() == table.read_bytes()


def test_cli_forwards_none_for_absent_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class Stop(Exception):
        pass

    def capture(_source: Any, **kwargs: Any) -> Any:
        captured.update(kwargs)
        raise Stop

    monkeypatch.setattr(cli, "track", capture)
    with pytest.raises(Stop):
        cli.main(["track", "movie.npy"])
    assert captured["detections"] is None
    assert captured["detector"] is None
    assert captured["roi"] is None
    assert captured["method"] == cli.DEFAULT_METHOD


# --------------------------------------------------------------------------
# flag registry
# --------------------------------------------------------------------------


def test_new_flag_codes_are_registered_at_the_levels_emitted() -> None:
    assert QC_FLAG_LEVELS["roi_restricted"] == "info"
    assert QC_FLAG_LEVELS["detection_quality_unassessed"] == "warn"
    assert {"roi_restricted", "detection_quality_unassessed"} <= qc.QC_FLAG_CODES
    with pytest.raises(ValueError, match="contract requires"):
        mtrack.Flag("warn", "roi_restricted", "x")
    with pytest.raises(ValueError, match="contract requires"):
        mtrack.Flag("info", "detection_quality_unassessed", "x")

"""Exact membership ground truth for the model-neutral segmentation bridge."""
from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack.events import polygon_mask
from mtrack.imagej import Roi, roi_polygon
from mtrack.regions import RegionLabels, assign_regions, labels_from_masks, load_region_labels
from mtrack.types import Calibration, Result, SourceMeta


MARK_AREA_CASES = json.loads(
    (Path(__file__).resolve().parents[2] / "viewer/fixtures/marks-area-edges.json")
    .read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", MARK_AREA_CASES, ids=lambda case: case["name"])
def test_shared_viewer_area_edges(case):
    vertices = tuple(map(tuple, case["points_yx"]))
    if case["shape"] == "oval":
        vertices = roi_polygon(Roi("oval", vertices))
    expected = np.array([[v == "1" for v in row] for row in case["mask"]])
    if case["shape"] == "rectangle":
        # A Fiji rectangle traces pixel edges. Shift those edges by half a
        # pixel before checking its raster with the polygon sampler.
        x, y, width, height = case["macro_rectangle"]
        vertices = roi_polygon(Roi("rectangle", ((y - .5, x - .5),
                                                  (y + height - .5, x + width - .5))))
        yy, xx = np.indices(expected.shape)
        x0, x1 = min(p[1] for p in case["points_yx"]), max(p[1] for p in case["points_yx"])
        y0, y1 = min(p[0] for p in case["points_yx"]), max(p[0] for p in case["points_yx"])
        np.testing.assert_array_equal((y0 <= yy) & (yy <= y1) & (x0 <= xx) & (xx <= x1), expected)
    np.testing.assert_array_equal(polygon_mask(vertices, *expected.shape), expected)
    np.testing.assert_array_equal(polygon_mask(vertices[::-1], *expected.shape), expected)


def result_with_points(rows, *, calibrated=True):
    points = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px", "gap"])
    points[["y_px", "x_px"]] = points[["y_px", "x_px"]].astype(float)
    points["det_id"] = [(-1 if gap else i) for i, gap in enumerate(points["gap"])]
    return Result(source=SourceMeta(n_frames=3, height_px=8, width_px=10),
                  calib=Calibration(source="user" if calibrated else "assumed"), points=points)


def two_regions():
    labels = np.zeros((8, 10), dtype=np.uint16)
    labels[1:7, 1:4] = 1
    labels[1:7, 6:9] = 2
    return labels


def measured_result(*, calibrated=True):
    result = result_with_points([
        (0, 0, 3, 2, False), (0, 1, 3, 2.2, False),  # stable 1
        (1, 0, 3, 7, False), (1, 1, 4, 7, False),  # stable 2
        (2, 0, 3, 2, False), (2, 1, 3, 7, False),  # crosses
        (3, 0, 3, 2, False), (3, 1, 3, 5, False),  # inside + outside
        (4, 0, 0, 0, False),                         # outside
        (5, 0, 2, 2, True),                          # no observations
        (6, 0, 2, 2, False), (6, 1, 2, 3, True), (6, 2, 3, 2, False),
    ], calibrated=calibrated)
    result.track_stats = pd.DataFrame([
        {"track_id": tid, "start_frame": 0, "end_frame": 2 if tid == 6 else 1, "n_points": 2,
         "n_gaps": 1 if tid == 6 else 0, "mean_speed_um_min": speed} for tid, speed in
        [(0, 10.), (1, 20.), (2, 1000.), (3, 2000.), (6, 30.)]
    ])
    result.segments = pd.DataFrame([
        {"track_id": tid, "segment_index": 0, "kind": "growth", "start_frame": 0,
         "end_frame": 1, "speed_um_min": speed, "duration_s": 1., "length_um": speed/60.,
         "r2": 1.} for tid, speed in [(0, 12.), (1, 22.), (2, 1000.), (3, 2000.), (6, 32.)]
    ])
    return result


def test_known_membership_and_region_safe_existing_measurements():
    report = assign_regions(measured_result(), two_regions(), names={1: "Cell A", 2: "Cell B"})
    assert report["schema"] == "mtrack.regions.v1"
    assert [t["status"] for t in report["tracks"]] == [
        "stable", "stable", "crossing", "mixed", "unassigned", "no_observations", "stable"]
    assert [p["region_id"] for p in report["points"]] == [1, 1, 2, 2, 1, 2, 1, None, None, 1, 1]
    assert report["summary"]["n_gap_points"] == 2
    assert report["summary"]["n_observed_points"] == 11
    assert report["summary"]["n_unassigned_points"] == 2
    a, b = report["regions"]
    assert a["name"] == "Cell A"
    assert a["touching_track_ids"] == [0, 2, 3, 6]
    assert a["measurement_track_ids"] == [0, 6]
    assert a["median_path_speed_um_min"] == 20.
    assert a["growth_rate_um_min"] == {"median": 22., "iqr": [17., 27.], "n": 2, "n_tracks_contributing": 2}
    assert b["measurement_track_ids"] == [1]
    assert b["median_path_speed_um_min"] == 20.
    assert b["growth_rate_um_min"]["median"] == 22.
    # The interpolated excursion to a boundary supplies no membership evidence.
    assert report["tracks"][-1]["n_boundary_points"] == 0


def test_qc_exclusion_retains_raw_measurements():
    result = measured_result()
    result.qc["path_speed_unreliable_track_ids"] = [6]
    a = assign_regions(result, two_regions())["regions"][0]
    assert a["raw_median_path_speed_um_min"] == 20.
    assert a["median_path_speed_um_min"] == 10.
    assert a["n_path_speed_tracks"] == 1
    assert a["n_path_speed_tracks_excluded"] == 1
    assert a["path_speed_qc_applied"] is True


def test_rejected_tracks_are_auditable_but_do_not_contribute():
    result = measured_result()
    result.track_stats["status"] = "unreviewed"
    result.track_stats.loc[result.track_stats.track_id == 6, "status"] = "rejected"
    report = assign_regions(result, two_regions())
    assert report["regions"][0]["stable_track_ids"] == [0, 6]
    assert report["regions"][0]["measurement_track_ids"] == [0]
    assert report["regions"][0]["growth_rate_um_min"]["median"] == 12.


def test_time_varying_labels_require_stable_identity_assertion():
    result = result_with_points([(0, 0, 3, 2, False), (0, 1, 3, 7, False)])
    labels = np.stack([two_regions()] * 3)
    labels[1, 1:7, 6:9] = 1
    with pytest.raises(ValueError, match="temporal_identity_confirmed"):
        assign_regions(result, labels)
    report = assign_regions(result, labels, temporal_identity_confirmed=True)
    assert report["tracks"][0]["stable_region_id"] == 1
    assert report["labels"]["axes"] == "TYX"
    assert report["labels"]["temporal_identity_confirmed"] is True


def test_binary_sam_records_preserve_overlap_and_do_not_choose_winner():
    first = np.zeros((8, 10), dtype=bool)
    second = first.copy()
    first[2:5, 1:5] = True
    second[2:5, 4:8] = True
    masks = [{"segmentation": first, "predicted_iou": .1},
             {"segmentation": second, "predicted_iou": .99}]
    labels = labels_from_masks(masks)
    assert labels.labels[3, 4] == 0
    assert labels.ambiguous[3, 4]
    assert labels.labels[3, 3] == 1
    assert labels.labels[3, 5] == 2
    result = result_with_points([(0, 0, 3, 3, False), (0, 1, 3, 4, False)])
    report = assign_regions(result, labels)
    assert report["points"][1]["membership"] == "ambiguous"
    assert report["points"][0]["boundary"] is True
    assert report["tracks"][0]["status"] == "mixed"
    assert report["summary"]["n_ambiguous_points"] == 1
    assert report["summary"]["n_outside_points"] == 0
    assert report["labels"]["n_ambiguous_pixels"] == 3
    assert report["regions"][0]["measurement_track_ids"] == []
    with pytest.raises(ValueError, match="overlapping"):
        labels_from_masks(masks, overlap="error")
    np.testing.assert_array_equal(labels_from_masks(np.stack([first, second])).labels, labels.labels)


def test_three_way_overlap_and_empty_masks():
    full = np.ones((8, 10), dtype=bool)
    labels = labels_from_masks([full, full, full])
    assert not labels.labels.any()
    assert labels.ambiguous.all()
    assert not labels_from_masks([], shape=(8, 10)).labels.any()
    assert labels_from_masks(np.empty((0, 8, 10), dtype=bool)).labels.shape == (8, 10)
    with pytest.raises(ValueError, match="shape"):
        labels_from_masks([])


def test_video_mask_stack_requires_identity_at_assignment():
    masks = np.zeros((2, 3, 8, 10), dtype=bool)
    masks[0, :, 1:7, 1:4] = True
    masks[1, :, 1:7, 6:9] = True
    labels = labels_from_masks(masks)
    with pytest.raises(ValueError, match="temporal_identity_confirmed"):
        assign_regions(measured_result(), labels)
    report = assign_regions(measured_result(), labels, temporal_identity_confirmed=True)
    assert report["tracks"][0]["stable_region_id"] == 1


def test_no_calibration_withholds_physical_metrics_but_keeps_membership():
    report = assign_regions(measured_result(calibrated=False), two_regions())
    a = report["regions"][0]
    assert a["measurement_track_ids"] == [0, 6]
    assert a["median_path_speed_um_min"] is None
    assert a["raw_median_path_speed_um_min"] is None
    assert a["growth_rate_um_min"] == {"median": None, "iqr": None, "n": 0, "n_tracks_contributing": 0}


@pytest.mark.parametrize("labels", [np.ones((8, 10), bool), np.ones((8, 10), float),
    np.full((8, 10), -1), np.full((8, 10), 2**53, dtype=np.uint64),
    np.ones((3, 8, 10, 1), dtype=int), np.ones((0, 10), dtype=int),
    np.ones((7, 10), dtype=int)])
def test_invalid_labels_rejected(labels):
    with pytest.raises(ValueError):
        assign_regions(measured_result(), labels)


@pytest.mark.parametrize("bad", [np.full((8, 10), np.nan), np.full((8, 10), 2),
    np.ones((8, 10), complex), np.ones((8,), bool), {"score": .9}])
def test_invalid_masks_rejected(bad):
    with pytest.raises(ValueError):
        labels_from_masks([bad])


def test_masks_mismatched_dimensions_and_ambiguity_rejected():
    with pytest.raises(ValueError, match="same shape"):
        labels_from_masks([np.ones((8, 10), bool), np.ones((7, 10), bool)])
    with pytest.raises(ValueError, match="shape"):
        labels_from_masks([np.ones((8, 10), bool)], shape=(7, 10))
    with pytest.raises(ValueError, match="label zero"):
        RegionLabels(two_regions(), ambiguous=two_regions() > 0)
    with pytest.raises(ValueError, match="boolean"):
        RegionLabels(two_regions(), ambiguous=np.zeros((8, 10)))
    with pytest.raises(ValueError, match="overlap"):
        labels_from_masks([], shape=(8, 10), overlap="first")


@pytest.mark.parametrize("field,value", [("frame", 3), ("y_px", 8), ("x_px", -0.01)])
def test_out_of_source_points_rejected_before_sampling(field, value):
    result = result_with_points([(0, 0, 2, 2, False)])
    result.points.loc[0, field] = value
    with pytest.raises(ValueError, match="outside"):
        assign_regions(result, two_regions())


def test_nearest_pixel_tie_and_source_edge_boundary():
    labels = np.ones((8, 10), dtype=np.uint8)
    labels[:, 3:] = 2
    result = result_with_points([(0, 0, 3.0, 2.5, False), (1, 0, 7.9, 9.9, False)])
    report = assign_regions(result, labels)
    assert report["points"][0]["sample_x_px"] == 3
    assert report["points"][0]["region_id"] == 2
    assert report["points"][0]["boundary"]
    assert report["points"][1]["sample_y_px"] == 7
    assert report["points"][1]["sample_x_px"] == 9
    assert report["points"][1]["boundary"]


def test_names_provenance_and_identity_validation():
    result = measured_result()
    for names in ({0: "outside"}, {3: "missing"}, {1: 12}, {True: "bool"}):
        with pytest.raises(ValueError):
            assign_regions(result, two_regions(), names=names)
    for provenance in ({"score": float("nan")}, {1: "bad key"}, {"array": np.arange(2)}):
        with pytest.raises(ValueError, match="provenance"):
            assign_regions(result, two_regions(), provenance=provenance)
    with pytest.raises(ValueError, match="boolean"):
        assign_regions(result, two_regions(), temporal_identity_confirmed=1)


def test_determinism_json_roundtrip_hash_and_no_input_mutation():
    result = measured_result()
    result.result_id = "unchanged_runtime_value"
    before = deepcopy(result)
    labels = two_regions()
    before_labels = labels.copy()
    provenance = {"layer": "cells", "model": "external", "reviewed": False}
    a = assign_regions(result, labels, provenance=provenance)
    result.points = result.points.sample(frac=1, random_state=3)
    b = assign_regions(result, labels.astype(">u8"), provenance=provenance)
    assert a == b
    assert json.loads(json.dumps(a, allow_nan=False)) == a
    assert result.result_id == before.result_id
    pd.testing.assert_frame_equal(result.points.sort_index(), before.points)
    pd.testing.assert_frame_equal(result.track_stats, before.track_stats)
    pd.testing.assert_frame_equal(result.segments, before.segments)
    assert result.params == before.params and result.qc == before.qc and result.summary == before.summary
    np.testing.assert_array_equal(labels, before_labels)
    provenance["layer"] = "later mutation"
    assert a["provenance"]["layer"] == "cells"
    changed = labels.copy()
    changed[0, 0] = 1
    assert assign_regions(result, changed)["labels"]["sha256"] != a["labels"]["sha256"]
    ambiguous = RegionLabels(labels, ambiguous=np.zeros(labels.shape, bool))
    ambiguous_bitmap = np.zeros(labels.shape, bool)
    ambiguous_bitmap[0, 0] = True
    altered = RegionLabels(labels, ambiguous=ambiguous_bitmap)
    assert assign_regions(result, ambiguous)["labels"]["sha256"] != assign_regions(result, altered)["labels"]["sha256"]


def test_empty_result_is_valid_with_source_dimensions():
    result = Result(source=SourceMeta(n_frames=3, height_px=8, width_px=10))
    report = assign_regions(result, two_regions())
    assert report["summary"]["n_points"] == 0
    assert report["tracks"] == report["points"] == []
    assert len(report["regions"]) == 2


def test_npy_and_tiff_label_loading(tmp_path):
    import tifffile
    labels = two_regions()
    np.save(tmp_path / "labels.npy", labels)
    tifffile.imwrite(tmp_path / "labels.tif", labels)
    np.testing.assert_array_equal(load_region_labels(tmp_path / "labels.npy"), labels)
    np.testing.assert_array_equal(load_region_labels(tmp_path / "labels.tif"), labels)
    with pytest.raises(ValueError, match=".npy"):
        load_region_labels(tmp_path / "labels.json")
    np.save(tmp_path / "objects.npy", np.array([{}], dtype=object))
    with pytest.raises(ValueError):
        load_region_labels(tmp_path / "objects.npy")


def test_public_exports_are_lazy_and_available():
    assert mtrack.assign_regions is assign_regions
    assert mtrack.RegionLabels is RegionLabels
    assert mtrack.SCHEMA_REGIONS == "mtrack.regions.v1"

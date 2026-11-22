"""A TYX regions report names the source frame each label plane maps to.

Under ``frame_range=(10, 19, 3)`` label plane k is source frame 10 + 3k; the
report must record that mapping.
"""
import numpy as np
import pandas as pd

from mtrack.regions import assign_regions
from mtrack.types import Calibration, Result, SourceMeta


def _result(load):
    points = pd.DataFrame([(0, 0, 3.0, 2.0, False), (0, 1, 3.0, 2.2, False)],
                          columns=["track_id", "frame", "y_px", "x_px", "gap"])
    points["det_id"] = [0, 1]
    return Result(source=SourceMeta(n_frames=3, height_px=8, width_px=10),
                  calib=Calibration(source="user"), points=points, params={"load": load})


def _labels():
    labels = np.zeros((8, 10), dtype=np.uint16)
    labels[1:7, 1:4] = 1
    return labels


def test_tyx_report_maps_each_plane_to_its_source_frame():
    load = {"frame_range": [10, 19, 3], "source_n_frames": 40, "source_frame_indices": [10, 13, 16]}
    report = assign_regions(_result(load), np.stack([_labels()] * 3), temporal_identity_confirmed=True)
    assert report["labels"]["plane_source_frames"] == [10, 13, 16]
    assert report["labels"]["source_frame_range"] == [10, 19, 3]


def test_yx_report_has_no_plane_mapping_but_keeps_the_frame_range():
    load = {"frame_range": [10, 19, 3], "source_n_frames": 40, "source_frame_indices": [10, 13, 16]}
    report = assign_regions(_result(load), _labels())
    assert report["labels"]["plane_source_frames"] is None
    assert report["labels"]["source_frame_range"] == [10, 19, 3]

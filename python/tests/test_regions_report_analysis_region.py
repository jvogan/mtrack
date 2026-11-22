"""A regions report on a region-restricted result records the analysed area.

Tracking with an ROI analyses part of the field. A label region outside the ROI
then has no observed points because it was never analysed, and the report must
say so instead of reading as an empty region.
"""
import numpy as np
import pandas as pd

from mtrack.regions import assign_regions
from mtrack.types import AnalysisRegion, Calibration, Result, SourceMeta


def _result(params):
    points = pd.DataFrame([(0, 0, 3.0, 2.0, False), (0, 1, 3.0, 2.2, False)],
                          columns=["track_id", "frame", "y_px", "x_px", "gap"])
    points["det_id"] = [0, 1]
    return Result(source=SourceMeta(n_frames=3, height_px=8, width_px=10),
                  calib=Calibration(source="user"), points=points, params=params)


def _labels():
    labels = np.zeros((8, 10), dtype=np.uint16)
    labels[1:7, 1:4] = 1   # inside the ROI below
    labels[1:7, 6:9] = 2   # wholly outside it
    return labels


def test_report_records_the_roi_and_each_regions_share_of_it():
    roi = AnalysisRegion.from_spec((0, 0, 7, 4))
    result = _result({"roi": roi.to_record()})
    result.summary["analysis_region"] = roi.summary_block((8, 10))
    report = assign_regions(result, _labels())
    assert report["analysis_region"]["roi"] == roi.to_record()
    assert report["analysis_region"]["fraction_of_field"] == result.summary["analysis_region"]["fraction_of_field"]
    share = {r["region_id"]: r["fraction_in_analysis_region"] for r in report["regions"]}
    assert share == {1: 1.0, 2: 0.0}
    assert any("not analysed" in line for line in report["limitations"])


def test_report_on_a_whole_field_result_records_no_roi():
    report = assign_regions(_result({}), _labels())
    assert report["analysis_region"] is None
    assert [r["fraction_in_analysis_region"] for r in report["regions"]] == [1.0, 1.0]
    assert not any("not analysed" in line for line in report["limitations"])

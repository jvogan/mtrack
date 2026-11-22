"""The regions command names the real cause when a result has no source file.

``mtrack synth`` tracks an in-memory array, so its result records no file and no
Z reduction. The refusal must say that, not that the result is old.
"""
import pandas as pd
import pytest

from mtrack.regions import _movie_for_result
from mtrack.types import Calibration, Result, SourceMeta


def _result(**source):
    points = pd.DataFrame(columns=["track_id", "frame", "y_px", "x_px", "gap", "det_id"])
    return Result(source=SourceMeta(n_frames=3, height_px=8, width_px=10, **source),
                  calib=Calibration(source="user"), points=points)


def test_in_memory_result_is_refused_for_having_no_source_file(tmp_path):
    with pytest.raises(ValueError, match="in-memory array") as caught:
        _movie_for_result(tmp_path / "movie.tif", _result())
    assert "predates" not in str(caught.value)
    assert "mtrack track" in str(caught.value)


def test_file_result_without_z_provenance_is_still_called_old(tmp_path):
    with pytest.raises(ValueError, match="predates Z-reduction provenance"):
        _movie_for_result(tmp_path / "movie.tif", _result(filename="movie.tif"))

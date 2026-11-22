"""Supplied detections the writer would refuse are refused by ``track()``.

Before, a centroid in [-0.5, 0), half a tip pair, a tip far from its centroid
or a bad comet width passed ``track()``; ``write_result`` then refused the
result, so the command line exited 2 after the whole run and wrote no file.
Each case must now fail at the door with a message that names the row and the
cause, and an edge row the writer accepts must still pass.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import synth
from mtrack.io import result_to_dict


@pytest.fixture(scope="module")
def movie_and_table() -> tuple[object, pd.DataFrame]:
    preset = dataclasses.replace(synth.PRESETS["easy"], n_frames=12, seed=1)
    movie, truth = synth.simulate(preset)
    table = truth.points[["frame", "y_px", "x_px"]].copy().reset_index(drop=True)
    return movie, table


def _with(table: pd.DataFrame, **columns: object) -> pd.DataFrame:
    out = table.copy()
    for name, value in columns.items():
        out[name] = value
    return out


def _cases(table: pd.DataFrame, width: int) -> list[tuple[str, pd.DataFrame, str]]:
    cases = []
    t = table.copy(); t.loc[0, "y_px"] = -0.25
    cases.append(("y below first pixel centre", t, r"row 0 has y_px outside"))
    t = table.copy(); t.loc[0, "x_px"] = -0.5
    cases.append(("x at the image edge", t, r"row 0 has x_px outside"))
    t = _with(table, tip_y_px=table["y_px"], tip_x_px=table["x_px"] + 1.0)
    t.loc[0, "tip_x_px"] = np.nan
    cases.append(("half a tip pair", t, r"row 0 has tip_y_px but no tip_x_px"))
    t = _with(table, tip_y_px=table["y_px"], tip_x_px=table["x_px"] + 1.0)
    t.loc[0, "tip_y_px"] = t.loc[0, "y_px"] + 100.0
    cases.append(("tip far from centroid", t, r"row 0 places its tip more than 64 px from its centroid"))
    t = _with(table, tip_y_px=table["y_px"], tip_x_px=table["x_px"] + 1.0)
    t.loc[0, "tip_x_px"] = width + 70.0
    cases.append(("tip far outside image", t, r"row 0 has tip_x_px more than 64 px outside"))
    t = _with(table, comet_halfmax_extent_px=3.0)
    t.loc[0, "comet_halfmax_extent_px"] = -1.0
    cases.append(("negative width", t, r"row 0 has negative comet_halfmax_extent_px; a comet width"))
    t = _with(table, comet_length_px=3.0, comet_halfmax_extent_px=3.0)
    t.loc[0, "comet_halfmax_extent_px"] = 4.0
    cases.append(("length differs from extent", t,
                  r"row 0 has different comet_length_px and comet_halfmax_extent_px"))
    t = _with(table, tip_direction_asymmetry=0.5)
    t.loc[0, "tip_direction_asymmetry"] = 1.5
    cases.append(("asymmetry above 1", t, r"row 0 has tip_direction_asymmetry outside 0 to 1"))
    return cases


CASE_IDS = [
    "y below first pixel centre", "x at the image edge", "half a tip pair",
    "tip far from centroid", "tip far outside image", "negative width",
    "length differs from extent", "asymmetry above 1",
]


@pytest.mark.parametrize("case", CASE_IDS)
def test_track_refuses_what_the_writer_would_refuse(
    movie_and_table: tuple[object, pd.DataFrame], case: str
) -> None:
    movie, table = movie_and_table
    width = int(np.asarray(movie.frames).shape[-1])
    cases = {name: (t, message) for name, t, message in _cases(table, width)}
    bad, message = cases[case]
    with pytest.raises(ValueError, match=message):
        mtrack.track(movie, detections=bad, detector={"name": "truth"},
                     run_dynamics=False, compute_hash=False)


def test_edge_rows_the_writer_accepts_still_pass(
    movie_and_table: tuple[object, pd.DataFrame], tmp_path: Path
) -> None:
    movie, table = movie_and_table
    height, width = np.asarray(movie.frames).shape[-2:]
    edge = table.copy()
    edge.loc[0, ["y_px", "x_px"]] = [0.0, width - 0.5]
    edge.loc[1, ["y_px", "x_px"]] = [height - 0.5, 0.0]
    edge["tip_y_px"] = edge["y_px"]
    edge["tip_x_px"] = edge["x_px"] + 1.0
    edge["comet_length_px"] = 3.0
    edge["comet_halfmax_extent_px"] = 3.0
    result = mtrack.track(movie, detections=edge, detector={"name": "truth"},
                          run_dynamics=False, compute_hash=False)
    result_to_dict(result)
    assert result.params["detect"]["coordinate_convention"].endswith(
        "y in [0, H-0.5], x in [0, W-0.5]"
    )
    path = mtrack.write_result(result, tmp_path / "edge.result.json")
    assert Path(path).exists()

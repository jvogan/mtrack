"""A refused detections table is described by column and row, never by a cell.

The connector returns the tail of this process's stderr to the assistant, so a
cell repeated in an error leaves the machine with the reply. Each case puts a
sentinel in the cell a check refuses and requires that the error names the
column and the 0-based row but not the sentinel. The missing-column message
names the missing columns and how many columns the table has, and names a
found column only when it is one of mtrack's own field names: in a headerless
CSV the "header" is the first row of data, which can hold a secret.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import tifffile

from mtrack import cli
from mtrack.cli import _bind_external_detections

SECRET = "LOCALSECRET42"


def _movie(tmp_path: Path) -> Path:
    path = tmp_path / "movie.tif"
    tifffile.imwrite(path, np.zeros((4, 16, 16), np.uint16))
    return path


def _track(tmp_path: Path, csv_bytes: bytes, capsys: pytest.CaptureFixture[str]) -> str:
    table = tmp_path / "detections.csv"
    table.write_bytes(csv_bytes)
    code = cli.main([
        "track", str(_movie(tmp_path)), "--axes", "TYX",
        "--detections", str(table), "--detector-name", "probe",
        "-o", str(tmp_path / "out.json"),
    ])
    captured = capsys.readouterr()
    assert code == 2, captured
    assert not (tmp_path / "out.json").exists()
    return captured.out + captured.err


def test_a_text_cell_is_named_by_column_and_row_through_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = _track(tmp_path, f"frame,y_px,x_px\n0,{SECRET},3\n".encode(), capsys)
    assert SECRET not in printed
    assert "detections column 'y_px' must hold numbers; row 0" in printed


def test_a_csv_parse_failure_gives_a_fixed_sentence_not_pandas_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # pandas' UnicodeDecodeError repeats the offending byte and its offset.
    printed = _track(tmp_path, b"frame,y_px,x_px\n0,\xff" + SECRET.encode() + b",3\n", capsys)
    assert "0xff" not in printed and "position" not in printed
    assert SECRET not in printed
    assert "could not be read as CSV (save it as UTF-8); check quoting" in printed

    printed = _track(tmp_path, f"frame,y_px,x_px\n0,1,2\n0,1,2,{SECRET}\n".encode(), capsys)
    assert "C error" not in printed and "Expected 3 fields" not in printed
    assert "could not be read as CSV; check quoting, encoding and the number" in printed


def test_missing_columns_name_the_count_not_the_header(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = _track(tmp_path, b"FRAME,POSITION_Y,POSITION_X\n0,1,2\n", capsys)
    # FRAME is read as frame; the one-line refusal names the missing roles
    # in mtrack's own words, never a header cell.
    assert "has no y or x column" in printed
    assert "'FRAME'" not in printed
    assert "POSITION_Y" not in printed and "POSITION_X" not in printed


def test_a_headerless_table_does_not_leave_through_the_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A credentials file named as detections: no line of it is printed.
    printed = _track(
        tmp_path, f"AKIA{SECRET},wJalr{SECRET}KEY\n1,2\n".encode(), capsys
    )
    assert SECRET not in printed
    assert "has no frame, y or x column" in printed


def test_a_known_column_name_is_still_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = _track(tmp_path, f"frame,{SECRET}\n0,1\n".encode(), capsys)
    # frame is found, so only y and x are asked for.
    assert "has no y or x column" in printed
    assert SECRET not in printed


def _bind(table: pd.DataFrame, *, shape=(16, 16), n_frames=4, analysed=None) -> None:
    _bind_external_detections(
        table,
        shape_yx=shape,
        source_n_frames=n_frames,
        analysed_source_frames=list(range(n_frames)) if analysed is None else analysed,
    )


def _rows(**columns: list) -> pd.DataFrame:
    base = {"frame": [0, 1], "y_px": [2.0, 3.0], "x_px": [4.0, 5.0]}
    base.update(columns)
    return pd.DataFrame(base)


_CROWD = pd.DataFrame({
    "frame": [4242] * 65,
    "y_px": [float(i // 13) for i in range(65)],
    "x_px": [float(i % 13) for i in range(65)],
})

# (case, table, binder keywords, text the error must keep, cell text it must not repeat)
CASES = [
    ("text in an optional column", _rows(snr=[SECRET, "1"]), {},
     "column 'snr' must hold numbers; row 0", SECRET),
    ("fractional frame", _rows(frame=[0, 4242.125]), {},
     "column 'frame' must hold whole numbers; row 1 has a fractional value", "4242"),
    ("negative frame", _rows(frame=[0, -4242]), {},
     "column 'frame' must be a whole number from 0 to", "4242"),
    ("frame past the end", _rows(frame=[0, 4242]), {},
     "row 1 has a frame past the end of the movie, which has 4 frames", "4242"),
    ("frame outside the selection", _rows(frame=[0, 4242]),
     {"n_frames": 5000, "analysed": [0, 1]},
     "1 detection row(s), the first of them row 1, lie on source frames", "4242"),
    ("y outside the movie", _rows(y_px=[2.0, 4242.25]), {},
     "row 1 has y_px outside this 16 x 16 px movie (accepted y_px range 0 to 15.5", "4242"),
    ("repeated det_id", _rows(det_id=[4242, 4242]), {},
     "row 1 repeats the det_id of row 0", "4242"),
    ("repeated position", _rows(frame=[0, 0], y_px=[2.4242, 2.4242], x_px=[3.0, 3.0]), {},
     "row 1 repeats the frame, y_px and x_px of row 0", "4242"),
    ("tip outside the movie", _rows(tip_y_px=[2.0, 3.0], tip_x_px=[4.0, 4242.25]), {},
     "row 1 has tip_x_px more than 16 px outside this 16 x 16 px movie", "4242"),
    ("tip far from its centroid",
     _rows(tip_y_px=[2.0, 3.0], tip_x_px=[4.0, 111.4242]), {"shape": (512, 512)},
     "row 1 places its tip more than 64 px from its centroid", "106.4"),
    ("negative comet width", _rows(comet_halfmax_extent_px=[1.0, -4242.5]), {},
     "row 1 has negative comet_halfmax_extent_px", "4242"),
    ("legacy width disagrees",
     _rows(comet_length_px=[1.0, 4242.0], comet_halfmax_extent_px=[1.0, 4243.0]), {},
     "row 1 has different comet_length_px and comet_halfmax_extent_px", "424"),
    ("asymmetry above one", _rows(tip_direction_asymmetry=[0.5, 4242.5]), {},
     "row 1 has tip_direction_asymmetry outside 0 to 1", "4242"),
    ("too many rows on one frame", _CROWD, {"n_frames": 5000},
     "has 65 rows on one frame (the frame of row 0); more than 64", "4242"),
]


@pytest.mark.parametrize(
    "table, keywords, kept, secret",
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_binder_errors_keep_column_and_row_but_not_the_cell(
    table: pd.DataFrame, keywords: dict, kept: str, secret: str
) -> None:
    with pytest.raises(ValueError) as caught:
        _bind(table, **keywords)
    message = str(caught.value)
    assert kept in message
    assert secret not in message

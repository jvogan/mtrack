"""Reading a supplied detections CSV: one pass, an honest ceiling, a raw header.

These call the reader and binder directly, so no movie is tracked.
"""
from __future__ import annotations

import hashlib
import io as stdlib_io
import os
import tracemalloc
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mtrack import cli
from mtrack.types import COMET_MEASUREMENT_COLUMNS, DETECTION_COLUMNS


def _full_width_table(n: int) -> pd.DataFrame:
    """Every column mtrack's detectors write, each value as wide as it gets.

    Frame numbers have four digits and det_id seven, as at the 5,000,000-row
    limit; every float carries its full round-trip precision.
    """
    rng = np.random.default_rng(0)
    table = pd.DataFrame({
        "frame": rng.integers(9000, 10000, n),
        "det_id": np.arange(4_990_000, 4_990_000 + n),
        "y_px": rng.uniform(1000, 2047, n),
        "x_px": rng.uniform(1000, 2047, n),
        "intensity": rng.uniform(1000, 60000, n),
        "snr": rng.uniform(10, 99, n),
        "sigma_px": rng.uniform(1, 9, n),
        "angle_rad": rng.uniform(-3.14, -0.1, n),
        "elongation": rng.uniform(1, 9, n),
    })
    table["tip_y_px"] = table["y_px"] - rng.uniform(1, 9, n)
    table["tip_x_px"] = table["x_px"] - rng.uniform(1, 9, n)
    for column in (
        "comet_halfmax_extent_px", "comet_front_halfwidth_px", "comet_rear_halfwidth_px"
    ):
        table[column] = rng.uniform(1, 9, n)
    table["tip_direction_asymmetry"] = rng.uniform(0.1, 0.9, n)
    table["comet_length_px"] = table["comet_halfmax_extent_px"]
    table["score"] = rng.uniform(0.0, 1.0, n)  # another detector's own score
    assert list(table.columns) == list(DETECTION_COLUMNS) + list(COMET_MEASUREMENT_COLUMNS)
    return table


def test_the_byte_ceiling_admits_a_full_width_table_at_the_row_limit():
    """The largest honest table: 5,000,000 rows of all sixteen columns.

    Measured at about 273 bytes a row, it needs 1.37 GB; the old 1 GiB
    ceiling refused it.
    """
    n = 4000
    buffer = stdlib_io.StringIO()
    _full_width_table(n).to_csv(buffer, index=False)
    body = buffer.getvalue().split("\n", 1)[1]
    bytes_per_row = len(body.encode("utf-8")) / n
    assert bytes_per_row > 250, bytes_per_row
    honest_maximum = cli.MAX_EXTERNAL_DETECTIONS * bytes_per_row
    assert honest_maximum <= cli.MAX_EXTERNAL_DETECTIONS_BYTES, (
        f"{cli.MAX_EXTERNAL_DETECTIONS} rows x {bytes_per_row:.0f} bytes = "
        f"{honest_maximum:.0f} bytes, above the {cli.MAX_EXTERNAL_DETECTIONS_BYTES}-byte ceiling"
    )


def test_the_file_is_never_held_in_memory_beside_the_table(tmp_path):
    # Zero-padded numbers make the file about seven times the size of the
    # table it parses to, so a whole-file copy dominates the peak.
    path = tmp_path / "padded.csv"
    n = 120_000
    rows = "".join(
        f"{i % 50:060d},{i % 97:058d}.5,{i % 89:057d}.25\n" for i in range(n)
    )
    path.write_text("frame,y_px,x_px\n" + rows, encoding="utf-8")
    size = path.stat().st_size
    assert size > 20_000_000

    tracemalloc.start()
    try:
        table, record = cli._read_external_detections(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < size / 2, f"peak {peak} bytes while reading a {size}-byte file"
    assert len(table) == n
    assert table["frame"].iloc[51] == 1 and table["x_px"].iloc[2] == 2.25
    # The digest still covers every byte of the file, read in one pass.
    assert record == {
        "filename": "padded.csv",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "bytes": size,
    }


def test_a_file_that_grows_past_the_ceiling_while_read_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "growing.csv"
    path.write_text("frame,y_px,x_px\n" + "0,1.5,2.5\n" * 200, encoding="utf-8")
    monkeypatch.setattr(cli, "MAX_EXTERNAL_DETECTIONS_BYTES", 1000)
    real_stat = Path.stat

    def stat_taken_before_it_grew(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.name != "growing.csv":
            return result
        fields = list(result)
        fields[6] = 100  # st_size
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", stat_taken_before_it_grew)
    with pytest.raises(ValueError, match=r"'growing.csv' is more than 1000 bytes \(it grew while it was read\); at most 1000 bytes"):
        cli._read_external_detections(path)


def test_a_file_above_the_ceiling_is_refused_before_it_is_read(tmp_path, monkeypatch):
    path = tmp_path / "large.csv"
    path.write_text("frame,y_px,x_px\n" + "0,1.5,2.5\n" * 20, encoding="utf-8")
    monkeypatch.setattr(cli, "MAX_EXTERNAL_DETECTIONS_BYTES", 100)

    def never(*args, **kwargs):
        raise AssertionError("pandas was asked to parse a file above the ceiling")

    monkeypatch.setattr(cli.pd, "read_csv", never)
    with pytest.raises(ValueError, match=r"'large.csv' is 216 bytes; at most 100 bytes are read.*Drop columns"):
        cli._read_external_detections(path)


@pytest.mark.parametrize(
    "header, row, repeated, positions",
    [
        ("frame,frame,y_px,x_px", "0,99,1,2", "frame", "columns 1 and 2"),
        ("frame,y_px,x_px,snr,snr", "0,1,2,5,50", "snr", "columns 4 and 5"),
        ("x_px,frame,y_px,x_px", "2,0,1,7", "x_px", "columns 1 and 4"),
        ('"frame",y_px,x_px,"frame"', "0,1,2,9", "frame", "columns 1 and 4"),
    ],
)
def test_a_repeated_header_name_is_refused_before_pandas_renames_it(
    tmp_path, header, row, repeated, positions
):
    path = tmp_path / "repeated.csv"
    path.write_text(f"{header}\n{row}\n", encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        cli._read_external_detections(path)
    message = str(caught.value)
    assert f"'repeated.csv' names the column '{repeated}' twice" in message
    assert positions in message
    assert "rename or delete the other" in message


def test_a_detections_file_mtrack_writes_reads_back_unchanged(tmp_path):
    path = tmp_path / "spots.detections.csv"
    written = _full_width_table(50)
    written.to_csv(path, index=False)
    table, record = cli._read_external_detections(path)
    assert list(table.columns) == list(written.columns)
    pd.testing.assert_frame_equal(table, written, check_dtype=False)
    assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_unread_columns_are_named_in_the_provenance(tmp_path):
    # A byte-order mark, quoted names, a column mtrack does not read and two
    # empty trailing names from a spreadsheet export.
    path = tmp_path / "exported.csv"
    path.write_bytes(
        '﻿"frame","y_px","x_px",model_probability,,\r\n0,1.5,2.5,0.9,,\r\n'.encode("utf-8")
    )
    table, _ = cli._read_external_detections(path)
    _, facts = cli._bind_external_detections(
        table, shape_yx=(8, 8), source_n_frames=1, analysed_source_frames=[0]
    )
    assert facts["columns_used"] == ["frame", "y_px", "x_px"]
    assert facts["ignored_columns"] == ["Unnamed: 4", "Unnamed: 5", "model_probability"]


def test_a_header_too_long_to_check_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "MAX_EXTERNAL_DETECTIONS_HEADER_BYTES", 24)
    path = tmp_path / "wide.csv"
    path.write_text("frame,y_px,x_px,a_long_column_name\n0,1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"'wide.csv' has a header line longer than 24 bytes"):
        cli._read_external_detections(path)

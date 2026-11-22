"""An absurd scalar in an input file must not make a reader allocate without bound."""

from __future__ import annotations

import struct
import tracemalloc

import pytest

from mtrack import table
from mtrack.io import _calib_from_ome
from mtrack.types import MAX_ROI_VERTICES


def _peak_bytes(call):
    tracemalloc.start()
    try:
        result = call()
        return result, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_ome_size_z_is_not_materialised():
    planes = "".join(
        f'<Plane TheT="{t}" TheZ="0" TheC="0" DeltaT="{2.0 * t}" DeltaTUnit="s"/>' for t in range(3)
    )
    xml = ('<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06"><Image ID="Image:0">'
           f'<Pixels ID="Pixels:0" SizeZ="1000000000000" SizeT="3" SizeC="1">{planes}</Pixels>'
           '</Image></OME>')
    _, peak = _peak_bytes(lambda: _calib_from_ome(xml, z="max"))
    assert peak < 4 << 20, f"SizeZ allocated {peak} bytes"


def test_source_frame_count_is_refused_above_the_result_bound(monkeypatch):
    assert list(table._source_frames({"n_frames": 3}, {})) == [0, 1, 2]
    # The bound is the reader's JSON node limit; a small stand-in keeps this cheap.
    monkeypatch.setattr(table, "_MAX_JSON_NODES", 1000, raising=False)
    assert len(table._source_frames({"n_frames": 1000}, {})) == 1000
    with pytest.raises(ValueError, match=r"source\.n_frames is 1001, above the 1000 frames"):
        table._source_frames({"n_frames": 1001}, {})
    with pytest.raises(ValueError, match=r"source_n_frames is 1001"):
        table._source_frames({"n_frames": 2}, {"load": {"frame_range": [0, 2], "source_n_frames": 1001}})


def test_region_identity_keeps_one_rotation_and_refuses_oversized_outlines():
    square = [[0, 0], [0, 4], [4, 4], [4, 0]]
    turned = [[4, 4], [0, 4], [0, 0], [4, 0]]  # Other start vertex and winding.
    assert (table._region_identity({"roi": {"polygons_yx": [square]}})
            == table._region_identity({"roi": {"polygons_yx": [turned]}}))
    # A strictly convex outline: no vertex is collinear with its neighbours.
    n = MAX_ROI_VERTICES
    convex = [[float(i), float(i * i)] for i in range(n)]
    _, peak = _peak_bytes(lambda: table._region_identity({"roi": {"polygons_yx": [convex]}}))
    assert peak < 4 << 20, f"{n} vertices allocated {peak} bytes"
    with pytest.raises(ValueError, match=f"has {n + 1} vertices; tracking accepts at most {n}"):
        table._region_identity({"roi": {"polygons_yx": [[*convex, [float(n), float(n * n)]]]}})


def test_plot_height_is_bounded_for_long_labels():
    pytest.importorskip("matplotlib")
    movies = [{"label": f"{index}-" + "x" * 1000, "group": "All movies",
               "growth_rate_status": "withheld", "growth_median_um_min": None}
              for index in range(30)]
    movies.append({"label": "kept", "group": "All movies",
                   "growth_rate_status": "usable", "growth_median_um_min": 10.0})
    png = table._plot_bytes({"movies": movies}, "png")
    width, height = struct.unpack(">II", png[16:24])
    assert height <= 2400, f"{width}x{height} px"


@pytest.mark.parametrize("indices", [[], [7], list(range(60)), [0, 2, 4], [5, 3, 1]])
def test_regular_frame_selections_have_equal_identity(indices):
    explicit = table._source_frames({}, {"load": {"source_frame_indices": indices}})
    step = indices[1] - indices[0] if len(indices) > 1 else 1
    expected = range(indices[0], indices[-1] + step, step) if indices else range(0)
    assert explicit == expected
    assert hash(explicit) == hash(expected)
    source = {"sha256": "a" * 64, "n_frames": len(indices)}
    legacy = {"load": {"frame_range": [indices[0] if indices else 0, None, step]}}
    listed = {"load": {"source_frame_indices": indices}}
    assert table._acquisition_identity(source, legacy) == table._acquisition_identity(source, listed)
    if indices == list(range(60)):
        assert table._acquisition_identity(source, {}) == table._acquisition_identity(source, listed)


def test_irregular_explicit_frame_selections_stay_bounded_by_the_recorded_rows():
    assert table._source_frames({}, {"load": {"source_frame_indices": [0, 2, 3]}}) == (0, 2, 3)
    assert table._source_frames({"n_frames": 3}, {"load": {"frame_range": [0, 5, 2], "source_n_frames": 5}}) == range(0, 5, 2)


def test_table_memory_depends_on_rows_not_stated_frames():
    import copy
    import json
    from pathlib import Path

    fixture = Path(__file__).resolve().parents[2] / "connector/fixtures/minimal-result.v1.json"
    normal = json.loads(fixture.read_text())
    normal["source"]["n_frames"] = 60
    normal["params"]["load"] = {}
    expected = table.stats_table([normal])
    assert expected["movies"][0]["frames_analysed"] == "0:60:1"
    large = copy.deepcopy(normal)
    large["source"]["n_frames"] = 24_999_999
    actual, peak = _peak_bytes(lambda: table.stats_table([large]))
    assert peak < 4 << 20, f"stated frame count allocated {peak} bytes"
    assert actual["movies"][0]["frames_analysed"] == "0:24999999:1"
    actual["movies"][0]["n_frames"] = 60
    actual["movies"][0]["frames_analysed"] = "0:60:1"
    assert actual == expected
    large["source"]["n_frames"] = 3
    large["params"]["load"] = {"source_n_frames": 24_999_999, "frame_range": [0, None, 2]}
    actual, peak = _peak_bytes(lambda: table.stats_table([large]))
    assert peak < 4 << 20, f"source frame count allocated {peak} bytes"
    assert actual["movies"][0]["frames_analysed"] == "0:25000000:2"

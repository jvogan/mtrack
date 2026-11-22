"""The segments CSV gives each phase's middle and its distance from the cell body.

``mtrack regions`` splits the cell into zones by distance from the cell body.
The segments file's distance_from_body_um samples the same map, so a segment the
regions answer counts as far lies beyond the far zone's inner edge.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mtrack import biology, events
from mtrack.io import SEGMENTS_CSV_COLUMNS, SEGMENTS_CSV_POSITION_COLUMNS, write_csv
from mtrack.regions import assign_regions
from mtrack.types import Calibration, Result, SourceMeta

H, W, N = 128, 256, 30
PX, DT = 0.1, 2.0


def _neuron_mask() -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W]
    soma = np.hypot(yy - 64, xx - 40) <= 20
    process = (np.abs(yy - 64) <= 3) & (xx >= 40) & (xx <= 250)
    return soma | process


def _result() -> Result:
    # Comets grow along the process at several distances; the last runs outside the cell.
    starts = [(64.0, 45.0), (64.0, 80.0), (63.0, 120.0), (65.0, 160.0), (64.0, 200.0), (64.0, 228.0),
              (10.0, 150.0)]
    pts, segs = [], []
    for tid, (y0, x0) in enumerate(starts):
        for k in range(9):
            pts.append({"track_id": tid, "frame": k, "y_px": y0, "x_px": x0 + 2.0 * k,
                        "det_id": len(pts), "gap": False})
        segs.append({"track_id": tid, "segment_index": 0, "kind": "growth", "start_frame": 0,
                     "end_frame": 8, "duration_s": 8 * DT, "length_um": 16 * PX,
                     "speed_um_min": 16 * PX / (8 * DT) * 60.0, "r2": 1.0,
                     "counts_for_growth_rate": True})
    det = pd.DataFrame([{"frame": p["frame"], "id": p["det_id"], "y_px": p["y_px"], "x_px": p["x_px"]}
                        for p in pts])
    return Result(
        source=SourceMeta(filename="planted.tif", n_frames=N, height_px=H, width_px=W),
        calib=Calibration(pixel_size_um=PX, frame_interval_s=DT, source="user"),
        points=pd.DataFrame(pts), segments=pd.DataFrame(segs), detections=det,
        summary={"min_track_length_frames": 5, "dynamics": {"comet_mode": True}},
    )


@pytest.fixture
def zones(monkeypatch: pytest.MonkeyPatch) -> dict:
    mask = _neuron_mask()
    monkeypatch.setattr(biology, "cell_mask_from_movie", lambda frames, px, **_: (mask, {}))
    found = events.cell_body_zones(np.zeros((N, H, W), np.float32), PX)
    assert found["found"] and "far from the cell body" in found["zones"]
    return found


def _segments(tmp_path, result: Result, distance) -> pd.DataFrame:
    paths = write_csv(result, tmp_path / "cell", body_distance_px=distance)
    return pd.read_csv(next(p for p in paths if p.name.endswith("_segments.csv")), comment="#")


def test_far_segments_lie_beyond_the_far_zone(tmp_path, zones) -> None:
    result = _result()
    labels, names = events.part_labels((H, W), list(events.BODY_PARTS), body_zones=zones["zones"])
    report = assign_regions(result, labels, names=names, check_orientation=False)
    far = next(r for r in report["regions"] if r["name"] == "far from the cell body")
    assert far["stable_track_ids"], "the planted comets must reach the far zone"
    segs = _segments(tmp_path, result, zones["distance_px"])
    beyond = zones["band_edges_um"][2]
    far_rows = segs[segs.track_id.isin(far["stable_track_ids"])]
    assert (far_rows["distance_from_body_um"] > beyond).all()
    # Distance grows along the process, from the middle of each phase.
    inside = segs[segs.track_id < 6]
    assert inside["distance_from_body_um"].is_monotonic_increasing
    assert inside["mid_x_um"].tolist() == pytest.approx([(x + 8.0) * PX for x in (45, 80, 120, 160, 200, 228)])
    assert segs.loc[segs.track_id == 6, "distance_from_body_um"].isna().all()


def test_columns_are_appended_and_blank_without_a_cell_body(tmp_path, zones) -> None:
    result = _result()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_body = _segments(tmp_path / "a", result, zones["distance_px"])
    without = _segments(tmp_path / "b", result, None)
    assert list(with_body.columns) == SEGMENTS_CSV_COLUMNS + SEGMENTS_CSV_POSITION_COLUMNS
    pd.testing.assert_frame_equal(with_body[SEGMENTS_CSV_COLUMNS], without[SEGMENTS_CSV_COLUMNS])
    pd.testing.assert_frame_equal(with_body[["mid_y_um", "mid_x_um"]], without[["mid_y_um", "mid_x_um"]])
    # No cell body: empty cells, never zero.
    assert without["distance_from_body_um"].isna().all()
    raw = (tmp_path / "b" / "cell_segments.csv").read_text().splitlines()[4]
    assert raw.endswith(",")


def test_the_skill_sends_distance_questions_to_the_column() -> None:
    """Asked for speed against distance, the app's assistant read mtrack's source for 5 minutes."""
    from pathlib import Path

    skill = Path(__file__).resolve().parents[2] / "skills" / "microtubule-tracking" / "SKILL.md"
    row = next(line for line in skill.read_text(encoding="utf-8").splitlines() if "distance_from_body_um" in line)
    # The row names the file and the column, so the source need not be read.
    assert "PREFIX_segments.csv" in row and "csv_prefix" in row and "`distance_from_body_um` (blank: no cell body)" in row


def test_the_column_guide_says_when_the_distance_is_blank() -> None:
    """A table written after curation has no movie to measure from: its blank cells must not read as "no cell body"."""
    from mtrack.io import COLUMN_GUIDE

    meaning = {c: m for c, _u, m in COLUMN_GUIDE["segments"]}["distance_from_body_um"]
    assert "no cell body was found" in meaning and "after curation" in meaning
    assert "drift-corrected" in meaning and "1 µm outside the cell" in meaning


def test_a_drift_corrected_result_leaves_the_distance_blank(tmp_path, zones, monkeypatch) -> None:
    """Drift-corrected tracks are not in raw-frame coordinates; the body map is built on raw frames."""
    from types import SimpleNamespace

    from mtrack import cli, regions

    movie = tmp_path / "planted.tif"
    movie.write_bytes(b"")
    monkeypatch.setattr(regions, "_movie_for_result", lambda path, result: SimpleNamespace(frames=np.zeros((N, H, W))))
    plain = _result()
    found = cli._csv_body_distance(plain, str(movie))
    assert found is not None
    np.testing.assert_array_equal(found, zones["distance_px"])
    corrected = _result()
    corrected.params = {"preprocess": {"drift": {"applied": True}}}
    assert cli._csv_body_distance(corrected, str(movie)) is None
    segs = _segments(tmp_path, corrected, cli._csv_body_distance(corrected, str(movie)))
    assert segs["distance_from_body_um"].isna().all()
    assert segs["mid_x_um"].notna().all()

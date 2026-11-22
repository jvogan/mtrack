"""CSV export of the automatic kymograph segments (write_auto_segments_csv)."""

from __future__ import annotations

import copy
import csv
import io
import re
from pathlib import Path

import numpy as np
import pytest

import mtrack
from mtrack import cli
from mtrack import kymograph as kymograph_module
from mtrack.kymograph import (
    build_document,
    document_identity,
    validate_document,
    write_auto_segments_csv,
)
from mtrack.synth import simulate
from mtrack.types import Result

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_TS = REPO_ROOT / "connector" / "src" / "server.ts"


@pytest.fixture(scope="module")
def sim():
    movie, gt = simulate(
        n_frames=60,
        n_microtubules=8,
        snr=10.0,
        growth_rate_um_min=15.0,
        growth_rate_sd_um_min=1.0,
        curvature_rad_per_um=0.0,
        seed=11,
    )
    points = gt.points[["track_id", "frame", "y_px", "x_px"]].copy()
    points["det_id"] = np.arange(len(points))
    points["gap"] = False
    track_id = int(points.groupby("track_id").size().idxmax())
    return movie, points, track_id


@pytest.fixture(scope="module")
def tracked(sim):
    """A track-mode record: one ROI along the longest track, with its id."""
    movie, points, track_id = sim
    result = Result(source=movie.meta, calib=movie.calib, points=points)
    doc = build_document(
        movie, mode="track", result=result, track_ids=[track_id], marker_mode="comet"
    )
    assert doc["auto_measurements"]["segments"], "the fixture must give segments"
    return doc


@pytest.fixture(scope="module")
def lined(sim):
    """A line-mode record along the same track: same streaks, no track id."""
    movie, points, track_id = sim
    yx = points[points.track_id == track_id].sort_values("frame")[["y_px", "x_px"]]
    yx = yx.to_numpy(float)
    centre = yx.mean(axis=0)
    axis = np.linalg.svd(yx - centre)[2][0]
    t = (yx - centre) @ axis
    ext = 0.25 * (t.max() - t.min())
    h, w = movie.shape_yx
    a = np.clip(centre + axis * (t.min() - ext), 0, [h - 1, w - 1])
    b = np.clip(centre + axis * (t.max() + ext), 0, [h - 1, w - 1])
    doc = build_document(
        movie, mode="line", lines_yx=[[a.tolist(), b.tolist()]], marker_mode="comet"
    )
    assert doc["auto_measurements"]["segments"], "the fixture must give segments"
    return doc


def _rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    text = path.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    return list(reader.fieldnames or []), list(reader)


def _with_params(doc: dict, **params) -> dict:
    edited = copy.deepcopy(doc)
    auto_params = edited["auto_measurements"]["params"]
    for key, value in params.items():
        if value is None:
            auto_params.pop(key, None)
        else:
            auto_params[key] = value
    edited["kymograph_id"] = document_identity(edited)
    return validate_document(edited)


def _failing(doc: dict, index: int, reason: str) -> dict:
    """The record with segment ``index`` failing its SNR cut-off for ``reason``."""
    edited = copy.deepcopy(doc)
    auto = edited["auto_measurements"]
    quality = auto["segments"][index]["quality"]
    quality["snr"] = float(auto["params"]["min_snr"]) - 1.0
    quality["passes"] = False
    quality["reason"] = reason
    reasons = {int(r["roi_id"]): r["reason"] for r in auto["rois"]}
    checks = {int(r["roi_id"]): r["cross_check"] for r in auto["rois"]}
    auto["rois"], auto["pooled"] = kymograph_module._auto_summaries(
        edited, auto["segments"], reasons, checks
    )
    edited["kymograph_id"] = document_identity(edited)
    return validate_document(edited)


def test_header_carries_the_units(tracked, tmp_path):
    path = write_auto_segments_csv(tracked, tmp_path / "auto.csv")
    header, _rows_ = _rows(path)
    assert header == [
        "kymograph_id", "source_sha256", "segment_id", "roi_id", "track_id",
        "seeded", "status", "classification", "passes", "reason",
        "start_row", "start_column", "start_frame", "start_time_s",
        "start_distance_px", "start_distance_um",
        "end_row", "end_column", "end_frame", "end_time_s",
        "end_distance_px", "end_distance_um",
        "elapsed_frames", "distance_px", "slope_px_per_frame",
        "slope_se_px_per_frame", "rate_um_per_min", "rate_se_um_per_min",
        "quality_score", "rows", "displacement_px", "rms_px", "snr", "slope_t",
    ]
    for unit, name in [
        ("µm/frame", "um_per_frame"),
        ("px/min", "px_per_min"),
        ("px/frame", "px_per_frame"),
    ]:
        fields = kymograph_module._auto_segments_csv_fields(unit)
        assert fields[26:28] == [f"rate_{name}", f"rate_se_{name}"]


def test_one_row_per_segment_matches_the_record(tracked, tmp_path):
    path = write_auto_segments_csv(tracked, tmp_path / "auto.csv")
    _header, rows = _rows(path)
    segments = tracked["auto_measurements"]["segments"]
    assert [row["segment_id"] for row in rows] == [seg["id"] for seg in segments]
    track_id = tracked["rois"][0]["source_track_id"]
    for row, seg in zip(rows, segments):
        assert row["kymograph_id"] == tracked["kymograph_id"]
        assert row["source_sha256"] == (tracked["source"]["sha256"] or "")
        assert int(row["roi_id"]) == seg["roi_id"]
        assert int(row["track_id"]) == track_id
        assert row["status"] == seg["status"] == "auto"
        assert row["classification"] == "growth"
        assert row["passes"] == str(seg["quality"]["passes"])
        assert row["reason"] == (seg["quality"]["reason"] or "")
        for name in ("start", "end"):
            for key in ("row", "column", "frame", "time_s", "distance_px", "distance_um"):
                assert float(row[f"{name}_{key}"]) == seg[name][key]
        for key in (
            "elapsed_frames", "distance_px", "slope_px_per_frame",
            "slope_se_px_per_frame",
        ):
            assert float(row[key]) == seg[key]
        assert float(row["rate_um_per_min"]) == seg["rate"]["value"]
        assert float(row["rate_se_um_per_min"]) == seg["rate"]["se"]
        quality = seg["quality"]
        assert float(row["quality_score"]) == quality["score"]
        assert int(row["rows"]) == quality["rows"]
        for key in ("displacement_px", "rms_px", "snr", "slope_t"):
            assert float(row[key]) == quality[key]


def test_failing_segments_are_written_and_formula_reasons_are_guarded(tracked, tmp_path):
    doc = _failing(tracked, 0, "=HYPERLINK(\"http://example.invalid\")")
    path = write_auto_segments_csv(doc, tmp_path / "auto.csv")
    _header, rows = _rows(path)
    assert len(rows) == len(doc["auto_measurements"]["segments"])
    assert rows[0]["passes"] == "False"
    assert rows[0]["reason"] == "'=HYPERLINK(\"http://example.invalid\")"
    # The record keeps the original text; only the spreadsheet copy is guarded.
    assert doc["auto_measurements"]["segments"][0]["quality"]["reason"].startswith("=")


def test_seeded_marks_the_named_segment_on_a_tracked_path(tracked, tmp_path):
    # A record before v4 names its one seeded segment by index.
    segments = tracked["auto_measurements"]["segments"]
    index = int(segments[0]["id"].rsplit("-", 1)[1])
    doc = _with_params(tracked, seeded_segment_index=index, seeded_segment_ids=None)
    _header, rows = _rows(write_auto_segments_csv(doc, tmp_path / "seeded.csv"))
    assert [row["seeded"] for row in rows] == [
        str(seg["id"] == segments[0]["id"]) for seg in segments
    ]
    assert rows[0]["seeded"] == "True"

    absent = _with_params(tracked, seeded_segment_index=None, seeded_segment_ids=None)
    _header, rows = _rows(write_auto_segments_csv(absent, tmp_path / "absent.csv"))
    assert {row["seeded"] for row in rows} == {"False"}


def test_seeded_marks_every_listed_piece(tracked, tmp_path):
    # v4: params.seeded_segment_ids lists every piece of the tracked comet.
    listed = tracked["auto_measurements"]["params"]["seeded_segment_ids"]
    assert listed
    _header, rows = _rows(write_auto_segments_csv(tracked, tmp_path / "pieces.csv"))
    assert {row["segment_id"] for row in rows if row["seeded"] == "True"} == set(listed)


def test_seeded_needs_a_tracked_path(lined, tmp_path):
    segments = lined["auto_measurements"]["segments"]
    index = int(segments[0]["id"].rsplit("-", 1)[1])
    doc = _with_params(lined, seeded_segment_index=index)
    _header, rows = _rows(write_auto_segments_csv(doc, tmp_path / "line.csv"))
    assert len(rows) == len(segments)
    assert {row["seeded"] for row in rows} == {"False"}
    assert {row["track_id"] for row in rows} == {""}


def test_a_record_without_automatic_measurements_gives_the_header_alone(lined, tmp_path):
    plain = {k: v for k, v in lined.items() if k != "auto_measurements"}
    plain["kymograph_id"] = document_identity(plain)
    text = write_auto_segments_csv(plain, tmp_path / "plain.csv").read_text("utf-8")
    assert text.count("\n") == 1
    assert ",rate_um_per_min,rate_se_um_per_min," in text


def test_existing_file_needs_overwrite(tracked, tmp_path):
    path = tmp_path / "auto.csv"
    path.write_text("old\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_auto_segments_csv(tracked, path)
    write_auto_segments_csv(tracked, path, overwrite=True)
    assert path.read_text(encoding="utf-8").startswith("kymograph_id,")


def test_the_package_exports_it():
    assert mtrack.write_kymograph_auto_segments_csv is write_auto_segments_csv
    assert "write_auto_segments_csv" in kymograph_module.__all__


def test_cli_refuses_an_existing_auto_segments_csv_without_overwrite(tracked, tmp_path, capsys):
    record = tmp_path / "source.json"
    kymograph_module.write_document(tracked, record)
    review = tmp_path / "review.json"
    review.write_text("{}", encoding="utf-8")
    occupied = tmp_path / "rates.auto_segments.csv"
    occupied.write_text("keep\n", encoding="utf-8")
    code = cli.main(
        [
            "kymograph-apply-review", str(record), str(review),
            "--output", str(tmp_path / "reviewed.json"),
            "--csv", str(tmp_path / "rates.csv"),
        ]
    )
    assert code != 0
    assert str(occupied) in capsys.readouterr().err
    assert occupied.read_text(encoding="utf-8") == "keep\n"
    assert not (tmp_path / "rates.csv").exists()


@pytest.mark.skipif(not SERVER_TS.is_file(), reason="the connector is not in this checkout")
def test_the_connector_recognises_the_same_headers():
    text = SERVER_TS.read_text(encoding="utf-8")

    def strings(name: str) -> list[str]:
        found = re.search(rf"const {name} = \[(.*?)\];", text, flags=re.DOTALL)
        assert found, f"connector/src/server.ts no longer defines {name}"
        return re.findall(r"'([^']+)'", found.group(1))

    assert strings("KYMOGRAPH_AUTO_SEGMENTS_LEAD") == list(
        kymograph_module._AUTO_SEGMENTS_CSV_LEAD
    )
    assert strings("KYMOGRAPH_AUTO_SEGMENTS_TAIL") == list(
        kymograph_module._AUTO_SEGMENTS_CSV_TAIL
    )
    assert strings("KYMOGRAPH_AUTO_SEGMENTS_RATE_UNITS") == list(
        kymograph_module._AUTO_RATE_UNIT_COLUMNS.values()
    )

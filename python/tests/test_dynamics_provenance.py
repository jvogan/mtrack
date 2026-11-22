"""How the dynamics numbers were produced, across the two seams that lose it.

``segment_tracks`` records its realised configuration in
``segments.attrs["mtrack_dynamics"]`` — comet mode, the coordinate convention,
the thresholds. ``DataFrame.attrs`` survives no tabular, JSON or CSV round trip,
so that record dies at every persistence boundary, and downstream code that
defaults ``comet_mode`` to ``False`` turns quantities which are *unobservable*
for EB comets into measurements of zero.

Two seams, tested here because neither component is wrong on its own:

* ``read_result`` re-attaches the record from ``params["dynamics"]``, which does
  round-trip verbatim.
* ``apply_curation`` preserves a tip-measured run for status-only review, and
  withholds it after geometry changes because the curated point table has no
  tip columns and cannot faithfully re-segment it.
"""

from __future__ import annotations

import json
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from mtrack.curation import apply_curation  # noqa: E402
from mtrack.dynamics import comet_mode_of, segment_tracks  # noqa: E402
from mtrack.io import read_result, write_result  # noqa: E402
from mtrack.link import track_statistics  # noqa: E402
from mtrack.types import (  # noqa: E402
    POINT_COLUMNS,
    Calibration,
    Result,
    SourceMeta,
)


def _calib() -> Calibration:
    return Calibration(
        pixel_size_um=0.1, frame_interval_s=2.0, source="metadata",
        pixel_size_source="metadata", frame_interval_source="metadata",
    )


def _points(*, with_tip: bool) -> pd.DataFrame:
    """One steadily growing track.

    When tips are present the comet *lengthens* as it grows, so the tip advances
    at 3.2 px/frame against the centroid's 3.0. A constant tip offset would give
    both the same slope and no test here could tell a tip fit from a centroid
    one.
    """
    rows = []
    for frame in range(14):
        row = {
            "track_id": 1, "frame": frame, "y_px": 20.0,
            "x_px": 10.0 + 3.0 * frame, "det_id": frame, "gap": False,
        }
        if with_tip:
            row["tip_y_px"] = 20.0
            row["tip_x_px"] = 10.9 + 3.2 * frame
        rows.append(row)
    return pd.DataFrame(rows)


def _result(points: pd.DataFrame, segments: pd.DataFrame) -> Result:
    calib = _calib()
    return Result(
        generated_at="2026-08-02T00:00:00Z",
        source=SourceMeta(
            filename="f.tif", sha256="0" * 64, n_frames=14,
            height_px=64, width_px=128, dtype="uint16",
        ),
        calib=calib,
        params={"dynamics": dict(segments.attrs.get("mtrack_dynamics", {}))},
        points=points,
        detections_present=False,
        track_stats=track_statistics(points[list(POINT_COLUMNS)], calib),
        segments=segments,
        summary={"n_tracks": 1},
        qc={},
    )


def _curation(result_id: str) -> dict:
    return {
        "schema": "mtrack.curation.v1",
        "curator": "A. Curator",
        "created_at": "2026-08-02T01:00:00Z",
        "source_result": {"result_id": result_id},
        "operations": [
            {"op": "verify_track", "track_id": 1, "at": "2026-08-02T01:01:00Z"}
        ],
        "track_status": {"1": "verified"},
    }


# --------------------------------------------------------------------------- #
# Seam 1: the JSON round trip
# --------------------------------------------------------------------------- #


def test_dynamics_metadata_survives_a_json_round_trip(tmp_path):
    points = _points(with_tip=False)
    segments = segment_tracks(points, _calib(), comet_mode=True)
    original = dict(segments.attrs["mtrack_dynamics"])

    path = write_result(_result(points, segments), tmp_path / "r.json")
    back = read_result(path)

    recovered = dict(getattr(back.segments, "attrs", {}).get("mtrack_dynamics", {}))
    assert recovered, "attrs was empty: the record died at the file boundary"
    for key in ("comet_mode", "coordinate_source_used", "projection", "orient"):
        assert recovered[key] == original[key], key


def test_comet_mode_is_not_downgraded_to_false_by_a_round_trip(tmp_path):
    """The harm this exists to prevent.

    ``comet_mode`` False means "no shrink segment may ever be emitted" was NOT
    in force, so catastrophe frequency, dynamicity and shrink time come back as
    ``0.0`` — measurements — where the honest answer is that they are not
    observable at all.
    """
    points = _points(with_tip=False)
    segments = segment_tracks(points, _calib(), comet_mode=True)
    assert comet_mode_of(segments) is True

    path = write_result(_result(points, segments), tmp_path / "r.json")
    back = read_result(path)
    assert comet_mode_of(back.segments) is True, (
        "a result read from disk forgot it came from EB-comet data"
    )


def test_a_document_without_dynamics_params_arrives_with_no_metadata(tmp_path):
    """An older document must not crash, and must not acquire invented metadata."""
    points = _points(with_tip=False)
    segments = segment_tracks(points, _calib(), comet_mode=True)
    result = _result(points, segments)
    result.params = {}                    # as an older writer would have left it
    result.segments = result.segments.copy()
    result.segments.attrs = {}

    path = write_result(result, tmp_path / "r.json")
    assert "dynamics" not in json.loads(path.read_text())["params"]

    back = read_result(path)
    assert not getattr(back.segments, "attrs", {}).get("mtrack_dynamics")
    # Fail closed: absent is absent, never a confident False dressed as a fact.
    assert comet_mode_of(back.segments) is False


def test_recovered_metadata_is_not_aliased_to_params(tmp_path):
    """Mutating one carrier must not silently edit the other."""
    points = _points(with_tip=False)
    segments = segment_tracks(points, _calib(), comet_mode=True)
    path = write_result(_result(points, segments), tmp_path / "r.json")
    back = read_result(path)

    back.segments.attrs["mtrack_dynamics"]["comet_mode"] = False
    assert back.params["dynamics"]["comet_mode"] is True


# --------------------------------------------------------------------------- #
# Seam 2: curation
# --------------------------------------------------------------------------- #


def test_status_only_curation_preserves_a_tip_measured_result(tmp_path):
    """A verdict does not alter geometry, so the source tip fit stays exact.

    ``_Work`` carries ``ys``/``xs`` and ``_points_frame`` emits only
    POINT_COLUMNS, and curation can *invent* points (``add_point``) that never
    had a detection behind them. Re-segmenting anyway returned centroid rates
    under the recorded ``coordinate_source_used == "tip"`` label.
    """
    points = _points(with_tip=True)
    segments = segment_tracks(
        points, _calib(), comet_mode=True, coordinate_source="tip"
    )
    assert segments.attrs["mtrack_dynamics"]["coordinate_source_used"] == "tip"
    tip_speed = float(segments["speed_um_min"].iloc[0])

    result = _result(points, segments)
    path = write_result(result, tmp_path / "r.json")
    curated = apply_curation(
        read_result(path), _curation(json.loads(path.read_text())["result_id"])
    )

    assert not curated.segments.empty
    assert float(curated.segments["speed_um_min"].iloc[0]) == pytest.approx(tip_speed)
    assert (
        curated.segments.attrs["mtrack_dynamics"]["coordinate_source_used"]
        == "tip"
    )
    assert curated.params.get("dynamics", {}).get("status") != "skipped"


def test_curation_sees_the_tip_convention_via_the_summary_carrier(tmp_path):
    """`summary.dynamics` is the carrier the contract tells readers to use.

    A result can arrive with the convention recorded there and nowhere else —
    `attrs` dies on any round trip, and `params.dynamics` is written by the CLI
    but not required. Reading only a subset of the three carriers lets the
    silent centroid reversion back in through the door left open.
    """
    points = _points(with_tip=True)
    segments = segment_tracks(
        points, _calib(), comet_mode=True, coordinate_source="tip"
    )
    result = _result(points, segments)
    # Only the summary knows.
    result.params = {}
    result.segments = result.segments.copy()
    result.segments.attrs = {}
    result.summary = {
        "n_tracks": 1,
        "dynamics": {"comet_mode": True, "coordinate_source_used": "tip"},
    }

    path = write_result(result, tmp_path / "r.json")
    curated = apply_curation(
        read_result(path), _curation(json.loads(path.read_text())["result_id"])
    )
    assert not curated.segments.empty
    assert curated.summary["dynamics"]["coordinate_source_used"] == "tip"
    assert curated.params.get("dynamics", {}).get("status") != "skipped"


def test_status_only_curation_preserves_a_centroid_measured_result(tmp_path):
    """The ordinary centroid case is preserved rather than refitted."""
    points = _points(with_tip=False)
    segments = segment_tracks(points, _calib(), comet_mode=True)
    assert segments.attrs["mtrack_dynamics"]["coordinate_source_used"] == "centroid"

    result = _result(points, segments)
    path = write_result(result, tmp_path / "r.json")
    curated = apply_curation(
        read_result(path), _curation(json.loads(path.read_text())["result_id"])
    )

    assert not curated.segments.empty, "withheld segments from a centroid run"
    assert curated.params.get("dynamics", {}).get("status") != "skipped"


def test_geometry_curated_tip_result_withholds_stale_tip_numbers(tmp_path):
    """A moved point has no tip coordinate, so the original fit becomes stale."""
    points = _points(with_tip=True)
    segments = segment_tracks(
        points, _calib(), comet_mode=True, coordinate_source="tip"
    )
    result = _result(points, segments)
    path = write_result(result, tmp_path / "r.json")
    doc = _curation(json.loads(path.read_text())["result_id"])
    doc["operations"] = [
        {
            "op": "move_point", "track_id": 1, "frame": 4,
            "y_px": 20.0, "x_px": 23.0, "at": "2026-08-02T01:00:00Z",
        }
    ]
    doc["track_status"] = {}
    curated = apply_curation(read_result(path), doc)

    assert curated.segments.empty
    assert curated.summary["dynamics"]["status"] == "stale_after_geometry_curation"
    assert curated.params["dynamics"]["status"] == "skipped"
    # The declared measurement schema survives so unchanged observations keep
    # their detector evidence. Only the manually moved coordinate loses the
    # detector-derived tip that no longer describes it.
    assert "tip_x_px" in curated.points.columns
    moved = curated.points.loc[curated.points["frame"] == 4].iloc[0]
    assert pd.isna(moved["tip_y_px"])
    assert pd.isna(moved["tip_x_px"])
    assert curated.points.loc[curated.points["frame"] == 3, "tip_x_px"].notna().all()

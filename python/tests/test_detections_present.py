"""The `detections_present` claim, downstream of the reader that recovers it.

``test_io.py`` establishes that ``mtrack.io`` keeps ``"detections": null`` --
the optional table was never written -- apart from ``"detections": []``, the
detector ran across a movie with no comets. That test stops at the reader. The
distinction is only worth recovering if it then survives the calls that build a
new :class:`Result` from an existing one, and the one that does -- curation --
dropped it, so ``mtrack curate`` rewrote a document that said "we did not look"
into one that said "we looked and found nothing".

These tests cover the seams between components rather than the components,
because that is where this value gets lost.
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
from mtrack.io import read_result, result_to_dict, write_result  # noqa: E402
from mtrack.link import link, track_statistics  # noqa: E402
from mtrack.types import (  # noqa: E402
    COMET_MEASUREMENT_COLUMNS,
    DETECTION_COLUMNS,
    POINT_COLUMNS,
    Calibration,
    Result,
    SourceMeta,
)

PX = 0.107
DT = 2.0


def _calib() -> Calibration:
    return Calibration(
        pixel_size_um=PX,
        frame_interval_s=DT,
        source="metadata",
        pixel_size_source="metadata",
        frame_interval_source="metadata",
    )


def _result(*, n_tracks: int = 2, n_frames: int = 6, summary=None) -> Result:
    """Two straight tracks with a detection behind every point."""
    calib = _calib()
    drows, prows = [], []
    det_id = 0
    for track_id in range(1, n_tracks + 1):
        for frame in range(n_frames):
            drows.append(
                {
                    "frame": frame, "det_id": det_id,
                    "y_px": 10.0 + 4.0 * track_id, "x_px": 5.0 + 2.0 * frame,
                    "intensity": 120.0, "snr": 9.0, "sigma_px": 1.4,
                    "angle_rad": 0.0, "elongation": 1.8,
                }
            )
            prows.append(
                {
                    "track_id": track_id, "frame": frame,
                    "y_px": 10.0 + 4.0 * track_id, "x_px": 5.0 + 2.0 * frame,
                    "det_id": det_id, "gap": False,
                }
            )
            det_id += 1
    points = pd.DataFrame(prows, columns=list(POINT_COLUMNS))
    return Result(
        generated_at="2026-07-24T13:19:00Z",
        source=SourceMeta(
            filename="fixture.tif", sha256="0" * 64, n_frames=n_frames,
            height_px=128, width_px=128, dtype="uint16",
        ),
        calib=calib,
        params={"detect": {"method": "fixture"}},
        detections=pd.DataFrame(drows, columns=list(DETECTION_COLUMNS)),
        points=points,
        track_stats=track_statistics(points, calib),
        summary={"n_tracks": n_tracks} if summary is None else summary,
        qc={"mean_snr": 9.0},
    )


def _curation(result_id: str, track_id: int = 2) -> dict:
    """A log that rejects one track, with the status map its ops imply."""
    return {
        "schema": "mtrack.curation.v1",
        "curator": "A. Curator",
        "created_at": "2026-07-24T14:00:00Z",
        "source_result": {"result_id": result_id},
        "operations": [
            {"op": "reject_track", "track_id": track_id, "at": "2026-07-24T14:01:00Z"}
        ],
        "track_status": {str(track_id): "rejected"},
    }


# --------------------------------------------------------------------------- #
# The curation seam
# --------------------------------------------------------------------------- #


def test_curation_keeps_an_omitted_detections_table_omitted(tmp_path):
    """`mtrack curate` on a `--no-detections` run must not invent a detector run.

    The reader recovers ``detections_present is False`` from ``"detections":
    null``. ``apply_curation`` then built its Result without forwarding the
    flag, so it defaulted to ``True`` and the next write emitted ``[]`` -- the
    exact upgrade of "we did not look" into "we looked and found nothing" that
    ``write_result``'s own docstring promises cannot happen.
    """
    run = write_result(_result(), tmp_path / "run.json", include_detections=False)
    assert json.loads(run.read_text())["detections"] is None

    reread = read_result(run)
    assert reread.detections_present is False

    curated = apply_curation(reread, _curation(json.loads(run.read_text())["result_id"]))
    assert curated.detections_present is False, (
        "curation carried the empty table but dropped the claim about it"
    )

    out = write_result(curated, tmp_path / "curated.json", include_detections=True)
    assert json.loads(out.read_text())["detections"] is None


def test_curation_keeps_a_measured_empty_table_measured(tmp_path):
    """The opposite direction: a real zero must not decay into "not written"."""
    looked = _result()
    looked.detections = looked.detections.iloc[0:0]
    looked.points["det_id"] = -1
    assert looked.detections_present is True

    run = write_result(looked, tmp_path / "run.json", include_detections=True)
    assert json.loads(run.read_text())["detections"] == []

    reread = read_result(run)
    assert reread.detections_present is True

    curated = apply_curation(reread, _curation(json.loads(run.read_text())["result_id"]))
    assert curated.detections_present is True

    out = write_result(curated, tmp_path / "curated.json", include_detections=True)
    assert json.loads(out.read_text())["detections"] == []


def test_curated_summary_reports_a_measured_zero_as_zero(tmp_path):
    """An empty-but-present table is a count of 0, not an unknown count.

    ``_aggregate_summary`` asked the imported summary for ``n_detections``
    rather than the flag, so a document that plainly said ``"detections": []``
    came out as ``null`` whenever its summary carried no count of its own --
    which is every programmatically built or third-party ``v1`` document.
    """
    looked = _result(summary={})
    looked.detections = looked.detections.iloc[0:0]
    looked.points["det_id"] = -1
    run = write_result(looked, tmp_path / "run.json", include_detections=True)
    doc = json.loads(run.read_text())
    assert doc["detections"] == []
    assert doc["summary"]["n_detections"] == 0

    curated = apply_curation(read_result(run), _curation(doc["result_id"]))
    assert curated.summary["n_detections"] == 0


def test_curated_summary_leaves_an_unwritten_table_unknown(tmp_path):
    """The counterpart policy, which the fix above must not trample.

    When the table was never written the pre-curation count cannot be
    reconstructed from the curated tables, so it stays ``null`` rather than
    being carried over stale.
    """
    run = write_result(_result(), tmp_path / "run.json", include_detections=False)
    doc = json.loads(run.read_text())
    curated = apply_curation(read_result(run), _curation(doc["result_id"]))
    assert curated.summary["n_detections"] is None


def test_curate_cli_does_not_upgrade_an_omitted_table(tmp_path):
    """The user-facing path, end to end: `mtrack apply-curation RESULT CURATION -o ...`."""
    cli = pytest.importorskip("mtrack.cli")
    run = write_result(_result(), tmp_path / "run.json", include_detections=False)
    doc = json.loads(run.read_text())
    (tmp_path / "curation.json").write_text(json.dumps(_curation(doc["result_id"])))

    rc = cli.main(
        [
            "apply-curation",
            str(run),
            str(tmp_path / "curation.json"),
            "--output", str(tmp_path / "curated.json"),
        ]
    )
    assert rc == 0
    assert json.loads((tmp_path / "curated.json").read_text())["detections"] is None


# --------------------------------------------------------------------------- #
# The DETECTION_COLUMNS contract, in both directions
# --------------------------------------------------------------------------- #


def test_an_undeclared_detection_column_is_dropped_by_the_writer(tmp_path):
    """DETECTION_COLUMNS documents this; nothing enforced it.

    An extra column is permitted in memory and silently dropped by a JSON round
    trip. That asymmetry is the documented behaviour precisely because
    ``mtrack.result.v1`` fixes the detection key set, so it needs a guard rather
    than a docstring.
    """
    result = _result()
    result.detections = result.detections.assign(detector_scratch=42.0)

    doc = result_to_dict(result, include_detections=True)
    assert "detector_scratch" not in doc["detections"][0]
    assert set(doc["detections"][0]) == {
        "frame", "id", "y_px", "x_px", "intensity", "snr",
        "sigma_px", "angle_rad", "elongation",
    }

    path = write_result(result, tmp_path / "r.json", include_detections=True)
    assert "detector_scratch" not in read_result(path).detections.columns


def test_an_undeclared_detection_key_is_dropped_by_the_reader(tmp_path):
    """The same rule in the other direction, for a third-party document."""
    path = write_result(_result(), tmp_path / "r.json", include_detections=True)
    doc = json.loads(path.read_text())
    for detection in doc["detections"]:
        detection["third_party_field"] = 7
    (tmp_path / "r2.json").write_text(json.dumps(doc))

    back = read_result(tmp_path / "r2.json")
    assert "third_party_field" not in back.detections.columns
    assert list(back.detections.columns) == list(DETECTION_COLUMNS)


def test_a_declared_comet_measurement_survives_both_directions(tmp_path):
    """The supported way to carry a per-detection measurement across the seam."""
    result = _result()
    result.detections = result.detections.assign(
        tip_y_px=12.0,
        tip_x_px=8.0,
        comet_halfmax_extent_px=5.4,
        comet_front_halfwidth_px=1.1,
        comet_rear_halfwidth_px=4.3,
        tip_direction_asymmetry=0.59,
        comet_length_px=5.4,
        score=0.87,
    )
    path = write_result(result, tmp_path / "r.json", include_detections=True)
    doc = json.loads(path.read_text())
    for column in COMET_MEASUREMENT_COLUMNS:
        assert column in doc["detections"][0]

    back = read_result(path)
    for column in COMET_MEASUREMENT_COLUMNS:
        assert column in back.detections.columns


def test_carrying_an_undeclared_column_onto_points_does_not_cross_the_seam():
    """`link(carry_columns=...)` accepts any column; only declared ones survive.

    Carrying is not declaring. The point payload emits the same fixed key set as
    the detection payload, so an undeclared column reaches ``Result.points`` in
    memory and is still gone from the document.
    """
    result = _result()
    detections = result.detections.assign(detector_scratch=42.0)
    carried = link(detections, _calib(), max_distance_px=6.0,
                   carry_columns=["detector_scratch"])
    assert "detector_scratch" in carried.columns, "link carries undeclared columns"

    doc = result_to_dict(
        Result(source=result.source, calib=result.calib, detections=detections,
               points=carried),
        include_detections=False,
    )
    assert "detector_scratch" not in doc["tracks"][0]["points"][0]

"""After a geometry edit the measurement contract says dynamics were withheld.

Rates stay withheld after a geometry edit. Before the
fix the curated result still carried the source run's
``measurement_contract.dynamics_status == "measured"`` beside
``summary.dynamics.status == "stale_after_geometry_curation"`` and no segments.
``withheld`` is the contract's existing value for a run whose dynamics exist
but are not reported.
"""

from __future__ import annotations

import pandas as pd

from mtrack import curation
from mtrack.types import SEGMENT_COLUMNS

from test_curation import _straight_result  # noqa: E402

PERSON = {"kind": "human", "name": "A Curator"}
T0 = "2026-11-13T09:00:00Z"


def _measured_result():
    result = _straight_result()
    result.segments = pd.DataFrame(
        [
            {
                "track_id": tid, "segment_index": 0, "kind": "growth",
                "start_frame": 0, "end_frame": 11, "duration_s": 22.0,
                "length_um": 3.6, "speed_um_min": 9.8, "r2": 0.99,
            }
            for tid in range(4)
        ],
        columns=list(SEGMENT_COLUMNS),
    )
    result.params = dict(
        result.params,
        measurement_contract={"marker_mode": "comet", "dynamics_status": "measured"},
        dynamics={"status": "ok", "comet_mode": True},
    )
    return result


def _curate(result, op):
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    edit = curation.add_operations(result, log, [op], author=PERSON, at=T0)
    return curation.apply_curation(result, edit.document)


def test_a_geometry_edit_records_dynamics_as_withheld_in_the_measurement_contract():
    result = _measured_result()
    curated = _curate(
        result,
        {"op": "move_point", "track_id": 1, "frame": 5, "y_px": 39.0, "x_px": 30.0},
    )
    assert curated.summary["dynamics"]["status"] == "stale_after_geometry_curation"
    assert curated.params["measurement_contract"] == {
        "marker_mode": "comet",
        "dynamics_status": "withheld",
    }
    # The source result's params are not changed in place.
    assert result.params["measurement_contract"]["dynamics_status"] == "measured"


def test_a_status_only_curation_keeps_the_measured_status():
    result = _measured_result()
    curated = _curate(result, {"op": "reject_track", "track_id": 1})
    assert curated.params["measurement_contract"]["dynamics_status"] == "measured"
    assert curated.summary["dynamics"].get("status") != "stale_after_geometry_curation"

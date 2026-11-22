"""Region selections: a mixed track is crossing-or-mixed, an unobserved one is neither.

The earlier region
selection test used full-width label bands, so every track was ``stable`` or
``unassigned``: ``crossing_or_mixed`` could select no ``mixed`` track, and
``outside`` could select a track with no observed point, and nothing failed.
"""

from __future__ import annotations

import numpy as np

from mtrack import curation
from mtrack.link import track_statistics
from mtrack.regions import assign_regions

from test_curation import _straight_result  # noqa: E402

T0 = "2026-11-13T09:00:00Z"


def _labels(result):
    labels = np.zeros((result.source.height_px, result.source.width_px), dtype=np.int32)
    # Track 0 starts inside region 1 and leaves it into background: "mixed".
    labels[0:30, 0:30] = 1
    return labels


def _select(result, membership):
    report = assign_regions(result, _labels(result))
    log = curation.new_curation(result, curator="A Curator", created_at=T0)
    statuses = {t["track_id"]: t["status"] for t in report["tracks"]}
    selected = curation.select_tracks(
        result, log, "region_membership", regions=report, membership=membership
    )["track_ids"]
    return statuses, selected


def test_crossing_or_mixed_selects_a_track_that_leaves_a_region_into_background():
    statuses, selected = _select(_straight_result(), "crossing_or_mixed")
    assert statuses[0] == "mixed"
    assert selected == [0]


def test_outside_skips_a_track_with_no_observed_point():
    result = _straight_result()
    points = result.points.copy()
    points.loc[points["track_id"] == 3, ["gap", "det_id"]] = [True, -1]
    result.points = points
    result.track_stats = track_statistics(points, result.calib)
    statuses, selected = _select(result, "outside")
    assert statuses[3] == "no_observations"
    assert statuses[1] == statuses[2] == "unassigned"
    assert selected == [1, 2]

"""Region comparisons keep to one rate gate.

A comparison between two regions stands on those two regions' counts: a
pooled field whose own rate is withheld does not remove it. Each side of a
comparison must pass the rate gate before a rate or a ratio is printed or
stored. Cases from a reviewer's planted-count checks.
"""
from __future__ import annotations

import numpy as np

from mtrack import events
from test_events_endings import _result


def _stripes(spec):
    """Comets in vertical stripes: ``spec`` is (endings, intervals at risk, x0, x1, label).

    Every comet ends inside its stripe. A comet with five detections adds one
    interval at risk; each detection beyond the fifth adds one more.
    """
    tracks, labels = [], np.zeros((400, 200), np.int32)
    for endings, intervals, x0, x1, label in spec:
        labels[:, x0:x1] = label
        extra, remainder = divmod(intervals - endings, endings)
        per_column = 25
        for i in range(endings):
            life = 5 + extra + (i < remainder)
            f0 = 5 + (i % 7) * 2
            frames = np.arange(f0, f0 + life)
            y = 20 + 14 * (i % per_column)
            x = x0 + 3 + 5 * (i // per_column)
            assert x + 0.2 * life < x1 - 1, "stripe too narrow"
            tracks.append((frames, y + 0 * frames, x + 0.2 * (frames - f0)))
    return _result(tracks, n_frames=80), labels


def test_two_bounded_regions_are_compared_when_only_the_pooled_rate_is_withheld():
    # Two inner regions at 24 endings in 36 and 38 intervals; the rest of the
    # field ends nearly every interval (220 in 221).
    result, labels = _stripes([(24, 36, 0, 30, 1), (24, 38, 30, 60, 2), (220, 221, 60, 200, 0)])
    rates = events.region_rates(result, labels, {1: "inner A", 2: "inner B"}, compare_within_regions=True)
    a, b = rates["regions"]
    assert (a["endings"], a["intervals_at_risk"], b["endings"], b["intervals_at_risk"]) == (24, 36, 24, 38)
    assert a["ci95_per_min"] is not None and b["ci95_per_min"] is not None
    first = rates["comparison"][0]
    assert first["ratio"] is not None and first["ratio_ci95"] is not None
    assert not rates["first_line"].startswith("Comet disappearance rate withheld")
    assert len(rates["lines"]) == 2  # the ratio's interval, then the per-region list
    assert "Ratio" in rates["lines"][0] and "withheld" not in rates["lines"][0]


def test_a_comparison_needs_both_sides_to_pass_the_rate_gate():
    # The rest of the field (everything outside the region) ends in every
    # interval at risk, so it has no rate; the region's own rate stands.
    result, labels = _stripes([(24, 120, 0, 60, 1), (30, 30, 60, 200, 0)])
    rates = events.region_rates(result, labels, {1: "slow"})
    assert rates["rest"]["status"] == "withheld" and rates["rest"]["rate_per_min"] is None
    assert rates["regions"][0]["status"] != "withheld"
    c = rates["comparison"][0]
    assert c["outside"]["rate_per_min"] is None and c["outside"]["status"] == "withheld"
    assert c["ratio"] is None and c["ratio_ci95"] is None
    text = " ".join([rates["first_line"], *rates["lines"]])
    assert "Ratio" not in text and "against" not in text


def test_a_comparison_with_23_endings_outside_publishes_no_outside_rate():
    result, labels = _stripes([(24, 120, 0, 60, 1), (23, 60, 60, 200, 0)])
    c = events.region_rates(result, labels, {1: "slow"})["comparison"][0]
    assert c["outside"]["endings"] == 23
    assert c["outside"]["rate_per_min"] is None and c["ratio"] is None

"""A region's disappearance rate is printed only with its 95% interval.

The gate: at least 24 endings, and an interval at risk that did not end.
Then the exact binomial 95% interval of the ending probability per interval
has both ends, so more endings, or more intervals at risk, never turn a
printed rate into a withheld one. The Poisson bound on the count used before
withheld 25 endings in 36 intervals but printed 24 in 36, and printed 24 in
30 with no interval at all.
"""
from __future__ import annotations

import json

import numpy as np
import pytest
from scipy.stats import beta

import mtrack
from mtrack import events
from mtrack.regions import main
from test_events_endings import _result


def _field(endings: int, intervals: int):
    """``endings`` comets ending in the left half after 1 or 2 intervals at risk; 200 long ones on the right."""
    tracks = []
    for i in range(endings):
        life = 6 if i < intervals - endings else 5  # five detections: 1 interval at risk; six: 2
        f0 = 10 + (i % 5) * 3
        frames = np.arange(f0, f0 + life)
        tracks.append((frames, 20 + 14 * (i % 25) + 0 * frames, 20 + 0.5 * (frames - f0) + 6 * (i // 25)))
    for i in range(200):
        f0 = 5 + (i % 40)
        frames = np.arange(f0, f0 + 25)
        tracks.append((frames, 10 + 1.9 * i + 0 * frames, 120 + 0.5 * (frames - f0)))
    return _result(tracks, n_frames=80)


def _left(endings, intervals):
    labels = np.zeros((400, 200), np.int32)
    labels[:, :100] = 1
    return events.region_rates(_field(endings, intervals), labels, {1: "left"})["regions"][0]


def _oracle(k, n):
    """A reviewer's rule, from scipy's beta directly: both ends of the binomial 95% interval exist."""
    if k < events.MIN_ENDINGS or k >= n:
        return None
    return beta.ppf(0.025, k, n - k + 1), beta.ppf(0.975, k + 1, n - k)


@pytest.mark.parametrize("endings, intervals, shown", [
    (23, 30, False), (24, 30, True), (24, 36, True), (25, 36, True), (25, 50, True), (24, 24, False)])
def test_the_rate_gate_is_monotone(endings, intervals, shown):
    block = _left(endings, intervals)
    assert (block["endings"], block["intervals_at_risk"]) == (endings, intervals)
    assert (block["status"] != "withheld") is shown is (_oracle(endings, intervals) is not None)
    if shown:
        lo, hi = block["ci95_per_min"]
        p_lo, p_hi = _oracle(endings, intervals)
        assert lo == pytest.approx(-np.log1p(-p_lo) * 60, rel=1e-5)
        assert hi == pytest.approx(-np.log1p(-p_hi) * 60, rel=1e-5)
        assert lo < block["rate_per_min"] < hi
    else:
        assert block["rate_per_min"] is None and block["ci95_per_min"] is None


def test_every_interval_ending_is_withheld_with_its_reason():
    block = _left(24, 24)
    assert block["reason"] == "all 24 intervals at risk ended, so the rate has no upper end"


def test_regions_command_prints_a_rate_with_its_interval_at_24_in_30(tmp_path, capsys):
    path = tmp_path / "run.mtrack.json"
    result = _field(24, 30)
    result.points["det_id"] = -1  # no detection table is written with this hand-built result
    mtrack.write_result(result, path)
    assert main(["--result", str(path), "--part", "left", "--output", str(tmp_path / "l.regions.json")]) == 0
    printed = capsys.readouterr().out
    record = json.loads((tmp_path / "l.regions.json").read_text())
    left = record["disappearance"]["regions"][0]
    assert left["endings"] == 24 and left["status"] != "withheld"
    lo, hi = left["ci95_per_min"]
    assert lo < left["rate_per_min"] < hi and left["rate_per_min"] == pytest.approx(96.57, abs=0.01)
    assert "no upper end" not in printed and "Too few" not in printed


@pytest.mark.parametrize("endings, intervals, withheld", [(23, 30, True), (24, 30, False), (24, 24, True)])
def test_the_roi_rate_passes_the_same_gate(endings, intervals, withheld):
    from mtrack import trust

    summary = {"analysis_region": {"kind": "rectangle"}, "dynamics": {"catastrophe": {"risk_set": {
        "n_events_upper": endings, "intervals_at_risk_upper": intervals}}}}
    reason = trust._roi_few_endings({}, summary)
    assert (reason is not None) is withheld is (_oracle(endings, intervals) is None)
    if endings == intervals:
        assert reason == "All 24 intervals at risk inside the region of interest ended, so the rate has no upper end."


@pytest.mark.parametrize("endings, intervals, words", [
    (23, 30, "Too few comet endings to compare: 23 outside right (a rate needs 24)"),
    (24, 24, "No rate outside right: its 95% interval has no upper end (24 endings"),
])
def test_the_headline_names_the_outside_when_it_fails_the_gate(endings, intervals, words):
    """The region passes the gate and the field outside it does not: the headline names the outside."""
    labels = np.zeros((400, 200), np.int32)
    labels[:, 100:] = 1
    out = events.region_rates(_field(endings, intervals), labels, {1: "right"})
    assert out["regions"][0]["status"] != "withheld"
    assert out["first_line"].startswith(words), out["first_line"]

"""Comet endings and the disappearance rate by region (mtrack.events).

The rows are the numerator of the result's own disappearance rate; regions and
the rest of the field add up to the whole field; a comet crossing a region's
edge is no ending; a half with a higher ending rate is found; a region with
too few endings is withheld.
"""
from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import dynamics, events
from mtrack.types import Calibration, Result, SourceMeta

DT = 1.0
PX = 0.1


def _result(tracks, *, n_frames=80, shape=(400, 200)) -> Result:
    """A comet result from straight growth tracks, summarised by compute_summary.

    ``tracks`` is a list of (frames, ys, xs). Each track is one growth segment.
    """
    points, segments = [], []
    for tid, (frames, ys, xs) in enumerate(tracks):
        frames = np.asarray(frames, int)
        for f, y, x in zip(frames, ys, xs):
            points.append((tid, int(f), float(y), float(x), len(points), False))
        length = math.hypot(ys[-1] - ys[0], xs[-1] - xs[0]) * PX
        duration = (frames[-1] - frames[0]) * DT
        segments.append((tid, 0, "growth", int(frames[0]), int(frames[-1]), duration, length,
                         length / duration * 60.0, 1.0, False))
    pts = pd.DataFrame(points, columns=["track_id", "frame", "y_px", "x_px", "det_id", "gap"])
    seg = pd.DataFrame(segments, columns=["track_id", "segment_index", "kind", "start_frame",
                                          "end_frame", "duration_s", "length_um", "speed_um_min",
                                          "r2", "backward"])
    calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="metadata",
                        pixel_size_source="metadata", frame_interval_source="metadata")
    summary = dynamics.compute_summary(
        pts, pd.DataFrame(), seg, calib, comet_mode=True, n_frames=n_frames, shape_yx=shape,
        min_track_length_frames=5, max_gap_frames=2)
    res = Result(source=SourceMeta(n_frames=n_frames, height_px=shape[0], width_px=shape[1]),
                 calib=calib, points=pts, segments=seg, summary=summary,
                 params={"dynamics": {"comet_mode": True}})
    # Regions reassess the source's trust; this hand-built result lacks the QC
    # measures the rules need, so it carries the block a passing run stores.
    from mtrack import trust  # noqa: PLC0415

    block = trust.trust_for_result(res)
    block["event_rates"] = {**block["event_rates"], "status": "usable_with_caveats", "blocking": []}
    res.qc = {**res.qc, "trust": block, "trust_rules_revision": trust.TRUST_RULES_REVISION}
    return res


def _simulated_halves(h_left=0.25, h_right=0.08, n_per_side=300, seed=0) -> Result:
    """Comets growing straight down; after the 5th detection each frame ends one
    with probability h_left in the left half and h_right in the right half."""
    rng = np.random.default_rng(seed)
    tracks = []
    for side, h in (("left", h_left), ("right", h_right)):
        for _ in range(n_per_side):
            x = rng.uniform(10, 90) if side == "left" else rng.uniform(110, 190)
            start = int(rng.integers(0, 50))
            n = 5 + int(rng.geometric(h)) - 1
            frames = np.arange(start, min(start + n, 80))
            ys = 20.0 + np.arange(frames.size) * 1.5
            tracks.append((frames, ys, np.full(frames.size, x)))
    return _result(tracks)


def _halves(shape=(400, 200)):
    labels = np.zeros(shape, np.int32)
    labels[:, :100] = 1
    return labels, {1: "left"}


def test_rows_are_the_numerator_of_the_whole_field_rate():
    res = _simulated_halves()
    risk = res.summary["dynamics"]["catastrophe"]["risk_set"]
    rows = events.comet_endings(res)
    assert list(rows.columns) == list(events.COLUMNS)
    assert len(rows) == risk["n_events_upper"]
    assert int((~rows["at_field_edge"]).sum()) == risk["n_events_excluding_border"]
    assert set(rows["kind"]) == {"ending"}
    assert np.allclose(rows["time_s"], rows["frame"] * DT)
    record = events.events_record(res)
    assert record["n_rows"] == len(rows) and record["columns"] == list(events.COLUMNS)
    json.dumps(record, allow_nan=False)


def test_region_and_rest_add_up_to_the_whole_field_and_the_result():
    res = _simulated_halves()
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    whole, rest, (left,) = rates["whole_field"], rates["rest"], rates["regions"]
    risk = res.summary["dynamics"]["catastrophe"]["risk_set"]
    assert whole["endings"] == risk["n_events_upper"]
    assert whole["intervals_at_risk"] == risk["intervals_at_risk_upper"]
    assert left["endings"] + rest["endings"] == whole["endings"]
    assert left["intervals_at_risk"] + rest["intervals_at_risk"] == whole["intervals_at_risk"]
    stored = res.summary["catastrophe_freq_per_min"]["upper"]
    assert whole["rate_per_min"] == pytest.approx(stored, rel=1e-6)


def test_a_half_with_a_higher_ending_rate_is_found():
    res = _simulated_halves(h_left=0.25, h_right=0.08)
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    left, rest = rates["regions"][0], rates["rest"]
    truth_left = -math.log(1 - 0.25) * 60.0
    truth_right = -math.log(1 - 0.08) * 60.0
    assert left["ci95_per_min"][0] <= truth_left <= left["ci95_per_min"][1]
    assert rest["ci95_per_min"][0] <= truth_right <= rest["ci95_per_min"][1]
    cmp = rates["comparison"][0]
    assert cmp["within_error"] is False and cmp["ratio_ci95"][0] > 2.0
    assert rates["first_line"].startswith("Comets disappear ")
    assert "times as often in the left" in rates["first_line"]


def test_equal_halves_are_within_the_error():
    res = _simulated_halves(h_left=0.12, h_right=0.12, seed=3)
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    assert rates["comparison"][0]["within_error"] is True
    assert "within the error" in rates["first_line"]


def test_a_comet_crossing_the_edge_is_not_an_ending_there():
    # Grows left to right across x = 100 and ends at x = 150 (right half); a
    # second one crosses and is still growing at the last frame (no ending).
    frames = np.arange(10, 30)
    ending = (frames, np.full(frames.size, 200.0), 50.0 + 5.0 * np.arange(frames.size))
    frames2 = np.arange(60, 80)
    alive = (frames2, np.full(frames2.size, 300.0), 50.0 + 5.0 * np.arange(frames2.size))
    res = _result([ending, alive])
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    left, rest, whole = rates["regions"][0], rates["rest"], rates["whole_field"]
    assert whole["endings"] == 1
    assert left["endings"] == 0 and rest["endings"] == 1
    assert left["intervals_at_risk"] > 0  # the left half kept its growth time
    assert left["intervals_at_risk"] + rest["intervals_at_risk"] == whole["intervals_at_risk"]
    rows = events.comet_endings(res)
    assert len(rows) == 1 and rows.loc[0, "x_px"] > 100


def test_a_tiny_region_is_withheld_with_its_count():
    res = _simulated_halves()
    labels = np.zeros((400, 200), np.int32)
    labels[30:36, 0:12] = 1
    rates = events.region_rates(res, labels, {1: "corner"})
    corner = rates["regions"][0]
    assert corner["endings"] < events.MIN_ENDINGS
    assert corner["status"] == "withheld" and corner["rate_per_min"] is None
    assert corner["reason"].startswith(f"only {corner['endings']} ending")
    assert corner["upper_bound_per_min"] > 0 and "95% bound" in corner["reason"]
    assert rates["comparison"][0]["ratio"] is None
    # The rule is about the count: at a high ending chance the rate's interval reaches 61% above
    # it at 24 endings (sY 16), so no sentence promises 50% for the rate.
    assert "the count's 95% interval" in corner["reason"]
    assert "of its count" in rates["min_endings_rule"] and "61% above" in rates["min_endings_rule"]
    assert "its 95% interval reaches more than 50% above it" not in corner["reason"]


def test_the_minimum_comes_from_the_poisson_interval():
    from scipy.stats import chi2

    k = events.MIN_ENDINGS
    assert chi2.ppf(0.975, 2 * (k + 1)) / 2 <= 1.5 * k
    assert chi2.ppf(0.975, 2 * k) / 2 > 1.5 * (k - 1)


def test_named_parts_and_overlap_refusal():
    labels, names = events.part_labels((100, 200), ["lower left", "upper right"])
    assert names == {1: "lower left", 2: "upper right"}
    assert labels[99, 0] == 1 and labels[0, 199] == 2 and labels[0, 0] == 0
    assert events.canonical_part("Bottom-Left") == "lower left"
    with pytest.raises(ValueError, match="overlaps"):
        events.part_labels((100, 200), ["left", "lower left"])
    with pytest.raises(ValueError, match="cell body"):
        events.part_labels((100, 200), ["near the cell body"])
    poly, pnames = events.part_labels((100, 200), [], [("box", [(10, 10), (10, 50), (50, 50), (50, 10)])])
    assert pnames == {1: "box"} and poly[30, 30] == 1 and poly[80, 80] == 0


def test_picture_is_a_small_png(tmp_path):
    res = _simulated_halves()
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    out = events.picture(res, labels, names, rates, tmp_path / "regions.png")
    data = out.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) < 300_000


def test_tracked_movie_rows_equal_the_numerator():
    from mtrack import synth

    movie, _truth = synth.simulate_preset("easy")
    res = mtrack.track(movie)
    risk = res.summary["dynamics"]["catastrophe"]["risk_set"]
    rows = events.comet_endings(res)
    assert len(rows) == risk["n_events_upper"]
    assert int((~rows["at_field_edge"]).sum()) == risk["n_events_excluding_border"]
    # events.py walks the risk set itself (it also needs the intervals); its endings must be
    # dynamics' endings, row for row.
    rule = dynamics.comet_disappearance_endings(
        res.points, res.segments, res.summary, n_frames=res.source.n_frames,
        shape_yx=(res.source.height_px, res.source.width_px))
    rule = rule.sort_values(["frame", "track_id"], kind="stable").reset_index(drop=True)
    pd.testing.assert_frame_equal(rows[list(rule.columns)].reset_index(drop=True), rule, check_dtype=False)
    labels, names = events.part_labels((movie.frames.shape[1], movie.frames.shape[2]), list(events.QUARTERS))
    rates = events.region_rates(res, labels, names)
    assert sum(r["endings"] for r in rates["regions"]) + rates["rest"]["endings"] == len(rows)
    assert (sum(r["intervals_at_risk"] for r in rates["regions"]) + rates["rest"]["intervals_at_risk"]
            == risk["intervals_at_risk_upper"])


def test_regions_command_names_parts_and_writes_picture_and_rows(tmp_path, capsys):
    from mtrack import synth
    from mtrack.regions import main

    movie, _truth = synth.simulate_preset("easy")
    result_path = tmp_path / "run.mtrack.json"
    mtrack.write_result(mtrack.track(movie), result_path)
    out = tmp_path / "ll.regions.json"
    assert main(["--result", str(result_path), "--part", "lower left", "--output", str(out)]) == 0
    printed = capsys.readouterr().out
    record = json.loads(out.read_text())
    block = record["disappearance"]
    assert printed.splitlines()[0] == block["first_line"]
    assert record["regions"][0]["name"] == "lower left"
    assert record["regions"][0]["disappearance"] == block["regions"][0]
    assert record["provenance"]["review_status"] == "unreviewed"  # regions mtrack drew: no person reviewed them
    assert record["files"] == {"picture": "ll.regions.png", "endings_csv": "ll.regions-endings.csv",
                               "labels": "ll.regions-labels.tif"}
    assert (tmp_path / "ll.regions.png").stat().st_size < 300_000
    rows = (tmp_path / "ll.regions-endings.csv").read_text().splitlines()
    assert rows[0] == "track_id,frame,time_s,y_px,x_px,kind,at_field_edge,region"
    assert len(rows) - 1 == block["whole_field"]["endings"]
    # No region named: the four quarters (no movie, so no cell body).
    auto = tmp_path / "auto.regions.json"
    assert main(["--result", str(result_path), "--output", str(auto)]) == 0
    record = json.loads(auto.read_text())
    assert [r["name"] for r in record["regions"]] == list(events.QUARTERS)
    assert "no movie was given" in record["disappearance"]["division_reason"]
    with pytest.raises(SystemExit):
        main(["--result", str(result_path), "--part", "lower left", "--labels", "x.tif",
              "--output", str(tmp_path / "x.json"), "--bogus"])
    assert main(["--result", str(result_path), "--part", "left", "--part", "lower left",
                 "--output", str(tmp_path / "bad.json")]) == 2
    assert "overlaps" in capsys.readouterr().err


@pytest.mark.parametrize("width", [60, 20, 8])
def test_strips_censor_exits_and_bound_tiny_regions(width):
    """Check --roi strips 60, 20 and 8 px wide on the easy
    preset (45 frames) from one whole-field track. A comet leaving the
    strip is no ending there, the strip and the rest add up, and a strip with
    too few endings gives an upper bound instead of a rate."""
    from mtrack import synth

    movie, _truth = synth.simulate_preset("easy", n_frames=45)
    res = mtrack.track(movie, _settings_search=False)
    h, w = movie.frames.shape[1:]
    y0, x0, y1, x1 = 20, 80 - width / 2, 140, 80 + width / 2
    labels, names = events.part_labels((h, w), [], [("strip", [(y0, x0), (y0, x1), (y1, x1), (y1, x0)])])
    rates = events.region_rates(res, labels, names)
    strip, rest, whole = rates["regions"][0], rates["rest"], rates["whole_field"]
    assert strip["endings"] + rest["endings"] == whole["endings"]
    assert strip["intervals_at_risk"] + rest["intervals_at_risk"] == whole["intervals_at_risk"]
    # Every ending counted in the strip is a comet last seen inside it.
    rows = events.comet_endings(res)
    inside = events._sample(labels, rows["frame"].to_numpy(), rows["y_px"].to_numpy(), rows["x_px"].to_numpy())
    assert int((inside == 1).sum()) == strip["endings"]
    assert strip["status"] == "withheld" and strip["rate_per_min"] is None
    if strip["intervals_at_risk"]:
        assert strip["upper_bound_per_min"] > 0 and "95% bound" in strip["reason"]


def _tip_result() -> Result:
    """Labelled tips: each track grows, shrinks, is rescued and grows again (or a pause
    bridges growth into shrinkage), so the result's own counts hold catastrophes and rescues."""
    points, segments = [], []
    plans = [
        [("growth", 0, 10), ("shrink", 10, 16), ("growth", 16, 30)],
        [("growth", 5, 15), ("pause", 15, 19), ("shrink", 19, 25)],
        [("shrink", 2, 8), ("growth", 8, 20), ("shrink", 20, 26), ("growth", 26, 40)],
    ]
    for tid, plan in enumerate(plans):
        x0 = 30.0 + 120.0 * (tid % 2)
        y = 100.0 + 80.0 * tid
        pos = x0
        seen = {}
        for index, (kind, a, b) in enumerate(plan):
            step = {"growth": 1.0, "shrink": -2.0, "pause": 0.0}[kind]
            for f in range(a, b + 1):
                if f not in seen:
                    seen[f] = pos + step * (f - a)
            length = step * (b - a) * PX
            segments.append((tid, index, kind, a, b, (b - a) * DT, length,
                             length / ((b - a) * DT) * 60.0, 1.0, False))
            pos = pos + step * (b - a)
        for f in sorted(seen):
            points.append((tid, f, y, seen[f], len(points), False))
    pts = pd.DataFrame(points, columns=["track_id", "frame", "y_px", "x_px", "det_id", "gap"])
    seg = pd.DataFrame(segments, columns=["track_id", "segment_index", "kind", "start_frame",
                                          "end_frame", "duration_s", "length_um", "speed_um_min",
                                          "r2", "backward"])
    calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="metadata",
                        pixel_size_source="metadata", frame_interval_source="metadata")
    summary = dynamics.compute_summary(pts, pd.DataFrame(), seg, calib, comet_mode=False,
                                       n_frames=60, shape_yx=(400, 200))
    return Result(source=SourceMeta(n_frames=60, height_px=400, width_px=200), calib=calib,
                  points=pts, segments=seg, summary=summary,
                  params={"dynamics": {"comet_mode": False}})


def test_labelled_tip_rows_are_the_results_catastrophes_and_rescues(tmp_path):
    res = _tip_result()
    dyn = res.summary["dynamics"]
    rows = events.comet_endings(res)
    assert int((rows["kind"] == "catastrophe").sum()) == dyn["catastrophe"]["n_events"] == 3
    assert int((rows["kind"] == "rescue").sum()) == dyn["rescue"]["n_events"] == 3
    # The pause between growth and shrinkage is bridged: the catastrophe is where shrinkage began.
    bridged = rows[(rows["track_id"] == 1) & (rows["kind"] == "catastrophe")]
    assert list(bridged["frame"]) == [19]
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    assert rates["marker"] == "labelled_tip"
    left, rest, whole = rates["regions"][0], rates["rest"], rates["whole_field"]
    assert left["catastrophes"] + rest["catastrophes"] == whole["catastrophes"] == 3
    assert left["rescues"] + rest["rescues"] == whole["rescues"] == 3
    assert left["growth_time_min"] + rest["growth_time_min"] == pytest.approx(whole["growth_time_min"])
    assert whole["growth_time_min"] == pytest.approx(dyn["time_growth_min"])
    out = events.picture(res, labels, names, rates, tmp_path / "tips.png")
    assert out.stat().st_size < 300_000


def test_a_drawn_region_is_never_refused_as_transposed(tmp_path, monkeypatch):
    """The swapped-axes check is for label files; a y,x polygon or a named part cannot be transposed."""
    from mtrack import interop, synth
    from mtrack.regions import main

    movie, _truth = synth.simulate_preset("easy")
    result_path = tmp_path / "run.mtrack.json"
    mtrack.write_result(mtrack.track(movie), result_path)

    def transposed(*_args, **_kwargs):
        raise ValueError("The label image looks transposed")

    monkeypatch.setattr(interop, "check_labels_against_points", transposed)
    out = tmp_path / "box.regions.json"
    box = "box=20,20;20,120;120,120;120,20"
    assert main(["--result", str(result_path), "--region", box, "--output", str(out)]) == 0
    assert json.loads(out.read_text())["regions"][0]["name"] == "box"
    assert main(["--result", str(result_path), "--part", "left", "--output", str(tmp_path / "l.json")]) == 0


def test_a_review_leaves_rejected_tracks_out_of_endings_and_region_rates():
    """After a rejection, a split and a merge, the endings and region rates
    count the same tracks as the reviewed result's own disappearance rate."""
    from mtrack.curation import (apply_curation, merge_tracks, new_curation, reject_tracks,
                                 split_track)

    import copy

    from mtrack.link import track_statistics

    sim = _simulated_halves(n_per_side=150)
    seg = dynamics.segment_tracks(sim.points, sim.calib, comet_mode=True)
    res = Result(source=sim.source, calib=sim.calib, points=sim.points,
                 track_stats=track_statistics(sim.points, sim.calib), segments=seg,
                 params={"dynamics": copy.deepcopy(seg.attrs["mtrack_dynamics"]),
                         "link": {"max_gap_frames": 2, "min_track_length_frames": 5}})
    res.summary = dynamics.compute_summary(
        res.points, res.track_stats, seg, res.calib, comet_mode=True, n_frames=80,
        shape_yx=(400, 200), min_track_length_frames=5, max_gap_frames=2)
    who = {"kind": "human", "name": "test"}
    spans = res.points.groupby("track_id")["frame"].agg(["min", "max", "size"])
    long_ids = [int(t) for t in spans.index[spans["size"] >= 12]]
    doc = new_curation(res, curator="test")
    doc = reject_tracks(res, doc, list(range(0, 300, 3)), author=who).document
    split_id = next(t for t in long_ids if t % 3)
    doc = split_track(res, doc, split_id, int(spans.loc[split_id, "min"]) + 6, author=who).document
    a = next(int(t) for t in spans.index if t % 3 and t != split_id and spans.loc[t, "max"] < 40)
    b = next(int(t) for t in spans.index if t % 3 and t not in (split_id, a)
             and spans.loc[t, "min"] > spans.loc[a, "max"] + 1)
    doc = merge_tracks(res, doc, a, b, author=who).document
    curated = apply_curation(res, doc)
    assert (curated.track_stats["status"] == "rejected").sum() == 100
    assert curated.params["curation"]["dynamics_provenance"]["recomputed_track_ids"]
    risk = curated.summary["dynamics"]["catastrophe"]["risk_set"]
    rows = events.comet_endings(curated)
    assert len(rows) == risk["n_events_upper"]
    rejected = set(curated.track_stats.loc[curated.track_stats["status"] == "rejected", "track_id"])
    assert not set(rows["track_id"]) & rejected
    labels, names = _halves()
    whole = events.region_rates(curated, labels, names)["whole_field"]
    assert whole["endings"] == risk["n_events_upper"]
    assert whole["intervals_at_risk"] == risk["intervals_at_risk_upper"]
    stored = curated.summary["catastrophe_freq_per_min"]["upper"]
    assert whole["rate_per_min"] == pytest.approx(stored, rel=1e-6)


def test_a_region_with_a_tenth_of_the_rate_is_named_not_no_part_stands_out():
    """Two large regions at 10 per min and a small one at 1 per min: the first
    line names the low one, not "no part stands out"."""
    dt = 0.01
    counts = [(10000, 6000000), (10000, 6000000), (24, 144000)]
    regions = [dict(events._rate_block(name, e, n, dt, "usable", None), region_id=i)
               for i, (name, (e, n)) in enumerate(zip(("A", "B", "protected region"), counts), 1)]
    total_e, total_i = sum(e for e, _ in counts), sum(n for _, n in counts)
    whole = events._rate_block("whole field", total_e, total_i, dt, "usable", None)
    rest = events._rate_block("rest", 0, 0, dt, "usable", None)
    comparison = []
    for e, n in counts:
        ratio, ci = events._ratio(e, n, total_e - e, total_i - n, dt)
        comparison.append({"ratio": ratio, "ratio_ci95": ci, "within_error": ci[0] <= 1 <= ci[1],
                           "outside": events._rate_block("rest", total_e - e, total_i - n, dt,
                                                         "usable", None)})
    head, interval, _ = events._reply_lines(regions, rest, comparison, whole)
    assert head.startswith("Comets disappear least often in protected region: 0.10 times"), head
    assert len(head.split()) < 25
    # The head gives the ratio once; the next line adds only its interval.
    assert interval.startswith("95% interval 0.06 to 0.15"), interval
    assert "Ratio" not in interval and "0.10" not in interval


def test_a_withheld_tip_frequency_prints_no_number_anywhere():
    """A region line said "withheld" after printing 3.7 catastrophes and 3.0 rescues per minute."""
    import re

    from mtrack.regions import _region_line

    res = _tip_result()
    labels, names = _halves()
    rates = events.region_rates(res, labels, names)
    blocks = [*rates["regions"], rates["rest"], rates["whole_field"]]
    assert all(block["status"] == "withheld" for block in blocks)  # 3 catastrophes, under MIN_ENDINGS
    rate = re.compile(r"\d\.\d")
    for block in blocks:
        assert block["catastrophe_per_min"] is None and block["rescue_per_min"] is None, block
        line = _region_line(block)
        assert "withheld" in line and "per min" not in line and not rate.search(line), line
    for line in [rates["first_line"], *rates["lines"]]:
        assert not rate.search(line) and "n/a" not in line, line


def test_the_reply_gives_a_standout_ratio_once():
    """"1.3 times" in the first line was repeated as "Ratio 1.30" in the next (aL finding 7)."""
    dt = 0.01
    counts = [(1000, 600000), (1000, 600000), (300, 120000)]
    regions = [dict(events._rate_block(name, e, n, dt, "usable", None), region_id=i)
               for i, (name, (e, n)) in enumerate(zip(("A", "B", "busy region"), counts), 1)]
    total_e, total_i = sum(e for e, _ in counts), sum(n for _, n in counts)
    whole = events._rate_block("whole field", total_e, total_i, dt, "usable", None)
    rest = events._rate_block("rest", 0, 0, dt, "usable", None)
    comparison = []
    for e, n in counts:
        ratio, ci = events._ratio(e, n, total_e - e, total_i - n, dt)
        comparison.append({"ratio": ratio, "ratio_ci95": ci, "within_error": ci[0] <= 1 <= ci[1],
                           "outside": events._rate_block("rest", total_e - e, total_i - n, dt,
                                                         "usable", None)})
    head, interval, _ = events._reply_lines(regions, rest, comparison, whole)
    assert head.startswith("Comets disappear most often in busy region:") and " times " in head, head
    assert interval.startswith("95% interval "), interval
    assert "Ratio" not in interval

"""Small simulations of the trust and biology rules, each with a known answer."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from mtrack import biology
from mtrack.dynamics import compute_summary
from mtrack.link import track_statistics
from mtrack.types import Calibration, Result, SourceMeta


def exact_tracks(paths, *, comet=True, n_frames=45, flags=(), depth=None, qc=None, dt=1.0):
    """Tracks with prescribed positions and phases: (y, x, start frame, [(kind, intervals, vy, vx)])."""
    calib = Calibration(0.1, dt, "user")
    points, segments = [], []
    for tid, (y, x, start, phases) in enumerate(paths):
        points.append(dict(track_id=tid, frame=start, y_px=y, x_px=x, gap=False, det_id=len(points)))
        for index, (kind, intervals, vy, vx) in enumerate(phases):
            stop = start + intervals
            distance = np.hypot(vy, vx) * intervals * calib.pixel_size_um
            segments.append(dict(track_id=tid, segment_index=index, kind=kind, start_frame=start,
                                 end_frame=stop, duration_s=intervals * dt, length_um=distance,
                                 speed_um_min=distance * 60 / (intervals * dt), r2=1.0))
            for frame in range(start + 1, stop + 1):
                y += vy
                x += vx
                points.append(dict(track_id=tid, frame=frame, y_px=y, x_px=x, gap=False, det_id=len(points)))
            start = stop
    load = {}
    if depth == "plane":
        load = {"source_z_index": 2, "source_n_z_planes": 5}
    elif depth == "merged":
        load = {"source_n_z_planes": 5}
    result = Result(source=SourceMeta(n_frames=n_frames, height_px=128, width_px=128,
                                      effective_axes="TZYX" if depth else "TYX",
                                      z_reduction=load.get("source_z_index") if depth == "plane"
                                      else "max" if depth == "merged" else None),
                    calib=calib, params={"load": load, "link": {"max_gap_frames": 2}},
                    points=pd.DataFrame(points), segments=pd.DataFrame(segments),
                    qc=dict(qc or {}), flags=list(flags))
    result.track_stats = track_statistics(result.points, calib)
    result.summary = compute_summary(
        result.points, result.track_stats, result.segments, calib,
        comet_mode=comet, n_frames=n_frames, shape_yx=(128, 128),
        min_track_length_frames=5, max_gap_frames=2,
    )
    return result


def _lifetime(result):
    return biology.measure(result, n_boot=10)["measurements"]["growth_lifetime"]


def test_only_a_track_entering_at_the_field_edge_is_censored_for_lifetime():
    """A comet first seen at the edge is censored; growth from an observed rescue near the edge is not."""
    entrant = exact_tracks([
        (30, 3, 4, [("growth", 8, 0, 2)]),
        (40, 20, 4, [("growth", 12, 0, 2)]),
    ])
    life = _lifetime(entrant)
    assert life["n"]["segments"] == 1
    assert life["value"] == 12.0

    rescue = exact_tracks([
        (30, 18, 4, [("shrink", 7, 0, -2), ("growth", 8, 0, 2), ("shrink", 5, 0, -2)]),
        (40, 34, 4, [("shrink", 7, 0, -2), ("growth", 12, 0, 2), ("shrink", 5, 0, -2)]),
    ], comet=False)
    assert rescue.points.query("track_id == 0 and frame == 11").x_px.iloc[0] == 4
    life = _lifetime(rescue)
    assert life["n"]["segments"] == 2
    assert life["value"] == 10.0


def test_new_comets_with_no_time_to_count_are_not_measurable_and_export():
    """Births are counted after the start window; a movie with no frame left gives a row with no number."""
    mask = np.ones((128, 128), dtype=bool)

    def movie(n_frames, starts):
        return exact_tracks([(20 + 5 * i, 40, f, [("growth", 4, 0, 2)]) for i, f in enumerate(starts)],
                            n_frames=n_frames)

    rate = biology.measure(movie(24, [0, 1, 2, 3, 7, 19]), cell_mask=mask, n_boot=10)["measurements"]
    rate = rate["appearance_rate"]
    assert rate["n"]["new_tracks"] == 3
    assert abs(rate["value"] - 3 * 100 / ((118 * 118 * .01) * 17 / 60)) < 1e-6

    doc = biology.measure(movie(7, [1, 2]), cell_mask=mask, n_boot=10)
    doc["table_text"] = biology.format_table(doc)
    short = doc["measurements"]["appearance_rate"]
    assert short["value"] is None
    assert "too short" in short["not_measurable"]
    json.dumps(doc, allow_nan=False, default=biology._json_default)


def test_drift_hidden_by_equal_speeds_keeps_the_caveat():
    """Equal speeds in balanced directions hide a drift: 21.6 µm/min reads 12, so 'usable' must not stand."""
    from mtrack.trust import trust_for_result
    from mtrack.types import Flag

    observed = [(2, 0)] * 20 + [(-2, 0)] * 20 + [(0, 2)] * 2 + [(0, -2)] * 2
    result = exact_tracks([(10 + 2 * i, 55, 4, [("growth", 8, *v)]) for i, v in enumerate(observed)],
                          qc={"expected_step_px_at_20um_min": 20 / 6},
                          flags=[Flag("warn", "drift_not_estimable", "No drift estimate.")])
    growth = trust_for_result(result)["growth_rate"]
    assert growth["status"] == "usable_with_caveats"
    assert "drift_not_estimable" in [c["code"] for c in growth["caveats"]]


def _flag(code, text):
    from mtrack.types import Flag

    return Flag("warn", code, text)


def test_regions_reassess_an_older_result_and_print_no_withheld_rate(tmp_path):
    """One z plane withholds the rate; a result stored under older rules must not show it by region."""
    from mtrack.events import region_rates
    from mtrack.io import read_result, write_result
    from mtrack.trust import TRUST_RULES_REVISION, trust_for_result

    plane = exact_tracks([(10 + 3 * i, 20, 4, [("growth", 8, 0, 1.2)]) for i in range(30)],
                         flags=[_flag("z_plane_2d", "The depth of the measurement is limited.")], depth="plane")
    trust = trust_for_result(plane)
    stale = dict(trust, event_rates=dict(trust["event_rates"], status="usable_with_caveats", blocking=[]))
    plane.qc = {**plane.qc, "trust": stale, "trust_rules_revision": TRUST_RULES_REVISION - 1}
    write_result(plane, tmp_path / "plane.json", include_detections=False)
    stored = read_result(tmp_path / "plane.json")
    labels = np.ones((128, 128), dtype=int)
    halves = labels.copy()
    halves[55:, :] = 2
    for lab, names in ((labels, {1: "all"}), (halves, {1: "top", 2: "bottom"})):
        block = region_rates(stored, lab, names)
        assert block["whole_field"]["status"] == "withheld"
        assert block["whole_field"]["rate_per_min"] is None
        assert all(c["outside"]["rate_per_min"] is None for c in block["comparison"])
        printed = " ".join([block["first_line"], *block["lines"]])
        assert "/min" not in printed and "per min" not in printed
        assert ".." not in printed


def test_regions_withhold_tip_frequencies_the_source_withholds(tmp_path):
    """Labelled tips with a withheld source and no stored trust block print no frequency by region."""
    from mtrack.events import region_rates
    from mtrack.io import read_result, write_result

    phases = [("growth", 6, 0, 2), ("shrink", 5, 0, -3), ("growth", 6, 0, 2)]
    tips = exact_tracks([(10 + 3 * i, 40, 4, phases) for i in range(30)], comet=False,
                        flags=[_flag("linking_too_permissive", "Spots cannot be linked reliably.")])
    write_result(tips, tmp_path / "tips.json", include_detections=False)
    whole = region_rates(read_result(tmp_path / "tips.json"), np.ones((128, 128), dtype=int), {1: "all"})
    whole = whole["whole_field"]
    assert whole["status"] == "withheld"
    assert whole["catastrophe_per_min"] is None and whole["rescue_per_min"] is None


def test_a_region_of_interest_with_few_endings_withholds_the_rate():
    """Withhold the ROI disappearance rate for one interior ending. The minimum is 24, as
    for labelled regions.
    """
    from mtrack.dynamics import compute_summary
    from mtrack.events import MIN_ENDINGS
    from mtrack.trust import trust_for_result

    roi = exact_tracks([(45, 20, 4, [("growth", 7, 0, 2)]), (55, 27, 4, [("growth", 6, 0, 2)])])
    roi.summary = compute_summary(roi.points, roi.track_stats, roi.segments, roi.calib, comet_mode=True,
                                  n_frames=45, shape_yx=(128, 128), min_track_length_frames=5,
                                  max_gap_frames=2, analysis_region=(5, 5, 122, 40))
    assert roi.summary["dynamics"]["catastrophe"]["risk_set"]["n_events_upper"] == 1
    events = trust_for_result(roi)["event_rates"]
    assert events["status"] == "withheld"
    assert [b["code"] for b in events["blocking"]] == ["roi_few_endings"]
    assert f"needs at least {MIN_ENDINGS}" in events["line"]


def test_shrinkage_is_checked_on_its_own_when_no_growth_was_fitted():
    """Shrink-only labelled tips at a true 18.0 µm/min are measured, not hidden behind absent growth."""
    from mtrack.trust import trust_for_result

    shrink = exact_tracks([(10 + 3 * i, 80, 4, [("shrink", 8, 0, -3)]) for i in range(30)], comet=False)
    assert abs(shrink.summary["shrink_rate_um_min"]["median"] - 18.0) < 1e-6
    entry = trust_for_result(shrink)["shrinkage_rate"]
    assert entry["status"] != "not_measured"
    assert "no shrinkage segment was fitted" not in entry["line"]


def test_the_disappearance_interval_says_what_it_assumes():
    """Garwood coverage holds for independent counts; synchronised endings broke it (53.18% in one check)."""
    rows = [(10 + 3 * i, 40, 4, [("growth", 8, 0, 2)]) for i in range(30)]
    text = biology.measure(exact_tracks(rows), n_boot=10)["measurements"]["comet_disappearance"]["definition"]
    assert "covers at least 95%" not in text
    assert "It assumes comets end independently" in text

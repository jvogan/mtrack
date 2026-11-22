"""Gallery tile facts: the path-speed median and the track counts they name.

Two defects: "Path speed, median" was described as net displacement and showed
the raw summary median, not the QC-qualified one; and on a curated result
"Linked tracks: before the minimum-length filter" showed the curated
non-rejected count (65 where 251 were linked), while the tile count included
rejected tracks.
"""

from __future__ import annotations

import mtrack
from mtrack import gallery, synth, viewer


def _doc(*, statuses, summary, link=None, qc=None):
    tracks = [{"id": i, "status": s, "points": []} for i, s in enumerate(statuses)]
    doc = {"summary": summary, "tracks": tracks, "params": {}}
    if link is not None:
        doc["params"]["link"] = link
    if qc is not None:
        doc["qc"] = qc
    return doc


def _fact(facts, label):
    found = [f for f in facts if f["label"] == label]
    return found[0] if found else None


def test_linked_tracks_reads_the_pre_filter_record_on_a_curated_result():
    doc = _doc(statuses=["verified"] * 3 + ["rejected"] * 2 + ["unreviewed"] * 4,
               summary={"n_tracks": 7, "n_tracks_analysed": 7, "n_detections": 900},
               link={"n_tracks_before_filter": 31})
    facts = gallery._facts(doc, True, True)
    assert _fact(facts, "Linked tracks")["value"] == 31
    assert _fact(facts, "Tracks in result")["value"] == 9
    assert _fact(facts, "Tracks in result")["detail"] == "2 rejected"
    assert _fact(facts, "Analysed tracks")["value"] == 7


def test_a_curated_result_without_the_link_record_shows_no_pre_filter_count():
    doc = _doc(statuses=["rejected", "verified", "unreviewed"],
               summary={"n_tracks": 2, "n_tracks_analysed": 2})
    assert _fact(gallery._facts(doc, True, True), "Linked tracks") is None


def test_an_uncurated_result_without_the_link_record_keeps_the_summary_count():
    doc = _doc(statuses=["unreviewed"] * 3, summary={"n_tracks": 12, "n_tracks_analysed": 3})
    assert _fact(gallery._facts(doc, True, True), "Linked tracks")["value"] == 12


def test_the_track_table_counts_rejected_tracks():
    doc = _doc(statuses=["rejected", "verified", "rejected", "unreviewed"], summary={})
    table = gallery._track_table(doc, 1, True, True)
    assert table["n"] == 4 and table["rejected"] == 2


def test_path_speed_shows_the_qc_qualified_median():
    report = {"raw_median_um_min": 12.0, "reportable_median_um_min": 10.0,
              "n_tracks_considered": 3, "n_tracks_eligible": 2}
    doc = _doc(statuses=["unreviewed"] * 3, summary={"median_path_speed_um_min": 12.0},
               qc={"path_speed_report": report})
    facts = gallery._facts(doc, True, True)
    fact = _fact(facts, "Path speed, median")
    assert fact["value"] == 10.0
    assert "net displacement" not in fact["detail"]
    assert "path length over elapsed time" in fact["detail"] and "2 of 3 tracks pass path-speed QC" in fact["detail"]
    assert _fact(facts, "Path speed, raw median") is None


def test_a_null_reportable_median_is_not_replaced_by_the_raw_one():
    report = {"raw_median_um_min": 14.77, "reportable_median_um_min": None,
              "n_tracks_considered": 4, "n_tracks_eligible": 0}
    doc = _doc(statuses=["unreviewed"] * 4, summary={"median_path_speed_um_min": 14.77},
               qc={"path_speed_report": report})
    facts = gallery._facts(doc, True, True)
    assert _fact(facts, "Path speed, median")["value"] is None
    assert _fact(facts, "Path speed, raw median") is None


def test_a_curated_result_with_created_tracks_and_no_rejections_shows_no_summary_n_tracks():
    doc = _doc(statuses=["verified", "unreviewed", "unreviewed"], summary={"n_tracks": 3, "n_tracks_analysed": 3})
    facts = gallery._facts(doc, True, True)
    assert _fact(facts, "Linked tracks") is None
    assert _fact(facts, "Tracks in result")["detail"] == "0 rejected"


def test_path_speed_without_a_qc_report_is_labelled_raw():
    doc = _doc(statuses=["unreviewed"], summary={"median_path_speed_um_min": 12.0})
    facts = gallery._facts(doc, True, True)
    assert _fact(facts, "Path speed, median") is None
    fact = _fact(facts, "Path speed, raw median")
    assert fact["value"] == 12.0 and "not QC-qualified" in fact["detail"]


def _tracked_tile(**link):
    # 40 frames give 15 growth segments at the automatic distance: 24 frames
    # gave 9, under trust.GROWTH_MIN_SEGMENTS, which withholds the rate.
    movie, _truth = synth.simulate_preset("easy", n_frames=40, height_px=72, width_px=88, seed=1)
    result = mtrack.track(movie, keep_movie=True, method="dog", auto_params=False, sigma_px=1.3,
                          threshold_snr=5.0, min_separation_px=2.4, edge_margin_px=2.4,
                          link_method="lap_motion", max_gap_frames=2,
                          min_track_length_frames=5, comet_mode=True, **link)
    doc = viewer.result_to_dict(result)
    entry = gallery.build_payload([gallery.from_result(doc, movie=result.movie)])["items"][0]
    return doc, entry


def test_a_tracked_result_tile_shows_the_reportable_median_and_the_link_record():
    doc, entry = _tracked_tile()
    assert doc["qc"]["trust"]["growth_rate"]["status"] != "withheld", doc["qc"]["trust"]["growth_rate"]
    report = doc["qc"]["path_speed_report"]
    speed = _fact(entry["facts"], "Path speed, median")
    assert speed["value"] == gallery._number(report["reportable_median_um_min"])
    assert _fact(entry["facts"], "Linked tracks")["value"] == doc["params"]["link"]["n_tracks_before_filter"]


def test_a_tile_whose_growth_rate_is_withheld_for_linking_shows_no_path_speed():
    """A 5 px linking distance cuts this movie's comet steps off, so the
    growth rate is withheld, and the path speed rests on the same tracks."""
    doc, entry = _tracked_tile(max_distance_px=5.0)
    growth = doc["qc"]["trust"]["growth_rate"]
    assert growth["status"] == "withheld", growth
    assert all(reason["source"] != "calibration" for reason in growth["blocking"])
    assert not [fact for fact in entry["facts"] if fact["label"].startswith("Path speed")]
    assert _fact(entry["facts"], "Linked tracks")["value"] == doc["params"]["link"]["n_tracks_before_filter"]


def test_duration_and_raw_path_speed_read_their_own_fields_and_units():
    doc = _doc(statuses=["unreviewed"], summary={"median_path_speed_um_min": 12.5, "mean_track_duration_s": 42.0})
    facts = gallery._facts(doc, True, True)
    assert _fact(facts, "Path speed, raw median")["value"] == 12.5
    duration = _fact(facts, "Track duration, mean")
    assert duration["value"] == 42.0 and duration["unit"] == "s"

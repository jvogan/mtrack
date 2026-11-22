"""Gallery tiles show the growth median for usable and caveated trust statuses, withhold
the other medians, identify synthetic results and mark tracks excluded from the
path-speed median. These tests read the embedded data. ``viewer/gallery-smoke.mjs``
checks the rendered page.
"""

from __future__ import annotations

import copy
import dataclasses
import json

import pytest

import mtrack
from mtrack import gallery, synth, viewer

TRACKING = {
    "method": "dog", "auto_params": False, "sigma_px": 1.3, "threshold_snr": 5.0,
    "min_separation_px": 2.4, "edge_margin_px": 2.4, "link_method": "lap_motion",
    "max_distance_px": 5.0, "max_gap_frames": 2, "min_track_length_frames": 5,
    "comet_mode": True,
}
USABLE_LINE = "Growth rate usable: median 12.34 µm/min (IQR 10.00–14.00), 9 segments from 9 tracks."
WITHHELD_LINE = "Growth rate withheld: pixel size unknown; supply it to get µm/min."
#: The blocking reason behind WITHHELD_LINE. A withheld entry must name one:
#: an entry withheld with no reason is a block the pages cannot read.
CALIBRATION_REASON = {"code": "pixel_size_unknown", "source": "calibration",
                      "reason": "Pixel size unknown; supply it to get µm/min."}
DRIFT_REASON = {"code": "drift_uncorrected", "source": "flag",
                "reason": "Stage drift was measured but not removed; re-run with --correct-drift."}


@pytest.fixture(scope="module")
def tracked():
    movie, _truth = synth.simulate_preset("easy", n_frames=24, height_px=72, width_px=88, seed=1)
    return mtrack.track(movie, keep_movie=True, **TRACKING)


def _doc(result):
    return viewer.result_to_dict(result, include_detections=False)


def _entry(doc, frames, **item):
    tile = gallery.GalleryItem(label=item.pop("label", "movie"), frames=frames, result=doc,
                               source=dict(doc["source"]) if doc else {}, **item)
    return gallery.build_payload([tile])["items"][0]


def _with_growth(doc, status, line, median=12.3456, reason=CALIBRATION_REASON):
    doc = copy.deepcopy(doc)
    doc["summary"]["growth_rate_um_min"] = {"median": median, "iqr": [10.0, 14.0], "n": 9,
                                            "n_tracks_contributing": 9}
    doc["qc"]["trust"]["growth_rate"] = {
        "status": status, "blocking": [reason] if status == "withheld" else [], "caveats": [],
        "line": line,
    }
    return doc


def _growth_fact(entry):
    found = [f for f in entry["facts"] if f["label"] == "Growth rate, median"]
    return found[0] if found else None


def test_a_withheld_growth_rate_is_not_in_the_page_data(tracked):
    doc = _with_growth(_doc(tracked), "withheld", WITHHELD_LINE, median=98.7654)
    entry = _entry(doc, tracked.movie.frames)
    trust = entry["trust"]["growth_rate"]
    assert trust["status"] == "withheld"
    assert trust["line"] == WITHHELD_LINE
    assert trust["median"] is None and trust["unit"] is None
    fact = _growth_fact(entry)
    assert fact is not None and fact["value"] is None
    assert entry["overlay"]["t"] and "growth_speed" not in entry["overlay"]
    # The stored median stays in the result; the page carries no copy of it.
    text = json.dumps(entry)
    assert "98.77" not in text and "98.765" not in text


def test_a_usable_growth_rate_is_copied_with_its_status_and_line(tracked):
    doc = _with_growth(_doc(tracked), "usable", USABLE_LINE)
    entry = _entry(doc, tracked.movie.frames)
    assert entry["trust"]["growth_rate"] == {
        "status": "usable", "line": USABLE_LINE, "median": 12.3456, "unit": "µm/min"}
    assert entry["trust"]["event_rates"]["status"] == doc["qc"]["trust"]["event_rates"]["status"]
    assert _growth_fact(entry)["value"] == 12.35


def test_growth_overlay_uses_counted_fits_for_all_drawn_tracks(tracked, monkeypatch):
    doc = _with_growth(_doc(tracked), "usable", USABLE_LINE)
    first, second, rejected = doc["tracks"][:3]
    doc["tracks"] = [rejected, second, first]
    rejected["status"] = "rejected"
    segment = dict(kind="growth", speed_um_min=10.012345, counts_for_growth_rate=True)
    first["segments"] = [
        segment, dict(segment, speed_um_min=14.012346),
        dict(segment, speed_um_min=60, counts_for_growth_rate=False),
        dict(segment, kind="pause", speed_um_min=0),
        dict(segment, speed_um_min=None),
    ]
    second["segments"] = [dict(segment, counts_for_growth_rate=False)]
    rejected["segments"] = [dict(segment, speed_um_min=43)]
    monkeypatch.setattr(gallery, "MAX_TRACK_ROWS", 0)
    entry = _entry(doc, tracked.movie.frames)

    assert entry["tracks"]["shown"] == 0
    overlay = entry["overlay"]
    assert list(dict.fromkeys(overlay["t"])) == sorted(t["id"] for t in doc["tracks"])
    assert dict(zip(dict.fromkeys(overlay["t"]), overlay["growth_speed"])) == {
        first["id"]: 12.0123455, second["id"]: None, rejected["id"]: None,
    }


@pytest.mark.parametrize("source_step, expected", [(1, 9.5), (2, None)])
def test_legacy_growth_overlay_uses_the_recorded_minimum_on_acquired_frames(
    tracked, source_step, expected,
):
    doc = _with_growth(_doc(tracked), "usable", USABLE_LINE)
    doc["summary"]["dynamics"]["growth_rate"] = {
        "segment_speed": "linear_fit_along_axis", "min_observations": 3,
    }
    track = doc["tracks"][0]
    doc["tracks"] = [track]
    track["points"] = [{"frame": f, "y_px": 1, "x_px": f, "gap": f == 1} for f in range(4)]
    track["segments"] = [
        dict(kind="growth", start_frame=0, end_frame=3, speed_um_min=9.5),
        dict(kind="growth", start_frame=0, end_frame=2, speed_um_min=80),
    ]
    overlay = _entry(doc, tracked.movie.frames, frame_step=source_step)["overlay"]
    assert overlay.get("growth_speed") == ([expected] if expected is not None else None)


def test_usable_with_caveats_prints_the_number_and_not_measured_does_not(tracked):
    caveat = _entry(_with_growth(_doc(tracked), "usable_with_caveats", "Growth rate usable with caveats: x."),
                    tracked.movie.frames)
    assert caveat["trust"]["growth_rate"]["median"] == 12.3456
    absent = _entry(_with_growth(_doc(tracked), "not_measured", "Growth rate not measured: no track."),
                    tracked.movie.frames)
    assert absent["trust"]["growth_rate"]["median"] is None
    assert _growth_fact(absent)["value"] == "not measured"


def test_a_result_written_before_trust_gets_no_block_and_says_so(tracked):
    doc = _doc(tracked)
    del doc["qc"]["trust"]
    doc["summary"]["growth_rate_um_min"] = {"median": 12.0, "iqr": [10.0, 14.0], "n": 9,
                                            "n_tracks_contributing": 9}
    entry = _entry(doc, tracked.movie.frames)
    assert entry["tracked"] is True and entry["trust"] is None
    assert "predates the record" in _growth_fact(entry)["detail"]


def test_an_untracked_tile_has_no_trust_block(tracked):
    entry = gallery.build_payload([gallery.from_movie(tracked.movie, label="raw")])["items"][0]
    assert entry["tracked"] is False and entry["trust"] is None


def test_the_track_list_marks_speeds_path_speed_qc_excluded(tracked):
    doc = _doc(tracked)
    ids = [t["id"] for t in doc["tracks"] if t.get("mean_speed_um_min") is not None]
    assert len(ids) >= 3
    doc["qc"]["path_speed_unreliable_track_ids"] = ids[:2]
    columns = _entry(doc, tracked.movie.frames)["tracks"]["columns"]
    marked = [tid for tid, x in zip(columns["id"], columns["speed_excluded"]) if x]
    assert marked == sorted(ids[:2])
    doc["qc"]["path_speed_unreliable_track_ids"] = []
    assert "speed_excluded" not in _entry(doc, tracked.movie.frames)["tracks"]["columns"]


def test_an_uncalibrated_track_list_marks_nothing(tracked):
    doc = _doc(tracked)
    doc["qc"]["path_speed_unreliable_track_ids"] = [t["id"] for t in doc["tracks"]][:2]
    item = gallery.GalleryItem(label="m", frames=tracked.movie.frames, result=doc,
                               source={**doc["source"], "calibration_source": None,
                                       "pixel_size_calibration_source": "assumed",
                                       "frame_interval_calibration_source": "assumed"})
    columns = gallery.build_payload([item])["items"][0]["tracks"]["columns"]
    assert all(v is None for v in columns["speed"]) and "speed_excluded" not in columns


def test_a_bundle_with_no_source_file_name_is_labelled_by_its_folder(tmp_path, tracked):
    # mtrack synth tracks an array in memory and writes result.viewer.json.
    assert _doc(tracked)["source"]["filename"] is None
    folder = tmp_path / "mtrack-synth-easy-seed1"
    folder.mkdir()
    path, _ = viewer.write_bundle(tracked, folder / "result.viewer.json")
    assert gallery.from_file(path).label == "mtrack-synth-easy-seed1/result"
    assert gallery.from_bundle(path).label == "mtrack-synth-easy-seed1/result"
    assert gallery.from_file(path, label="cell 3").label == "cell 3"
    # A name the user chose is kept.
    named, _ = viewer.write_bundle(tracked, folder / "cell07.viewer.json")
    assert gallery.from_file(named).label == "cell07"


def test_a_result_file_named_result_is_labelled_by_its_movie(tmp_path, tracked):
    # mt_track saves every run as result.json in its own folder: every tile read "result".
    source = {"filename": "DMSO_220412_cell0004_after.ome.tif"}
    assert gallery._file_label(tmp_path / "track-IuR5bG" / "result.json", {"source": source}) \
        == "DMSO_220412_cell0004_after"
    named = copy.copy(tracked)
    named.source = dataclasses.replace(tracked.source, filename="Tax_220412_cell0000_after.ome.tif")
    path, _ = viewer.write_bundle(named, tmp_path / "result.viewer.json")
    assert gallery.from_file(path).label == "Tax_220412_cell0000_after"
    # A stem the user chose still wins over the movie's name.
    assert gallery._file_label(tmp_path / "cell07.json", {"source": source}) == "cell07"


def test_the_review_sheet_rows_carry_the_figures_the_tiles_show():
    # The saved files are read back by the connector, which picks the triage v1
    # fields by name: every one of them stays. The sheet also carries the track
    # count, the growth-rate status and the usable median, because qc_verdict
    # alone ("warn" for every movie) did not say which marks rested on a usable
    # rate. The median comes from the same check the tile uses (printableRate),
    # so a withheld movie has a blank cell.
    text = gallery.template_text()
    row = ("{item_id: d.id, label: d.label, group: d.group, plane: planeText(d), filename: id.filename, "
           "source_sha256: id.source_sha256, frames_sha256: id.frames_sha256, result_id: id.result_id, "
           "analysis_result_id: id.analysis_result_id, channel: id.channel, z_reduction: id.z_reduction, "
           "tracked: d.tracked, qc_verdict: d.tracked ? d.qc.verdict : null, qc_flag_codes: "
           "d.qc.flags.map(f => f.code), n_tracks: d.tracked ? d.tracks.n : null, "
           "growth_trust: trustKey(d), growth_rate_um_min: sheetRate(d), "
           "reviewer_mark: markOf(t), reviewer_note: noteOf(t), proposed_mark: proposedMark(d)}")
    assert row in text
    assert "const sheetRate = d => { const g = printableRate(d); return g ? g.median : null; };" in text
    assert ("const CSV_COLUMNS = ['item_id', 'label', 'group', 'plane', 'filename', 'source_sha256', "
            "'frames_sha256', 'result_id', 'channel', 'z_plane', 'z_projection', 'qc_verdict', "
            "'qc_flag_codes', 'n_tracks', 'growth_trust', 'growth_rate_um_min', 'reviewer_mark', "
            "'reviewer_note', 'proposed_mark', 'record'];") in text
    # No per-quantity trust block is copied into the sheet, only the status key
    # and the median the tile prints.
    rows = text[text.index("function sheetRows()"):text.index("function markCounts()")]
    assert "d.trust" not in rows and "event_rates" not in rows


def test_the_about_preview_block_is_short_and_states_the_page_limits(tracked):
    payload = gallery.build_payload([gallery.from_movie(tracked.movie, label="raw")],
                                    max_tile_px=96, max_frames=40)
    note = payload["notes"]["previews"]
    assert note == ("Previews show up to 96 px and 40 frames. Longer movies skip frames. "
                    "Contrast is scaled per tile, so brightness is not comparable.")
    assert len(note.split()) <= 30


def _break(doc, how):
    """The same broken shapes as ``test_viewer.BROKEN_TRUST``."""
    trust = doc["qc"]["trust"]
    if how == "withheld_without_reason":
        trust["growth_rate"]["blocking"] = []
    elif how == "unknown_event_status":
        trust["event_rates"]["status"] = "provisional"
    elif how == "no_routine_notes":
        del trust["routine_notes"]
    elif how == "not_an_object":
        doc["qc"]["trust"] = "usable"
    elif how == "reason_on_usable":
        trust["growth_rate"]["status"] = "usable"
    else:
        raise AssertionError(how)
    return doc


@pytest.mark.parametrize("how", ["withheld_without_reason", "unknown_event_status",
                                 "no_routine_notes", "not_an_object", "reason_on_usable"])
def test_an_unreadable_trust_block_prints_no_number(tracked, how):
    """An invalid trust block reads as "status unreadable" and supplies no median to the
    page.
    """
    doc = _break(_with_growth(_doc(tracked), "withheld", WITHHELD_LINE, median=98.7654,
                              reason=DRIFT_REASON), how)
    entry = _entry(doc, tracked.movie.frames)
    trust = entry["trust"]["growth_rate"]
    assert trust["status"] == "unreadable"
    assert trust["median"] is None and trust["unit"] is None
    assert trust["line"].startswith("Status unreadable: ")
    assert "predates" not in trust["line"]
    fact = _growth_fact(entry)
    assert fact is not None and fact["value"] == "status unreadable"
    assert "predates" not in fact["detail"]
    text = json.dumps(entry)
    assert "98.77" not in text and "98.765" not in text


def test_a_rejected_calibration_gives_path_speeds_in_pixels_per_frame(tracked):
    """A pixel size of 107 µm/px gives path speeds about 1000 times too large
    in µm/min (rd-pages S1). When a blocking reason names the calibration,
    the focus view shows path speeds in px/frame, as the tracking page does,
    and says that path speed is not the growth rate."""
    doc = _with_growth(_doc(tracked), "withheld", WITHHELD_LINE, median=98.7654)
    entry = _entry(doc, tracked.movie.frames)
    speed = [f for f in entry["facts"] if f["label"].startswith("Path speed")]
    assert speed and speed[0]["unit"] == "px/frame", entry["facts"]
    assert "not the growth rate" in speed[0]["detail"]
    assert entry["tracks"]["speed_unit"] == "px/frame"
    usable = _entry(_with_growth(_doc(tracked), "usable", USABLE_LINE), tracked.movie.frames)
    speed = [f for f in usable["facts"] if f["label"].startswith("Path speed")]
    assert speed and speed[0]["unit"] == "µm/min" and "not the growth rate" not in speed[0]["detail"]
    not_measured = _entry(_with_growth(_doc(tracked), "not_measured", "Growth rate not measured: x."),
                          tracked.movie.frames)
    speed = [f for f in not_measured["facts"] if f["label"].startswith("Path speed")]
    assert speed and speed[0]["unit"] == "µm/min" and "not the growth rate" in speed[0]["detail"]


def _speed_facts(entry):
    return [f for f in entry["facts"] if f["label"].startswith("Path speed")]


@pytest.mark.parametrize("reasons", [[DRIFT_REASON], [CALIBRATION_REASON, DRIFT_REASON]])
def test_no_path_speed_fact_beside_a_rate_withheld_for_more_than_calibration(tracked, reasons):
    """The tile printed "Path speed, median" beside a growth rate withheld for
    crowding; the command line and the connector hide it, because the path
    speed rests on the same tracks. Only a rate withheld for its calibration
    alone keeps its px/frame speed (the test above)."""
    doc = _with_growth(_doc(tracked), "withheld", "Growth rate withheld: drift.")
    doc["qc"]["trust"]["growth_rate"]["blocking"] = reasons
    report = doc["qc"].get("path_speed_report") or {}
    medians = [v for v in (doc["summary"].get("median_path_speed_um_min"), report.get("reportable_median_um_min"))
               if isinstance(v, float)]
    assert medians
    entry = _entry(doc, tracked.movie.frames)
    assert _speed_facts(entry) == [], entry["facts"]
    facts = json.dumps(entry["facts"])
    for v in medians:
        assert f"{v:.2f}" not in facts and str(round(v, 6)) not in facts
    # Per-track speeds stay: they are what a reviewer inspects.
    assert any(v is not None for v in entry["tracks"]["columns"]["speed"])


def test_no_path_speed_fact_beside_an_unreadable_trust_block(tracked):
    doc = _break(_with_growth(_doc(tracked), "usable", USABLE_LINE), "unknown_event_status")
    assert _speed_facts(_entry(doc, tracked.movie.frames)) == []
    del doc["qc"]["trust"]
    assert _speed_facts(_entry(doc, tracked.movie.frames))


def test_tile_actions_keep_mtracks_suggestion_off_the_preview() -> None:
    # Suggestions remain available in the tile's actions and review sheet.
    text = gallery.template_text()
    assert ("const PROPOSAL = {usable: 'keep', usable_with_caveats: 'keep', "
            "withheld: 'needs_fix', not_measured: 'needs_fix'};") in text
    assert "return p === 'keep' && d.trust.event_rates.status === 'withheld' ? null : p;" in text
    assert "const p = m ? null : proposedMark(t.d);" in text
    assert "t.pm.hidden = !m;" in text
    assert "t.suggestion.textContent = p ? 'mtrack suggests ' + MARK_TEXT[p]" in text

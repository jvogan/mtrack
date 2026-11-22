"""One test decides whether a result is curated, for the tag and the track facts.

A curation that only adds tracks leaves every status "unreviewed", yet the
result is curated: it carries ``params.curation`` and the ``human_curated``
flag. Its tile must not call its tracks "tracks that passed the length
filter", because a created track never met that filter, and the "curated"
tag and the track facts must come from the same decision.
"""

from __future__ import annotations

import pytest

import mtrack
from mtrack import gallery, synth, viewer
from mtrack.io import _document_result_identity

_FLAG = {"level": "info", "code": "human_curated", "message": "1 manual curation operation(s) were replayed"}


def _doc(statuses, *, curation=None, flagged=False):
    tracks = [{"id": i, "status": s, "points": []} for i, s in enumerate(statuses)]
    doc = {"summary": {"n_tracks": len(statuses), "n_tracks_analysed": len(statuses)},
           "tracks": tracks, "params": {"link": {"n_tracks_before_filter": 9}}}
    if curation is not None:
        doc["params"]["curation"] = curation
    if flagged:
        doc["qc"] = {"flags": [dict(_FLAG)]}
    return doc


def _fact(facts, label):
    found = [f for f in facts if f["label"] == label]
    return found[0] if found else None


def test_a_curation_that_only_adds_tracks_is_not_called_length_filtered():
    doc = _doc(["unreviewed"] * 4, curation={"created_track_ids": [3]}, flagged=True)
    fact = _fact(gallery._facts(doc, True, True), "Tracks in result")
    assert fact["value"] == 4
    assert fact["detail"] == "0 rejected"


@pytest.mark.parametrize(("curation", "flagged"), [({"created_track_ids": [3]}, False), (None, True)],
                         ids=["curation-record-alone", "flag-alone"])
def test_either_curation_record_alone_marks_the_result_curated(curation, flagged):
    doc = _doc(["unreviewed"] * 4, curation=curation, flagged=flagged)
    assert _fact(gallery._facts(doc, True, True), "Tracks in result")["detail"] == "0 rejected"


def test_an_uncurated_result_keeps_the_length_filter_wording():
    doc = _doc(["unreviewed"] * 4)
    assert _fact(gallery._facts(doc, True, True), "Tracks in result")["detail"] == "tracks that passed the length filter"


@pytest.mark.parametrize("n_rejected", [0, 2])
def test_the_curated_tag_and_the_track_facts_agree(n_rejected):
    movie, _truth = synth.simulate_preset("easy", n_frames=24, height_px=72, width_px=88, seed=1)
    result = mtrack.track(movie, keep_movie=True, method="dog", auto_params=False, sigma_px=1.3,
                          threshold_snr=5.0, min_separation_px=2.4, edge_margin_px=2.4,
                          link_method="lap_motion", max_distance_px=5.0, max_gap_frames=2,
                          min_track_length_frames=5, comet_mode=True)
    doc = viewer.result_to_dict(result)
    assert len(doc["tracks"]) > n_rejected
    for track in doc["tracks"]:
        track["status"] = "unreviewed"
    for track in doc["tracks"][:n_rejected]:
        track["status"] = "rejected"
    doc["params"]["curation"] = {"created_track_ids": [doc["tracks"][-1]["id"]]}
    doc.setdefault("qc", {}).setdefault("flags", []).append(dict(_FLAG))
    doc["result_id"] = _document_result_identity(doc)
    entry = gallery.build_payload([gallery.from_result(doc, movie=result.movie)])["items"][0]
    fact = _fact(entry["facts"], "Tracks in result")
    assert entry["curation"]["curated"] is True
    # The tile line reads "<tracks.n> tracks in the table (<tracks.rejected> rejected)".
    assert fact["value"] == entry["tracks"]["n"] == len(doc["tracks"])
    assert entry["tracks"]["rejected"] == n_rejected
    assert fact["detail"] == f"{entry['tracks']['rejected']} rejected"

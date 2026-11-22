"""Spots or tracks from another tool come in with the column names a person's CSV carries.

x, y, t, Frame, track, id and the like are read as mtrack's names in any
letter case, and the result says which column was read as what. A table whose
columns cannot be told apart is refused in one line naming what is missing.
"""

from __future__ import annotations

import warnings

import pandas as pd
import pytest

import mtrack
from mtrack import interop, synth


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def movie():
    return synth.simulate_preset("easy", n_frames=40)[0]


@pytest.fixture(scope="module")
def own(movie):
    return mtrack.track(movie, compute_hash=False)


def test_spots_with_frame_x_and_y_in_capitals_are_read_and_the_reading_is_recorded(tmp_path, movie, own):
    det = own.detections[["frame", "y_px", "x_px"]]
    det.rename(columns={"frame": "FRAME", "y_px": "Y", "x_px": "X"}).to_csv(tmp_path / "spots.csv", index=False)
    res = mtrack.track(movie, detections=str(tmp_path / "spots.csv"), detector={"name": "other"},
                       compute_hash=False)
    assert res.params["detect"]["columns_read_as"] == {"FRAME": "frame", "Y": "y_px", "X": "x_px"}
    assert len(res.detections) == len(det)
    from mtrack.cli import _short_reply

    # The reading stays in the result file; the reply names whose spots they are.
    assert _short_reply(res).splitlines()[1] == "Spots from other, not mtrack's detector."


def test_a_table_headed_exactly_as_fiji_writes_it_is_asked_for_its_units(tmp_path, movie, own):
    # X, Y and Frame (or Slice), spelled as Fiji spells them and nothing else, is
    # a Fiji Results table: frames from 1, units not recorded. It is not read as
    # pixels and frames from 0 without a word.
    det = own.detections[["frame", "y_px", "x_px"]]
    det.rename(columns={"frame": "Frame", "y_px": "Y", "x_px": "X"}).to_csv(tmp_path / "spots.csv", index=False)
    with pytest.raises(ValueError, match="ImageJ Results does not record the units of X and Y"):
        mtrack.track(movie, detections=str(tmp_path / "spots.csv"), detector={"name": "other"},
                     compute_hash=False)
    one_based = det.assign(frame=det["frame"] + 1)
    one_based.rename(columns={"frame": "Frame", "y_px": "Y", "x_px": "X"}).to_csv(tmp_path / "fiji.csv", index=False)
    res = mtrack.track(movie, detections=str(tmp_path / "fiji.csv"), detector={"name": "other"},
                       fiji_results_units="px", compute_hash=False)
    assert len(res.detections) == len(det)
    assert int(res.detections["frame"].min()) == int(det["frame"].min())


def test_tracks_with_track_t_x_and_y_are_read_and_measured_the_same(tmp_path, movie, own):
    written = interop.export_tracks(own, "tracks-csv", tmp_path / "t.csv")
    table = pd.read_csv(written, comment="#", float_precision="round_trip")
    table = table[["track_id", "frame", "x_px", "y_px"]]
    table.columns = ["track", "t", "x", "y"]
    table.to_csv(tmp_path / "mine.csv", index=False)
    back = mtrack.track(movie, tracks=str(tmp_path / "mine.csv"), tracker={"name": "mine"},
                        compute_hash=False)
    read = back.params["link"]["tracks_read"]
    assert read["columns_read_as"] == {"track": "track_id", "t": "frame", "y": "y_px", "x": "x_px"}
    assert back.n_tracks == own.n_tracks


@pytest.mark.parametrize("header, message", [
    ("a,b,c", "The spots table has no frame, y or x column; name them frame or t (0-based); "
              "y or y_px (pixels, 0-based, the row); x or x_px (pixels, 0-based)."),
    ("frame,x,X,y", "The spots table has columns 'x' and 'X', which could each be x; rename one."),
])
def test_spots_whose_columns_cannot_be_told_apart_are_refused_in_one_line(tmp_path, movie, header, message):
    path = tmp_path / "bad.csv"
    path.write_text(header + "\n" + ",".join(["1"] * len(header.split(","))) + "\n", encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        mtrack.track(movie, detections=str(path), detector={"name": "other"}, compute_hash=False)
    assert str(caught.value) == message
    assert "\n" not in str(caught.value)


def test_exact_names_win_over_lookalikes():
    assert interop.read_columns_as(["frame", "t", "y_px", "y", "x_px"], ("frame", "y_px", "x_px")) == {}
    assert interop.read_columns_as(["TRACK_ID", "ID", "FRAME", "x", "y"], interop.TRACK_CSV_COLUMNS) == {
        "TRACK_ID": "track_id", "FRAME": "frame", "y": "y_px", "x": "x_px"}


def test_line_1_breaks_into_sentences_of_at_most_twenty_words():
    from mtrack.cli import _short_sentences

    withheld = ("Growth rate withheld (912 segments in 880 of 1170 tracks): some tracks look like two joined "
                "spots, inflating speeds at 6.7 px, and no linking distance from 6.7 to 6.8 px gave a rate; "
                "spots from nnspot: doubled or false spots can cause this.")
    assert _short_sentences(withheld) == (
        "Growth rate withheld (912 segments in 880 of 1170 tracks). Some tracks look like two joined spots, "
        "inflating speeds at 6.7 px. No linking distance from 6.7 to 6.8 px gave a rate. Spots from nnspot: "
        "doubled or false spots can cause this.")
    usable = ("Growth rate: 15.8 µm/min, usable with caveats (464 segments in 440 of 567 tracks); drift could "
              "not be checked: no fixed features; expected error unknown.")
    assert _short_sentences(usable) == (
        "Growth rate: 15.8 µm/min, usable with caveats (464 segments in 440 of 567 tracks). Drift could "
        "not be checked: no fixed features; expected error unknown.")
    short = "Growth rate: 19.8 µm/min ±4%, usable (1224 segments in 1147 of 1373 tracks)."
    assert _short_sentences(short) == short


def test_the_supplied_spots_reply_has_one_detector_line_and_no_sentence_over_twenty_words(tmp_path, movie, own):
    import re

    from mtrack.cli import _short_reply

    own.detections[["frame", "y_px", "x_px"]].rename(columns={"y_px": "y", "x_px": "x"}).to_csv(
        tmp_path / "xy.csv", index=False)
    res = mtrack.track(movie, detections=str(tmp_path / "xy.csv"), detector={"name": "nnspot"},
                       compute_hash=False)
    reply = _short_reply(res)
    assert reply.count("nnspot") == 1 and "Detections supplied by" not in reply, reply
    for line in reply.splitlines():
        if line.startswith("Next: "):
            continue
        for sentence in re.split(r"(?<=\.)\s+(?=[A-Z])", line):
            assert len(sentence.split()) <= 20, sentence

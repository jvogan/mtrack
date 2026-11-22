"""Both replies use the same scorer with a 3 px gate. ``mt_synth`` scores linked track
points including gap-filled points. ``mt_compare`` scores detections including those
outside tracks. Each reply names its population.
"""

from __future__ import annotations

import warnings

import pytest

import mtrack
from mtrack import cli, roundtrip, synth, validate
from mtrack import compare as cmp


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def run():
    movie, truth = synth.simulate_preset("easy", n_frames=40)
    return mtrack.track(movie, compute_hash=False), truth


def test_the_comparison_scores_every_detected_spot(tmp_path, run):
    own, truth = run
    path = tmp_path / "own.json"
    mtrack.write_result(own, path)
    gt = synth.write_groundtruth(truth, tmp_path / "groundtruth.json")
    doc = cmp.compare(path, path, truth=gt, out_dir=tmp_path / "c", label_b="copy")
    every = validate.score(own.detections[["frame", "y_px", "x_px"]], truth)["detection"]
    assert doc["a"]["truth"]["precision"] == pytest.approx(every["precision"])
    assert doc["a"]["truth"]["recall"] == pytest.approx(every["recall"])
    assert doc["answer"].startswith("F1 against the truth, all detected spots: mtrack "), doc["answer"]


def test_the_comparison_names_each_sides_spots_when_they_differ(tmp_path, run):
    """A file saved without detections is scored on its tracked spots, and the line says so."""
    own, truth = run
    every, tracked = tmp_path / "every.json", tmp_path / "tracked.json"
    mtrack.write_result(own, every)
    mtrack.write_result(own, tracked, include_detections=False)
    gt = synth.write_groundtruth(truth, tmp_path / "groundtruth.json")
    doc = cmp.compare(every, tracked, truth=gt, out_dir=tmp_path / "c", label_b="copy")
    assert (doc["a"]["spots_source"], doc["b"]["spots_source"]) == ("detections", "track points")
    assert doc["answer"].startswith("F1 against the truth: mtrack "), doc["answer"]
    assert " on all its spots, copy " in doc["answer"], doc["answer"]
    assert " on its tracked spots; growth-rate error " in doc["answer"], doc["answer"]
    _within_60_words(doc)


def test_unlike_spots_with_growth_errors_and_no_movie_fit_60_words(tmp_path, run):
    """Two "mtrack" sides, a growth error each and no movie read 63 words; precision stays in compare.json."""
    own, truth = run
    every, tracked = tmp_path / "every.json", tmp_path / "tracked.json"
    mtrack.write_result(own, every)
    mtrack.write_result(own, tracked, include_detections=False)
    gt = synth.write_groundtruth(truth, tmp_path / "groundtruth.json")
    doc = cmp.compare(every, tracked, truth=gt, out_dir=tmp_path / "c")
    assert "growth-rate error" in doc["answer"] and any("not found" in line for line in doc["lines"])
    assert doc["a"]["truth"]["precision"] is not None
    _within_60_words(doc)


def _within_60_words(doc):
    """At most 60 words above the files as `mtrack compare` prints them and as mt_compare replies."""
    printed = [line for line in doc["lines"] if not line.startswith(("Picture:", "Files:"))]
    replied = [line for line in doc["lines"] if not line.startswith(("Files:", "Spots within"))]
    for body in (printed, replied):
        assert sum(len(line.split()) for line in body) <= 60, body
        for line in body:
            for sentence in line.replace(". ", "; ").split("; "):
                assert len(sentence.split()) <= 20, sentence


def test_one_tracked_point_against_every_spot_fits_the_reply(tmp_path):
    """A side scored on one track point read 71 words, past the 60-word reply."""
    from mtrack import dynamics, io, link, trust
    from mtrack.types import Calibration, Result, SourceMeta

    movie, gt = synth.simulate(seed=42, snr=6, n_frames=15, n_microtubules=4, height_px=48, width_px=48)
    spots = gt.points[~gt.points["gap"]][["frame", "y_px", "x_px"]].reset_index(drop=True)
    cal = Calibration(pixel_size_um=0.1, frame_interval_s=1, source="user")
    one = spots.iloc[[0]].assign(track_id=0, det_id=0, gap=False)
    stats = link.track_statistics(one, cal)
    seg = dynamics.segment_tracks(one, cal, comet_mode=True, orient="net")
    summary = dynamics.compute_summary(one, stats, seg, cal, comet_mode=True, n_frames=15, shape_yx=(100, 100),
                                       min_track_length_frames=5, max_gap_frames=2)
    result = Result(source=SourceMeta(n_frames=15, height_px=100, width_px=100), calib=cal, points=one,
                    track_stats=stats, segments=seg, summary=summary,
                    params={"dynamics": dynamics.dynamics_metadata(seg)})
    result.qc = {"trust": trust.trust_for_result(result), "trust_rules_revision": trust.TRUST_RULES_REVISION}
    result.source, result.calib = movie.meta, movie.calib
    result.detections = spots.assign(det_id=range(len(spots)), snr=10.0, intensity=100.0)
    every, tracked = tmp_path / "every.json", tmp_path / "tracked.json"
    io.write_result(result, every)
    io.write_result(result, tracked, include_detections=False)
    truth = synth.write_groundtruth(gt, tmp_path / "truth.json")
    doc = cmp.compare(every, tracked, truth=truth, out_dir=tmp_path / "c")
    assert doc["answer"] == ("F1 against the truth: mtrack (A) 1.00 on all its spots, "
                             "mtrack (B) 0.05 on its tracked spots."), doc["answer"]
    _within_60_words(doc)


def test_the_simulation_scores_tracked_spots_and_says_so(run):
    own, truth = run
    tracked = validate.score(own, truth)["detection"]
    assert tracked["prediction_scope"] == "tracked_points_including_interpolated_gaps"
    agreement = roundtrip._agreement(own, truth)["detection"]
    assert agreement["precision"] == pytest.approx(tracked["precision"])
    assert agreement["recall"] == pytest.approx(tracked["recall"])
    # Two different sets of spots: untracked detections lower precision, raise recall.
    every = validate.score(own.detections[["frame", "y_px", "x_px"]], truth)["detection"]
    assert (agreement["precision"], agreement["recall"]) != pytest.approx((every["precision"], every["recall"]))


@pytest.mark.parametrize("verbose", [[], ["--verbose"]])
def test_the_printed_simulation_table_names_tracked_spots(tmp_path, capsys, verbose):
    assert cli.main(["synth", "--preset", "easy", "-o", str(tmp_path / "s"), "--no-viewer-bundle", *verbose]) == 0
    rows = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert any(row.startswith("tracked spots") and "recall" in row for row in rows), rows
    assert not any(row.startswith("detection") for row in rows), rows

"""`mtrack compare`: two results of one movie, side by side, and against truth.

Every case is built on a simulated movie whose spots are known: identical
inputs agree completely, a spoiled copy gives back the exact numbers dropped
and added, tracks moved by 2 px are reported as shifted (not as paired), and
results of another movie or calibration are refused in one sentence.
"""

from __future__ import annotations

import dataclasses
import json
import warnings

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import compare as cmp
from mtrack import interop, synth
from mtrack.cli import main as cli_main
from mtrack.io import COLUMN_GUIDE


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def sim():
    movie, truth = synth.simulate_preset("easy", n_frames=40)
    return movie, truth


@pytest.fixture(scope="module")
def own(sim):
    return mtrack.track(sim[0], compute_hash=False)


@pytest.fixture()
def own_json(tmp_path, own):
    path = tmp_path / "own.json"
    mtrack.write_result(own, path)
    return path


def _spoil(own, rng, drop=0.2, add=0.1, min_dist=8.0):
    """A fifth of the spots dropped, a tenth added far from every real one."""
    det = own.detections[["frame", "y_px", "x_px"]].reset_index(drop=True)
    keep = rng.random(len(det)) >= drop
    h, w = own.source.height_px, own.source.width_px
    fake = []
    for f in rng.choice(det["frame"].unique(), size=int(round(add * len(det)))):
        here = det[det["frame"] == f][["y_px", "x_px"]].to_numpy()
        for _ in range(500):
            y, x = rng.uniform(12, h - 12), rng.uniform(12, w - 12)
            if np.hypot(here[:, 0] - y, here[:, 1] - x).min() >= min_dist:
                fake.append((int(f), y, x))
                break
    table = pd.concat([det[keep], pd.DataFrame(fake, columns=["frame", "y_px", "x_px"])])
    return table, int(keep.sum()), int((~keep).sum()), len(fake)


def _short(doc):
    """At most 60 words above the file lines; no sentence over 20 words."""
    body = [line for line in doc["lines"] if not line.startswith(("Picture:", "Files:"))]
    assert sum(len(line.split()) for line in body) <= 60, body
    for line in body:
        for sentence in line.replace(". ", "; ").split("; "):
            assert len(sentence.split()) <= 20, sentence


def test_identical_results_agree_completely(tmp_path, own_json, own):
    doc = cmp.compare(own_json, own_json, out_dir=tmp_path / "c")
    n = len(own.detections)
    assert doc["spots"]["matched"] == n
    assert doc["spots"]["only_a"] == doc["spots"]["only_b"] == 0
    assert doc["spots"]["found_pct"] == pytest.approx(100.0)
    assert doc["answer"].startswith(f"mtrack (B) finds 100% of mtrack (A)'s {n:,} spots and adds none of its own.")
    _short(doc)
    assert doc["tracks"]["a_followed"] == doc["tracks"]["a_total"] == own.n_tracks
    assert doc["tracks"]["shifted"] == 0
    assert len(doc["lines"]) <= 12
    for key in ("json", "picture", "frames_csv", "tracks_csv", "columns"):
        assert (tmp_path / "c").joinpath(doc["files"][key].rsplit("/", 1)[-1]).exists()


def test_a_spoiled_copy_gives_the_numbers_dropped_and_added(tmp_path, sim, own, own_json):
    table, kept, dropped, added = _spoil(own, np.random.default_rng(3))
    spots = tmp_path / "spoiled.csv"
    table.to_csv(spots, index=False)
    other = mtrack.track(sim[0], detections=str(spots), detector={"name": "spoiled"},
                         compute_hash=False)
    other_json = tmp_path / "spoiled.json"
    mtrack.write_result(other, other_json)
    doc = cmp.compare(own_json, other_json, out_dir=tmp_path / "c")
    assert doc["b"]["label"] == "spoiled" and doc["a"]["label"] == "mtrack"
    assert doc["spots"]["matched"] == kept
    assert doc["spots"]["only_a"] == dropped
    assert doc["spots"]["only_b"] == added
    found = round(100 * kept / len(own.detections))
    assert doc["answer"].startswith(f"spoiled finds {found}% of mtrack's {len(own.detections):,} spots")
    frames = pd.read_csv(doc["files"]["frames_csv"])
    assert list(frames.columns) == [c for c, _u, _m in COLUMN_GUIDE["compare_frames"]]
    assert frames["matched"].sum() == kept and frames["only_b"].sum() == added


def test_tracks_moved_by_two_pixels_are_reported_as_shifted(tmp_path, sim, own, own_json):
    pts = interop.observed_points(own)[["track_id", "frame", "y_px", "x_px"]]
    ids = sorted(pts["track_id"].unique())
    moved = set(ids[::5])
    pts.loc[pts["track_id"].isin(moved), "x_px"] += 2.0
    path = tmp_path / "moved.csv"
    pts.to_csv(path, index=False)
    other = mtrack.track(sim[0], tracks=str(path), tracker={"name": "moved"}, compute_hash=False)
    other_json = tmp_path / "moved.json"
    mtrack.write_result(other, other_json)
    doc = cmp.compare(own_json, other_json, out_dir=tmp_path / "c")
    shifted = set(doc["tracks"]["shifted_a_track_ids"])
    analysed = set(own.points["track_id"].unique())
    assert shifted == moved & analysed
    assert doc["tracks"]["shifted"] == len(moved & analysed)
    assert any("over 1 px apart" in line for line in doc["lines"])
    _short(doc)
    tracks = pd.read_csv(doc["files"]["tracks_csv"])
    assert list(tracks.columns) == [c for c, _u, _m in COLUMN_GUIDE["compare_tracks"]]
    a = tracks[tracks["side"] == "A"].set_index("track_id")
    assert (a.loc[sorted(moved & analysed), "status"] == "shifted").all()


def test_a_whole_pixel_offset_is_named(tmp_path, sim, own, own_json):
    table = own.detections[["frame", "y_px", "x_px"]].assign(y_px=lambda t: t["y_px"] + 1.0)
    path = tmp_path / "offset.csv"
    table.to_csv(path, index=False)
    other = mtrack.track(sim[0], detections=str(path), detector={"name": "onebased"},
                         compute_hash=False)
    other_json = tmp_path / "offset.json"
    mtrack.write_result(other, other_json)
    doc = cmp.compare(own_json, other_json, out_dir=tmp_path / "c")
    assert doc["spots"]["median_offset_px"]["dy"] == pytest.approx(1.0, abs=1e-6)
    assert any("1.0 px down" in line and "pixel origin" in line for line in doc["lines"])


def test_truth_scores_each_side(tmp_path, sim, own_json):
    truth = synth.write_groundtruth(sim[1], tmp_path / "groundtruth.json")
    doc = cmp.compare(own_json, own_json, truth=truth, out_dir=tmp_path / "c", label_b="copy")
    assert doc["answer"].startswith("F1 against the truth, all detected spots: mtrack ")
    _short(doc)
    t = doc["a"]["truth"]
    assert 0.5 < t["f1"] <= 1.0 and t["n_true_spots"] == len(sim[1].points)
    assert doc["a"]["truth"] == doc["b"]["truth"]
    assert doc["lines"][1] == "One movie is one sample: repeat with other --seed values."
    assert doc["lines"][-3].startswith("Precision ")


def test_the_picture_marks_the_true_comets(tmp_path, sim, own_json, monkeypatch):
    seen = {}
    draw = cmp.draw_picture

    def spy(*args, **kwargs):
        seen["truth"] = kwargs.get("truth_spots")
        return draw(*args, **kwargs)

    monkeypatch.setattr(cmp, "draw_picture", spy)
    truth = synth.write_groundtruth(sim[1], tmp_path / "groundtruth.json")
    doc = cmp.compare(own_json, own_json, truth=truth, out_dir=tmp_path / "c")
    points = sim[1].points
    expected = points[points["frame"] == doc["picture_frame"]]
    if "gap" in expected:
        expected = expected[~expected["gap"].astype(bool)]
    assert len(seen["truth"]) == len(expected) > 0
    assert (tmp_path / "c" / "compare.png").stat().st_size > 0
    doc = cmp.compare(own_json, own_json, out_dir=tmp_path / "d")
    assert seen["truth"] is None


def test_extra_spots_beside_shared_ones_are_counted(tmp_path, sim, own, own_json):
    det = own.detections[["frame", "y_px", "x_px"]].reset_index(drop=True)
    width = sim[0].shape_yx[1]
    # A second mark 4 px along x beside ten spots: beyond the 3 px match,
    # within 6 px of a shared spot. Spots near the right edge are skipped.
    pick = det.index[(det["x_px"] < width - 6)][:10]
    extra = det.loc[pick].assign(x_px=lambda t: t["x_px"] + 4.0)
    table = pd.concat([det, extra], ignore_index=True)
    spots = tmp_path / "doubled.csv"
    table.to_csv(spots, index=False)
    other = mtrack.track(sim[0], detections=str(spots), detector={"name": "doubled"},
                         compute_hash=False)
    other_json = tmp_path / "doubled.json"
    mtrack.write_result(other, other_json)
    doc = cmp.compare(own_json, other_json, out_dir=tmp_path / "c")
    only_b = doc["spots"]["only_b"]
    assert only_b >= 1
    assert doc["spots"]["only_b_near_shared"] == only_b
    # The count, its denominator, and whose position nearness is measured from.
    n_a = doc["spots"]["matched"] + doc["spots"]["only_a"]
    assert (
        f"of mtrack's {n_a:,} spots and adds {only_b:,} more, {only_b:,} within 6 px "
        "of shared spots. Growth rate"
    ) in doc["answer"], doc["answer"]
    _short(doc)
    # Each rate keeps its status: two caveated rates must not read as two clean ones.
    from mtrack.cli import _STATUS_WORDS

    a, b = doc["a"]["growth"], doc["b"]["growth"]
    assert a["median_um_min"] is not None and b["median_um_min"] is not None, (a, b)
    words_a, words_b = _STATUS_WORDS[a["status"]], _STATUS_WORDS[b["status"]]
    rate_a, rate_b = f"{a['median_um_min']:.1f}", f"{b['median_um_min']:.1f}"
    line = (f"Growth rate {words_a}: mtrack {rate_a}, doubled {rate_b} µm/min."
            if a["status"] == b["status"] else
            f"Growth rate: mtrack {rate_a} µm/min ({words_a}), doubled {rate_b} µm/min ({words_b}).")
    assert doc["answer"].endswith(line), doc["answer"]


def test_another_movie_or_calibration_is_refused(tmp_path, own_json, own, sim):
    movie2, truth_other = synth.simulate_preset("easy", n_frames=30)
    other = mtrack.track(movie2, compute_hash=False)
    path = tmp_path / "other.json"
    mtrack.write_result(other, path)
    with pytest.raises(ValueError, match="come from different movies"):
        cmp.compare(own_json, path, out_dir=tmp_path / "c")
    recal = mtrack.track(sim[0], pixel_size_um=0.2, compute_hash=False)
    path2 = tmp_path / "recal.json"
    mtrack.write_result(recal, path2)
    with pytest.raises(ValueError, match="use different calibrations"):
        cmp.compare(own_json, path2, out_dir=tmp_path / "c")
    truth2 = synth.write_groundtruth(truth_other, tmp_path / "gt2.json")
    with pytest.raises(ValueError, match="truth file describes another movie"):
        cmp.compare(own_json, own_json, truth=truth2, out_dir=tmp_path / "c")
    with pytest.raises(ValueError, match="must be a number of pixels"):
        cmp.compare(own_json, own_json, match_px=0, out_dir=tmp_path / "c")
    with pytest.raises(ValueError, match="is not an mtrack result file"):
        cmp.compare(tmp_path / "missing.json", own_json, out_dir=tmp_path / "c")


def _with_checksum(obj, sha256):
    """A copy of a result or a truth that records ``sha256`` for its movie."""
    return dataclasses.replace(obj, source=dataclasses.replace(obj.source, sha256=sha256))


def test_a_truth_of_another_movie_by_checksum_is_refused(tmp_path, own, sim):
    mine, other = "a" * 64, "b" * 64
    result_json = tmp_path / "own.json"
    mtrack.write_result(_with_checksum(own, mine), result_json)
    wrong = synth.write_groundtruth(_with_checksum(sim[1], other), tmp_path / "wrong.json")
    with pytest.raises(ValueError, match="truth file is for another movie") as refused:
        cmp.compare(result_json, result_json, truth=wrong, out_dir=tmp_path / "c")
    assert mine in str(refused.value) and other in str(refused.value)
    assert not (tmp_path / "c" / "compare.json").exists()
    # The same checksum, and a truth that records none, are scored.
    right = synth.write_groundtruth(_with_checksum(sim[1], mine), tmp_path / "right.json")
    unhashed = synth.write_groundtruth(sim[1], tmp_path / "unhashed.json")
    for truth, note in ((right, None), (unhashed, "The truth file records no movie checksum")):
        doc = cmp.compare(result_json, result_json, truth=truth, out_dir=tmp_path / "c")
        assert doc["answer"].startswith("F1 against the truth")
        # The record says when the checksum could not be compared; the printed lines do not.
        if note is None:
            assert doc["ground_truth_note"] is None
        else:
            assert doc["ground_truth_note"].startswith(note)
        assert not any("checksum" in line for line in doc["lines"])
    # Results that record no checksum have nothing to compare it with; one that does is enough.
    bare = tmp_path / "bare.json"
    mtrack.write_result(own, bare)
    doc = cmp.compare(bare, bare, truth=wrong, out_dir=tmp_path / "c2")
    assert doc["answer"].startswith("F1 against the truth")
    assert doc["ground_truth_note"].startswith("Neither result records a movie checksum")
    with pytest.raises(ValueError, match="truth file is for another movie"):
        cmp.compare(bare, result_json, truth=wrong, out_dir=tmp_path / "c3")
    assert cmp.compare(bare, bare, out_dir=tmp_path / "c4")["ground_truth_note"] is None


def test_a_simulator_truth_carries_its_movie_checksum_and_another_seeds_is_refused(tmp_path):
    from mtrack import roundtrip  # noqa: PLC0415
    from mtrack.io import sha256_file  # noqa: PLC0415

    folders = {seed: tmp_path / f"seed{seed}" for seed in (42, 43)}
    for seed, folder in folders.items():
        roundtrip.run("easy", folder, seed=seed, do_track=False, viewer_bundle=False)
        recorded = json.loads((folder / "groundtruth.json").read_text())["source"]["sha256"]
        assert recorded == sha256_file(folder / "movie.tif")
    result_json = tmp_path / "seed42.json"
    mtrack.write_result(mtrack.track(folders[42] / "movie.tif"), result_json)
    with pytest.raises(ValueError, match="truth file is for another movie"):
        cmp.compare(result_json, result_json, truth=folders[43] / "groundtruth.json",
                    out_dir=tmp_path / "c43")
    assert not (tmp_path / "c43" / "compare.json").exists()
    doc = cmp.compare(result_json, result_json, truth=folders[42] / "groundtruth.json",
                      out_dir=tmp_path / "c42")
    assert doc["ground_truth_note"] is None
    assert doc["a"]["truth"]["f1"] > 0.5


def _image_file(tmp_path, axes):
    """Two simulated movies as two channels (TCYX) or three z planes (TZYX) of one TIFF."""
    import tifffile  # noqa: PLC0415

    movies = [synth.simulate_preset("easy", n_frames=20, seed=s)[0] for s in (1, 2, 3)]
    count = 2 if axes == "TCYX" else 3
    frames = np.stack([m.frames for m in movies[:count]], axis=1).astype(np.uint16)
    px, dt = movies[0].calib.pixel_size_um, movies[0].calib.frame_interval_s
    path = tmp_path / f"{axes}.tif"
    tifffile.imwrite(path, frames, imagej=True, resolution=(1 / px, 1 / px),
                     metadata={"axes": axes, "unit": "um", "finterval": dt})
    return path


def _curated_truth(result, path, seed=1):
    """A truth exported from ``result``: its source record, with the points of the
    simulated movie of ``seed`` (channel or plane ``seed - 1`` of the file)."""
    from mtrack import curation  # noqa: PLC0415

    truth = synth.simulate_preset("easy", n_frames=20, seed=seed)[1]
    return curation.write_groundtruth(dataclasses.replace(truth, source=result.source), path)


def test_a_truth_of_another_channel_or_z_plane_of_the_same_file_is_refused(tmp_path):
    two = _image_file(tmp_path, "TCYX")
    results = {}
    for channel in (0, 1):
        results[channel] = mtrack.track(two, channel=channel)
        mtrack.write_result(results[channel], tmp_path / f"c{channel}.json")
    truth = _curated_truth(results[0], tmp_path / "truth_c0.json")
    with pytest.raises(ValueError, match="truth file is channel 0 and this result is channel 1") as refused:
        cmp.compare(tmp_path / "c1.json", tmp_path / "c1.json", truth=truth, out_dir=tmp_path / "x")
    assert "pass the truth written for channel 1" in str(refused.value)
    doc = cmp.compare(tmp_path / "c0.json", tmp_path / "c0.json", truth=truth, out_dir=tmp_path / "ok")
    assert doc["a"]["truth"]["f1"] > 0.5 and doc["ground_truth_note"] is None

    planes = _image_file(tmp_path, "TZYX")
    for z in (0, 2, "middle"):
        mtrack.write_result(mtrack.track(planes, z=z), tmp_path / f"z{z}.json")
    truth = _curated_truth(mtrack.track(planes, z=0), tmp_path / "truth_z0.json")
    with pytest.raises(ValueError, match="truth file is z plane 0 and this result is z plane 2"):
        cmp.compare(tmp_path / "z2.json", tmp_path / "z2.json", truth=truth, out_dir=tmp_path / "x")
    assert cmp.compare(tmp_path / "z0.json", tmp_path / "z0.json", truth=truth,
                       out_dir=tmp_path / "ok")["a"]["truth"]["f1"] > 0.5
    # The middle of three planes is plane 1: a truth named either way is scored against
    # a result named either way. A projection is not a plane.
    for z in (1, "max"):
        mtrack.write_result(mtrack.track(planes, z=z), tmp_path / f"z{z}.json")
    for source, other in (("middle", 1), (1, "middle"), ("middle", "middle")):
        truth = _curated_truth(mtrack.track(planes, z=source), tmp_path / f"truth_{source}.json", seed=2)
        assert cmp.compare(tmp_path / f"z{other}.json", tmp_path / f"z{other}.json", truth=truth,
                           out_dir=tmp_path / "ok")["a"]["truth"]["f1"] > 0.5
    with pytest.raises(ValueError, match="truth file is z plane 1 and this result is the brightest"):
        cmp.compare(tmp_path / "zmax.json", tmp_path / "zmax.json", truth=tmp_path / "truth_middle.json",
                    out_dir=tmp_path / "x")


def _stack(tmp_path, shape, axes, name):
    """A TIFF holding simulated frames in ``shape``, with the axes ImageJ records."""
    import tifffile  # noqa: PLC0415

    movie = synth.simulate_preset("easy", n_frames=shape[0], seed=1)[0]
    planes = int(np.prod(shape[1:-2]))
    frames = np.stack([movie.frames * (1 + 0.2 * k) for k in range(planes)], axis=1)
    path = tmp_path / f"{name}.tif"
    px, dt = movie.calib.pixel_size_um, movie.calib.frame_interval_s
    tifffile.imwrite(path, frames.reshape(shape).astype(np.uint16), imagej=True,
                     resolution=(1 / px, 1 / px), metadata={"axes": axes, "unit": "um", "finterval": dt})
    return path


def test_every_z_selection_of_a_one_plane_stack_is_the_same_image(tmp_path):
    movie = synth.simulate_preset("easy", n_frames=20, seed=1)[0]
    one = tmp_path / "one.npy"
    np.save(one, movie.frames[:, None])
    calib = {"pixel_size_um": movie.calib.pixel_size_um, "frame_interval_s": movie.calib.frame_interval_s}
    for z in (0, "max", "mean", "middle"):
        mtrack.write_result(mtrack.track(one, axes="TZYX", z=z, **calib), tmp_path / f"z{z}.json")
    truth = _curated_truth(mtrack.track(one, axes="TZYX", z=0, **calib), tmp_path / "truth.json")
    for z in ("max", "mean", "middle", 0):
        doc = cmp.compare(tmp_path / f"z{z}.json", tmp_path / "z0.json", truth=truth, out_dir=tmp_path / "c")
        assert doc["ground_truth_note"] is None and doc["a"]["truth"]["f1"] > 0.5


def test_a_middle_plane_truth_is_compared_as_the_plane_the_stack_depth_gives(tmp_path):
    planes = _image_file(tmp_path, "TZYX")
    for z in (0, 1):
        mtrack.write_result(mtrack.track(planes, z=z), tmp_path / f"z{z}.json")
    truth = _curated_truth(mtrack.track(planes, z="middle"), tmp_path / "truth.json", seed=2)
    with pytest.raises(ValueError, match="truth file is z plane 1 and this result is z plane 0"):
        cmp.compare(tmp_path / "z0.json", tmp_path / "z0.json", truth=truth, out_dir=tmp_path / "x")
    doc = cmp.compare(tmp_path / "z1.json", tmp_path / "z1.json", truth=truth, out_dir=tmp_path / "ok")
    assert doc["ground_truth_note"] is None and doc["a"]["truth"]["f1"] > 0.5
    # Without matching checksums the file's depth is not the truth's, so the plane is unchecked.
    doc = json.loads(truth.read_text())
    doc["source"]["sha256"] = None
    (tmp_path / "bare.json").write_text(json.dumps(doc))
    note = cmp.compare(tmp_path / "z0.json", tmp_path / "z0.json", truth=tmp_path / "bare.json",
                       out_dir=tmp_path / "bare")["ground_truth_note"]
    assert note.startswith("The truth file records no movie checksum")
    assert "names the middle z plane without the number of planes" in note and "either result's" in note


def test_one_array_read_with_its_axes_in_another_order_is_another_image(tmp_path):
    five = _stack(tmp_path, (20, 2, 2, 160, 160), "TZCYX", "five")
    for axes in ("TCZYX", "TZCYX"):
        mtrack.write_result(mtrack.track(five, axes=axes, z=1), tmp_path / f"{axes}.json")
    truth = _curated_truth(mtrack.track(five, axes="TCZYX", z=1), tmp_path / "truth.json")
    with pytest.raises(ValueError, match="truth file reads the movie's axes as TCZYX and this result as "
                       "TZCYX: these are different images; pass the truth written for axes TZCYX"):
        cmp.compare(tmp_path / "TZCYX.json", tmp_path / "TZCYX.json", truth=truth, out_dir=tmp_path / "x")
    with pytest.raises(ValueError, match="A reads the file's axes as TCZYX, B as TZCYX"):
        cmp.compare(tmp_path / "TCZYX.json", tmp_path / "TZCYX.json", out_dir=tmp_path / "x")
    assert cmp.compare(tmp_path / "TCZYX.json", tmp_path / "TCZYX.json", truth=truth,
                       out_dir=tmp_path / "ok")["ground_truth_note"] is None


def test_a_truth_is_compared_with_the_image_of_a_file_that_holds_several(tmp_path):
    import tifffile  # noqa: PLC0415

    path = tmp_path / "twins.ome.tif"
    with tifffile.TiffWriter(path, ome=True) as writer:
        for seed in (1, 2):
            frames = synth.simulate_preset("easy", n_frames=20, seed=seed)[0].frames
            writer.write(frames.astype(np.uint16), photometric="minisblack",
                         metadata={"axes": "TYX", "PhysicalSizeX": 0.107, "PhysicalSizeY": 0.107,
                                   "TimeIncrement": 2.0})
    for index in (0, 1):
        mtrack.write_result(mtrack.track(path, series=index), tmp_path / f"image{index}.json")
    truth = _curated_truth(mtrack.track(path, series=1), tmp_path / "truth.json", seed=2)
    # The exported truth does not record its image, and the record says so.
    note = cmp.compare(tmp_path / "image0.json", tmp_path / "image0.json", truth=truth,
                       out_dir=tmp_path / "c")["ground_truth_note"]
    assert note.startswith("The truth file does not say which image of the file it marks")
    # A truth that records its image is refused against another one.
    doc = json.loads(truth.read_text())
    doc["source"]["series"] = {"index": 1, "name": "", "count": 2}
    (tmp_path / "named.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="truth file is image 1 of the file and this result is image 0"):
        cmp.compare(tmp_path / "image0.json", tmp_path / "image0.json", truth=tmp_path / "named.json",
                    out_dir=tmp_path / "x")
    assert cmp.compare(tmp_path / "image1.json", tmp_path / "image1.json", truth=tmp_path / "named.json",
                       out_dir=tmp_path / "ok")["ground_truth_note"] is None


def test_each_result_without_a_checksum_is_named(tmp_path, own, sim):
    mine = "a" * 64
    hashed, bare = tmp_path / "hashed.json", tmp_path / "bare.json"
    mtrack.write_result(_with_checksum(own, mine), hashed)
    mtrack.write_result(own, bare)
    truth = synth.write_groundtruth(_with_checksum(sim[1], mine), tmp_path / "truth.json")
    for a, b, name in ((hashed, bare, "B"), (bare, hashed, "A")):
        note = cmp.compare(a, b, truth=truth, out_dir=tmp_path / "c")["ground_truth_note"]
        assert note.startswith(f"Result {name} records no movie checksum")
    other = synth.write_groundtruth(_with_checksum(sim[1], "b" * 64), tmp_path / "other.json")
    with pytest.raises(ValueError, match="truth file is for another movie"):
        cmp.compare(bare, hashed, truth=other, out_dir=tmp_path / "x")


def test_a_damaged_movie_found_by_search_is_skipped(tmp_path, own):
    broken = tmp_path / "broken.oif"
    broken.write_text("not an Olympus file")
    named = dataclasses.replace(own, source=dataclasses.replace(
        own.source, sha256="a" * 64, path=str(broken), filename=broken.name))
    pair = [(named, str(tmp_path / "r.json")), (named, str(tmp_path / "r.json"))]
    assert cmp._find_movie(pair, None) == (None, None)
    with pytest.raises(ValueError, match="broken.oif"):
        cmp._find_movie(pair, str(broken))


def test_command_line_prints_at_most_twelve_lines_and_refuses_in_one(tmp_path, own_json, capsys):
    assert cli_main(["compare", str(own_json), str(own_json), "--out-dir", str(tmp_path / "c")]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert 5 <= len(out) <= 12 and "finds 100%" in out[0]
    doc = json.loads((tmp_path / "c" / "compare.json").read_text())
    assert doc["schema"] == "mtrack.compare.v1" and doc["lines"] == out
    assert cli_main(["compare", str(own_json), str(tmp_path / "nope.json")]) == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and err[0].startswith("error: ") and "is not an mtrack result file" in err[0]


def test_the_picture_uses_the_movie_and_refuses_another(tmp_path, sim, own_json):
    import tifffile

    right, wrong = tmp_path / "movie.tif", tmp_path / "small.tif"
    frames = np.asarray(sim[0].frames).astype(np.float32)
    tifffile.imwrite(right, frames, imagej=True, metadata={"axes": "TYX"})
    tifffile.imwrite(wrong, frames[:, :32, :32], imagej=True, metadata={"axes": "TYX"})
    doc = cmp.compare(own_json, own_json, movie=str(right), out_dir=tmp_path / "c")
    assert doc["picture_movie"] == str(right) and "no movie found" not in doc["lines"][-2]
    with pytest.raises(ValueError, match="is not the movie these results were measured on"):
        cmp.compare(own_json, own_json, movie=str(wrong), out_dir=tmp_path / "d")
    assert not (tmp_path / "d").exists()


def test_two_z_planes_of_one_movie_are_refused(tmp_path, own_json, own):
    """Two results of one movie at different z planes (or z merging) share no
    comet: compare refuses them, naming both, instead of a "100% found"."""
    import copy

    def at(z, index, name):
        r = copy.deepcopy(own)
        r.params["load"] = {**(r.params.get("load") or {}), "z_reduction": z,
                            "source_z_index": index, "source_n_z_planes": 10}
        path = tmp_path / name
        mtrack.write_result(r, path)
        return path

    three, seven, brightest = at(3, 3, "z3.json"), at(7, 7, "z7.json"), at("max", None, "zmax.json")
    with pytest.raises(ValueError, match="A is z plane 3, B is z plane 7: these are different images"):
        cmp.compare(three, seven, out_dir=tmp_path / "c")
    with pytest.raises(ValueError, match="B is the brightest of its z planes"):
        cmp.compare(three, brightest, out_dir=tmp_path / "c")
    doc = cmp.compare(three, at(3, 3, "z3b.json"), out_dir=tmp_path / "same")
    assert doc["spots"]


@pytest.mark.parametrize("p, text", [
    (float("nan"), "n/a"), (0.0, "0"), (0.06, "under 1"), (0.5, "under 1"), (1.0, "1"),
    (49.5, "50"), (99.4, "99"), (99.5, "over 99"), (99.94, "over 99"), (100.0, "100"), (151.2, "151"),
])
def test_a_percentage_says_zero_and_hundred_only_when_exact(p, text):
    assert cmp._whole(p) == text


def _other(tmp_path, sim, table, name):
    spots = tmp_path / f"{name}.csv"
    table.to_csv(spots, index=False)
    other = mtrack.track(sim[0], detections=str(spots), detector={"name": name}, compute_hash=False)
    path = tmp_path / f"{name}.json"
    mtrack.write_result(other, path)
    return path


def test_one_spot_found_is_not_called_none_and_one_spot_missed_is_not_called_all(tmp_path, sim, own, own_json):
    det = own.detections[["frame", "y_px", "x_px"]].reset_index(drop=True)
    tiny = cmp.compare(own_json, _other(tmp_path, sim, det.iloc[[0]], "tiny"), out_dir=tmp_path / "c1")
    assert tiny["spots"]["matched"] == 1
    assert tiny["answer"].startswith(f"tiny finds under 1% of mtrack's {len(det):,} spots and adds none of its own.")
    almost = cmp.compare(own_json, _other(tmp_path, sim, det.iloc[1:], "almost"), out_dir=tmp_path / "c2")
    assert almost["spots"]["only_a"] == 1
    word = "over 99" if almost["spots"]["found_pct"] >= 99.5 else "99"
    assert almost["answer"].startswith(f"almost finds {word}% of mtrack's {len(det):,} spots and adds none of its own.")
    extra = det.iloc[1:].copy()
    extra.loc[len(extra)] = {"frame": 0, "y_px": 20.0, "x_px": 20.0}
    added = cmp.compare(own_json, _other(tmp_path, sim, extra, "extra"), out_dir=tmp_path / "c3")
    assert "spots and adds 1 more, " in added["answer"] and 0 < added["spots"]["added_pct"] < 1


def test_a_pair_exactly_at_the_match_radius_matches_and_one_a_hair_beyond_does_not():
    # Spots 40 px apart, so no other neighbour can take the place of a partner.
    grid = pd.DataFrame({"frame": 0, "y_px": np.repeat(np.arange(10) * 40.0 + 10.123, 10),
                         "x_px": np.tile(np.arange(10) * 40.0 + 10.456, 10)})
    for dy, dx in ((0.0, 3.0), (1.8, 2.4), (2.4, 1.8)):    # each exactly 3 px from its partner
        moved = grid.assign(y_px=grid["y_px"] + dy, x_px=grid["x_px"] + dx)
        assert len(cmp.match_spots(grid, moved, 3.0)[0]) == len(grid), (dy, dx)
    beyond = grid.assign(x_px=grid["x_px"] + 3.0 + 1e-6)
    assert len(cmp.match_spots(grid, beyond, 3.0)[0]) == 0


def _npy_track(path, **options):
    movie = synth.simulate_preset("easy", n_frames=2, seed=1)[0]
    return mtrack.track(path, pixel_size_um=movie.calib.pixel_size_um,
                        frame_interval_s=movie.calib.frame_interval_s, **options)


def test_a_one_plane_axis_excuses_only_its_own_position(tmp_path):
    frames = synth.simulate_preset("easy", n_frames=20, seed=1)[0].frames
    path = tmp_path / "t2z1.npy"
    np.save(path, np.stack([frames, frames * 1.5], axis=1)[:, :, None])
    mtrack.write_result(_npy_track(path, axes="TCZYX"), tmp_path / "c.json")
    # Read as TZCYX the same array has two z planes and one channel: another image.
    truth = _curated_truth(_npy_track(path, axes="TZCYX", z=1), tmp_path / "truth.json")
    with pytest.raises(ValueError, match="reads the movie's axes as TZCYX and this result as TCZYX"):
        cmp.compare(tmp_path / "c.json", tmp_path / "c.json", truth=truth, out_dir=tmp_path / "x")


def test_a_truth_or_result_without_a_z_selection_is_named_unchecked(tmp_path):
    planes = _image_file(tmp_path, "TZYX")
    mtrack.write_result(mtrack.track(planes, z=1), tmp_path / "z1.json")
    truth = _curated_truth(mtrack.track(planes, z=1), tmp_path / "truth.json", seed=2)
    doc = json.loads(truth.read_text())
    doc["source"]["z_reduction"] = None
    (tmp_path / "unnamed.json").write_text(json.dumps(doc))
    note = cmp.compare(tmp_path / "z1.json", tmp_path / "z1.json", truth=tmp_path / "unnamed.json",
                       out_dir=tmp_path / "c")["ground_truth_note"]
    assert note == ("The truth file records no z selection, so its z plane was not compared with "
                    "either result's.")
    # A result whose record names no z selection is not given one in words.
    result = mtrack.track(planes, z=1)
    load = {key: value for key, value in result.params["load"].items()
            if key not in ("z_reduction", "source_z_index")}
    bare = dataclasses.replace(result, params={**result.params, "load": load},
                               source=dataclasses.replace(result.source, z_reduction=None))
    assert cmp._image_words(bare) == (None, "channel 0")


def test_any_truth_selection_of_a_one_plane_stack_matches_without_checksums(tmp_path):
    frames = synth.simulate_preset("easy", n_frames=20, seed=1)[0].frames
    path = tmp_path / "one.npy"
    np.save(path, frames[:, None])
    mtrack.write_result(_npy_track(path, axes="TZYX", z=0, compute_hash=False), tmp_path / "z0.json")
    truth = _curated_truth(_npy_track(path, axes="TZYX", z="max", compute_hash=False),
                           tmp_path / "truth.json")
    doc = cmp.compare(tmp_path / "z0.json", tmp_path / "z0.json", truth=truth, out_dir=tmp_path / "c")
    assert doc["ground_truth_note"].startswith("The truth file records no movie checksum")
    assert "z plane" not in doc["ground_truth_note"] and doc["a"]["truth"]["f1"] > 0.5

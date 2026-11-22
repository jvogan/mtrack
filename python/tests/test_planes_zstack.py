"""Z-stacks and channels: the reply says what was done with the planes, one
call says what a file holds, one run surveys, ranks and tracks the planes,
and 2-D tracking of 3-D motion measures the in-plane speed."""

from __future__ import annotations

import contextlib
import io
import json
import re
from html import escape
from pathlib import Path

import numpy as np
import pytest
import tifffile

from mtrack import planes
from mtrack.cli import _main
from mtrack.io import load_movie

from _zstack import comet_stack, write_ome


def _track(movie: Path, out: Path, *extra: str) -> tuple[list[str], dict]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _main(["track", "--output", str(out), *extra, "--", str(movie)])
    assert code == 0
    return buffer.getvalue().splitlines(), json.loads(out.read_text())


@pytest.fixture(scope="module")
def stack_file(tmp_path_factory) -> Path:
    # Comets gather around plane 3 of 5, so that plane holds the most.
    stack, _ = comet_stack(n_t=14, n_z=5, size=72, n_comets=10, seed=3,
                           z_centre_plane=3, z_spread_planes=0.4)
    path = tmp_path_factory.mktemp("zstack") / "cells.ome.tif"
    write_ome(path, stack)
    return path


# ── Z-1: the reply says what was done with the planes and channels ─────────


def test_stack_lines_say_merged_plane_and_channel():
    assert planes.stack_lines({"source_n_z_planes": 51, "z_reduction": "max"}) == [
        "Z: 51 planes merged (brightest pixel), so speeds omit motion along z; "
        "for one plane, pass z=0 to 50."
    ]
    assert planes.stack_lines({"source_n_z_planes": 51, "z_reduction": 25, "source_z_index": 25}) == [
        "Z: plane 25 of 51 (planes count from 0); a comet leaving this plane ends its track there."
    ]
    assert planes.stack_lines({"source_n_channels": 2, "channel": 1}) == [
        "Channel 1, the second of 2 (channels count from 0)."
    ]
    # A plain movie: nothing added, so its reply is unchanged.
    assert planes.stack_lines({"z_reduction": "max", "channel": 0}) == []
    assert planes.stack_lines(None) == []


def test_track_reply_says_what_was_done_with_the_planes(stack_file, tmp_path):
    merged, doc = _track(stack_file, tmp_path / "merged.json")
    assert merged[1].startswith("Z: 5 planes merged (brightest pixel), so speeds omit motion along z")
    assert doc["params"]["load"]["source_n_z_planes"] == 5
    assert "source_n_channels" not in doc["params"]["load"]
    one, doc = _track(stack_file, tmp_path / "p3.json", "--z", "3")
    assert one[1] == "Z: plane 3 of 5 (planes count from 0); a comet leaving this plane ends its track there."
    assert doc["params"]["load"]["source_z_index"] == 3


def test_track_reply_names_the_channel_of_a_two_channel_file(tmp_path):
    # Comets in channel 1 only; channel 0 holds the same background and noise.
    stack, truth = comet_stack(n_t=14, n_z=1, size=72, n_comets=10, seed=4)
    comets = stack[:, 0]
    rng = np.random.default_rng(5)
    blank = (100.0 + rng.normal(0, 8.0, comets.shape)).clip(0).astype(comets.dtype)
    path = tmp_path / "two.ome.tif"
    tifffile.imwrite(path, np.stack([blank, comets], axis=1), ome=True,
                     metadata={"axes": "TCYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1,
                               "TimeIncrement": 1.0})
    lines, doc = _track(path, tmp_path / "c1.json", "--channel", "1")
    assert lines[1] == "Channel 1, the second of 2 (channels count from 0)."
    assert sum(line.startswith("Channel ") for line in lines) == 1
    assert doc["params"]["load"]["source_n_channels"] == 2 and doc["params"]["load"]["channel"] == 1
    lines0, doc0 = _track(path, tmp_path / "c0.json")
    assert lines0[1] == "Channel 0, the first of 2 (channels count from 0)."
    assert doc0["params"]["load"]["channel"] == 0
    # The line names the channel that was tracked: the comets are in channel 1.
    assert len(doc["tracks"]) > 3 * max(1, len(doc0["tracks"]))


def test_plain_movie_reply_and_result_are_unchanged(tmp_path):
    path = tmp_path / "plain.ome.tif"
    stack, _ = comet_stack(n_t=10, n_z=1, size=64, n_comets=6, seed=1)
    tifffile.imwrite(path, stack[:, 0], ome=True, metadata={"axes": "TYX", "PhysicalSizeX": 0.1,
                                                          "PhysicalSizeY": 0.1, "TimeIncrement": 1.0})
    lines, doc = _track(path, tmp_path / "plain.json")
    assert not any(line.startswith(("Z:", "Channel ")) for line in lines)
    assert "source_n_z_planes" not in doc["params"]["load"]


def test_refusals_name_the_valid_values_and_count_from_zero(stack_file, tmp_path):
    with pytest.raises(ValueError) as refused:
        load_movie(stack_file, z=9, compute_hash=False)
    assert str(refused.value) == (
        "No z plane 9: this file has 5, counted from 0. Choose z plane 0 to 4, "
        "or leave z out to merge them."
    )
    two = tmp_path / "two.ome.tif"
    tifffile.imwrite(two, np.zeros((3, 2, 16, 16), np.uint16), ome=True, metadata={"axes": "TCYX"})
    with pytest.raises(ValueError, match=r"^No channel 2: this file has 2, counted from 0\. Choose channel 0 or 1\.$"):
        load_movie(two, channel=2, compute_hash=False)
    rgb = tmp_path / "rgb.tif"
    tifffile.imwrite(rgb, np.zeros((4, 16, 16, 3), np.uint8), photometric="rgb")
    with pytest.raises(ValueError, match=r"If this is all you have, give axes TYXC and channel 0 \(red\), 1 \(green\) or 2 \(blue\), counted from 0\."):
        load_movie(rgb, compute_hash=False)


# ── Z-2: what is in the file, before tracking ──────────────────────────────


def test_describe_reads_one_time_point_and_says_what_the_file_holds(stack_file):
    report = planes.describe(stack_file)
    assert report["readable"] and report["n_z_planes"] == 5 and report["n_frames"] == 14
    assert report["n_channels"] is None
    assert report["pixel_size_um"] == pytest.approx(0.1) and report["pixel_size_source"] == "metadata"
    assert report["frame_interval_s"] == pytest.approx(1.0)
    assert report["lines"][0] == "cells.ome.tif: 14 frames, 5 z planes, 72 x 72 px (axes TZYX)."
    assert report["lines"][1] == "Calibration: 0.1 µm per pixel; 1 s per frame (from the file)."
    assert report["lines"][2].startswith("Z: 5 planes, merged unless given one (z=0 to 4); tracking takes about ")
    assert len(report["lines"]) == 3


def test_describe_says_what_is_missing_and_what_it_refuses(tmp_path):
    path = tmp_path / "nocal.tif"
    tifffile.imwrite(path, np.zeros((3, 2, 16, 16), np.uint16), ome=True, metadata={"axes": "TCYX"})
    lines = planes.describe(path)["lines"]
    assert lines[1] == "Calibration: pixel size missing; frame interval missing."
    assert lines[2] == "Channel: 0 unless given 0 to 1 (channels count from 0)."
    rgb = tmp_path / "rgb.tif"
    tifffile.imwrite(rgb, np.zeros((4, 16, 16, 3), np.uint8), photometric="rgb")
    report = planes.describe(rgb)
    assert not report["readable"] and report["lines"][0].startswith("rgb.tif is a colour (RGB) image")


# ── Z-3: every plane in one run ────────────────────────────────────────────


def test_planes_run_surveys_ranks_tracks_and_shows_the_planes(stack_file, tmp_path):
    report = planes.run(stack_file, tmp_path / "out", n_best=2, survey_frames=4)
    assert report["n_z_planes"] == 5 and len(report["ranked"]) == 5
    # The survey puts the plane the comets gather around first; `ranked` and
    # `rank` start with the plane the answer names, then the other tracked planes.
    assert {row["plane"]: row["survey_rank"] for row in report["planes"]}[3] == 1
    assert report["ranked"][0] == report["best_plane"]
    tracked = [row for row in report["planes"] if row["tracked"]]
    assert {row["plane"] for row in tracked} == set(report["ranked"][:len(tracked)])
    if report["spread_over"]:
        assert {row["plane"] for row in tracked} <= set(report["spread_over"])
    else:
        assert sorted(row["plane"] for row in tracked) == sorted(report["ranked"][:2])
    for row in tracked:
        assert Path(row["result"]).is_file() and Path(row["viewer_bundle"]).is_file()
        assert row["status"] in ("usable", "usable_with_caveats", "withheld", "not_measured")
    # On a plateau the answer ranks the 2 tracked planes only, not all 5.
    named = (f"Of 2 tracked planes, plane {report['best_plane']} " if report["spread_over"]
             else f" of 2 tracked: plane {report['best_plane']}")
    assert report["best_sentence"].startswith(named) or named in report["best_sentence"]
    assert "of 5" not in report["best_sentence"]
    header = next(line for line in report["reply"] if line.startswith("plane"))
    assert header.split() == ["plane", "comets/frame", "signal", "growth", "rate", "tracks"]
    # The plane the first line names heads the table, with the count it quotes.
    first = report["reply"][report["reply"].index(header) + 1].split()
    assert first[0] == str(report["best_plane"])
    best_row = next(r for r in tracked if r["plane"] == report["best_plane"])
    assert first[1] == f"{best_row['comets_per_frame']:g}" and best_row["best"]
    manifest = json.loads((tmp_path / "out" / "planes.json").read_text())
    assert manifest["done"] and manifest["stage"] == "done"
    page = Path(report["gallery_html"]).read_text(encoding="utf-8")
    assert "Tracked 2 of 5 surveyed planes · cells.ome.tif" in page
    with open(report["table_csv"], encoding="utf-8") as handle:
        assert handle.readline().strip() == (
            "plane,rank,survey_rank,survey_comets_per_frame,survey_still_per_frame,comets_per_frame,signal,"
            "tracked,best,status,growth_rate_um_min,n_segments,n_tracks")
    assert f'"label":"Plane {report["best_plane"]} of 5"' in page
    assert f'data-best-plane="{report["best_plane"]}"' in page
    reason = planes._gallery_best_reason(tracked, report["best_plane"])
    assert f'<p id="plane-summary">{escape(reason)}</p>' in page
    assert page.index('id="title"') < page.index('id="plane-summary"') < page.index('id="grid"')


def test_named_planes_out_of_range_are_refused_in_plain_words(stack_file, tmp_path):
    with pytest.raises(ValueError, match=r"No z plane 7: this file has 5, counted from 0\. Choose z plane 0 to 4"):
        planes.run(stack_file, tmp_path / "bad", planes=[1, 7], survey_frames=2, gallery=False)


def test_planes_command_refuses_a_movie_without_planes(tmp_path, capsys):
    path = tmp_path / "flat.ome.tif"
    tifffile.imwrite(path, np.zeros((3, 16, 16), np.uint16), ome=True, metadata={"axes": "TYX"})
    assert planes.main([str(path), "--out", str(tmp_path / "o")]) == 2
    assert "has no z planes (axes TYX); track it as one movie." in capsys.readouterr().err


# ── Z-4: what 2-D tracking of 3-D motion measures ──────────────────────────


def test_tracked_speed_is_the_in_plane_part_of_3d_motion(tmp_path):
    """Comets at 15 µm/min tilted 60° out of the plane read 7.5 µm/min, merged or on one plane."""
    stack, truth = comet_stack(n_t=40, n_z=9, size=112, n_comets=14, seed=7,
                               lifetime_frames=(15, 25), elevation_deg=60.0)
    path = tmp_path / "tilt60.ome.tif"
    write_ome(path, stack)
    _, merged = _track(path, tmp_path / "merged.json")
    _, plane = _track(path, tmp_path / "plane.json", "--z", "4")
    in_plane = float(np.median(truth["in_plane_speed_um_min"]))
    assert in_plane == pytest.approx(7.5, abs=0.01)
    for doc in (merged, plane):
        assert doc["summary"]["growth_rate_um_min"]["median"] == pytest.approx(in_plane, rel=0.1)
    # On one plane, comets leave the plane: tracks are shorter than on the merged image.
    assert plane["summary"]["mean_track_duration_s"] < merged["summary"]["mean_track_duration_s"]


# ── K-5: the survey finds the comet plane; one count; spread over a plateau ─


def _puncta_and_comets(path: Path) -> Path:
    """Planes 0-2 hold 24 fixed puncta each; plane 3 holds 12 growing comets."""
    rng = np.random.default_rng(19)
    yy, xx = np.mgrid[:80, :80]
    stack = 100 + rng.normal(0, 0.3, (18, 4, 80, 80))
    for t in range(18):
        for z in range(3):
            for y in (12.0, 28.0, 44.0, 60.0):
                for x in (10.0, 22.0, 34.0, 46.0, 58.0, 70.0):
                    stack[t, z] += 120 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.2 ** 2))
        for row, y in enumerate((15.0, 30.0, 45.0, 60.0)):
            sign = 1 if row % 2 == 0 else -1
            for start in ((12.0, 32.0, 52.0) if sign == 1 else (28.0, 48.0, 68.0)):
                x = start + sign * t
                stack[t, 3] += 120 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.2 ** 2))
    tifffile.imwrite(path, stack.astype(np.float32), photometric="minisblack",
                     metadata={"axes": "TZYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1,
                               "PhysicalSizeZ": 0.5, "TimeIncrement": 1.0})
    return path


def test_the_survey_ranks_moving_comets_above_fixed_puncta(tmp_path):
    path = _puncta_and_comets(tmp_path / "puncta.ome.tif")
    rows = planes.survey(path)
    by_plane = {row["plane"]: row for row in rows}
    assert by_plane[3]["comets_per_frame"] == pytest.approx(12, abs=1)
    for z in (0, 1, 2):
        assert by_plane[z]["comets_per_frame"] <= 1 and by_plane[z]["still_per_frame"] >= 20
    assert planes.rank_planes(rows)[0] == 3
    report = planes.run(path, tmp_path / "out", n_best=1, gallery=False)
    assert report["best_plane"] == 3
    assert report["best_sentence"].startswith("Best of 1 tracked: plane 3, growth rate 6 µm/min")


_YX = np.mgrid[:68, :96]


def _spots(frame, ys, xs):
    for y in ys:
        for x in xs:
            frame += 110 * np.exp(-((_YX[0] - y) ** 2 + (_YX[1] - x) ** 2) / (2 * 1.2 ** 2))


def test_a_train_of_comets_that_refills_old_places_counts_as_moving(tmp_path):
    # Plane 3: a train at 3 px a frame, 12 px apart, puts a new comet on each
    # old place every four frames. Planes 0 to 2: two comets at 1 px a frame.
    stack = 100 + np.random.default_rng(912).normal(0, 0.31, (21, 4, 68, 96))
    for t in range(21):
        for z in range(3):
            _spots(stack[t, z], [28 + 5 * z], [13 + t, 46 + t])
        _spots(stack[t, 3], [23, 44], np.arange(12 + (3 * t) % 12, 79, 12)[:5])
    path = tmp_path / "train.npy"
    np.save(path, stack.astype(np.float32))
    rows = planes.survey(path, axes="TZYX")
    assert [row["comets_per_frame"] for row in rows] == pytest.approx([2, 2, 2, 10], abs=0.5)
    assert planes.rank_planes(rows)[0] == 3


def test_the_table_counts_comets_on_moving_tracks_not_fixed_puncta(tmp_path):
    # Plane 0: 12 fixed puncta. Plane 1: 8 comets at 0.9 px a frame.
    stack = 100 + np.random.default_rng(912).normal(0, 0.31, (21, 2, 68, 96))
    for t in range(21):
        _spots(stack[t, 0], [16, 33, 50], [13, 31, 49, 67])
        _spots(stack[t, 1], [22, 44], 12 + np.arange(4) * 18 + 0.9 * t)
    path = tmp_path / "puncta.npy"
    np.save(path, stack.astype(np.float32))
    report = planes.run(path, tmp_path / "out", axes="TZYX", gallery=False)
    table = {row["plane"]: row["comets_per_frame"] for row in report["planes"]}
    assert table[0] == pytest.approx(0, abs=0.5) and table[1] == pytest.approx(8, abs=0.5)
    assert report["best_plane"] == 1


def _tracked(plane, status, segments, comets):
    return {"plane": plane, "tracked": True, "status": status, "n_segments": segments,
            "comets_per_frame": comets, "growth_rate_um_min": None, "n_tracks": 500,
            "rank": 1, "reply_first_line": "Growth rate withheld (spots): spots too close to tell apart."}


def test_the_first_line_and_the_table_name_the_same_plane_and_count():
    rows = [_tracked(31, "withheld", 900, 99.5), _tracked(24, "withheld", 800, 102.5)]
    best, sentence = planes.best_plane_sentence(rows, 51)
    assert best == 24
    assert sentence.startswith("Most comets of 2 tracked: plane 24 (102.5 comets per frame). None gave")
    rows = [dict(r, best=r["plane"] == best) for r in rows]
    table = planes.table_text(rows)
    assert table[1].split()[:2] == ["24", "102.5"] and table[2].split()[:2] == ["31", "99.5"]


def test_the_answer_keeps_its_reason_when_the_tracking_line_states_it_as_a_sentence():
    # The tracking reply's line 1 on a HeLa plane, as `mtrack track` prints it now.
    first = ("Growth rate withheld (221 segments in 217 of 340 tracks). Comets are too close to "
             "follow and may leave this plane between frames; image faster (shorter frame interval).")
    rows = [dict(_tracked(23, "withheld", 221, 102.9), reply_first_line=first)]
    assert planes.best_plane_sentence(rows, 51)[1] == (
        "Most comets of 1 tracked: plane 23 (102.9 comets per frame). None gave a growth rate: "
        "comets are too close to follow and may leave this plane between frames.")


def test_a_plateau_of_planes_is_tracked_spread_out_and_the_reply_says_so():
    survey = [{"plane": z, "comets_per_frame": 100.0 if 17 <= z <= 40 else 40.0, "signal": 9.0}
              for z in range(51)]
    survey[24]["comets_per_frame"] = 101.0
    order = planes.rank_planes(survey)
    chosen = planes._choose(None, order, 3, 51, survey)
    assert chosen == [17, 29, 40]
    tracked = {z: {"status": "withheld", "comets_per_frame": c, "reply_first_line": _WITHHELD}
               for z, c in zip(chosen, (92.6, 94.2, 73.1))}
    best, sentence = planes.best_plane_sentence(
        [dict(r, tracked=True, plane=z) for z, r in tracked.items()], 51, survey)
    # The app's faults: "Most comets: plane 29 of 51" ranked 51 planes on 3 tracked ones, and
    # with "Of the 3 tracked" in a second sentence the answer became "the best of the 51".
    assert best == 29 and sentence == (
        "Of 3 tracked planes, plane 29 had most comets: 94.2 per frame. Planes 17-40 had "
        'near-equal counts when surveyed. For the single best plane, track all 51 (planes="all").')
    assert sentence.split(". ")[0].startswith("Of 3 tracked planes, plane 29")
    rows = planes._table_rows(survey, tracked, order, best)
    report = {"n_z_planes": 51, "best_sentence": sentence,
              "survey_frames": [0, 8, 16, 24, 32, 39], "spread_over": planes.plateau(survey),
              "planes": rows}
    # Line 1 says it once: the next line is the survey's, not the plateau again.
    lines = planes.reply_lines(report)
    assert lines[0] == sentence and lines[1].startswith("Surveyed 51 planes on 6 frames")
    # A rated plane is the best of the tracked ones only, too.
    tracked[40].update(status="usable", growth_rate_um_min=14.2, n_segments=40)
    assert planes.best_plane_sentence(
        [dict(r, tracked=True, plane=z) for z, r in tracked.items()], 51, survey)[1] == (
        "Of 3 tracked planes, plane 40 is best: growth rate 14.2 µm/min, usable (40 segments). "
        'Planes 17-40 had near-equal counts when surveyed. For the single best plane, track '
        'all 51 (planes="all").')


_WITHHELD = ("Growth rate withheld (221 segments in 217 of 340 tracks). Comets are too close to "
             "follow and may leave this plane between frames; image faster (shorter frame interval).")


def test_with_every_plane_tracked_or_no_plateau_the_answer_is_as_before():
    survey = [{"plane": z, "comets_per_frame": 100.0 if 17 <= z <= 40 else 40.0, "signal": 9.0}
              for z in range(51)]
    old = ("Most comets of 51 tracked: plane 23 (102.9 comets per frame). None gave a growth rate: "
           "comets are too close to follow and may leave this plane between frames.")
    every = [dict(_tracked(z, "withheld", 200, 102.9 if z == 23 else 90.0), reply_first_line=_WITHHELD)
             for z in range(51)]
    assert planes.best_plane_sentence(every, 51, survey) == (23, old)
    # No plateau: one plane leads the survey by more than 10%.
    peak = [dict(row, comets_per_frame=150.0 if row["plane"] == 23 else 40.0) for row in survey]
    three = [dict(_tracked(z, "withheld", 200, 102.9 if z == 23 else 90.0), reply_first_line=_WITHHELD)
             for z in (22, 23, 24)]
    # Only 3 of the 51 were tracked and ranked, so the line says 3, not 51 (the app read
    # "plane 23 of 51" as the best of all 51).
    assert planes.best_plane_sentence(three, 51, peak) == (23, old.replace("of 51 tracked", "of 3 tracked"))


def test_the_gallery_tiles_follow_the_table_rows(stack_file, tmp_path, monkeypatch):
    # The app's run: the survey ranked 31, 24, 29 but the tracked runs counted
    # differently, so tile 3 was plane 24 while row 3 was plane 22. Here the
    # tracked counts reverse the survey's order; tiles must follow the table.
    from mtrack import gallery

    counts = {0: 50.0, 1: 40.0, 2: 30.0, 3: 20.0, 4: 10.0}

    def fake_track(path, folder, z, **_):
        folder.mkdir(parents=True, exist_ok=True)
        return {"status": "withheld", "comets_per_frame": counts[int(z)], "growth_rate_um_min": None,
                "n_segments": 3, "n_tracks": 9, "reply_first_line": "Growth rate withheld (spots): too close.",
                "result": str(folder / "result.json"), "viewer_bundle": str(folder / "viewer.json"),
                "viewer_html": str(folder / "viewer.html") if z == 0 else None}

    labels: list[str] = []
    viewer_links: list[str | None] = []
    display: dict = {}

    def from_bundle(bundle, label, *, viewer_html, **_):
        labels.append(label)
        viewer_links.append(viewer_html)
        return label

    def write_html(items, page, **options):
        display.update(options)
        Path(page).write_text("page")

    monkeypatch.setattr(planes, "_track_one", fake_track)
    monkeypatch.setattr(gallery, "from_bundle", from_bundle)
    monkeypatch.setattr(gallery, "write_html", write_html)
    # One worker: the fake tracker lives in this process only.
    report = planes.run(stack_file, tmp_path / "out", planes="all", survey_frames=4, workers=1)
    header = next(i for i, line in enumerate(report["reply"]) if line.startswith("plane"))
    rows = [line.split()[0] for line in report["reply"][header + 1:header + 6]]
    assert rows == ["0", "1", "2", "3", "4"]
    assert labels == [f"Plane {z} of 5" for z in rows]
    assert viewer_links == ["z00/viewer.html", None, None, None, None]
    assert display["title"] == "5 planes of cells.ome.tif"
    # With every rate withheld, the report still points to the plane with most comets.
    assert display["best_plane"] == report["best_plane"] == 0
    assert re.fullmatch(r"Plane 0 had the most comets \([0-9.]+ per frame\)\.", display["plane_summary"])


def test_gallery_explains_the_winning_criterion_for_tracked_planes():
    rows = [
        dict(tracked=True, plane=0, status="usable", n_segments=14, comets_per_frame=4.4),
        dict(tracked=True, plane=1, status="usable_with_caveats", n_segments=24, comets_per_frame=8),
        dict(tracked=False, plane=2, status="usable", n_segments=31, comets_per_frame=12),
    ]
    assert planes._gallery_best_reason(rows, 0) == "Plane 0 was the only plane with a growth rate rated usable."
    rows[1].update(status="usable", n_segments=13)
    assert planes._gallery_best_reason(rows, 0) == "Plane 0 had the most growth segments (14) among planes rated usable."
    rows[1].update(n_segments=14, comets_per_frame=4.2)
    rows.extend([
        dict(tracked=True, plane=4, status="usable", n_segments=14, comets_per_frame=3.9),
        dict(tracked=True, plane=3, status="usable", n_segments=14, comets_per_frame=4.0),
    ])
    assert planes._gallery_best_reason(rows, 0) == (
        "Plane 0 is best: most growth segments (14, tied with planes 1, 3 and 4) "
        "and most comets per frame (4.4)."
    )
    rows[1]["comets_per_frame"] = 4.4
    assert planes._gallery_best_reason(rows, 0) == (
        "Plane 0 is best: most growth segments (14, tied with planes 1, 3 and 4) "
        "and most comets per frame (4.4, tied with plane 1), with the lowest plane number in the tie."
    )
    rows[1]["comets_per_frame"] = 4.2
    rows.append(dict(tracked=True, plane=5, status="usable_with_caveats", n_segments=24, comets_per_frame=8))
    assert planes._gallery_best_reason(rows, 0) == (
        "Plane 0 is best: most growth segments among planes rated usable (14, tied with planes 1, 3 and 4) "
        "and most comets per frame among those tied planes (4.4)."
    )


# ── The table's rank is the order the answer, the reply and the gallery follow ──


def _survey(counts):
    return [{"plane": z, "comets_per_frame": c, "signal": 4.0, "still_per_frame": 0.0}
            for z, c in enumerate(counts)]


def _fake_tracked(counts, status="withheld", segments=3):
    return {z: {"status": status, "comets_per_frame": c, "growth_rate_um_min": None,
                "n_segments": segments, "n_tracks": 9}
            for z, c in counts.items()}


def test_rank_follows_the_tracked_run_and_survey_rank_keeps_the_survey_order():
    # Survey order: 1, 3, 4, 2, 5, 0. The tracked runs count differently:
    # plane 3 leads, then 4, then 1. Planes 0, 2 and 5 were only surveyed.
    survey = _survey([10.0, 60.0, 30.0, 55.0, 40.0, 20.0])
    order = planes.rank_planes(survey)
    assert order == [1, 3, 4, 2, 5, 0]
    tracked = _fake_tracked({1: 40.0, 3: 90.0, 4: 70.0})
    rows = planes._table_rows(survey, tracked, order, best=3)
    by_plane = {row["plane"]: row for row in rows}
    assert {z: by_plane[z]["rank"] for z in range(6)} == {3: 1, 4: 2, 1: 3, 2: 4, 5: 5, 0: 6}
    assert {z: by_plane[z]["survey_rank"] for z in range(6)} == {1: 1, 3: 2, 4: 3, 2: 4, 5: 5, 0: 6}
    # The plane the answer names is rank 1, and the reply's table lists the same order.
    best, _sentence = planes.best_plane_sentence(
        [dict(r, tracked=True, plane=z) for z, r in tracked.items()], 6, survey)
    assert best == 3 and by_plane[best]["rank"] == 1
    assert [line.split()[0] for line in planes.table_text(rows)[1:]] == ["3", "4", "1"]
    assert planes.tracked_order(rows) == [3, 4, 1]


def test_a_rated_plane_with_fewer_comets_ranks_first_as_the_answer_names_it():
    survey = _survey([80.0, 70.0, 60.0])
    tracked = _fake_tracked({0: 95.0, 2: 50.0})
    tracked[2].update(status="usable", growth_rate_um_min=14.2, n_segments=40)
    order = planes.rank_planes(survey)
    best, sentence = planes.best_plane_sentence(
        [dict(r, tracked=True, plane=z) for z, r in tracked.items()], 3, survey)
    assert best == 2 and sentence.startswith("Best of 2 tracked: plane 2,")
    by_plane = {row["plane"]: row for row in planes._table_rows(survey, tracked, order, best)}
    assert [by_plane[z]["rank"] for z in (0, 1, 2)] == [2, 3, 1]
    assert [by_plane[z]["survey_rank"] for z in (0, 1, 2)] == [1, 2, 3]


def test_rank_edge_cases_nothing_tracked_one_plane_a_tie_and_an_empty_survey():
    assert planes._table_rows([], {}, [], None) == []
    # One plane, tracked: it is rank 1 in both orders.
    survey = _survey([12.0])
    (only,) = planes._table_rows(survey, _fake_tracked({0: 9.0}), [0], 0)
    assert (only["rank"], only["survey_rank"]) == (1, 1)
    # Nothing tracked: the two orders are the same.
    survey = _survey([5.0, 9.0, 7.0])
    rows = planes._table_rows(survey, {}, planes.rank_planes(survey), None)
    assert [(r["plane"], r["rank"], r["survey_rank"]) for r in rows] == [(0, 3, 3), (1, 1, 1), (2, 2, 2)]
    # Equal tracked counts and segments: the lower plane number goes first.
    survey = _survey([5.0, 9.0, 7.0])
    rows = planes._table_rows(survey, _fake_tracked({0: 50.0, 2: 50.0}), planes.rank_planes(survey), 0)
    assert {r["plane"]: r["rank"] for r in rows} == {0: 1, 2: 2, 1: 3}
    # A count that is NaN or missing still gives every plane one rank, and the named plane leads.
    survey = _survey([5.0, float("nan"), 7.0, 9.0])
    tracked = _fake_tracked({0: 50.0, 1: float("nan"), 3: None})
    rows = planes._table_rows(survey, tracked, planes.rank_planes(survey), 3)
    assert sorted(r["rank"] for r in rows) == [1, 2, 3, 4]
    assert {r["plane"]: r["rank"] for r in rows}[3] == 1 and rows[2]["rank"] == 4
    assert sorted(r["survey_rank"] for r in rows) == [1, 2, 3, 4]
    # The merged image is a row but not a plane: no rank in either order.
    survey = _survey([5.0, 9.0, 7.0])
    rows = planes._table_rows(survey, {**_fake_tracked({0: 50.0}), "max": {"status": "withheld"}},
                              planes.rank_planes(survey), 0)
    merged = rows[-1]
    assert merged["plane"] == "merged" and merged["rank"] is None and merged["survey_rank"] is None
    assert sorted(r["rank"] for r in rows[:-1]) == [1, 2, 3]


def test_the_run_ranks_tracked_planes_first_and_writes_both_orders(stack_file, tmp_path, monkeypatch):
    # The app's fault: the survey put plane 1 first, the tracked runs put plane 3
    # first and the answer named plane 3, yet planes.csv ranked plane 1 first.
    survey = _survey([10.0, 60.0, 30.0, 55.0, 40.0])
    monkeypatch.setattr(planes, "_survey", lambda *a, **k: [dict(r) for r in survey])
    counts = {1: 40.0, 3: 90.0, 4: 70.0}

    def fake_track(path, folder, z, **_):
        folder.mkdir(parents=True, exist_ok=True)
        return {"status": "withheld", "comets_per_frame": counts[int(z)], "growth_rate_um_min": None,
                "n_segments": 3, "n_tracks": 9, "reply_first_line": "Growth rate withheld (spots): too close.",
                "result": str(folder / "result.json"), "viewer_bundle": str(folder / "viewer.json")}

    monkeypatch.setattr(planes, "_track_one", fake_track)
    report = planes.run(stack_file, tmp_path / "out", planes=[1, 3, 4], gallery=False, workers=1)
    assert report["best_plane"] == 3 and report["best_sentence"].startswith("Most comets of 3 tracked: plane 3 (")
    import csv

    with open(report["table_csv"], encoding="utf-8", newline="") as handle:
        table = list(csv.DictReader(handle))
    assert list(table[0])[:3] == ["plane", "rank", "survey_rank"]
    assert {r["plane"]: (r["rank"], r["survey_rank"]) for r in table} == {
        "3": ("1", "2"), "4": ("2", "3"), "1": ("3", "1"), "2": ("4", "4"), "0": ("5", "5")}
    # `ranked` lists the planes in `rank` order, so its first plane is the one the answer names.
    assert report["ranked"] == [3, 4, 1, 2, 0] and report["ranked"][0] == report["best_plane"]
    assert [r["plane"] for r in sorted(report["planes"], key=lambda r: r["rank"])] == report["ranked"]
    # The reply's table follows the same order.
    header = next(i for i, line in enumerate(report["reply"]) if line.startswith("plane"))
    assert [line.split()[0] for line in report["reply"][header + 1:]] == ["3", "4", "1"]
    # A column guide beside the table says in words what the two ranks are.
    guide = Path(report["columns_txt"]).read_text(encoding="utf-8")
    assert Path(report["columns_txt"]).parent == Path(report["table_csv"]).parent
    assert "  rank " in guide and "  survey_rank " in guide
    # The table has no calibration comments and no pixel columns, so the guide does not describe them.
    assert "comment='#'" not in guide and "Pixels:" not in guide
    for column in table[0]:
        assert f"  {column} " in guide

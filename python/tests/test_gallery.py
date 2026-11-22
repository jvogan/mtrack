"""The tiled review page: payload, escaping, budgets, determinism, inputs, demo.

``mtrack.gallery`` turns many tracking results and movies into one offline
page. These tests read the page the way a browser would: the embedded JSON,
the script and title elements, the decoded preview sheets. The browser
behaviour itself (playback, focus view, export) is checked by
``viewer/gallery-smoke.mjs``.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import html as html_lib
import importlib.util
import io
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import mtrack
from mtrack import gallery, synth, viewer
from mtrack.io import write_result

from _artifact_stack import _execution_runtime_difference, recording_stack_skip_reason

REPO_ROOT = Path(__file__).resolve().parents[2]
TRACKING = {
    "method": "dog", "auto_params": False, "sigma_px": 1.3, "threshold_snr": 5.0,
    "min_separation_px": 2.4, "edge_margin_px": 2.4, "link_method": "lap_motion",
    "max_distance_px": 5.0, "max_gap_frames": 2, "min_track_length_frames": 5,
    "comet_mode": True,
}
HOSTILE = '</script><img src=x onerror="alert(1)"><!-- \u2028 & __MTRACK_DATA__ </SCRIPT>'


def _movie(n_frames=24, seed=1, **overrides):
    movie, _truth = synth.simulate_preset(
        "easy", n_frames=n_frames, height_px=72, width_px=88, seed=seed, **overrides)
    return movie


@pytest.fixture(scope="module")
def tracked():
    movie = _movie()
    return mtrack.track(movie, keep_movie=True, **TRACKING)


@pytest.fixture(scope="module")
def uncalibrated():
    movie = mtrack.load_movie(_movie(seed=2).frames, axes="TYX")
    return mtrack.track(movie, keep_movie=True, **TRACKING)


def _page(path):
    text = Path(path).read_text(encoding="utf-8")
    match = re.search(r'<script id="mtrack-gallery-data" type="application/json">(.*?)</script>', text, re.S)
    assert match is not None, "no embedded gallery data"
    return text, json.loads(match.group(1)), match.group(1)


def _sheet(entry, index=0):
    raw = base64.b64decode(entry["preview"]["sheets"][index])
    return Image.open(io.BytesIO(raw))


def _strip_generated_at(text):
    return re.sub(r'"generated_at":"[^"]*"', '"generated_at":"X"', text)


# ── structure ──────────────────────────────────────────────────────────────


def test_page_is_self_contained_and_carries_the_result(tmp_path, tracked):
    path, size = gallery.write_html([gallery.from_result(tracked, label="cell 1", group="control")],
                                    tmp_path / "g.html")
    text, payload, _ = _page(path)
    assert size == len(text.encode("utf-8"))
    assert "default-src 'none'" in text and "connect-src 'none'" in text
    assert "http://" not in text and "https://" not in text
    assert len(re.findall(r"<script\b", text)) == 2
    assert f'content="{gallery.template_sha256()}"' in text
    assert f'<meta name="mtrack-gallery-id" content="{payload["gallery_id"]}">' in text
    # Light is the default theme on every mtrack page; dark and auto are asked for.
    assert '<html lang="en" data-theme="light">' in text

    assert payload["schema"] == gallery.SCHEMA_GALLERY
    assert payload["triage_schema"] == gallery.SCHEMA_TRIAGE
    assert "not measurements" in payload["notes"]["marks"]
    assert "computes no measurement" in payload["notes"]["measurement"]
    assert payload["notes"]["planes"] is None
    (entry,) = payload["items"]
    doc = viewer.result_to_dict(tracked, include_detections=False)
    assert entry["label"] == "cell 1" and entry["group"] == "control"
    assert entry["identity"]["result_id"] == doc["result_id"]
    assert entry["identity"]["frames_sha256"] == "sha256:" + hashlib.sha256(
        tracked.movie.frames.astype(np.float32).tobytes()).hexdigest()
    assert entry["tracks"]["n"] == len(doc["tracks"]) == tracked.n_tracks
    assert entry["timeline"] == {
        "n_frames": 24, "source_step": 1, "frame_interval_s": 2.0, "pixel_size_um": 0.107,
        "time_known": True, "space_known": True, "units": "µm/min",
        "calibration_text": "0.107 µm/px · 2 s/frame", "height_px": 72, "width_px": 88,
        # Each axis's source, for the review sheet's calibration lines.
        "pixel_size_source": "metadata", "frame_interval_source": "metadata",
    }
    # The verdict follows the connector's rule over de-duplicated flags.
    levels = {f.level for f in tracked.flags}
    assert entry["qc"]["verdict"] == ("fail" if "error" in levels else "warn" if "warn" in levels else "pass")
    assert sorted(f["code"] for f in entry["qc"]["flags"]) == sorted({f.code for f in tracked.flags})
    # Every number shown comes from the result document.
    facts = {f["label"]: f for f in entry["facts"]}
    assert facts["Tracks in result"]["value"] == len(doc["tracks"])
    assert facts["Detections"]["value"] == doc["summary"]["n_detections"]
    # The growth fact follows qc.trust: the stored median when it can be used,
    # null (shown as withheld) when it is withheld (docs/CONTRACT.md §8.1).
    growth = doc["summary"]["growth_rate_um_min"]
    status = doc["qc"]["trust"]["growth_rate"]["status"]
    assert entry["trust"]["growth_rate"]["status"] == status
    if status in ("usable", "usable_with_caveats"):
        assert math.isclose(facts["Growth rate, median"]["value"], growth["median"], rel_tol=1e-3)
        assert facts["Growth rate, median"]["unit"] == "µm/min"
    else:
        assert facts["Growth rate, median"]["value"] is None
        assert entry["trust"]["growth_rate"]["median"] is None

    preview = entry["preview"]
    assert preview["n"] == 24 and preview["step"] == 1
    assert (preview["tile_w"], preview["tile_h"]) == (88, 72)
    image = _sheet(entry)
    assert image.format == "JPEG" and image.mode == "L"
    assert image.size[0] == preview["cols"] * preview["tile_w"]
    # Overlay points are source pixels on the acquired timeline, one per point.
    overlay = entry["overlay"]
    n_points = sum(len(t["points"]) for t in doc["tracks"])
    assert len(overlay["t"]) == len(overlay["f"]) == len(overlay["x"]) == n_points
    assert max(overlay["f"]) <= 23 and max(overlay["x"]) < 88 and max(overlay["y"]) < 72


def test_hostile_strings_cannot_break_out(tmp_path, tracked):
    item = gallery.from_result(tracked, label=HOSTILE, group=HOSTILE)
    path, _ = gallery.write_html([item], tmp_path / "g.html", title=HOSTILE)
    text, payload, raw = _page(path)
    assert len(re.findall(r"<script\b", text, re.I)) == 2
    assert len(re.findall(r"</script", text, re.I)) == 2
    assert "<img" not in text and "<!--" not in raw and "\u2028" not in text
    assert "<" not in raw and ">" not in raw and "&" not in raw
    # The data round-trips exactly, so the page shows the text, not markup.
    expected = " ".join(HOSTILE.split())
    assert payload["items"][0]["label"] == expected
    assert payload["items"][0]["group"] == expected
    assert payload["title"] == expected
    title = re.search(r"<title>(.*?)</title>", text, re.S).group(1)
    assert title == html_lib.escape(expected, quote=True) + " · mtrack review gallery"
    # Substitution is single-pass: placeholder text inside the data stays text.
    assert text.count(raw) == 1 and "__MTRACK_DATA__" in title


def test_line_separators_are_escaped_in_the_embedded_data():
    # Labels are whitespace-normalised before they reach the data, so drive
    # the renderer directly with a raw U+2028/U+2029.
    payload = {"title": "a b c</script>", "gallery_id": "sha256:0", "items": []}
    page = gallery._render(payload, "dark")
    raw = re.search(r'type="application/json">(.*?)</script>', page, re.S).group(1)
    assert " " not in raw and " " not in raw and "<" not in raw
    assert json.loads(raw)["title"] == payload["title"]


def test_plane_report_is_escaped_outside_the_review_data(tmp_path, tracked):
    items = [gallery.from_result(tracked, label="Plane 0 of 1",
                                 plane={"axis": "z", "index": 0, "count": 1})]
    path, _ = gallery.write_html(items, tmp_path / "g.html", best_plane=0, plane_summary=HOSTILE)
    text, payload, _ = _page(path)
    assert 'data-best-plane="0"' in text
    assert f'<p id="plane-summary">{html_lib.escape(HOSTILE)}</p>' in text
    assert payload["gallery_id"] == gallery.build_payload(items)["gallery_id"]


@pytest.mark.parametrize("link", [
    "javascript:alert(1).html", " javascript:alert(1).html", "/abs/a.html", "//host/a.html",
    "a.html?x=1", "C:/a.html", "data:text/html,a.html", "a\\b.html", "viewer.json", "a\n.html",
])
def test_viewer_links_must_be_relative_html_paths(tracked, link):
    with pytest.raises(ValueError, match="relative path"):
        gallery.from_result(tracked, viewer_html=link)


def test_viewer_link_and_instruction(tmp_path, tracked):
    linked = gallery.from_result(tracked, label="a", viewer_html="viewers/a.viewer.html")
    plain = gallery.from_result(tracked, label="b")
    _, payload, _ = _page(gallery.write_html([linked, plain], tmp_path / "g.html")[0])
    a, b = payload["items"]
    assert a["viewer_html"] == "viewers/a.viewer.html"
    assert b["viewer_html"] is None
    assert "mtrack.viewer.write_html" in b["viewer_instruction"]
    assert "mt_export_viewer" in b["viewer_instruction"]


# ── budgets ────────────────────────────────────────────────────────────────


def test_budgets_cap_tiles_frames_and_bytes(tmp_path, tracked):
    item = gallery.from_result(tracked, label="long one")
    _, payload, _ = _page(gallery.write_html([item], tmp_path / "g.html", max_tile_px=40, max_frames=10)[0])
    preview = payload["items"][0]["preview"]
    assert max(preview["tile_w"], preview["tile_h"]) <= 40
    assert preview["step"] == 3 and preview["n"] == 8  # ceil(24 / 10) = 3; frames 0, 3, ... 21
    assert any("every 3rd acquired frame (8 of 24)" in n for n in payload["items"][0]["notes"])
    assert payload["preview"]["max_tile_px"] == 40 and payload["preview"]["max_frames"] == 10

    target = tmp_path / "too-big.html"
    with pytest.raises(ValueError) as error:
        gallery.write_html([item, item], target, max_bytes_mb=0.02)
    message = str(error.value)
    assert "'long one'" in message and "max_tile_px" in message and "max_frames" in message
    assert not target.exists(), "a page over the ceiling must not be written"


def test_parameters_are_validated(tmp_path, tracked):
    item = gallery.from_result(tracked)
    for bad in ({"max_tile_px": 8}, {"max_frames": 0}, {"quality": 100}, {"max_bytes_mb": -1},
                {"theme": "blue"}, {"title": ""}):
        with pytest.raises(ValueError):
            gallery.write_html([item], tmp_path / "x.html", **bad)
    with pytest.raises(ValueError, match="at least one"):
        gallery.write_html([], tmp_path / "x.html")


# ── determinism ────────────────────────────────────────────────────────────


def test_same_inputs_give_the_same_bytes_apart_from_generated_at(tmp_path, tracked, uncalibrated):
    items = [gallery.from_result(tracked, label="a"), gallery.from_result(uncalibrated, label="b")]
    first, _ = gallery.write_html(items, tmp_path / "1.html", title="t")
    second, _ = gallery.write_html(items, tmp_path / "2.html", title="t")
    one, two = first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8")
    assert _strip_generated_at(one) == _strip_generated_at(two)
    assert _page(first)[1]["gallery_id"] == _page(second)[1]["gallery_id"]
    third, _ = gallery.write_html(items, tmp_path / "3.html", title="t", quality=61)
    assert _page(third)[1]["gallery_id"] != _page(first)[1]["gallery_id"]


# ── inputs ─────────────────────────────────────────────────────────────────


def test_mixed_calibration_and_untracked_movies(tmp_path, tracked, uncalibrated):
    time_only = mtrack.load_movie(_movie(seed=3).frames, axes="TYX", frame_interval_s=3.0)
    items = [
        gallery.from_result(tracked, label="calibrated"),
        gallery.from_result(uncalibrated, label="uncalibrated"),
        gallery.from_movie(time_only, label="not tracked, time only"),
    ]
    _, payload, _ = _page(gallery.write_html(items, tmp_path / "g.html")[0])
    cal, uncal, raw = payload["items"]
    assert (cal["timeline"]["units"], uncal["timeline"]["units"], raw["timeline"]["units"]) == (
        "µm/min", "px/frame", "px/min")
    assert uncal["timeline"]["frame_interval_s"] is None and uncal["timeline"]["pixel_size_um"] is None
    assert raw["timeline"]["frame_interval_s"] == 3.0 and raw["timeline"]["pixel_size_um"] is None
    assert uncal["timeline"]["calibration_text"] == "pixel size unknown · frame interval unknown"
    withheld = {f["label"]: f for f in uncal["facts"]}["Physical rates"]
    assert withheld["value"] is None and "unknown" in withheld["detail"]
    assert not any(f["unit"] == "µm/min" for f in uncal["facts"])
    assert uncal["tracks"]["speed_unit"] is None
    assert all(v is None for v in uncal["tracks"]["columns"]["speed"])
    assert "no_calibration" in {f["code"] for f in uncal["qc"]["flags"]}
    assert raw["tracked"] is False and raw["qc"] == {"verdict": None, "flags": []}
    assert raw["overlay"] is None and raw["tracks"] is None
    assert "mt_track" in raw["viewer_instruction"]


def test_z_planes_make_one_grouped_tile_per_plane(tmp_path):
    base = _movie(n_frames=12, seed=4).frames
    stack = np.stack([base * 0.6, base, base * 0.8], axis=1)  # TZYX
    items = gallery.z_planes(stack, axes="TZYX", label="stack", pixel_size_um=0.1,
                             frame_interval_s=1.5)
    assert [i.label for i in items] == ["z plane 0 of 3", "z plane 1 of 3", "z plane 2 of 3"]
    assert {i.group for i in items} == {"stack: z planes"}
    assert [i.plane for i in items] == [{"axis": "z", "index": z, "count": 3} for z in range(3)]
    assert [i.source["z_reduction"] for i in items] == [0, 1, 2]
    assert np.allclose(items[1].frames, stack[:, 1])
    assert not any(i.tracked for i in items)

    tracked = gallery.z_planes(stack, axes="TZYX", planes=[1], label="stack", track=TRACKING,
                               pixel_size_um=0.1, frame_interval_s=1.5)
    assert len(tracked) == 1 and tracked[0].tracked
    assert tracked[0].result["source"]["z_reduction"] == 1
    _, payload, _ = _page(gallery.write_html(items + tracked, tmp_path / "z.html")[0])
    assert "not linked across planes" in payload["notes"]["planes"]
    planed = payload["items"][3]
    assert any("tracked on this plane alone" in n.lower() and "not linked" in n for n in planed["notes"])
    assert any("not tracked yet" in n.lower() for n in payload["items"][0]["notes"])

    with pytest.raises(ValueError, match="no Z axis"):
        gallery.z_planes(stack[:, 0], axes="TYX")
    with pytest.raises(ValueError, match="0..2"):
        gallery.z_planes(stack, axes="TZYX", planes=[3])
    with pytest.raises(ValueError, match="tracking parameters only"):
        gallery.z_planes(stack, axes="TZYX", track={"z": 1})


def test_channels_make_one_tile_per_channel(tmp_path):
    base = _movie(n_frames=8, seed=5).frames
    movie = np.stack([base, base[:, ::-1]], axis=1)  # TCYX
    items = gallery.channels(movie, axes="TCYX", label="two colour")
    assert [i.plane for i in items] == [{"axis": "channel", "index": c, "count": 2} for c in range(2)]
    assert [i.source["channel"] for i in items] == [0, 1]
    assert np.allclose(items[1].frames, movie[:, 1])
    _, payload, _ = _page(gallery.write_html(items, tmp_path / "c.html")[0])
    assert [e["identity"]["channel"] for e in payload["items"]] == [0, 1]
    assert payload["notes"]["planes"] is None


def test_z_planes_count_planes_in_a_tiff(tmp_path):
    tifffile = pytest.importorskip("tifffile")
    base = _movie(n_frames=6, seed=6).frames
    path = tmp_path / "stack.tif"
    tifffile.imwrite(path, np.stack([base, base], axis=1).astype(np.uint16), metadata={"axes": "TZYX"})
    items = gallery.z_planes(path, axes="TZYX")
    assert [i.plane["index"] for i in items] == [0, 1]
    assert items[0].source["filename"] == "stack.tif"
    assert items[0].label == "z plane 0 of 2" and items[0].group == "stack: z planes"


def test_viewer_bundles_including_strided_ones(tmp_path, tracked):
    full, _ = viewer.write_bundle(tracked, tmp_path / "full.bundle.json")
    strided, _ = viewer.write_bundle(tracked, tmp_path / "strided.bundle.json", max_frames=8)
    a = gallery.from_file(full, viewer_html="full.html")
    b = gallery.from_file(strided)
    assert a.display_ready and a.frame_step == 1 and a.label == "full"
    assert b.frame_step == 3 and b.source["n_frames_acquired"] == 24
    assert b.source["analysis_result_id"] == viewer.result_to_dict(tracked)["result_id"]
    _, payload, _ = _page(gallery.write_html([a, b], tmp_path / "g.html")[0])
    pa, pb = payload["items"]
    assert pa["identity"]["result_id"] == viewer.result_to_dict(tracked)["result_id"]
    assert pa["identity"]["frames_sha256"] is None
    assert pa["preview"]["contrast"] == [0.0, 255.0]
    assert pb["timeline"]["n_frames"] == 24 and pb["preview"]["step"] == 3
    assert all(f % 3 == 0 for f in pb["overlay"]["f"])
    assert any("already kept every 3rd frame" in n for n in pb["notes"])
    assert pb["identity"]["analysis_result_id"] == pa["identity"]["result_id"]


def test_result_json_with_its_movie_file(tmp_path, tracked):
    movie_path = synth.write_movie(tracked.movie, tmp_path / "cell.tif")
    reloaded = mtrack.load_movie(movie_path)
    result = mtrack.track(reloaded, keep_movie=False, **TRACKING)
    result_path = write_result(result, tmp_path / "cell.result.json")
    item = gallery.from_file(result_path, movie=movie_path)
    assert item.tracked and item.label == "cell"
    assert item.source["sha256"] == reloaded.meta.sha256
    with pytest.raises(ValueError, match="pass movie="):
        gallery.from_file(result_path)
    other = synth.write_movie(_movie(n_frames=10, seed=9), tmp_path / "other.tif")
    with pytest.raises(ValueError, match="does not match the result"):
        gallery.from_file(result_path, movie=other)


def test_stale_result_documents_are_refused(tracked):
    doc = viewer.result_to_dict(tracked)
    doc["summary"]["n_detections"] += 1
    with pytest.raises(ValueError, match="stale or modified"):
        gallery.from_result(doc, movie=tracked.movie)
    with pytest.raises(ValueError, match="keep_movie=True"):
        gallery.from_result(dataclasses.replace(tracked, movie=None))


# ── command line ───────────────────────────────────────────────────────────


def test_command_line_inputs_and_spec(tmp_path, tracked, capsys):
    bundle, _ = viewer.write_bundle(tracked, tmp_path / "a.bundle.json")
    movie_path = synth.write_movie(_movie(n_frames=10, seed=8), tmp_path / "raw.tif")
    out = tmp_path / "cli.html"
    assert gallery.main([str(out), str(bundle), str(movie_path), "--json", "--max-frames", "12"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["n_items"] == 2 and summary["n_tracked"] == 1
    _, payload, _ = _page(out)
    assert summary["gallery_id"] == payload["gallery_id"]
    assert payload["items"][0]["preview"]["step"] == 2

    spec = tmp_path / "spec" / "items.json"
    spec.parent.mkdir()
    spec.write_text(json.dumps({
        "title": "From a spec", "max_tile_px": 64,
        "items": [
            {"bundle": "../a.bundle.json", "label": "cell A", "group": "ctrl",
             "viewer_html": "a.viewer.html"},
            {"movie": str(movie_path), "label": "raw", "pixel_size_um": 0.2},
        ],
    }))
    assert gallery.main([str(tmp_path / "spec.html"), "--spec", str(spec)]) == 0
    _, payload, _ = _page(tmp_path / "spec.html")
    assert payload["title"] == "From a spec" and payload["preview"]["max_tile_px"] == 64
    assert [e["label"] for e in payload["items"]] == ["cell A", "raw"]
    assert payload["items"][1]["timeline"]["pixel_size_um"] == 0.2

    capsys.readouterr()
    spec.write_text(json.dumps([{"result": "../a.bundle.json"}]))
    assert gallery.main([str(tmp_path / "bad.html"), "--spec", str(spec)]) == 2
    assert "needs 'movie'" in capsys.readouterr().err
    spec.write_text(json.dumps([{"bundle": "../a.bundle.json", "colour": "red"}]))
    assert gallery.main([str(tmp_path / "bad.html"), "--spec", str(spec)]) == 2
    assert "unknown key" in capsys.readouterr().err


def test_python_dash_m_entry_point(tmp_path, tracked):
    bundle, _ = viewer.write_bundle(tracked, tmp_path / "a.bundle.json")
    out = tmp_path / "m.html"
    completed = subprocess.run(
        [sys.executable, "-m", "mtrack.gallery", str(out), str(bundle)],
        capture_output=True, text=True, check=False,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "python" / "src")},
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith(f"wrote {out}")
    assert out.exists()
    assert 'data-theme="light"' in out.read_text(encoding="utf-8")


# ── committed demo ─────────────────────────────────────────────────────────

EXAMPLE = REPO_ROOT / "examples" / "demo" / "review-gallery"
_SPEC = importlib.util.spec_from_file_location(
    "demo_review_gallery", REPO_ROOT / "scripts" / "demo_review_gallery.py")
demo = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(demo)
REGENERATE = f"Regenerate with `{demo.REPRODUCE}` and commit the result."


def _manifest(directory):
    return json.loads((directory / demo.MANIFEST_NAME).read_text(encoding="utf-8"))


def _assert_self_consistent(directory):
    manifest = _manifest(directory)
    assert set(manifest["files"]) == {demo.HTML_NAME, demo.README_NAME}
    for name, byte_count in manifest["files"].items():
        path = directory / name
        assert path.stat().st_size == byte_count, f"{name} size differs from the manifest"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest["file_sha256"][name], (
            f"{name} hash differs from the manifest")
    text, payload, _ = _page(directory / demo.HTML_NAME)
    record = manifest["gallery"]
    assert payload["gallery_id"] == record["gallery_id"]
    assert payload["generated_at"] == record["generated_at"]
    assert payload["title"] == record["title"] == demo.TITLE
    assert f'data-theme="{record["theme"]}"' in text
    assert f'content="{record["template_sha256"]}"' in text
    assert [e["id"] for e in record["items"]] == [i["id"] for i in payload["items"]]
    for entry, item in zip(record["items"], payload["items"]):
        assert entry["label"] == item["label"]
        assert entry["result_id"] == item["identity"]["result_id"]
        assert entry["n_tracks"] == item["tracks"]["n"]
        assert entry["verdict"] == item["qc"]["verdict"]
        assert entry["warn_flags"] == [f["code"] for f in item["qc"]["flags"] if f["level"] != "info"]
    return manifest, text, payload


def test_committed_demo_is_consistent():
    manifest, text, payload = _assert_self_consistent(EXAMPLE)
    assert manifest["reproduce"] == demo.REPRODUCE
    assert manifest["generator"] == "scripts/demo_review_gallery.py"
    assert manifest["source"]["kind"] == "simulated"
    assert manifest["tracking"]["parameters"] == demo.TRACKING
    assert manifest["gallery"]["parameters"] == demo.PAGE
    assert manifest["what_this_does_not_establish"]
    items = payload["items"]
    # The demo exercises the cases the page has to handle.
    assert len(items) == len(demo.MOVIES) + len(demo.ZSTACK["plane_gain"])
    assert {i["timeline"]["units"] for i in items} >= {"µm/min", "px/frame"}
    assert len({i["timeline"]["frame_interval_s"] for i in items if i["timeline"]["time_known"]}) >= 2
    assert len({i["timeline"]["n_frames"] for i in items}) >= 3
    assert any(i["preview"]["step"] > 1 for i in items)
    assert sum(1 for i in items if i["plane"] and i["plane"]["axis"] == "z") == 3
    assert "not linked across planes" in payload["notes"]["planes"]
    assert len({tuple(f["code"] for f in i["qc"]["flags"]) for i in items}) >= 3
    assert manifest["files"][demo.HTML_NAME] < 3_300_000, "the demo page should stay near 3 MB"
    readme = (EXAMPLE / demo.README_NAME).read_text(encoding="utf-8")
    assert demo.REPRODUCE in readme and "What it does not show" in readme
    assert "http://" not in text and "https://" not in text


def test_builder_reproduces_committed_demo(tmp_path):
    fresh_dir = tmp_path / "fresh"
    demo.build_demo(fresh_dir)
    _assert_self_consistent(fresh_dir)
    committed, fresh = _manifest(EXAMPLE), _manifest(fresh_dir)
    try:
        reason = recording_stack_skip_reason(
            None, "the review-gallery demo",
            recorded_execution=committed["execution"], fresh_execution=fresh["execution"])
    except AssertionError as error:
        raise AssertionError(f"{error}\n{REGENERATE}") from None
    assert committed["gallery"]["template_sha256"] == fresh["gallery"]["template_sha256"], (
        "examples/demo/review-gallery/ embeds an older page template than "
        "python/src/mtrack/_gallery.html. " + REGENERATE)
    # Tile results are checked on every stack, as the region-context demo checks
    # its tracking result_id: result identities digest rounded scientific
    # content and are meant to be stack-independent. They were not once: drift
    # was registered in float32, its sub-pixel peak moved with the numpy/scipy
    # stack, and the realistic-TIRF tile's result_id differed at the
    # numpy 1.24/scipy 1.10 floor. Only the preview frame hashes and the whole
    # page bytes are stack-specific.
    fresh_items = [{k: v for k, v in e.items() if k != "frames_sha256"} for e in fresh["gallery"]["items"]]
    committed_items = [{k: v for k, v in e.items() if k != "frames_sha256"} for e in committed["gallery"]["items"]]
    changed = [
        f"{c.get('id')} ({c.get('label')}): "
        + ", ".join(k for k in sorted(set(c) | set(f)) if c.get(k) != f.get(k))
        for c, f in zip(committed_items, fresh_items) if c != f
    ]
    if len(fresh_items) != len(committed_items):
        changed.append(f"tile count {len(committed_items)} -> {len(fresh_items)}")
    if reason is not None:
        runtime = "; ".join(
            f"{key}: {old!r} -> {new!r}" for key, (old, new) in _execution_runtime_difference(
                committed["execution"], fresh["execution"], "the review-gallery demo").items())
        assert not changed, (
            "tile results differ on this dependency stack although source and "
            "parameter identities match, so a scientific identity depends on the "
            f"stack ({runtime}). That is a numerical stack dependence to fix, not "
            "a stale demo:\n  " + "\n  ".join(changed))
    assert not changed, (
        "the tracking results behind the demo changed:\n  " + "\n  ".join(changed)
        + "\n" + REGENERATE)
    if reason is not None:
        pytest.skip(reason)
    assert fresh["gallery"]["gallery_id"] == committed["gallery"]["gallery_id"], REGENERATE
    page = lambda d: _strip_generated_at((d / demo.HTML_NAME).read_text(encoding="utf-8"))
    assert page(fresh_dir) == page(EXAMPLE), REGENERATE

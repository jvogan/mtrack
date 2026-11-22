"""Kymograph lines placed where a biologist would draw them (mtrack.kymo_lines).

A simulated cell: a cell body at (100, 100) with three processes. Comets run
along each process, most of them outward; a few still dots sit beside the
cell. The automatic lines must each follow one process, start at the body
and run outward, never enter the body, and come ranked by the comets along
them. A line that crosses the body is cut into two outward pieces.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mtrack import kymo_lines as kl

BODY = {"centre_yx": [100.0, 100.0], "radius_px": 15.0, "radius_um": 1.5, "source": "test"}
SHAPE = (200, 200)


def _comets(rng, start_yx, step_yx, n, outward_share, first_id):
    rows = []
    for k in range(n):
        tid = first_id + k
        frames = int(rng.integers(14, 22))
        offset = float(rng.uniform(0, 30))
        sign = 1 if k < round(n * outward_share) else -1
        y0 = start_yx[0] + step_yx[0] * offset / 2
        x0 = start_yx[1] + step_yx[1] * offset / 2
        if sign < 0:
            y0 += step_yx[0] * frames
            x0 += step_yx[1] * frames
        for f in range(frames):
            rows.append({
                "track_id": tid, "frame": f,
                "y_px": y0 + sign * step_yx[0] * f + rng.normal(0, 0.4),
                "x_px": x0 + sign * step_yx[1] * f + rng.normal(0, 0.4),
                "det_id": -1, "gap": False,
            })
    return rows


@pytest.fixture(scope="module")
def tracks():
    rng = np.random.default_rng(7)
    rows = []
    # Right process (busiest), up process, left process (quietest).
    rows += _comets(rng, (100.0, 118.0), (0.0, 2.0), 40, 0.75, 0)
    rows += _comets(rng, (82.0, 100.0), (-2.0, 0.0), 20, 0.8, 100)
    rows += _comets(rng, (100.0, 82.0), (0.0, -2.0), 8, 1.0, 200)
    # Still dots: many points, no movement. They never make a line or a pick.
    for k in range(10):
        for f in range(60):
            rows.append({"track_id": 300 + k, "frame": f, "y_px": 40.0 + rng.normal(0, 0.3),
                         "x_px": 160.0 + 2 * k + rng.normal(0, 0.3), "det_id": -1, "gap": False})
    return kl.track_table(pd.DataFrame(rows))


def _dist_to_body(coords):
    return np.hypot(coords[:, 0] - 100.0, coords[:, 1] - 100.0)


def test_lines_follow_the_comets_one_process_each_outward_and_ranked(tracks):
    lines = kl.traffic_lines(tracks, SHAPE, BODY, 3)
    assert len(lines) == 3
    along = [line["counts"]["along"] for line in lines]
    assert along == sorted(along, reverse=True)
    headings = []
    for line in lines:
        dense, _arc = kl._dense(line["vertices_yx"])
        d = _dist_to_body(dense)
        # Never inside the cell body; starts at its edge and runs outward.
        assert d.min() > BODY["radius_px"]
        assert d[0] < BODY["radius_px"] * kl.BODY_CLEAR_RADII + kl.BODY_CLEAR_PX + kl.BAND_PX + 3
        assert d[-1] > d[0] + 30
        headings.append(kl.heading_words(line["vertices_yx"][0], line["vertices_yx"][-1]))
    # Busiest process first: right, then up, then left.
    assert headings == ["to the right", "up", "to the left"]
    right = lines[0]["counts"]
    assert right["along"] >= 32
    assert right["start_to_end"] > right["end_to_start"]


def test_a_line_through_the_body_is_cut_into_two_outward_pieces():
    through = np.array([[100.0, 20.0], [100.0, 180.0]])
    pieces = kl.split_at_body(through, BODY, SHAPE)
    assert len(pieces) == 2
    for piece in pieces:
        d = _dist_to_body(kl._dense(piece)[0])
        assert d.min() > BODY["radius_px"]
        assert d[-1] > d[0]


def test_a_line_that_turns_at_the_body_is_cut_where_it_turns():
    # In along one process to just outside the body, then out along another.
    u_turn = np.array([[100.0, 180.0], [100.0, 125.0], [125.0, 100.0], [190.0, 100.0]])
    pieces = kl.split_at_body(u_turn, BODY, SHAPE)
    assert len(pieces) == 2
    for piece in pieces:
        d = _dist_to_body(kl._dense(piece)[0])
        assert d[-1] > d[0]


def test_placement_says_where_the_line_runs(tracks):
    lines = kl.traffic_lines(tracks, SHAPE, BODY, 1)
    roi = {"id": 1, "vertices_yx": lines[0]["vertices_yx"].tolist(), "length_px": None}
    (place,) = kl.placements([roi], method="comet_traffic", shape=SHAPE, px_um=0.1,
                             body=BODY, tracks=tracks)
    assert place["letter"] == "A"
    assert place["start_at_cell_body"] and place["outward"]
    assert place["where"].startswith("starts at the cell-body edge and runs")
    assert "to the right" in place["where"]
    assert place["tracks_along"] == lines[0]["counts"]["along"]
    assert place["start_yx"] == [round(v, 1) for v in lines[0]["vertices_yx"][0]]


def test_track_choice_takes_a_long_straight_moving_track_never_a_still_dot(tracks):
    ranked = kl.choose_track(tracks, 0.1, 1.0)
    ids = [row["track_id"] for row in ranked]
    assert ids and not any(300 <= tid < 310 for tid in ids)
    best = ranked[0]
    assert best["straightness"] >= kl.PICK_MIN_STRAIGHTNESS
    assert best["length_um"] == max(row["length_um"] for row in ranked)


def test_overview_picture_is_small_and_sized(tmp_path, tracks):
    import base64
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.fromarray((np.random.default_rng(1).random(SHAPE) * 255).astype(np.uint8)).save(
        buffer, format="PNG")
    lines = kl.traffic_lines(tracks, SHAPE, BODY, 2)
    rois = [{"id": i + 1, "vertices_yx": line["vertices_yx"].tolist()} for i, line in enumerate(lines)]
    doc = {"projection": {"data_url": "data:image/png;base64,"
                          + base64.b64encode(buffer.getvalue()).decode()},
           "rois": rois,
           "auto_measurements": {"cell_body": BODY, "lines": [
               {"roi_id": r["id"], "letter": "AB"[i]} for i, r in enumerate(rois)]}}
    out = kl.write_overview(doc, tmp_path / "lines.png")
    assert out["bytes"] < 300_000
    assert max(out["width_px"], out["height_px"]) == 1000


def test_a_given_line_follows_the_process_between_its_ends(tracks):
    # A start at the body and an end out on the right process, given as two
    # points: the line bends along the comet route and keeps both ends.
    start, end = [100.0, 118.0], [100.0, 170.0]
    route = kl.follow_route([start, end], SHAPE, tracks=tracks)
    assert route[0].tolist() == start and route[-1].tolist() == end
    dense = kl._dense(route)[0]
    assert np.abs(dense[:, 0] - 100.0).max() < 3.0
    # Without tracks it follows the bright ridge of the projection.
    image = np.zeros(SHAPE)
    image[60:62, 20:180] = 1.0          # a bright horizontal process at y = 60
    bent = kl.follow_route([[60.0, 20.0], [60.0, 179.0]], SHAPE, projection=image)
    assert np.abs(kl._dense(bent)[0][:, 0] - 60.5).max() < 2.0


def test_a_kymograph_from_a_result_takes_the_result_s_marker(tmp_path):
    import json

    from mtrack.cli import _result_marker_mode

    result = tmp_path / "r.json"
    result.write_text(json.dumps({"schema": "mtrack.result.v1",
                                  "params": {"measurement_contract": {"marker_mode": "comet"}}}))
    bundle = tmp_path / "v.json"
    bundle.write_text(json.dumps({"schema": "mtrack.viewer.v1", "result": {
        "params": {"measurement_contract": {"marker_mode": "labelled_tip"}}}}))
    assert _result_marker_mode(str(result)) == "comet"
    assert _result_marker_mode(str(bundle)) == "labelled_tip"
    assert _result_marker_mode(None) == "unknown"
    assert _result_marker_mode(str(tmp_path / "missing.json")) == "unknown"


def test_lines_rank_by_comets_whatever_their_speed():
    # Thirty slow comets (0.4 px per frame, 3.6 px each) tile one process;
    # five fast ones (3 px per frame) cover another. The slow process carries
    # six times the comets, so its line comes first.
    rows = []
    for tid in range(30):
        for f in range(10):
            rows.append({"track_id": tid, "frame": 10 * tid + f, "y_px": 35.0,
                         "x_px": 15 + tid * 1.8 + 0.4 * f, "gap": False})
    for tid in range(30, 35):
        for f in range(10):
            rows.append({"track_id": tid, "frame": f, "y_px": 75.0,
                         "x_px": 15 + (tid - 30) * 8 + 3 * f, "gap": False})
    tracks = kl.track_table(pd.DataFrame(rows))
    traffic = kl.traffic_map(tracks, (110, 100))
    assert traffic[:55].sum() > 0
    lines = kl.traffic_lines(tracks, (110, 100), None, 2)
    assert [round(float(line["vertices_yx"][0][0])) for line in lines] == [35, 75]
    assert lines[0]["counts"]["along"] >= 25
    assert lines[1]["counts"]["along"] == 5


def test_a_curved_line_running_out_along_its_process_is_called_outward():
    # The process leaves the body at (50, 50) to the right, turns down, then
    # back left. The line follows its outer arm: its far end lies nearer the
    # body in a straight line, but farther along the process.
    body = {"centre_yx": [50.0, 50.0], "radius_px": 5.0, "radius_um": 0.5, "source": "test"}
    curve = [[50.0, 90.0], [50.0, 100.0], [80.0, 100.0], [80.0, 70.0], [65.0, 70.0]]
    (place,) = kl.placements([{"id": 1, "vertices_yx": curve}], method="given",
                             shape=(120, 120), px_um=0.1, body=body, tracks=None)
    assert place["outward"] is True
    assert "toward the cell body" not in place["where"]
    (back,) = kl.placements([{"id": 1, "vertices_yx": curve[::-1]}], method="given",
                            shape=(120, 120), px_um=0.1, body=body, tracks=None)
    assert back["outward"] is False
    assert back["where"].endswith("it runs toward the cell body")


def test_a_line_that_starts_at_the_cell_body_runs_outward_however_it_bends():
    # A hairpin: the line leaves the body's edge at (50, 55), runs out and
    # around, and its last stretch points back at the body.
    body = {"centre_yx": [50.0, 50.0], "radius_px": 5.0, "radius_um": 0.5, "source": "test"}
    hairpin = [[50, 55], [50, 56], [83, 56], [83, 100], [50, 100], [50, 67]]
    (place,) = kl.placements([{"id": 1, "vertices_yx": hairpin}], method="manual",
                             shape=(120, 120), px_um=0.1, body=body, tracks=None)
    assert place["outward"] is True
    (back,) = kl.placements([{"id": 1, "vertices_yx": hairpin[::-1]}], method="manual",
                            shape=(120, 120), px_um=0.1, body=body, tracks=None)
    assert back["outward"] is False


def test_a_kymograph_with_a_result_uses_the_run_s_marker(tmp_path):
    import json

    from mtrack.cli import _kymograph_marker

    result = tmp_path / "r.json"
    result.write_text(json.dumps({"schema": "mtrack.result.v1",
                                  "params": {"measurement_contract": {"marker_mode": "comet"}}}))
    assert _kymograph_marker("unknown", str(result)) == "comet"
    assert _kymograph_marker(None, str(result)) == "comet"
    assert _kymograph_marker("comet", str(result)) == "comet"
    with pytest.raises(ValueError, match="run with marker comet, not labelled_tip"):
        _kymograph_marker("labelled_tip", str(result))
    assert _kymograph_marker("lattice", None) == "lattice"
    assert _kymograph_marker(None, None) == "unknown"


# ---------------------------------------------------- where a line's far end lies
# Processes of known geometry, simulated with mtrack's own synth: every
# microtubule seeds near the cell body and grows along its process, which ends
# mid-image, at the image edge, or bends. The line's far end must lie within
# 1 µm of the furthest comet, and must not run on through background.

SIM_PX_UM = 0.107


def _process_movie(processes, monkeypatch, n_per=14, seed=3):
    from mtrack import synth

    def build(p, rng):
        mts = []
        for proc in processes:
            y0, x0 = proc["start_yx"]
            theta, kappa, length = proc["theta"], proc.get("kappa", 0.0), proc["length_um"]
            for _ in range(n_per):
                s0 = float(rng.uniform(0.0, 0.2 * length))
                yy, xx = synth._arc_positions(y0, x0, theta, kappa, np.array([s0]), p.pixel_size_um)
                heading = theta + kappa * s0
                cap, cause = length - s0, "max_length"
                exit_um = synth._exit_arclength_um(float(yy[0]), float(xx[0]), heading, kappa, p)
                if exit_um < cap:
                    cap, cause = exit_um, "boundary"
                episodes = synth._clip_burn_in(synth._simulate_episodes(
                    p, rng, duration_s=p.total_duration_s() + p.frame_interval_s + p.burn_in_s,
                    cap_um=max(cap, 0.25), cap_cause=cause,
                    initial_length_um=float(rng.uniform(*p.initial_length_um)),
                    initial_state="growth"), p.burn_in_s)
                starts = np.array([e.t0_s for e in episodes])
                mts.append(synth._MT(len(mts), float(yy[0]), float(xx[0]), heading, kappa,
                                     max(cap, 0.25), cause, episodes, starts))
        return mts

    monkeypatch.setattr(synth, "_build_microtubules", build)
    movie, truth, _clean = synth.simulate_with_clean(
        height_px=200, width_px=200, n_frames=60, pixel_size_um=SIM_PX_UM,
        frame_interval_s=2.0, seed=seed, n_microtubules=n_per * len(processes),
        catastrophe_freq_per_min=0.6)
    return movie, truth


def _furthest_comet(points, proc):
    from mtrack import synth

    s = np.linspace(0.0, proc["length_um"] + 2.0, 2000)
    py, px = synth._arc_positions(*proc["start_yx"], proc["theta"], proc.get("kappa", 0.0),
                                  s, SIM_PX_UM)
    yx = points[["y_px", "x_px"]].to_numpy(float)
    d = np.hypot(yx[:, None, 0] - py[None], yx[:, None, 1] - px[None])
    along = np.where(d.min(1) < 4.0, s[d.argmin(1)], -1.0)
    return yx[int(np.argmax(along))]


PROCESSES = {
    "ends mid-image": ((100.0, 30.0, 10.0), [dict(start_yx=(100.0, 41.0), theta=0.0, length_um=10.0)]),
    "reaches the edge": ((100.0, 30.0, 10.0), [dict(start_yx=(100.0, 41.0), theta=0.0, length_um=25.0)]),
    "two processes": ((110.0, 90.0, 12.0), [dict(start_yx=(110.0, 103.0), theta=0.0, length_um=7.0),
                                             dict(start_yx=(97.0, 90.0), theta=-np.pi / 2, length_um=6.0)]),
    "curved": ((160.0, 40.0, 10.0), [dict(start_yx=(150.0, 48.0), theta=-0.9, kappa=0.12,
                                          length_um=12.0)]),
}


@pytest.mark.parametrize("name", list(PROCESSES))
def test_a_line_ends_within_a_micron_of_the_furthest_comet(name, monkeypatch):
    (cy, cx, r), processes = PROCESSES[name]
    body = {"centre_yx": [cy, cx], "radius_px": r, "radius_um": r * SIM_PX_UM, "source": "test"}
    movie, truth = _process_movie(processes, monkeypatch)
    lines = kl.traffic_lines(kl.track_table(truth.points), movie.frames.shape[1:], body,
                             len(processes))
    assert len(lines) == len(processes)
    ends = [line["vertices_yx"][-1] for line in lines]
    for proc in processes:
        last = _furthest_comet(truth.points, proc)
        off_um = min(float(np.hypot(*(end - last))) for end in ends) * SIM_PX_UM
        assert off_um <= 1.0, f"{name}: line ends {off_um:.2f} µm from the furthest comet"


def test_the_picture_keeps_a_thin_dim_process_visible_under_its_line(tmp_path):
    # A dim process 4 px wide beside a bright cell body: the line drawn on it
    # must leave the process showing, so a person can see the line is on it.
    import base64
    import io

    from PIL import Image

    image = np.full(SHAPE, 7, dtype=np.uint8)
    yy, xx = np.mgrid[0:SHAPE[0], 0:SHAPE[1]]
    image[np.hypot(yy - 100, xx - 100) <= 15] = 255
    image[98:102, 115:190] = 70
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    roi = {"id": 1, "vertices_yx": [[100.0, 117.0], [100.0, 185.0]], "width_px": 3.0}
    doc = {"projection": {"data_url": "data:image/png;base64,"
                          + base64.b64encode(buffer.getvalue()).decode()},
           "rois": [roi],
           "auto_measurements": {"cell_body": BODY, "lines": [{"roi_id": 1, "letter": "A"}]}}
    kl.write_overview(doc, tmp_path / "lines.png")
    out = np.asarray(Image.open(tmp_path / "lines.png").convert("RGB"), dtype=float)
    scale = out.shape[0] / SHAPE[0]
    row = int(round(100.0 * scale))
    cols = np.arange(int(130 * scale), int(170 * scale))
    centre = out[row, cols]
    # Grey, not the line's colour, and clearly brighter than the background.
    assert np.abs(centre[:, 0] - centre[:, 2]).max() < 10
    assert centre.mean() > 3 * out[int(40 * scale), int(40 * scale)].mean() + 20


def test_two_overlapping_lines_each_keep_their_colour_along_their_centre(tmp_path):
    # Two parallel lines 6 px apart with 10 px strips: each centre lies on the
    # other line's rail, which showed the other line's colour there. A dashed
    # centre line in the line's own colour now runs along the overlap.
    import base64
    import io

    from PIL import Image

    image = np.full((128, 128), 20, dtype=np.uint8)
    image[35:38, 25:105] = 85
    image[41:44, 25:105] = 85
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    rois = [{"id": i + 1, "vertices_yx": [[row, 25.0], [row, 104.0]], "width_px": 10.0}
            for i, row in enumerate((36.0, 42.0))]
    doc = {"projection": {"data_url": "data:image/png;base64,"
                          + base64.b64encode(buffer.getvalue()).decode()},
           "rois": rois,
           "auto_measurements": {"lines": [{"roi_id": 1, "letter": "A"}, {"roi_id": 2, "letter": "B"}]}}
    kl.write_overview(doc, tmp_path / "lines.png")
    out = np.asarray(Image.open(tmp_path / "lines.png").convert("RGB"), dtype=int)
    scale = out.shape[1] / 128
    cols = np.arange(int(35 * scale), int(95 * scale))
    for own, other, row in ((0, 1, 36.0), (1, 0, 42.0)):
        centre = out[int((row + 0.5) * scale), cols]
        is_own = (np.abs(centre - np.array(kl._COLOURS[own])).sum(axis=1) < 30).mean()
        is_other = (np.abs(centre - np.array(kl._COLOURS[other])).sum(axis=1) < 30).mean()
        assert is_own > 0.4 and is_other == 0, (row, is_own, is_other)
    # One line alone keeps the process showing between its rails (no dashes).
    assert kl._overlap_dashes(rois[:1]) == []


def test_the_picture_background_lifts_dim_processes_without_washing_out_bright_ones():
    # One display rule for the whole picture: mostly background at 10, a dim
    # process at 30, a cell body from 120 to 255.
    grey = np.concatenate([np.full(6000, 10), np.full(500, 30), np.linspace(120, 255, 3500)]).astype(np.uint8)
    levels = kl._display_levels(grey.reshape(100, 100))
    old = [round(255 * (v / 255) ** 0.8) for v in range(256)]
    assert levels[10] == 0                       # the background shows black
    assert levels[30] > old[30] + 10             # a dim process is brighter than before
    assert levels[200] < 250 and levels[160] < levels[200] < levels[240]  # the body keeps its texture
    assert all(a <= b for a, b in zip(levels, levels[1:]))
    # A blank picture still has a table.
    assert len(kl._display_levels(np.full((4, 4), 7, dtype=np.uint8))) == 256


def test_a_wide_strip_still_shows_where_its_line_runs(tmp_path):
    # A 36 px strip on a 32 px tall picture: both rails fall outside the
    # picture, so a thin centre line in the line's colour shows the path.
    import base64
    import io

    from PIL import Image

    image = np.full((32, 128), 12, dtype=np.uint8)
    image[15:18, 10:111] = 85
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    for width, drawn in ((36.0, True), (3.0, False)):
        doc = {"projection": {"data_url": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()},
               "rois": [{"id": 1, "vertices_yx": [[16.0, 10.0], [16.0, 110.0]], "width_px": width}],
               "auto_measurements": {"lines": [{"roi_id": 1, "letter": "A"}]}}
        kl.write_overview(doc, tmp_path / "wide.png", long_side=256)
        rgb = np.asarray(Image.open(tmp_path / "wide.png").convert("RGB"), dtype=int)
        middle = rgb[30:36, 90:150]  # rows around the line, columns well inside it
        yellow = (middle[..., 0] > middle[..., 1]) & (middle[..., 1] > middle[..., 2])
        assert (yellow.sum() > 50) == drawn, (width, yellow.sum())


def test_a_two_pixel_process_shows_between_its_rails_at_800_px(tmp_path):
    # The picture is seen about 800 px wide. A 2 px process on a 512 px movie,
    # under a line of the default 3 px strip, must show between the rails:
    # with the rails 1 px out, one rail covered half of it.
    import base64
    import io

    from PIL import Image

    image = np.full((512, 512), 10, dtype=np.uint8)
    image[255:257, 100:420] = 90
    image[400:440, 400:440] = 255
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    doc = {"projection": {"data_url": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()},
           "rois": [{"id": 1, "vertices_yx": [[256.0, 110.0], [256.0, 410.0]], "width_px": 3.0}],
           "auto_measurements": {"lines": [{"roi_id": 1, "letter": "A"}]}}
    kl.write_overview(doc, tmp_path / "lines.png")
    out = Image.open(tmp_path / "lines.png").convert("RGB").resize((800, 800), Image.Resampling.LANCZOS)
    a = np.asarray(out, dtype=float)
    s = 800 / 512
    centre = 256.5 * s
    band = a[int(round(centre - 2)):int(round(centre + 3)), int(200 * s):int(350 * s)].reshape(-1, 3)
    lit = (np.ptp(band, axis=1) < 12) & (band.mean(axis=1) > 60)
    assert lit.mean() > 0.5, lit.mean()


def test_marked_line_is_three_pixels_wide_and_has_a_dark_label_at_its_start(tmp_path):
    import base64
    import io

    from PIL import Image

    image = np.zeros((100, 100), dtype=np.uint8)
    image[40:60, 10:25] = 255
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    doc = {
        "projection": {"data_url": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()},
        "rois": [{"id": 1, "vertices_yx": [[50, 18], [50, 80]], "width_px": 3, "mark_name": "m2"}],
    }
    output = kl.write_overview(doc, tmp_path / "lines.png")
    assert output["width_px"] == 1000
    with Image.open(output["path"]) as png:
        rgb = np.asarray(png.convert("RGB"))
    assert (rgb[500:511, 500] >= 245).all(axis=1).sum() == 3
    # The badge spans the bright process at the marked line's start.
    assert rgb[489, 185].max() < 120
    assert rgb[467, 185].min() > 200


def _kymograph_doc(n_lines: int = 1):
    """A record whose kymographs each hold one bright streak, measured, and one left out."""
    import base64

    rows, cols = 60, 120
    rois, segments = [], []
    for i in range(n_lines):
        image = np.full((rows, cols), 100.0, dtype="<f4")
        for r in range(10, 50):  # 1.5 px per frame, five columns wide
            c = 20 + 1.5 * (r - 10)
            image[r, int(c) - 2:int(c) + 3] = 1000.0
        rois.append({"id": i + 1, "vertices_yx": [[0.0, 0.0], [0.0, cols - 1.0]], "width_px": 3.0,
                     "sampling": {"shape": [rows, cols], "data_base64": base64.b64encode(image.tobytes()).decode(),
                                  "display": {"lo": 100.0, "hi": 1000.0, "invert": False}},
                     "axes": {"distance": {"unit": "µm", "values": [0.15 * k for k in range(cols)]},
                              "time": {"unit": "s", "values": [1.0 * k for k in range(rows)]}}})
        segments.append({"id": f"auto-{i + 1}-0", "roi_id": i + 1, "status": "auto", "slope_px_per_frame": 1.5,
                         "start": {"row": 10.0, "column": 20.0}, "end": {"row": 49.0, "column": 78.5},
                         "rate": {"value": 13.5, "unit": "µm/min"}, "quality": {"passes": True}})
        segments.append({"id": f"auto-{i + 1}-1", "roi_id": i + 1, "status": "auto", "slope_px_per_frame": 1.0,
                         "start": {"row": 5.0, "column": 90.0}, "end": {"row": 25.0, "column": 110.0},
                         "rate": {"value": 9.0, "unit": "µm/min"}, "quality": {"passes": False}})
    auto = {"segments": segments, "pooled": {"unit": "µm/min"},
            "rois": [{"roi_id": i + 1, "median_rate": 13.5} for i in range(n_lines)],
            "lines": [{"roi_id": i + 1, "letter": kl.LETTERS[i]} for i in range(n_lines)]}
    return {"rois": rois, "auto_measurements": auto}


def test_the_kymograph_picture_draws_each_measured_streak_on_its_streak(tmp_path):
    from PIL import Image

    doc = _kymograph_doc(1)
    out = kl.write_kymograph_picture(doc, tmp_path / "kymograph.png")
    assert out["bytes"] < 500_000 and out["width_px"] == 1000 and out["letters"] == ["A"]
    img = np.asarray(Image.open(out["path"]).convert("RGB")).astype(int)
    green = np.array(kl.STREAK_COLOURS["ab"])

    def near(colour, x, y, r=2):
        patch = img[y - r:y + r + 1, x - r:x + r + 1].reshape(-1, 3)
        return bool((np.abs(patch - colour).sum(axis=1) < 40).any())

    # The panel's geometry, as write_kymograph_picture lays it out.
    left, top, plot_w = 76, 46, 1000 - 76 - 18
    plot_h = min(max(60 * 5, 240), 520)
    sx, sy = plot_w / 120, plot_h / 60
    for row in (15.0, 25.0, 45.0):
        column = 20 + 1.5 * (row - 10)
        x, y = round(left + (column + 0.5) * sx), round(top + (row + 0.5) * sy)
        assert near(green, x, y), f"no line on the streak at row {row}"
        # The streak still shows beside the thin line: bright, not covered.
        assert img[y, x + round(1.6 * sx)].mean() > 200 and img[y, x - round(1.6 * sx)].mean() > 200
    # The label sits on the middle of the bright streak. It dims its pixels
    # without a green box border and leaves the approach to the label visible.
    mid_x, mid_y = round(left + (49.25 + 0.5) * sx), round(top + 30 * sy)
    assert img[mid_y + 10, mid_x + 15].max() < 130
    assert img[mid_y + 14, mid_x + 40].mean() > 200
    # The streak left out is not drawn.
    x, y = round(left + (100 + 0.5) * sx), round(top + (15 + 0.5) * sy)
    assert not near(green, x, y, r=4)


def test_eight_lines_make_a_readable_two_column_picture(tmp_path):
    out = kl.write_kymograph_picture(_kymograph_doc(8), tmp_path / "kymograph.png")
    assert out["letters"] == list("ABCDEFGH")
    assert out["width_px"] == 1000 and out["height_px"] < 1600 and out["bytes"] < 500_000


def test_a_picture_over_the_limit_is_scaled_to_fit(tmp_path):
    out = kl.write_kymograph_picture(_kymograph_doc(8), tmp_path / "kymograph.png", max_bytes=40_000)
    assert out["bytes"] <= 40_000


def _picture_titles(monkeypatch, doc, tmp_path):
    """Every text the kymograph picture draws, in order."""
    from PIL import ImageDraw

    drawn = []
    original = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    kl.write_kymograph_picture(doc, tmp_path / "kymograph.png")
    return drawn


def test_a_panel_under_five_streaks_gives_no_median(tmp_path, monkeypatch):
    # The panel title follows the reply: under five streaks the count and
    # "too few for a rate"; from five the median, as before.
    assert kl.MIN_STREAKS_FOR_RATE == 5
    one = _picture_titles(monkeypatch, _kymograph_doc(1), tmp_path)
    assert "1 streak, too few for a rate" in one
    assert not any("median" in text for text in one)

    def with_streaks(doc, n):
        auto = doc["auto_measurements"]
        passing = [seg for seg in auto["segments"] if seg["quality"]["passes"]]
        for roi_seg in passing:
            for k in range(1, n):
                auto["segments"].append(dict(roi_seg, id=f"{roi_seg['id']}-copy{k}"))
        return doc

    four = _picture_titles(monkeypatch, with_streaks(_kymograph_doc(8), 4), tmp_path)
    titles = [text for text in four if "streak" in text]
    assert len(titles) == 8 and all(text.startswith("4 streaks") and text.endswith("too few for a rate") for text in titles)
    assert not any("median" in text for text in four)
    five = _picture_titles(monkeypatch, with_streaks(_kymograph_doc(1), 5), tmp_path)
    assert "median 13.5 µm/min, 5 streaks" in five


def test_time_ticks_read_the_sampled_frames_not_the_row_numbers(tmp_path, monkeypatch):
    # Sampled frames 3, 4, 7 and 11 are labelled by frame, each tick at its
    # row: frame 4 on the second row, frame 10 three quarters past frame 7.
    from PIL import ImageDraw

    from mtrack import kymograph

    movie = np.zeros((13, 18, 30), np.float32)
    for t in range(len(movie)):
        movie[t, 9, 2 + t] = 100
    doc = kymograph.build_document(movie, axes="TYX", mode="line", line_yx=[(9, 0), (9, 20)],
                                   frame_indices=[3, 4, 7, 11], auto_measure_streaks=False)
    drawn = []
    original = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append((float(xy[0]), float(xy[1]), str(text)))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    kl.write_kymograph_picture(doc, tmp_path / "kymograph.png")
    ticks = [(x, y, text) for x, y, text in drawn if x < 76]
    # "10 frame" is wider than the margin, so the unit sits under the 10.
    assert [text for _x, _y, text in ticks] == ["4", "6", "8", "frame", "10"]
    assert all(x >= 0 for x, _y, _text in ticks)
    top, sy = 46, 240 / 4  # four rows over the 240 px a one-line panel takes at least
    assert ticks[0][1] == pytest.approx(top + 1.5 * sy - 12)
    assert ticks[-1][1] == pytest.approx(top + 3.25 * sy - 12)


def test_per_frame_speeds_on_the_picture_keep_three_figures(tmp_path, monkeypatch):
    # An uncalibrated streak at 0.06778 px/frame read "0.1"; it reads 0.0678,
    # as the page and the reply print it. Per minute stays at one decimal.
    doc = _kymograph_doc(1)
    auto = doc["auto_measurements"]
    for seg in auto["segments"]:
        seg["rate"] = {"value": 0.06778, "unit": "px/frame"}
    auto["pooled"]["unit"] = "px/frame"
    drawn = _picture_titles(monkeypatch, doc, tmp_path)
    assert "0.0678" in drawn and "0.1" not in drawn
    passing = next(seg for seg in auto["segments"] if seg["quality"]["passes"])
    auto["segments"] += [dict(passing, id=f"copy-{k}") for k in range(4)]
    auto["rois"][0]["median_rate"] = 0.06778
    assert "median 0.0678 px/frame, 5 streaks" in _picture_titles(monkeypatch, doc, tmp_path)
    assert kl.sig3(0.25) == "0.250" and kl.sig3(1.234) == "1.23" and kl.sig3(0.0004321) == "4.32e-4"


def test_a_path_rejected_in_review_counts_no_streak_on_the_picture(tmp_path, monkeypatch):
    # The record counts no streak on a rejected path; the picture said
    # "1 streak, too few for a rate" and drew it. Now both leave it out.
    from PIL import Image

    doc = _kymograph_doc(1)
    doc["rois"][0]["review_status"] = "rejected"
    assert kl.counted_streaks(doc, 1) == []
    drawn = _picture_titles(monkeypatch, doc, tmp_path)
    assert "no streak measured" in drawn and not any("streak," in text for text in drawn)
    img = np.asarray(Image.open(tmp_path / "kymograph.png").convert("RGB")).astype(int)
    green = np.array(kl.STREAK_COLOURS["ab"])
    assert not (np.abs(img - green).sum(axis=2) < 40).any(), "a streak on a rejected path is drawn"

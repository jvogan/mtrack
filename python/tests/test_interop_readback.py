"""Files mtrack writes read back in, and each CSV set carries its column guide.

Round trip per export format (export, import, same tracks): tracks-csv,
napari, trackmate-csv, ctc, geff (when the geff package is installed), and the
points table of ``--csv`` with its calibration comment lines. A missing
column is named in words. ``PREFIX_columns.txt`` is generated from
``mtrack.io.COLUMN_GUIDE`` and checked here against the real headers.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import compare as cmp
from mtrack import interop, synth
from mtrack.io import COLUMN_GUIDE, columns_guide_path


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=40)
    return movie


@pytest.fixture(scope="module")
def own(movie):
    return mtrack.track(movie, compute_hash=False)


def _same_tracks(own, imported, tol_px):
    """Same number of tracks, same track lengths, every point within tol_px."""
    a, b = interop.observed_points(own), interop.observed_points(imported)
    assert imported.n_tracks == own.n_tracks
    assert sorted(a.groupby("track_id").size()) == sorted(b.groupby("track_id").size())
    frames, _ia, _ib, dist = cmp.match_spots(a, b, tol_px)
    assert len(frames) == len(a) == len(b)
    return dist


@pytest.mark.parametrize("to,name,tol", [
    ("tracks-csv", "t.csv", 1e-3),
    ("napari", "n.csv", 1e-3),
    ("trackmate-csv", "tm.csv", 1e-2),
    ("ctc", "ctc", 0.5),
    ("geff", "g.geff", 1e-3),
])
def test_each_export_reads_back_as_the_same_tracks(tmp_path, movie, own, to, name, tol):
    if to == "geff":
        pytest.importorskip("geff")
    written = interop.export_tracks(own, to, tmp_path / name)
    imported = mtrack.track(movie, tracks=str(written), tracker={"name": "replay"},
                            compute_hash=False)
    _same_tracks(own, imported, tol)
    # The same tracks give the same growth rate and the same disappearance
    # rate: the movie-end window that censors endings is not narrowed to the
    # largest gap in the file.
    assert _growth(imported) == pytest.approx(_growth(own), rel=0.02 if to == "ctc" else 1e-3)
    assert _endings(imported) == _endings(own)
    if to != "geff":
        assert columns_guide_path(written).is_file()


def _growth(result):
    return result.summary["growth_rate_um_min"]["median"]


def _endings(result):
    cat = result.summary["dynamics"]["catastrophe"]
    return cat["terminations"], cat["freq_per_min"]["upper"], cat["movie_end_window_frames"]


def test_points_csv_with_its_comment_lines_reads_back(tmp_path, movie, own):
    paths = mtrack.write_csv(own, tmp_path / "cell")
    points = tmp_path / "cell_points.csv"
    assert points.read_text().startswith("# mtrack calibration")
    assert (tmp_path / "cell_columns.txt").is_file() and all(p.suffix == ".csv" for p in paths)
    imported = mtrack.track(movie, tracks=str(points), tracker={"name": "replay"},
                            compute_hash=False)
    dist = _same_tracks(own, imported, 1e-3)
    assert float(np.max(dist)) < 1e-3


def test_trackmate_own_spot_table_with_its_extra_header_rows(tmp_path, movie, own):
    table = pd.read_csv(interop.export_tracks(own, "trackmate-csv", tmp_path / "tm.csv"))
    header_rows = pd.DataFrame(
        [{c: c.title() for c in table.columns},
         {c: c[:4] for c in table.columns},
         {c: ("(micron)" if c.startswith("POSITION") else "") for c in table.columns}]
    )
    untracked = table.iloc[[0]].assign(TRACK_ID="None")
    pd.concat([header_rows, table.astype(object), untracked]).to_csv(tmp_path / "fiji.csv", index=False)
    read, record = interop.read_tracks(
        tmp_path / "fiji.csv", shape_tyx=movie.frames.shape,
        pixel_size_um=movie.calib.pixel_size_um,
    )
    assert record["format"] == "trackmate-csv" and record["n_header_rows_skipped"] == 3
    assert record["n_untracked_spots_dropped"] == 1
    assert len(read) == len(table)


def test_trackmate_spots_in_micrometres_need_a_pixel_size(tmp_path, movie, own):
    path = interop.export_tracks(own, "trackmate-csv", tmp_path / "tm.csv")
    with pytest.raises(ValueError, match="give --pixel-size-um"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=None)


def test_a_missing_column_is_named_in_words(tmp_path, movie):
    pd.DataFrame({"track_id": [0, 0], "score": [1.0, 2.0]}).to_csv(tmp_path / "x.csv", index=False)
    with pytest.raises(ValueError) as err:
        interop.read_tracks(tmp_path / "x.csv", shape_tyx=movie.frames.shape)
    text = str(err.value)
    assert "has no frame, y or x column; name them frame or t (0-based);" in text
    assert text.endswith("It has: track_id, score.")
    assert "Index(" not in text
    pd.DataFrame({"TRACK_ID": [0], "FRAME": [0]}).to_csv(tmp_path / "y.csv", index=False)
    with pytest.raises(ValueError, match="TrackMate positions are in µm: mtrack reads TRACK_ID, FRAME, POSITION_X"):
        interop.read_tracks(tmp_path / "y.csv", shape_tyx=movie.frames.shape)


# ---- the column guide ----------------------------------------------------


def _header(path):
    return [str(c) for c in pd.read_csv(path, comment="#", nrows=0).columns]


def test_csv_column_guide_matches_the_headers_written(tmp_path, own):
    mtrack.write_csv(own, tmp_path / "run")
    guide_text = (tmp_path / "run_columns.txt").read_text()
    for suffix, key in (("_tracks.csv", "tracks"), ("_points.csv", "points"),
                        ("_segments.csv", "segments")):
        path = tmp_path / f"run{suffix}"
        # score is written only when another detector supplied one.
        expected = [c for c, _u, _m in COLUMN_GUIDE[key] if c != "score" or "score" in own.points]
        assert _header(path) == expected, key
        assert f"run{suffix}" in guide_text
        for column in _header(path):
            assert f"  {column} " in guide_text


@pytest.mark.parametrize("to,key", [("tracks-csv", "tracks-csv"), ("napari", "napari"),
                                    ("trackmate-csv", "trackmate-csv"), ("ctc", "ctc-labels")])
def test_export_column_guides_match_the_headers_written(tmp_path, own, to, key):
    written = interop.export_tracks(own, to, tmp_path / ("out" if to == "ctc" else "out.csv"))
    table = written / "labels.csv" if to == "ctc" else written
    header = _header(table)
    known = [c for c, _u, _m in COLUMN_GUIDE[key]]
    if to == "tracks-csv":
        assert header[:4] == known[:4] and set(header) <= set(known)
    else:
        assert header == known
    text = columns_guide_path(written).read_text()
    for column in header:
        assert f"  {column} " in text


def test_the_guide_answers_what_a_fresh_reader_asked():
    meaning = {c: m for key in COLUMN_GUIDE for c, _u, m in COLUMN_GUIDE[key]}
    assert "0 points right" in meaning["direction_rad"] and "down the image" in meaning["direction_rad"]
    assert "displacement / path length" in meaning["straightness"]
    assert "lags 1 to max(3, n_points // 4) frames" in meaning["msd_alpha"]
    assert "background" in meaning["intensity"] and "noise" in meaning["snr"]
    for key, rows in COLUMN_GUIDE.items():
        assert len({c for c, _u, _m in rows}) == len(rows), key
        assert all(m.strip() for _c, _u, m in rows), key


# ---- read-back failures --------------------------------------------------


def _geff_of(own, path, *, keep_every, step_s):
    geff = pytest.importorskip("geff")
    nx = pytest.importorskip("networkx")
    pts = interop.observed_points(own)
    pts = pts[pts["frame"] % keep_every == 0]
    graph, last = nx.DiGraph(), {}
    for i, row in enumerate(pts.itertuples(index=False)):
        graph.add_node(i, t=int(row.frame) // keep_every, y=float(row.y_px), x=float(row.x_px))
        if row.track_id in last:
            graph.add_edge(last[row.track_id], i)
        last[row.track_id] = i
    geff.write(graph, str(path), axis_names=["t", "y", "x"], axis_types=["time", "space", "space"],
               axis_units=["frame", "pixel", "pixel"], axis_scales=[step_s, None, None],
               scaled_units=["second", None, None])
    return pts


def test_a_geff_time_scale_is_applied_and_a_conflicting_one_refused(tmp_path, movie, own):
    dt = float(movie.calib.frame_interval_s)
    pts = _geff_of(own, tmp_path / "every2.geff", keep_every=2, step_s=2 * dt)
    table, record = interop.read_tracks(tmp_path / "every2.geff", shape_tyx=movie.frames.shape,
                                        pixel_size_um=None, frame_interval_s=dt)
    assert sorted(table["frame"]) == sorted(pts["frame"])
    _geff_of(own, tmp_path / "odd.geff", keep_every=2, step_s=1.5 * dt)
    with pytest.raises(ValueError, match="do not fall on whole frames"):
        interop.read_tracks(tmp_path / "odd.geff", shape_tyx=movie.frames.shape,
                            pixel_size_um=None, frame_interval_s=dt)


def test_trackmate_tracks_that_move_in_z_get_the_in_plane_caveat(tmp_path, movie, own):
    pts = interop.observed_points(own)
    px = movie.calib.pixel_size_um
    for name, z_per_frame in (("flat.xml", 0.0), ("z.xml", 0.3)):
        body = "".join(
            "<particle>%s</particle>" % "".join(
                f'<detection t="{int(r.frame)}" x="{r.x_px * px}" y="{r.y_px * px}" '
                f'z="{z_per_frame * r.frame}" />' for r in g.itertuples(index=False))
            for _tid, g in pts.groupby("track_id"))
        (tmp_path / name).write_text(
            f'<Tracks spaceUnits="micron" frameInterval="2" timeUnits="sec">{body}</Tracks>')
    flat = mtrack.track(movie, tracks=str(tmp_path / "flat.xml"), tracker={"name": "trackmate"},
                        compute_hash=False)
    moving = mtrack.track(movie, tracks=str(tmp_path / "z.xml"), tracker={"name": "trackmate"},
                          compute_hash=False)
    assert not any(f.code == "z_projection_2d" for f in flat.flags)
    z_flags = [f for f in moving.flags if f.code == "z_projection_2d"]
    assert len(z_flags) == 1 and "in-plane part" in z_flags[0].message
    assert moving.params["link"]["tracks_read"]["n_tracks_moving_in_z"] == pts["track_id"].nunique()
    codes = {c["code"] for c in moving.qc["trust"]["growth_rate"]["caveats"]}
    assert "z_projection_2d" in codes


def test_non_square_pixels_export_in_the_file_pixels_and_read_back(tmp_path):
    import tifffile

    rng = np.random.default_rng(5)
    t_n, h, w = 30, 96, 128
    frames = rng.normal(100, 1, (t_n, h, w)).astype("float32")
    yy, xx = np.mgrid[:h, :w]
    for k in range(6):
        for t in range(t_n):
            y, x = 15 + 13 * k + 0.3 * t, 15 + 2.0 * t
            frames[t] += 60 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.3 ** 2))
    path = tmp_path / "aniso.ome.tif"
    tifffile.imwrite(path, frames, ome=True, photometric="minisblack", metadata={
        "axes": "TYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.2, "PhysicalSizeXUnit": "µm",
        "PhysicalSizeYUnit": "µm", "TimeIncrement": 1.0, "TimeIncrementUnit": "s"})
    opts = dict(auto_params=False, sigma_px=1.3, threshold_snr=4, max_distance_px=4,
                min_separation_px=4, background="none", compute_hash=False)
    own = mtrack.track(path, **opts)
    assert own.params["load"]["pixel_resample"]["axis"] == "Y"
    napari = pd.read_csv(interop.export_tracks(own, "napari", tmp_path / "n.csv"))
    assert np.allclose(napari[["y", "x"]].to_numpy(), mtrack.to_napari(own)[:, 2:4], atol=1e-5)
    assert napari["y"].max() < h
    written = interop.export_tracks(own, "tracks-csv", tmp_path / "t.csv")
    back = mtrack.track(path, tracks=str(written), tracker={"name": "replay"},
                        background="none", compute_hash=False)
    _same_tracks(own, back, 1e-3)
    assert _growth(back) == pytest.approx(_growth(own), rel=1e-3)


def test_spots_named_x_and_y_are_read_as_pixels(tmp_path, movie, own):
    own.detections[["frame", "y_px", "x_px"]].rename(columns={"y_px": "y", "x_px": "x"}).to_csv(
        tmp_path / "xy.csv", index=False)
    res = mtrack.track(movie, detections=str(tmp_path / "xy.csv"), detector={"name": "xy"},
                       compute_hash=False)
    assert res.params["detect"]["columns_read_as"] == {"y": "y_px", "x": "x_px"}


def test_export_says_where_its_column_guide_is(tmp_path, own, capsys):
    from mtrack.cli import main as cli_main

    path = tmp_path / "r.json"
    mtrack.write_result(own, path)
    assert cli_main(["export", str(path), "--to", "napari", "-o", str(tmp_path / "n.csv")]) == 0
    out = capsys.readouterr().out
    assert f"wrote {tmp_path / 'n_columns.txt'}" in out


def test_a_fractional_frame_in_a_mapped_points_csv_is_refused(tmp_path):
    # With "file frame = 6 + 2 x frame", frame 0.5 became
    # the whole file frame 7 and passed every later check.
    path = tmp_path / "fractional.csv"
    path.write_text(
        "# mtrack calibration\n# file frame = 6 + 2 x frame\n"
        "track_id,frame,y_px,x_px\n0,0.5,24,13.5\n"
    )
    with pytest.raises(ValueError, match="row 0 has frame 0.5, which is not a whole number"):
        interop.read_tracks(path, shape_tyx=(24, 64, 64))


def test_a_cycle_behind_a_branch_in_a_ctc_file_is_refused(tmp_path):
    # 99 -> 10 -> 1 -> 99 is a cycle; 99's second child, 2, ended the walk
    # along only children before it reached the cycle.
    import tifffile

    for f, label in enumerate([99, 10, 1, 2]):
        image = np.zeros((16, 32), dtype="uint16")
        image[4, 5 + f] = label
        tifffile.imwrite(tmp_path / f"mask{f:03}.tif", image)
    table = tmp_path / "res_track.txt"
    table.write_text("99 0 0 1\n10 1 1 99\n1 2 2 10\n2 3 3 99\n")
    with pytest.raises(ValueError, match="its own ancestor"):
        interop.read_tracks(tmp_path, shape_tyx=(4, 16, 32))
    # The same labels without the cycle still read as one chain and one track.
    table.write_text("99 0 0 0\n10 1 1 99\n1 2 2 10\n2 3 3 0\n")
    tracks, _ = interop.read_tracks(tmp_path, shape_tyx=(4, 16, 32))
    assert tracks.loc[tracks["frame"] < 3, "track_id"].nunique() == 1
    assert tracks["track_id"].nunique() == 2

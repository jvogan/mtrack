"""Other tools' tracks, points and masks: import checks, readers, exports.

Every format here is written to its published layout in the test itself:
TrackMate's session XML (``<TrackMate><Model><AllSpots>/<AllTracks>``, as
TrackMate 7-8 save it) and its simplified tracks export (``<Tracks><particle>
<detection t x y z>``), the GEFF layout through the geff package's own writer
and reader (MIT, optional), and the CTC result layout (``maskTTT.tif`` plus
``res_track.txt`` "L B E P"), read back with mtrack's CTC reader. No file from
another project is vendored.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import mtrack
from mtrack import interop, synth
from mtrack.cli import main as cli_main
from mtrack.regions import assign_regions


@pytest.fixture(autouse=True)
def _quiet():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.fixture(scope="module")
def movie():
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    assert movie.frames.shape[1] == movie.frames.shape[2]  # square: a swap stays in bounds
    return movie


@pytest.fixture(scope="module")
def own(movie):
    return mtrack.track(movie, compute_hash=False)


@pytest.fixture(scope="module")
def movie60():
    # 30 frames give 10 growth segments and the rate is withheld; 60 give 20,
    # so the round trips that keep the rate compare a measured number.
    movie, _truth = synth.simulate_preset("easy", n_frames=60)
    return movie


@pytest.fixture(scope="module")
def own60(movie60):
    return mtrack.track(movie60, compute_hash=False)


def _detections(result):
    return result.detections[["frame", "y_px", "x_px"]].copy()


def _growth(result):
    """The median growth rate; a round trip that loses it fails here."""
    value = (result.summary.get("growth_rate_um_min") or {}).get("median")
    assert value is not None, "no growth rate to compare"
    return value


# ---- F1: positions must sit on the comets --------------------------------


def test_own_detections_pass_and_record_the_signal(movie60, own60):
    movie, own = movie60, own60
    result = mtrack.track(movie, detections=_detections(own),
                          detector={"name": "replay"}, compute_hash=False)
    check = result.params["detect"]["position_check"]
    assert check["status"] == "passed"
    assert check["signal_as_given"] > interop.MIN_SIGNAL_NOISE_UNITS
    assert check["signal_as_given"] > 3 * check["signal_alternatives"]["x_y_swapped"]
    assert _growth(result) == pytest.approx(_growth(own), rel=1e-6)


def test_swapped_detections_fail_loudly(movie, own):
    swapped = _detections(own).rename(columns={"y_px": "x_px", "x_px": "y_px"})
    with pytest.raises(interop.PositionCheckError, match="x and y look swapped"):
        mtrack.track(movie, detections=swapped, detector={"name": "replay"},
                     compute_hash=False)


def test_one_based_frames_fail_loudly(movie, own):
    table = _detections(own)
    table["frame"] += 1
    table = table[table["frame"] < movie.n_frames]
    with pytest.raises(interop.PositionCheckError, match="subtract 1 from frame"):
        mtrack.track(movie, detections=table, detector={"name": "replay"},
                     compute_hash=False)


def test_positions_on_background_fail(movie, own):
    rng = np.random.default_rng(1)
    table = _detections(own)
    table["y_px"] = rng.uniform(0, movie.frames.shape[1] - 1, len(table))
    table["x_px"] = rng.uniform(0, movie.frames.shape[2] - 1, len(table))
    with pytest.raises(interop.PositionCheckError, match="sit on background"):
        mtrack.track(movie, detections=table, detector={"name": "replay"},
                     compute_hash=False)


def test_the_check_reads_as_a_refusal_on_the_command_line(tmp_path, movie, own, capsys):
    path = tmp_path / "movie.tif"
    import tifffile

    tifffile.imwrite(path, movie.frames)
    swapped = _detections(own).rename(columns={"y_px": "x_px", "x_px": "y_px"})
    swapped.to_csv(tmp_path / "swapped.csv", index=False)
    code = cli_main(["track", str(path), "--axes", "TYX", "--pixel-size-um", "0.107",
                     "--frame-interval-s", "2", "--detections", str(tmp_path / "swapped.csv"),
                     "--detector-name", "replay", "-o", str(tmp_path / "r.json")])
    err = capsys.readouterr().err
    assert code != 0
    assert "x and y look swapped" in err and "usable" not in err
    assert not (tmp_path / "r.json").exists()


# ---- F3: a track table is not a detection table ---------------------------


def test_track_table_given_as_detections_is_refused(tmp_path, movie, own):
    table = _detections(own).assign(track_id=0)
    with pytest.raises(ValueError, match="import-tracks"):
        mtrack.track(movie, detections=table, detector={"name": "x"}, compute_hash=False)
    with pytest.raises(ValueError, match="gap"):
        mtrack.track(movie, detections=_detections(own).assign(gap=False),
                     detector={"name": "x"}, compute_hash=False)


def test_a_track_column_import_reads_is_refused_as_detections():
    """TRACK_NUMBER imports as a track id, so as spots it is refused, not dropped."""
    renames = interop.read_columns_as(["TRACK_NUMBER", "T", "Y", "X"], ["track_id", "frame", "y_px", "x_px"])
    assert renames["TRACK_NUMBER"] == "track_id"
    with pytest.raises(ValueError, match=r"track ids \(TRACK_NUMBER\)"):
        interop.refuse_track_table_as_detections(["TRACK_NUMBER", "T", "Y", "X"])
    interop.refuse_track_table_as_detections(["ID", "frame", "y_px", "x_px"])  # spot numbers


# ---- tracks import --------------------------------------------------------


def test_tracks_csv_round_trip_keeps_tracks_and_rate(tmp_path, movie60, own60):
    movie, own = movie60, own60
    path = interop.write_tracks_csv(own, tmp_path / "tracks.csv")
    table = pd.read_csv(path)
    assert list(table.columns[:4]) == ["track_id", "frame", "y_px", "x_px"]
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "replay"},
                            compute_hash=False)
    assert imported.n_tracks == own.n_tracks
    assert _growth(imported) == pytest.approx(_growth(own), rel=1e-4)
    codes = {flag.code for flag in imported.flags}
    assert {"linking_external", "detection_quality_unassessed"} <= codes
    assert imported.params["link"]["method"] == "external"
    assert imported.params["link"]["tracker"]["name"] == "replay"
    assert imported.params["link"]["tracks_file"]["sha256"]
    # Gap-filled rows are interpolations: never observations.
    gaps = imported.points[imported.points["gap"]]
    assert (gaps["det_id"] == -1).all()
    assert len(imported.detections) == len(table)


def test_swapped_tracks_fail_loudly(tmp_path, movie, own):
    table = pd.read_csv(interop.write_tracks_csv(own, tmp_path / "t.csv"))
    table.rename(columns={"y_px": "x_px", "x_px": "y_px"}).to_csv(tmp_path / "s.csv", index=False)
    with pytest.raises(interop.PositionCheckError, match="swapped"):
        mtrack.track(movie, tracks=str(tmp_path / "s.csv"), tracker={"name": "x"},
                     compute_hash=False)


def test_tracks_csv_gap_rows_are_dropped(tmp_path, movie, own):
    table = pd.read_csv(interop.write_tracks_csv(own, tmp_path / "t.csv"))
    first = table[table["track_id"] == table["track_id"].iloc[0]].iloc[:2]
    fake = first.iloc[[0]].assign(frame=int(first["frame"].max()) + 50, gap=True)
    with_gap = pd.concat([table.assign(gap=False), fake], ignore_index=True)
    with_gap = with_gap[with_gap["frame"] < movie.n_frames]
    with_gap.to_csv(tmp_path / "g.csv", index=False)
    read, record = interop.read_tracks(tmp_path / "g.csv", shape_tyx=movie.frames.shape)
    assert "gap" not in read.columns
    assert len(read) == len(table)


def test_frame_window_survives_export_and_import(tmp_path, movie60):
    movie = movie60
    windowed = mtrack.track(movie, frame_range=(10, 55), compute_hash=False)
    tracks = pd.read_csv(interop.write_tracks_csv(windowed, tmp_path / "w.csv"))
    napari = pd.read_csv(interop.write_napari_csv(windowed, tmp_path / "n.csv"))
    trackmate = pd.read_csv(mtrack.to_trackmate_csv(windowed, tmp_path / "tm.csv"))
    array = mtrack.to_napari(windowed)
    for frames in (tracks["frame"], napari["t"], trackmate["FRAME"], array[:, 1]):
        assert frames.min() >= 10 and frames.max() <= 54
    assert np.allclose(trackmate["POSITION_T"], trackmate["FRAME"] * movie.calib.frame_interval_s)
    ctc = (tmp_path / "res.txt")
    mtrack.to_ctc(windowed, ctc)
    begins = [int(line.split()[1]) for line in ctc.read_text().splitlines()]
    assert min(begins) >= 10
    again = mtrack.track(movie, frame_range=(10, 55), tracks=str(tmp_path / "w.csv"),
                         tracker={"name": "replay"}, compute_hash=False)
    assert again.n_tracks == windowed.n_tracks
    assert _growth(again) == pytest.approx(_growth(windowed), rel=1e-4)


def _session_xml(own, movie, *, pixel_um=0.107, split=False) -> str:
    """A TrackMate session in the layout TrackMate 7-8 save, positions in microns."""
    pts = interop.observed_points(own)
    spots, tracks = [], []
    by_frame: dict[int, list[str]] = {}
    for i, row in enumerate(pts.itertuples(index=False)):
        by_frame.setdefault(int(row.frame), []).append(
            f'<Spot ID="{i}" name="ID{i}" FRAME="{int(row.frame)}" '
            f'POSITION_X="{row.x_px * pixel_um!r}" POSITION_Y="{row.y_px * pixel_um!r}" '
            f'POSITION_Z="0.0" POSITION_T="{row.frame * 2.0}" QUALITY="1" RADIUS="0.2" />'
        )
    for tid, idx in pts.groupby("track_id").indices.items():
        edges = "".join(
            f'<Edge SPOT_SOURCE_ID="{a}" SPOT_TARGET_ID="{b}" />' for a, b in zip(idx[:-1], idx[1:])
        )
        if split and tid == pts["track_id"].iloc[0] and len(idx) > 3:
            # A second branch from the first spot: a split TrackMate allows.
            edges += f'<Edge SPOT_SOURCE_ID="{idx[0]}" SPOT_TARGET_ID="{idx[2]}" />'
        tracks.append(f'<Track name="Track_{tid}" TRACK_ID="{tid}">{edges}</Track>')
    frames = "".join(
        f'<SpotsInFrame frame="{f}">{"".join(s)}</SpotsInFrame>' for f, s in sorted(by_frame.items())
    )
    t, h, w = movie.frames.shape
    return (
        '<?xml version="1.0" encoding="UTF-8"?><TrackMate version="8.0.0">'
        f'<Model spatialunits="micron" timeunits="sec"><AllSpots nspots="{len(pts)}">{frames}</AllSpots>'
        f'<AllTracks>{"".join(tracks)}</AllTracks><FilteredTracks>'
        + "".join(f'<TrackID TRACK_ID="{tid}" />' for tid in pts["track_id"].unique())
        + "</FilteredTracks></Model><Settings>"
        f'<ImageData filename="movie.tif" folder="" width="{w}" height="{h}" nslices="1" '
        f'nframes="{t}" pixelwidth="{pixel_um}" pixelheight="{pixel_um}" voxeldepth="1.0" '
        'timeinterval="2.0" /></Settings></TrackMate>'
    )


def test_trackmate_session_xml_is_read_in_pixels_with_splits_cut(tmp_path, movie, own):
    path = tmp_path / "session.xml"
    path.write_text(_session_xml(own, movie, split=True))
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)
    assert record["variant"] == "session" and record["coordinates"] == "physical"
    assert record["n_splits_cut"] == 1
    obs = interop.observed_points(own)
    assert np.allclose(np.sort(table["x_px"]), np.sort(obs["x_px"]), atol=1e-9)
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "trackmate"},
                            compute_hash=False)
    assert "linking_external" in {f.code for f in imported.flags}


def test_trackmate_session_with_another_pixel_size_is_refused(tmp_path, movie, own):
    path = tmp_path / "session.xml"
    path.write_text(_session_xml(own, movie, pixel_um=0.2))
    with pytest.raises(ValueError, match="agree within 1%"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


def test_trackmate_simplified_export(tmp_path, movie, own):
    pts = interop.observed_points(own)
    body = "".join(
        "<particle nSpots=\"%d\">%s</particle>" % (
            len(g), "".join(f'<detection t="{int(r.frame)}" x="{r.x_px}" y="{r.y_px}" z="0.0" />'
                            for r in g.itertuples(index=False)))
        for _tid, g in pts.groupby("track_id")
    )
    path = tmp_path / "tracks.xml"
    path.write_text(f'<?xml version="1.0"?><Tracks nTracks="{pts.track_id.nunique()}" '
                    f'spaceUnits="pixel" frameInterval="2.0" timeUnits="sec">{body}</Tracks>')
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape)
    assert record["variant"] == "simplified-export" and record["coordinates"] == "pixels"
    assert len(table) == len(pts)


def test_geff_written_by_the_geff_package_is_read(tmp_path, movie, own):
    geff = pytest.importorskip("geff")
    nx = pytest.importorskip("networkx")
    pts = interop.observed_points(own)
    graph = nx.DiGraph()
    last = {}
    for i, row in enumerate(pts.itertuples(index=False)):
        graph.add_node(i, t=int(row.frame), y=float(row.y_px), x=float(row.x_px))
        if row.track_id in last:
            graph.add_edge(last[row.track_id], i)
        last[row.track_id] = i
    path = tmp_path / "tracks.geff"
    geff.write(graph, str(path), axis_names=["t", "y", "x"],
               axis_types=["time", "space", "space"], axis_units=[None, None, None])
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape)
    assert record["format"] == "geff" and record["n_splits_cut"] == 0
    assert table["track_id"].nunique() == pts["track_id"].nunique()
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "trackastra"},
                            compute_hash=False)
    assert imported.n_tracks == own.n_tracks


def test_geff_export_is_read_by_the_geff_package(tmp_path, own):
    geff = pytest.importorskip("geff")
    path = interop.write_geff(own, tmp_path / "out.geff")
    geff.validate_structure(str(path))
    graph, metadata = geff.read(str(path), backend="networkx")
    obs = interop.observed_points(own)
    assert graph.number_of_nodes() == len(obs)
    assert graph.number_of_edges() == len(obs) - obs["track_id"].nunique()
    assert [a.name for a in metadata.axes] == ["t", "y", "x"]
    assert metadata.axes[1].scale == pytest.approx(own.calib.pixel_size_um)


def test_ctc_export_writes_masks_that_hold_the_points(tmp_path, own):
    import tifffile

    folder = interop.write_ctc(own, tmp_path / "ctc")
    rows = [list(map(int, line.split())) for line in (folder / "res_track.txt").read_text().splitlines()]
    labels = pd.read_csv(folder / "labels.csv")
    assert len(rows) == len(labels) >= own.n_tracks
    masks = sorted(folder.glob("mask*.tif"))
    assert len(masks) == own.source.n_frames
    obs = interop.observed_points(own)
    first = obs.iloc[0]
    label = labels[(labels.track_id == first.track_id) & (labels.begin <= first.frame)
                   & (labels.end >= first.frame)].label.iloc[0]
    mask = tifffile.imread(masks[int(first.frame)])
    assert mask[int(round(first.y_px)), int(round(first.x_px))] == label
    # Every label is present on every frame from B to E; a gap starts a child.
    for label_id, begin, end, parent in rows[:50]:
        for f in (begin, end):
            assert (tifffile.imread(masks[f]) == label_id).any()
    lifetimes = mtrack.datasets.read_ctc(folder / "res_track.txt")
    assert lifetimes.n_tracks == len(rows)


def test_export_command_writes_each_format(tmp_path, own):
    result_path = tmp_path / "r.json"
    mtrack.write_result(own, result_path)
    for to, name in (("tracks-csv", "t.csv"), ("napari", "n.csv"), ("trackmate-csv", "tm.csv"),
                     ("ctc", "ctc")):
        assert cli_main(["export", str(result_path), "--to", to, "-o", str(tmp_path / name)]) == 0
        assert (tmp_path / name).exists()


# ---- graphs and masks -----------------------------------------------------


def test_chains_cut_at_splits_and_merges():
    frames = np.array([0, 1, 2, 2, 3])
    edges = np.array([[0, 1], [1, 2], [1, 3], [3, 4]])
    track, record = interop.chains_from_graph(frames, edges)
    assert record["n_splits_cut"] == 1 and record["n_merges_cut"] == 0
    assert track[0] == track[1]
    assert len({track[2], track[3], track[1]}) == 3
    assert track[3] == track[4]


def test_transposed_label_image_is_refused(own):
    h, w = own.source.height_px, own.source.width_px
    obs = interop.observed_points(own)
    labels = np.zeros((h, w), dtype=np.uint16)
    for row in obs.itertuples(index=False):
        labels[max(0, int(row.y_px) - 3): int(row.y_px) + 4, max(0, int(row.x_px) - 3): int(row.x_px) + 4] = 1
    labels[: h // 2] *= 1
    labels[h // 2:][labels[h // 2:] > 0] = 2
    assign_regions(own, labels)  # as given: accepted
    with pytest.raises(ValueError, match="looks transposed"):
        assign_regions(own, labels.T.copy())


def test_linking_external_opens_with_one_plain_sentence(tmp_path, movie, own):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_openings", Path(__file__).with_name("test_flag_messages_open_with_one_plain_sentence.py"))
    openings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(openings)
    path = interop.write_tracks_csv(own, tmp_path / "t.csv")
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "replay"},
                            compute_hash=False)
    flag = next(f for f in imported.flags if f.code == "linking_external")
    openings.assert_plain_opening(flag)


def test_a_mask_restricts_the_analysis(movie, own):
    h, w = movie.frames.shape[1:]
    labels = np.zeros((h, w), dtype=np.uint16)
    labels[10:h // 2, 10:w - 10] = 3
    labels[h // 2 + 5:h - 10, 20:w // 2] = 4
    roi = interop.roi_from_labels(labels, [3])
    region = mtrack.track(movie, roi=roi, compute_hash=False)
    inside = region.detections
    assert len(inside) and (inside["y_px"] < h // 2).all() and (inside["y_px"] >= 9.5).all()
    assert "roi_restricted" in {f.code for f in region.flags}
    with pytest.raises(ValueError, match="not in the label image"):
        interop.roi_from_labels(labels, [9])


def test_import_tracks_and_roi_mask_on_the_command_line(tmp_path, movie, own, capsys):
    import tifffile

    movie_path = tmp_path / "movie.tif"
    tifffile.imwrite(movie_path, movie.frames)
    tracks = interop.write_tracks_csv(own, tmp_path / "tracks.csv")
    calib = ["--axes", "TYX", "--pixel-size-um", "0.107", "--frame-interval-s", "2"]
    code = cli_main(["import-tracks", str(movie_path), str(tracks), *calib,
                     "--tracker-name", "trackastra", "-o", str(tmp_path / "r.json")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Tracks supplied by trackastra" in out and "mtrack check" not in out  # the default short reply
    assert mtrack.read_result(tmp_path / "r.json").params["link"]["source"] == "external"
    h, w = movie.frames.shape[1:]
    labels = np.zeros((h, w), dtype=np.uint16)
    labels[10:h // 2, 10:w - 10] = 5
    tifffile.imwrite(tmp_path / "cells.tif", labels)
    code = cli_main(["track", str(movie_path), *calib, "--roi-mask",
                     f"{tmp_path / 'cells.tif'}:5", "-o", str(tmp_path / "m.json")])
    assert code == 0
    assert mtrack.read_result(tmp_path / "m.json").params["roi"]["n_detections_outside_roi"] > 0


def test_import_tracks_takes_the_tool_name_as_people_write_it(tmp_path, movie, own, capsys):
    import tifffile

    movie_path = tmp_path / "movie.tif"
    tifffile.imwrite(movie_path, movie.frames)
    tracks = interop.write_tracks_csv(own, tmp_path / "tracks.csv")
    calib = ["--axes", "TYX", "--pixel-size-um", "0.107", "--frame-interval-s", "2"]
    code = cli_main(["import-tracks", str(movie_path), str(tracks), *calib,
                     "--tracker-name", "TrackMate", "-o", str(tmp_path / "r.json")])
    capsys.readouterr()
    assert code == 0
    assert mtrack.read_result(tmp_path / "r.json").params["link"]["tracker"]["name"] == "trackmate"


# Path and output validation.


def _geff(tmp_path, name, **kw):
    geff = pytest.importorskip("geff")
    nx = pytest.importorskip("networkx")
    graph = nx.DiGraph()
    graph.add_node(0, t=0.0, y=20.0, x=10.0)
    graph.add_node(1, t=8.0, y=20.0, x=12.0)
    graph.add_edge(0, 1)
    path = tmp_path / name
    geff.write(graph, str(path), axis_names=["t", "y", "x"], axis_types=["time", "space", "space"], **kw)
    return path


def test_geff_offsets_and_unit_scales_are_refused(tmp_path):
    shape = (10, 40, 40)
    offset = _geff(tmp_path, "o.geff", axis_units=["frame", "pixel", "pixel"], axis_offset=[10, -0.5, -0.5])
    with pytest.raises(ValueError, match="offset"):
        interop.read_tracks(offset, shape_tyx=shape)
    unit_scale = _geff(tmp_path, "u.geff", axis_units=["frame", "micrometer", "micrometer"],
                       axis_scales=[None, 1000, 1000], scaled_units=[None, "nanometer", "nanometer"])
    with pytest.raises(ValueError, match="scale"):
        interop.read_tracks(unit_scale, shape_tyx=shape, pixel_size_um=0.1)
    uneven = _geff(tmp_path, "x.geff", axis_units=["frame", "pixel", "pixel"],
                   axis_scales=[None, 0.1, 0.2], scaled_units=[None, "micrometer", "micrometer"])
    with pytest.raises(ValueError, match="differently"):
        interop.read_tracks(uneven, shape_tyx=shape, pixel_size_um=0.1)


def test_geff_seconds_use_the_source_interval_under_a_frame_step(tmp_path):
    path = _geff(tmp_path, "s.geff", axis_units=["second", "pixel", "pixel"])
    table, _ = interop.read_tracks(path, shape_tyx=(10, 40, 40), frame_interval_s=2.0)
    assert table["frame"].tolist() == [0, 4]


def test_anisotropic_trackmate_pixels_are_refused(tmp_path):
    path = tmp_path / "s.xml"
    path.write_text(
        '<TrackMate><Model spatialunits="micron"><AllSpots><SpotsInFrame frame="0">'
        '<Spot ID="1" FRAME="0" POSITION_X="2" POSITION_Y="4"/></SpotsInFrame></AllSpots>'
        '</Model><Settings><ImageData width="100" height="100" nframes="1" nslices="1" '
        'pixelwidth="0.1" pixelheight="0.2"/></Settings></TrackMate>')
    with pytest.raises(ValueError, match="square pixels"):
        interop.read_tracks(path, shape_tyx=(1, 100, 100), pixel_size_um=0.1)


def test_a_short_table_on_a_blank_movie_is_refused():
    table = pd.DataFrame({"frame": range(19), "y_px": [10.0] * 19, "x_px": np.arange(19) + 5.0})
    blank = np.zeros((20, 40, 40), dtype=np.float32)
    with pytest.raises(interop.PositionCheckError):
        mtrack.track(blank, axes="TYX", detections=table, detector={"name": "t"},
                     min_track_length_frames=1, compute_hash=False)


def test_large_track_ids_do_not_collapse(tmp_path):
    (tmp_path / "t.csv").write_text(
        "track_id,frame,y_px,x_px\n9007199254740992,0,10,10\n9007199254740993,1,10,11\n")
    table, record = interop.read_tracks(tmp_path / "t.csv", shape_tyx=(2, 30, 30))
    assert record["n_tracks_supplied"] == 2


def test_ctc_refuses_comets_closer_than_a_pixel(tmp_path, own):
    from types import SimpleNamespace

    result = SimpleNamespace(
        points=pd.DataFrame({"track_id": [0, 1, 2], "frame": [0, 0, 0],
                             "y_px": [8.1, 8.101, 8.102], "x_px": [8.1, 8.101, 8.102],
                             "gap": [False] * 3, "det_id": [0, 1, 2]}),
        detections=None, params={"load": {"source_n_frames": 1}},
        source=SimpleNamespace(height_px=20, width_px=20))
    with pytest.raises(ValueError, match="closer than one pixel"):
        interop.write_ctc(result, tmp_path / "ctc")


def test_geff_seconds_land_on_source_frames_through_a_strided_window(tmp_path):
    path = _geff(tmp_path, "w.geff", axis_units=["second", "pixel", "pixel"])
    movie = np.zeros((10, 40, 40), dtype=np.float32)
    result = mtrack.track(movie, axes="TYX", pixel_size_um=0.1, frame_interval_s=2.0,
                          frame_range=(0, 10, 2), tracks=str(path), tracker={"name": "t"},
                          min_track_length_frames=1, compute_hash=False, run_dynamics=False)
    assert interop.observed_points(result)["frame"].tolist() == [0, 4]


# ---- supplied tracks against the movie's own comets, and mtrack beside them --


def _status(result):
    return result.qc["trust"]["growth_rate"]["status"]


def test_own_tracks_reimported_on_the_crowded_preset_withhold_like_mtrack(tmp_path):
    # Before the movie check, the supplied points alone (only the linked spots)
    # read 27% crowded and the import was usable with caveats while mtrack's
    # own run of the same movie withheld at 37%.
    movie, _truth = synth.simulate_preset("crowded")
    own = mtrack.track(movie, compute_hash=False)
    # mtrack's own run measures crowding within its motion
    # linker's radius and reads usable on this preset (-5.9%); supplied tracks
    # have no such linker, so the import is still judged by same-frame
    # neighbours inside the gate (37%) and withheld. Integrator n2 lists the
    # disagreement under OPEN.
    assert _status(own) == "usable"
    path = interop.write_tracks_csv(own, tmp_path / "own.csv")
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "replay"}, compute_hash=False)
    record = imported.qc["movie_comets"]
    assert record["crowding_from"] == "mtrack_comets"
    assert record["supplied_points_fraction"] < 1 - 2 ** -0.5 <= record["fraction_comets_with_neighbour_inside_gate"]
    assert "linking_too_permissive" in {f.code for f in imported.flags}
    assert _status(imported) == "withheld"
    assert record["n_points_on_no_comet"] == 0


def test_true_tracks_on_the_crowded_preset_are_judged_at_their_own_step(tmp_path):
    # Perfect links take shorter steps (8 px against mtrack's 11 px gate);
    # at that distance the movie's comets are 21% crowded, under the bound, so
    # the import may read better than mtrack, with the evidence recorded.
    movie, truth = synth.simulate_preset("crowded")
    path = tmp_path / "truth.csv"
    truth.points[["track_id", "frame", "y_px", "x_px"]].to_csv(path, index=False)
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "truth"}, compute_hash=False)
    record = imported.qc["movie_comets"]
    assert record["linking_distance_px"] < 9.0
    assert record["fraction_comets_with_neighbour_inside_gate"] < 1 - 2 ** -0.5
    assert record["n_comets_covered"] > 0.8 * record["n_comets"]
    assert _status(imported) == "usable_with_caveats"


def test_points_on_no_comet_are_counted(tmp_path, movie, own):
    pts = interop.observed_points(own)
    stray = pd.DataFrame({"track_id": 10_000, "frame": np.arange(10, 16),
                          "y_px": 20.0, "x_px": 20.0 + 0.5 * np.arange(6)})
    path = tmp_path / "stray.csv"
    pd.concat([pts[["track_id", "frame", "y_px", "x_px"]], stray]).to_csv(path, index=False)
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "replay"}, compute_hash=False)
    record = imported.qc["movie_comets"]
    assert record["n_points_on_no_comet"] >= 5
    assert record["n_points_on_no_comet"] <= 6 + 0.02 * record["n_points_checked"]


def test_compare_with_mtrack_matches_every_own_track(tmp_path, movie):
    import tifffile

    tif = tmp_path / "movie.tif"
    tifffile.imwrite(tif, movie.frames, imagej=True, resolution=(1 / 0.107, 1 / 0.107),
                     metadata={"axes": "TYX", "unit": "um", "finterval": 2.0})
    own = mtrack.track(str(tif))
    path = interop.write_tracks_csv(own, tmp_path / "own.csv")
    imported = mtrack.track(str(tif), tracks=str(path), tracker={"name": "replay"})
    report = interop.compare_with_mtrack(imported, own)
    assert report["n_imported_tracks_matched"] == report["n_imported_tracks"] == report["n_mtrack_tracks"]
    assert "ISBI 2012" in report["match_rule"]
    other = mtrack.track(str(tif), pixel_size_um=0.2)
    with pytest.raises(ValueError, match="another pixel size"):
        interop.compare_with_mtrack(imported, other)
    window = mtrack.track(str(tif), frame_range=(0, 20))
    with pytest.raises(ValueError, match="other frames"):
        interop.compare_with_mtrack(imported, window)
    # Reader finding: an import passed as "mtrack's own result" compared 513 of
    # 513 tracks with a zero difference against itself.
    with pytest.raises(ValueError, match="not tracked by mtrack"):
        interop.compare_with_mtrack(imported, imported)
    with pytest.raises(ValueError, match="does not record the movie's hash"):
        interop.compare_with_mtrack(imported, mtrack.track(movie, compute_hash=False))


def test_trackmate_session_at_another_frame_interval_is_refused(movie):
    # Reader finding: the fixture records 2 s per frame; a 20 s override read
    # every speed ten times too slow without a refusal.
    with pytest.raises(ValueError, match="2 s per frame and the movie is 20 s per frame"):
        mtrack.track(movie, tracks=str(TRACKMATE_SAVE), tracker={"name": "trackmate"},
                     frame_interval_s=20.0, compute_hash=False)


def test_app_import_and_export_round_trip(tmp_path, movie):
    import json

    import tifffile

    from mtrack import app_tools

    tif = tmp_path / "movie.tif"
    tifffile.imwrite(tif, movie.frames, imagej=True, resolution=(1 / 0.107, 1 / 0.107),
                     metadata={"axes": "TYX", "unit": "um", "finterval": 2.0})
    own = mtrack.track(str(tif), compute_hash=False)
    tracks = interop.write_tracks_csv(own, tmp_path / "tracks.csv")
    report = app_tools.import_tracks({
        "movie_path": str(tif), "tracks_path": str(tracks), "tracker_name": "trackmate",
        "compare": True, "result_path": str(tmp_path / "r.json"),
        "viewer_bundle_path": str(tmp_path / "v.json"), "html_path": str(tmp_path / "p.html"),
        "own_result_path": str(tmp_path / "own.json"),
    })
    json.dumps(report, allow_nan=False)
    assert report["comparison"]["n_imported_tracks_matched"] == report["comparison"]["n_imported_tracks"]
    assert report["calibration"]["pixel_size_um"] == pytest.approx(0.107)
    assert all(Path(report[k]).exists() for k in ("result_path", "viewer_bundle_path", "html_path", "mtrack_result_path"))
    out = app_tools.export({"result_path": report["result_path"], "to": "napari", "output_path": str(tmp_path / "n.csv")})
    assert out["files"] == [str(tmp_path / "n.csv")]
    assert (tmp_path / "n.csv").read_text().splitlines()[0] == "track_id,t,y,x"


def test_trackmate_session_labelled_pixels_with_a_calibrated_image_reads_micrometres(tmp_path, movie, own):
    # Headless TrackMate 7.14 can label calibrated coordinates as pixels. This fixture uses
    # 0.107 µm/px so unit handling affects the resulting positions.
    path = tmp_path / "headless.xml"
    path.write_text(_session_xml(own, movie).replace('spatialunits="micron"', 'spatialunits="pixels"'))
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)
    assert record["coordinates"] == "calibrated_units"
    obs = interop.observed_points(own)
    assert np.allclose(np.sort(table["x_px"]), np.sort(obs["x_px"]), atol=1e-6)
    wrong = _session_xml(own, movie, pixel_um=0.2).replace('spatialunits="micron"', 'spatialunits="pixels"')
    path.write_text(wrong)
    with pytest.raises(ValueError, match="agree within 1%"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


#: TrackMate 7.14.0 in Fiji stable, recorded 2026-11-16. Run headless on
#: `synth.simulate_preset("easy", n_frames=30)` at 0.107 µm/px and 2 s. Use LoG (radius
#: 0.25 µm, threshold retaining 172 spots) and linear-motion Kalman tracking (initial
#: search 1.5 µm, search 0.75 µm, frame gap 2). Save with `TmXmlWriter` with the model's
#: units set from the calibration, as Fiji's File > Save does.
TRACKMATE_SAVE = Path(__file__).with_name("trackmate_7_14_log_kalman.xml")


def test_a_real_trackmate_log_kalman_save_imports_onto_its_movie(tmp_path, movie):
    import tifffile

    tif = tmp_path / "movie.tif"
    tifffile.imwrite(tif, movie.frames, imagej=True, resolution=(1 / 0.107, 1 / 0.107),
                     metadata={"axes": "TYX", "unit": "um", "finterval": 2.0})
    own = mtrack.track(str(tif))
    imported = mtrack.track(str(tif), tracks=str(TRACKMATE_SAVE),
                            tracker={"name": "trackmate", "version": "7.14.0"})
    read = imported.params["link"]["tracks_read"]
    assert read["trackmate_version"] == "7.14.0" and read["variant"] == "session"
    assert read["coordinates"] == "physical" and read["pixel_size_um_used"] == pytest.approx(0.107)
    assert read["n_points"] == 172 and read["n_tracks_supplied"] == 48
    assert imported.params["detect"]["position_check"]["status"] == "passed"
    comets = imported.qc["movie_comets"]
    assert comets["n_comets_covered"] >= 0.9 * comets["n_comets"]
    # The threshold kept 1.3x as many spots as there are comets: the extra
    # ones are counted, not hidden.
    assert 0.15 * comets["n_points_checked"] <= comets["n_points_on_no_comet"] <= 0.35 * comets["n_points_checked"]
    report = interop.compare_with_mtrack(imported, own)
    assert report["n_imported_tracks_matched"] >= report["n_imported_tracks"] - 2


def test_a_spot_shared_by_two_tracks_stays_in_the_longer(tmp_path, movie, own):
    # Real TrackMate output: 11 coincident spot pairs among 24,900 on a neuron movie.
    pts = interop.observed_points(own)[["track_id", "frame", "y_px", "x_px"]]
    long_id = pts["track_id"].value_counts().index[0]
    copy = pts[pts["track_id"] == long_id].iloc[[3]].assign(track_id=99_999)
    path = tmp_path / "shared.csv"
    pd.concat([pts, copy]).to_csv(path, index=False)
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape)
    assert record["n_coincident_points_dropped"] == 1
    assert (table["track_id"] == long_id).sum() == (pts["track_id"] == long_id).sum()
    assert 99_999 not in set(table["track_id"])


def test_export_names_channel_0_and_a_z_projection_only_where_the_movie_has_them(tmp_path, movie):
    # "Positions are in the image as mtrack read it" left out channel 0 and a
    # maximum projection over z, because every 2-D movie also records both.
    import tifffile

    from mtrack import app_tools, io

    tif = tmp_path / "movie.tif"
    tifffile.imwrite(tif, movie.frames, imagej=True, resolution=(1 / 0.107, 1 / 0.107),
                     metadata={"axes": "TYX", "unit": "um", "finterval": 2.0})
    result = mtrack.track(str(tif), compute_hash=False)
    plain = tmp_path / "plain.json"
    io.write_result(result, plain)
    out = app_tools.export({"result_path": str(plain), "to": "napari", "output_path": str(tmp_path / "a.csv")})
    assert out["selection"]["channel"] is None and out["selection"]["z"] is None
    result.source.raw_axes = "TZCYX"
    stack = tmp_path / "stack.json"
    io.write_result(result, stack)
    out = app_tools.export({"result_path": str(stack), "to": "napari", "output_path": str(tmp_path / "b.csv")})
    assert out["selection"]["channel"] == 0 and out["selection"]["z"] == "max"

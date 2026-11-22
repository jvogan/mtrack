"""TrackMate sessions in the layout of a real file from the TrackMate project.

The project's own test file `LabelImage.xml` (TrackMate 7.0.0-SNAPSHOT,
GPL-3.0, so this repository does not carry it) is a detection-only session:
one frame, 469 spots, `spatialunits="pixel"`, `timeunits="frame"`, no tracks.
Each spot carries a polygon as its text. The sessions below copy that layout
with invented numbers and put the spots on a simulated movie.
"""

from __future__ import annotations

import warnings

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
    movie, _truth = synth.simulate_preset("easy", n_frames=30)
    return movie


@pytest.fixture(scope="module")
def own(movie):
    return mtrack.track(movie, compute_hash=False)


def _session(points, shape, *, link=True, filtered_ids=None) -> str:
    """The real file's layout: a licence comment, spots with polygon text,
    pixel units, frame time units and a display-settings block."""
    t, h, w = shape
    by_frame: dict[int, list[str]] = {}
    for i, r in enumerate(points.itertuples(index=False)):
        by_frame.setdefault(int(r.frame), []).append(
            f'<Spot ID="{i}" name="ID{i}" QUALITY="1244.0" POSITION_T="{float(r.frame)}" '
            f'FRAME="{int(r.frame)}" RADIUS="2.0" VISIBILITY="1" POSITION_X="{r.x_px!r}" '
            f'POSITION_Y="{r.y_px!r}" POSITION_Z="0.0" ROI_N_POINTS="2">'
            f"{r.x_px:.1f} {r.y_px:.1f} {r.x_px + 1:.1f} {r.y_px + 1:.1f}</Spot>"
        )
    tracks, ids = [], []
    if link:
        for tid, idx in points.groupby("track_id").indices.items():
            edges = "".join(
                f'<Edge SPOT_SOURCE_ID="{a}" SPOT_TARGET_ID="{b}" LINK_COST="1.0" />'
                for a, b in zip(idx[:-1], idx[1:])
            )
            tracks.append(f'<Track name="Track_{tid}" TRACK_ID="{tid}" NUMBER_SPOTS="{len(idx)}">{edges}</Track>')
            ids.append(tid)
    if filtered_ids is not None:
        ids = filtered_ids
    frames = "".join(
        f'<SpotsInFrame frame="{f}">{"".join(s)}</SpotsInFrame>' for f, s in sorted(by_frame.items())
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!--\n  #%L\n  TrackMate\n  #L%\n  -->\n\n'
        '<TrackMate version="7.0.0-SNAPSHOT">\n<Log>started&#xD;\nnext</Log>\n'
        '<Model spatialunits="pixel" timeunits="frame"><FeatureDeclarations />'
        f'<AllSpots nspots="{len(points)}">{frames}</AllSpots>'
        f'<AllTracks>{"".join(tracks)}</AllTracks><FilteredTracks>'
        + "".join(f'<TrackID TRACK_ID="{i}" />' for i in ids)
        + "</FilteredTracks></Model><Settings>"
        f'<ImageData filename="movie.tif" folder="/C:/example/movies/" width="{w}" height="{h}" '
        f'nslices="1" nframes="{t}" pixelwidth="1.0" pixelheight="1.0" voxeldepth="1.0" '
        'timeinterval="1.0" /></Settings><GUIState state="ConfigureViews" />'
        '<DisplaySettings>{ "name": "CurrentDisplaySettings" }</DisplaySettings></TrackMate>'
    )


def test_a_session_in_the_real_layout_reads_on_a_calibrated_movie(tmp_path, movie, own):
    points = interop.observed_points(own)
    path = tmp_path / "session.xml"
    path.write_text(_session(points, movie.frames.shape))
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107,
                                        frame_interval_s=2.0)
    assert record["coordinates"] == "pixels" and record["n_edges"] > 0
    assert len(table) == len(points)
    imported = mtrack.track(movie, tracks=str(path), tracker={"name": "trackmate"}, compute_hash=False)
    assert imported.params["link"]["tracks_read"]["n_tracks_supplied"] == points["track_id"].nunique()


def test_a_session_with_spots_and_no_tracks_is_refused_with_the_fix(tmp_path, movie, own):
    # The project's LabelImage.xml is this case: spots, no tracks. Before, it
    # imported as one-point tracks and the reply said "the 111 linked tracks
    # were all shorter than the 5-frame minimum".
    points = interop.observed_points(own)
    path = tmp_path / "spots_only.xml"
    path.write_text(_session(points, movie.frames.shape, link=False))
    with pytest.raises(ValueError, match=rf"has {len(points)} spots and no tracks.*tracking step"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


def test_a_session_whose_track_filter_removed_every_track_says_so(tmp_path, movie, own):
    points = interop.observed_points(own)
    path = tmp_path / "filtered.xml"
    path.write_text(_session(points, movie.frames.shape, filtered_ids=[]))
    n = points["track_id"].nunique()
    with pytest.raises(ValueError, match=rf"{n} tracks.*track filter"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


def test_a_session_with_no_spots_is_refused(tmp_path, movie, own):
    points = interop.observed_points(own).iloc[:0]
    path = tmp_path / "empty.xml"
    path.write_text(_session(points, movie.frames.shape, link=False))
    with pytest.raises(ValueError, match="no spots"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


def test_one_track_of_two_spots_is_still_read(tmp_path, movie, own):
    points = interop.observed_points(own)
    first = points[points["track_id"] == points["track_id"].iloc[0]].iloc[:2]
    path = tmp_path / "two.xml"
    path.write_text(_session(first, movie.frames.shape))
    table, record = interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)
    assert len(table) == 2 and record["n_edges"] == 1


@pytest.mark.parametrize("old, new, message", [
    (' POSITION_X="', ' PX="', "spot 0 has POSITION_X None, which is not a number"),
    ('POSITION_X="{x}"', 'POSITION_X=""', "spot 0 has POSITION_X '', which is not a number"),
    ('POSITION_Y="{y}"', 'POSITION_Y="NaN"', "spot 0 has POSITION_Y 'NaN', which is not a finite number"),
    ('POSITION_Y="{y}"', 'POSITION_Y="Infinity"', "POSITION_Y 'Infinity', which is not a finite number"),
    (' FRAME="0"', ' FRAME="two"', "FRAME 'two' is not a 0-based frame number"),
])
def test_a_spot_with_a_missing_or_unreadable_value_names_the_spot_and_the_field(tmp_path, movie, own, old, new, message):
    points = interop.observed_points(own)
    text = _session(points, movie.frames.shape)
    first = points.iloc[0]
    old = old.format(x=repr(float(first["x_px"])), y=repr(float(first["y_px"])))
    assert old in text
    path = tmp_path / "bad.xml"
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(ValueError, match=message):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


def test_a_detection_without_x_in_the_simplified_export_names_the_field(tmp_path, movie):
    path = tmp_path / "tracks.xml"
    path.write_text(
        '<Tracks nTracks="1" spaceUnits="pixel" frameInterval="1.0" timeUnits="frame">'
        '<particle nSpots="2"><detection t="0" x="5.0" y="6.0" z="0.0" />'
        '<detection t="1" y="6.0" z="0.0" /></particle></Tracks>'
    )
    with pytest.raises(ValueError, match="a detection of particle 0 has x None, which is not a number"):
        interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=0.107)


def _export(detections, unit="pixels") -> str:
    """TrackMate 8.1.6's "Export tracks to XML file" layout: one particle per track."""
    body = "".join(
        f'<particle nSpots="{len(track)}">'
        + "".join(f'<detection t="{t}" x="{x!r}" y="{y!r}" z="0.0" />' for t, x, y in track)
        + "</particle>"
        for track in detections
    )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<Tracks nTracks="{len(detections)}" '
        f'spaceUnits="{unit}" frameInterval="1.0" timeUnits="frames" '
        f'generationDateTime="Tue, 17 Nov 2026 15:56:17" from="TrackMate v8.1.6">{body}</Tracks>'
    )


# A 160 x 160 movie at 0.107 um per pixel is 17.12 um wide. A script that never calls
# model.setPhysicalUnits leaves the label "pixels" on positions TrackMate computed in um.
_UM_TRACKS = [
    [(0, 3.0, 4.0), (1, 6.0, 5.0), (2, 9.0, 6.0), (3, 12.0, 7.0)],
    [(0, 5.0, 16.9), (1, 8.0, 16.5), (2, 11.0, 16.1), (3, 16.9, 15.7)],
]


def _read_export(tmp_path, movie, detections, px=0.107, unit="pixels"):
    path = tmp_path / "tracks.xml"
    path.write_text(_export(detections, unit))
    return interop.read_tracks(path, shape_tyx=movie.frames.shape, pixel_size_um=px)


def test_an_export_labelled_pixels_with_positions_in_micrometres_reads_as_micrometres(tmp_path, movie):
    labelled, record = _read_export(tmp_path, movie, _UM_TRACKS)
    proper, _ = _read_export(tmp_path, movie, _UM_TRACKS, unit="micron")
    assert record["coordinates"] == "calibrated_units" and record["pixel_size_um_used"] == 0.107
    assert labelled[["y_px", "x_px"]].to_numpy() == pytest.approx(proper[["y_px", "x_px"]].to_numpy())
    assert labelled["x_px"].max() == pytest.approx(16.9 / 0.107)


@pytest.mark.parametrize("detections, px", [
    # Pixel positions across the whole 160 px frame: not micrometres.
    ([[(0, 10.0, 12.0), (1, 80.0, 90.0), (2, 150.0, 140.0)]], 0.107),
    # The movie's pixel size is unknown: nothing to convert with.
    (_UM_TRACKS, None),
    # One point just past the field's width in micrometres (17.12): pixels.
    ([[(0, 3.0, 4.0), (1, 17.2, 16.0)]], 0.107),
    # Positions in a corner of the field, under half its width: too little to say.
    ([[(0, 3.0, 4.0), (1, 6.0, 5.0), (2, 8.0, 6.0)]], 0.107),
    # A large pixel size makes pixels and micrometres too alike to tell apart.
    ([[(0, 10.0, 12.0), (1, 40.0, 50.0), (2, 90.0, 94.0)]], 0.6),
])
def test_an_export_labelled_pixels_stays_in_pixels_unless_it_fills_the_field_in_micrometres(tmp_path, movie, detections, px):
    table, record = _read_export(tmp_path, movie, detections, px=px)
    assert record["coordinates"] == "pixels"
    assert table["x_px"].tolist() == [x for track in detections for _t, x, _y in track]


def test_an_export_labelled_pixels_whose_positions_fill_the_field_exactly_is_micrometres(tmp_path, movie):
    width_um = 160 * 0.107
    table, record = _read_export(tmp_path, movie, [[(0, 1.0, 1.0), (1, width_um, width_um)]])
    assert record["coordinates"] == "calibrated_units"
    assert table["x_px"].max() == pytest.approx(160.0)

"""Keep tracking, clock validation, and review imagery on the same selection."""

import json

import numpy as np
import pytest
import tifffile

from mtrack import cli, gallery, io, synth, table, viewer


TRACK = dict(
    auto_params=False, background="none", sigma_px=1.0, threshold_snr=1e9,
    min_separation_px=1.0, edge_margin_px=0.0, max_distance_px=4.0,
    run_dynamics=False, run_qc=False, keep_movie=True,
)


@pytest.fixture
def stack(tmp_path):
    t, z, c, y, x = np.indices((30, 3, 2, 24, 28))
    frames = (1000 * t + 100 * z**2 + 30 * c + 2 * y + x).astype(np.uint16)
    path = tmp_path / "stack.ome.tif"
    tifffile.imwrite(path, frames, ome=True, metadata={
        "axes": "TZCYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1,
        "TimeIncrement": 1.0,
    })
    return path, frames


@pytest.mark.parametrize("build", [viewer.build_bundle, gallery.from_result])
def test_review_refuses_a_different_z_or_channel(stack, build):
    path, frames = stack
    result = cli.track(path, z=1, channel=1, **TRACK)
    build(result, movie=io.load_movie(path, z=1, channel=1))
    for z, channel, field, actual, declared in (
        (0, 1, "z_reduction", "0", "1"),
        (1, 0, "channel", "0", "1"),
        ("mean", 1, "z_reduction", "'mean'", "1"),
    ):
        wrong = io.load_movie(path, z=z, channel=channel)
        assert not np.array_equal(wrong.frames, frames[:, 1, 1])
        with pytest.raises(ValueError) as caught:
            build(result, movie=wrong)
        assert f"{field} {actual} != {declared}" in str(caught.value)


def test_ome_clock_uses_selected_plane_and_first_plane_of_projection(tmp_path):
    path = tmp_path / "sequential.ome.tif"
    frames = np.zeros((5, 3, 2, 12, 14), dtype=np.uint16)
    stamps = [t + z * 0.04 + c * 0.01
              for t in range(5) for z in range(3) for c in range(2)]
    # The unused channel has a genuinely irregular clock.
    stamps[2 * 6] += 0.3

    def write():
        tifffile.imwrite(path, frames, ome=True, metadata={
            "axes": "TZCYX", "TimeIncrement": 1.0,
            "Plane": {"DeltaT": stamps, "DeltaTUnit": ["s"] * len(stamps)},
        })

    write()
    for z in (0, 1, 2, "middle", "max", "mean"):
        movie = io.load_movie(path, z=z, channel=1)
        assert movie.calib.frame_interval_source == "metadata", z
        assert movie.calib.frame_interval_s == pytest.approx(1.0), z
        receipt = movie.meta._frame_interval_verification
        assert receipt["n_plane_timestamps"] == (15 if z in ("max", "mean") else 5)
        if z in ("max", "mean"):
            assert receipt["timepoint_reference"] == "first_plane"
            assert receipt["volume_span_s"] == pytest.approx([0.08] * 5)

    with pytest.warns(UserWarning, match="frame timing was not used"):
        irregular = io.load_movie(path, z=0, channel=0)
    assert irregular.calib.frame_interval_source == "assumed"

    # Even though the other Z planes stay regular, this selected plane is not.
    stamps[2 * 6 + 1 * 2 + 1] += 0.25
    write()
    with pytest.warns(UserWarning, match="frame timing was not used"):
        irregular = io.load_movie(path, z=1, channel=1)
    assert irregular.calib.frame_interval_source == "assumed"
    # A regular first-plane clock cannot excuse an irregular contributing plane.
    for z in ("max", "mean"):
        with pytest.warns(UserWarning, match="frame timing was not used"):
            projected = io.load_movie(path, z=z, channel=1)
        assert projected.calib.frame_interval_source == "assumed"
        assert projected.meta._frame_interval_verification["volume_span_s"] == pytest.approx(
            [0.08, 0.08, 0.29, 0.08, 0.08])


@pytest.mark.parametrize("z", ["max", "mean"])
@pytest.mark.parametrize("nominal", [None, 1.0])
@pytest.mark.parametrize("clock", ["irregular", "different_interval"])
def test_projection_checks_an_interior_plane_clock_despite_constant_spans(
    tmp_path, z, nominal, clock
):
    signal = np.arange(6 * 12 * 14, dtype=np.uint16).reshape(6, 12, 14) + 1
    frames = np.stack([np.zeros_like(signal), signal, np.zeros_like(signal)], axis=1)
    # The interior plane steps 1.8 and 0.2 s, or 1.1 s against the first
    # plane's 1.0 s: both outside the jitter band, io.FRAME_CLOCK_RTOL.
    offsets = [0.1 + (0.8 * (t % 2) if clock == "irregular" else 0.1 * t)
               for t in range(6)]
    stamps = [t + offset for t in range(6) for offset in (0, offsets[t], 0.95)]
    metadata = {"axes": "TZYX", "Plane": {"DeltaT": stamps}}
    if nominal is not None:
        metadata["TimeIncrement"] = nominal
    path = tmp_path / "interior-clock.ome.tif"
    tifffile.imwrite(path, frames, ome=True, metadata=metadata)

    with pytest.warns(UserWarning, match="frame timing was not used"):
        projected = io.load_movie(path, z=z)
    np.testing.assert_array_equal(
        projected.frames, signal if z == "max" else (signal / 3).astype(np.float32)
    )
    assert projected.calib.frame_interval_source == "assumed"
    receipt = projected.meta._frame_interval_verification
    assert receipt["status"] == "conflict"
    assert receipt["complete_time_indices"] is True
    assert receipt["n_plane_timestamps"] == 18
    assert receipt["timepoint_reference"] == "first_plane"
    assert receipt["delta_t_interval_s"] == pytest.approx(1.0)
    assert receipt["volume_span_s"] == pytest.approx([0.95] * 6)


@pytest.mark.parametrize("window", [(5, 20), (5, 24, 2), (-20, -2, 3)])
def test_windowed_gallery_result_reopens_the_same_pixels(stack, tmp_path, window):
    path, frames = stack
    tracking = {key: value for key, value in TRACK.items() if key != "keep_movie"}
    (item,) = gallery.z_planes(path, planes=[1], channel=1,
                               frame_range=window, track=tracking)
    assert item.result["params"]["load"]["frame_range"] == [
        *window, *([None] if len(window) == 2 else [])]
    saved = tmp_path / "window.result.json"
    saved.write_text(json.dumps(item.result))
    reopened = gallery.from_file(saved, movie=path)
    expected = frames[slice(*window), 1, 1]
    np.testing.assert_array_equal(reopened.frames, expected)
    np.testing.assert_array_equal(item.frames, expected)
    assert reopened.result["params"]["load"]["source_frame_indices"] == list(
        range(30)[slice(*window)])


def test_a_second_movie_window_keeps_original_source_indices(stack):
    path, frames = stack
    movie = io.load_movie(path, z=1, channel=1, frame_range=(3, 28, 2))
    result = cli.track(movie, frame_range=(2, 9, 3), **TRACK)
    assert result.params["load"]["source_frame_indices"] == [7, 13, 19]
    assert result.params["load"]["frame_range"] == [7, 20, 6]
    assert result.calib.frame_interval_s == 6.0
    item = gallery.from_result(result, movie=path)
    np.testing.assert_array_equal(item.frames, frames[[7, 13, 19], 1, 1])
    np.testing.assert_array_equal(movie.frames, frames[3:28:2, 1, 1])


@pytest.mark.parametrize("kind", ["tiff", "npy", "array", "loaded Movie"])
def test_middle_plane_identity_uses_the_resolved_source_index(stack, tmp_path, kind):
    path, frames = stack
    options = {}
    if kind == "npy":
        path = tmp_path / "stack.npy"
        np.save(path, frames[:, :, 1])
        options = {"axes": "TZYX", "channel": 0}
    elif kind == "array":
        path = frames
        options = {"axes": "TZCYX"}
    first = cli.track(path, z=1, channel=options.pop("channel", 1), **options, **TRACK)
    middle_movie = io.load_movie(path, z="middle", channel=first.source.channel, **options)
    second = cli.track(middle_movie, frame_range=(2, 20), **TRACK) if kind == "loaded Movie" else cli.track(
        path, z="middle", channel=first.source.channel, **options, **TRACK)
    if kind == "loaded Movie":
        first = cli.track(io.load_movie(path, z=1, channel=1), frame_range=(2, 20), **TRACK)
    expected = frames[2:20, 1, 1] if kind == "loaded Movie" else frames[:, 1, 1]
    np.testing.assert_array_equal(first.movie.frames, expected)
    np.testing.assert_array_equal(second.movie.frames, expected)
    assert first.params["load"]["source_z_index"] == second.params["load"]["source_z_index"] == 1
    # Arrays have no file checksum; assign a shared fixture acquisition identity.
    if kind == "array":
        first.source.sha256 = second.source.sha256 = "d" * 64
    saved = io.write_result(second, tmp_path / "middle.json")
    assert io.read_result(saved).params["load"]["source_z_index"] == 1
    with pytest.raises(ValueError, match="same movie"):
        table.stats_table([first, saved])
    # Older numeric selections still match; an older "middle" stays declared.
    first.params["load"].pop("source_z_index")
    with pytest.raises(ValueError, match="same movie"):
        table.stats_table([first, saved])
    legacy_middle = io.result_to_dict(second)
    legacy_middle["params"]["load"].pop("source_z_index")
    assert len(table.stats_table([first, legacy_middle])["movies"]) == 2
    with pytest.raises(ValueError, match="same movie"):
        table.stats_table([legacy_middle, legacy_middle])
    for z in (0, "mean", "max"):
        other = cli.track(path, z=z, channel=first.source.channel, **options, **TRACK)
        if kind == "array":
            other.source.sha256 = first.source.sha256
        if kind == "loaded Movie":
            other = cli.track(io.load_movie(path, z=z, channel=1), frame_range=(2, 20), **TRACK)
        assert not np.array_equal(other.movie.frames, expected)
        if z in ("mean", "max"):
            assert "source_z_index" not in other.params["load"]
        else:
            assert other.params["load"]["source_z_index"] == 0
        assert len(table.stats_table([first, other])["movies"]) == 2


@pytest.mark.parametrize("fault", ["missing", "duplicate"])
def test_ome_timing_requires_complete_unique_selected_plane_stamps(fault):
    planes = [f'<Plane TheT="{t}" TheC="1" TheZ="{z}" DeltaT="{t + z * 0.04}"/>'
              for t in range(5) for z in range(3)]
    if fault == "missing":
        planes.pop(7)  # Selected z=1, t=2.
    else:
        planes.append(planes[7])
    xml = '<OME><Image><Pixels SizeT="5" SizeZ="3" SizeC="2" TimeIncrement="1">'
    xml += "".join(planes) + "</Pixels></Image></OME>"
    for z in (1, "max"):
        calibration = io._calib_from_ome(xml, channel=1, z=z)
        assert "frame_interval_s" not in calibration
        assert calibration["frame_interval_verification"]["status"] == "conflict"


def test_suggest_measures_the_same_selection_as_track(stack, monkeypatch, capsys):
    path, frames = stack
    measured = []
    original = cli._suggest_params

    def capture(movie, **kwargs):
        measured.append(movie.frames.copy())
        return original(movie, **kwargs)

    monkeypatch.setattr(cli, "_suggest_params", capture)
    assert cli.main(["suggest", str(path), "--axes", "TZCYX", "--z", "1",
                     "--channel", "1", "--frames", "5:20", "--max-frames", "7",
                     "--background", "none"]) == 0
    cli.track(path, axes="TZCYX", z=1, channel=1, frame_range=(5, 12),
              background="none", run_dynamics=False, run_qc=False)
    assert len(measured) == 2
    for actual in measured:
        np.testing.assert_array_equal(actual, frames[5:12, 1, 1])
    assert "threshold_snr" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["track", "suggest"])
@pytest.mark.parametrize("source_kind", ["ome", "npy"])
@pytest.mark.parametrize("window,cap,expected", [
    ("-100:30", 80, list(range(30))),
    ("-20:30", 20, list(range(10, 30))),
    ("-20:-2", 7, list(range(10, 17))),
    ("-100:-2", 80, list(range(28))),
    ("-100:100", 7, list(range(7))),
    ("10:100", 80, list(range(10, 30))),
    ("10:30", 7, list(range(10, 17))),
])
def test_cli_frame_cap_follows_source_window_resolution(
    stack, monkeypatch, capsys, command, source_kind, window, cap, expected
):
    path, frames = stack
    selected = frames[:, 1, 1]
    options = ["--z", "1", "--channel", "1"]
    if source_kind == "npy":
        path = path.with_suffix(".npy")
        np.save(path, selected)
        options = ["--axes", "TYX"]
    measured = []
    original = cli._suggest_params

    def capture(movie, **kwargs):
        measured.append((movie.frames.copy(), movie.meta._source_frame_indices))
        return original(movie, **kwargs)

    monkeypatch.setattr(cli, "_suggest_params", capture)
    status = cli.main([command, str(path), *options,
                       "--frames=" + window, "--max-frames", str(cap),
                       "--background", "none"])
    output = capsys.readouterr()
    assert status == 0, output.err
    assert len(measured) == 1
    actual, indices = measured[0]
    assert indices == expected
    np.testing.assert_array_equal(actual, selected[expected])


def test_cli_frame_cap_resolves_against_a_preset_movie(stack, monkeypatch, capsys):
    _path, frames = stack
    selected = frames[:, 1, 1]
    movie = io.load_movie(selected, axes="TYX")
    monkeypatch.setattr(cli, "_load_preset", lambda *_args: movie)
    measured = []
    original = cli._suggest_params

    def capture(movie, **kwargs):
        measured.append(movie.frames.copy())
        return original(movie, **kwargs)

    monkeypatch.setattr(cli, "_suggest_params", capture)
    status = cli.main(["track", "--preset", "easy", "--frames=-100:30",
                       "--max-frames", "80", "--background", "none"])
    output = capsys.readouterr()
    assert status == 0, output.err
    assert len(measured) == 1
    np.testing.assert_array_equal(measured[0], selected)


@pytest.mark.parametrize("command", ["track", "suggest"])
def test_cli_frame_cap_keeps_unsafe_negative_indices_invalid(stack, capsys, command):
    path, _frames = stack
    status = cli.main([command, str(path), "--frames=-9007199254740992:30",
                       "--max-frames", "80"])
    assert status == 2
    assert "frame_range start must be a safe integer" in capsys.readouterr().err


@pytest.mark.parametrize("z", ["max", "mean"])
def test_projected_tracking_carries_a_visible_speed_caveat(z):
    movie, _ = synth.simulate_preset("easy", n_frames=24, height_px=64, width_px=72)
    volume = np.stack([movie.frames, movie.frames * 0.25], axis=1)
    result = cli.track(volume, axes="TZYX", z=z, pixel_size_um=0.107,
                       frame_interval_s=2.0, keep_movie=True)
    flags = [flag for flag in result.flags if flag.code == "z_projection_2d"]
    assert len(flags) == 1
    assert flags[0].message.startswith("The focal planes were merged into one image; treat speeds as 2-D")
    assert "motion through z" in flags[0].message
    assert "z_projection_2d" in {reason["code"] for reason in
                               result.qc["trust"]["growth_rate"]["caveats"]}
    assert "z_projection_2d" in {flag["code"] for flag in result.qc["flags"]}
    entry = gallery.build_payload([gallery.from_result(result)])["items"][0]
    assert any(flag["code"] == "z_projection_2d" for flag in entry["qc"]["flags"])
    plane = cli.track(volume, axes="TZYX", z=0, pixel_size_um=0.107,
                      frame_interval_s=2.0, run_dynamics=False)
    assert "z_projection_2d" not in {flag.code for flag in plane.flags}
    middle = cli.track(volume, axes="TZYX", z="middle", pixel_size_um=0.107,
                       frame_interval_s=2.0, run_dynamics=False)
    assert "z_projection_2d" not in {flag.code for flag in middle.flags}
    plain = cli.track(movie, run_dynamics=False)
    assert "z_projection_2d" not in {flag.code for flag in plain.flags}

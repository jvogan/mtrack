"""mtrack decides what it can from the image and says what it assumed.

The marker (comets against filaments), the axis of a plain 3-D TIFF (time
against depth), a rate without calibration (px/frame) and the catastrophe
line's words. Each decision states its basis; filaments and z stacks stop
the run instead of being tracked as comets.
"""

from __future__ import annotations

import numpy as np
import pytest
import tifffile
from scipy import ndimage as ndi

from mtrack import cli, io, trust
from mtrack.axis_guess import guess_stack_axis
from mtrack.marker_guess import guess_marker
from mtrack.synth import simulate


def _comets(n_frames: int = 12, seed: int = 1) -> np.ndarray:
    movie, _ = simulate(snr=6.0, seed=seed, n_frames=n_frames, n_microtubules=16,
                        height_px=128, width_px=128)
    return movie.frames


def _filaments(n_frames: int = 12, seed: int = 1) -> np.ndarray:
    movie, _ = simulate(snr=6.0, seed=seed, n_frames=n_frames, n_microtubules=16,
                        height_px=128, width_px=128, lattice_frac=4.0,
                        growth_rate_um_min=6.0, curvature_rad_per_um=0.05)
    return movie.frames


def test_comets_and_filaments_are_told_apart_with_their_basis() -> None:
    comets, filaments = guess_marker(_comets()), guess_marker(_filaments())
    assert comets["guess"] == "comet" and comets["persistence"] <= 0.55, comets
    assert comets["basis"] == "spots that move between frames"
    assert filaments["guess"] == "lattice" and filaments["persistence"] >= 0.68, filaments
    assert guess_marker(_comets()[:3])["guess"] is None
    # Stage drift moves a lattice too; it must not read as moving comets.
    drifting = np.stack([np.roll(f, (t, t), axis=(0, 1)) for t, f in enumerate(_filaments())])
    assert guess_marker(drifting)["guess"] == "lattice"


def test_a_z_stack_and_a_time_lapse_are_told_apart() -> None:
    sharp = _comets(n_frames=1)[0].astype(np.float32)
    zstack = np.stack([ndi.gaussian_filter(sharp, 0.3 + 0.6 * abs(z - 10)) for z in range(21)])
    assert guess_stack_axis(zstack)["axis"] == "Z"
    lapse = guess_stack_axis(_comets())
    assert lapse["axis"] == "T", lapse
    assert guess_stack_axis(zstack[:4])["axis"] is None
    # A z stack that starts in focus fades like bleaching, and a flat sample
    # keeps every plane sharp without motion: both are asked about.
    assert guess_stack_axis(zstack[10:])["axis"] is None
    flat = np.stack([sharp] * 12)
    assert guess_stack_axis(flat)["axis"] is None


def test_a_plain_comet_stack_tracks_as_time_and_gives_px_per_frame(tmp_path, capsys) -> None:
    path = tmp_path / "plain.tif"
    tifffile.imwrite(path, _comets().astype(np.uint16))
    assert cli.main(["track", str(path), "-o", str(tmp_path / "r.json")]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Marker: EB comets, judged from the image." in out
    # The short reply: line 1 is the px/frame speed and what is missing.
    assert "Axes: planes read as time; pass --axes ZYX if they are z slices." in out
    assert out.startswith("Track speed: ") and "px/frame" in out
    assert "pixel size and frame interval unknown" in out
    result = io.read_result(tmp_path / "r.json")
    assert result.params["marker_inference"]["guess"] == "comet"
    assert result.params["axes_inference"]["applied_axes"] == "TYX"
    speed = result.summary["track_speed_px_per_frame"]
    assert speed["median"] > 0 and speed["n_tracks"] > 0


def test_a_plain_stack_without_a_description_is_judged_too(tmp_path, capsys) -> None:
    """tifffile reads a TIFF written with no description as IYX, not QYX; the
    same data decide it (in an integration run the connector refused it)."""
    path = tmp_path / "bare.tif"
    tifffile.imwrite(path, _comets().astype(np.uint16), metadata=None)
    with tifffile.TiffFile(path) as handle:
        assert handle.series[0].axes == "IYX"
    assert cli.main(["track", str(path), "-o", str(tmp_path / "r.json")]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Axes: planes read as time; pass --axes ZYX if they are z slices." in out
    assert io.read_result(tmp_path / "r.json").params["axes_inference"]["applied_axes"] == "TYX"


def test_the_chosen_image_of_a_two_image_tiff_is_judged_on_its_own_planes(tmp_path, capsys) -> None:
    """Image 0 is a comet time lapse and image 1 a z stack; --series 1 must be
    judged from the z stack, as the same planes in a file of their own are."""
    sharp = _comets(n_frames=1)[0].astype(np.float32)
    zstack = np.stack([ndi.gaussian_filter(sharp, 0.3 + 0.6 * abs(z - 10)) for z in range(21)])
    path = tmp_path / "two.tif"
    with tifffile.TiffWriter(path) as writer:
        writer.write(_comets().astype(np.uint16), photometric="minisblack")
        writer.write(zstack.astype(np.uint16), photometric="minisblack")
    with tifffile.TiffFile(path) as handle:
        assert [tuple(series.shape) for series in handle.series] == [(12, 128, 128), (21, 128, 128)]
    assert cli.main(["track", str(path), "--series", "1", "-o", str(tmp_path / "r.json")]) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "Judged from the data, it looks like a z stack: focus peaks on plane" in err
    assert not (tmp_path / "r.json").exists()
    assert cli.main(["track", str(path), "--series", "0", "-o", str(tmp_path / "r0.json")]) == 0
    assert "Axes: planes read as time" in " ".join(capsys.readouterr().out.split())


def test_a_named_marker_skips_the_judgement(tmp_path, capsys) -> None:
    path = tmp_path / "plain.tif"
    tifffile.imwrite(path, _comets().astype(np.uint16))
    assert cli.main(["track", str(path), "--axes", "TYX", "--marker-mode", "comet",
                     "-o", str(tmp_path / "r.json")]) == 0
    assert "judged from the image" not in capsys.readouterr().out
    assert "marker_inference" not in io.read_result(tmp_path / "r.json").params


def test_a_filament_movie_stops_with_the_label_question(tmp_path, capsys) -> None:
    path = tmp_path / "tubulin.tif"
    tifffile.imwrite(path, _filaments().astype(np.uint16))
    assert cli.main(["track", str(path), "--axes", "TYX", "-o", str(tmp_path / "r.json")]) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "What is labelled in tubulin.tif? It looks like tubulin along filaments" in err
    assert not (tmp_path / "r.json").exists()


def test_a_plain_z_stack_is_refused_with_what_the_data_showed(tmp_path, capsys) -> None:
    sharp = _comets(n_frames=1)[0].astype(np.float32)
    path = tmp_path / "zstack.tif"
    tifffile.imwrite(path, np.stack(
        [ndi.gaussian_filter(sharp, 0.3 + 0.6 * abs(z - 10)) for z in range(21)]
    ).astype(np.uint16))
    assert cli.main(["track", str(path), "-o", str(tmp_path / "r.json")]) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "Judged from the data, it looks like a z stack: focus peaks on plane" in err


def test_the_comet_event_line_names_catastrophe_frequency_and_its_two_numbers() -> None:
    value = {"unexplained": 4.69, "backgap": 0.586, "interior": 4.63, "ceiling": 15.0,
             "convention": "per minute of growth", "qualifying_detections": 5, "endings": 1062}
    assert trust._event_name(True) == "Comet disappearance rate"
    phrase = trust._event_phrase(value, True)
    # The ending rate's meaning (comets that stop being tracked, per minute of
    # growth after the detection that made each track count; not a bracket),
    # the edge-excluded rate beside it, the back-gap rate over all tracked
    # growth, and the ceiling.
    assert phrase == (
        "4.69 comets stop being tracked per minute of growth after a comet's fifth detection "
        "(1,062 endings), 4.63 without edge endings, 0.586 back-gap reappearances per minute "
        "of tracked growth, and this movie resolves up to 15.0 per minute"
    )
    assert "segmented growth time" not in phrase and " to " not in phrase.split(",")[0]


@pytest.mark.parametrize("missing", ["interior", "ceiling"])
def test_the_comet_event_line_leaves_out_a_number_it_does_not_have(missing) -> None:
    value = {"unexplained": 4.69, "backgap": 0.586, "interior": 4.63, "ceiling": 15.0}
    value.pop(missing)
    phrase = trust._event_phrase(value, True)
    assert ("without edge endings" in phrase) == (missing != "interior")
    assert ("resolves up to" in phrase) == (missing != "ceiling")


def test_the_catastrophe_line_still_splits_into_value_and_caveat() -> None:
    # The CLI and the connector split a usable line at its first "; ", so the
    # value phrase must hold none.
    value = {"unexplained": 4.69, "backgap": 0.586, "interior": 4.63, "ceiling": 15.0}
    phrase = trust._event_phrase(value, True)
    assert "; " not in phrase
    entry = {"status": "usable_with_caveats",
             "line": f"{trust._event_name(True)} usable with caveats: {phrase}; EB comets mark growing ends only."}
    name, _, got, reason = cli._split_trust_line(entry)
    assert name == "Comet disappearance rate"
    assert got == phrase and reason == "EB comets mark growing ends only"


def test_noise_is_not_judged_as_comets_or_as_time() -> None:
    noise = np.random.default_rng(42).normal(100, 10, (20, 128, 128))
    assert guess_marker(noise)["guess"] is None
    assert guess_stack_axis(noise)["axis"] is None


def test_counts_that_do_not_bracket_are_named_as_two_estimates() -> None:
    phrase = trust._event_phrase({"backgap": 3.0, "unexplained": 1.0}, True)
    assert phrase.startswith("1.00 comets stop being tracked per minute of tracked growth, "
                             "3.00 back-gap reappearances")
    assert " to " not in phrase.split(",")[0]

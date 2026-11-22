"""Microscope files load as the equivalent OME-TIFF does, with no reader installed.

The reader packages are replaced by the fakes in ``_fake_readers``, which serve
known pixels and metadata. Each fixture is built to catch a loader that reads
the wrong field: X and Y pixel sizes differ, channel and z orders differ from
the default, time stamps are irregular, and files hold two images.
"""

from __future__ import annotations

import itertools
import sys
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import tifffile

import mtrack._microscope as microscope
from mtrack.io import MovieAnswer, load_movie

from _fake_readers import (
    LSMSpec,
    ND2Spec,
    fake_lsm_tifffile,
    fake_nd2,
    plane,
    plane_value,
    stack,
)


def _touch(path: Path) -> Path:
    # Large enough that a fake's declared pixels stay within the header-size
    # bound the readers apply (4096 bytes of pixels per byte of file).
    path.write_bytes(b"\0" * 4096)
    return path


def _ome_tiff(
    path: Path,
    data: np.ndarray,
    axes: str,
    *,
    x_um: float,
    y_um: float,
    increment_s: float | None = None,
    delta_t: list[float] | None = None,
    unit: str = "µm",
) -> Path:
    metadata: dict[str, Any] = {
        "axes": axes,
        "PhysicalSizeX": x_um,
        "PhysicalSizeY": y_um,
        "PhysicalSizeXUnit": unit,
        "PhysicalSizeYUnit": unit,
    }
    if increment_s is not None:
        metadata["TimeIncrement"] = increment_s
        metadata["TimeIncrementUnit"] = "s"
    if delta_t is not None:
        metadata["Plane"] = {"DeltaT": delta_t, "DeltaTUnit": ["s"] * len(delta_t)}
    tifffile.imwrite(path, data, ome=True, photometric="minisblack", metadata=metadata)
    return path


def _load(path: Path, **kwargs: Any):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path, compute_hash=False, **kwargs)
    return movie, [str(w.message) for w in caught]


def _same_movie(a, b) -> None:
    """Two loads agree on every number and record a load produces."""
    np.testing.assert_array_equal(a.frames, b.frames)
    assert a.frames.dtype == b.frames.dtype == np.float32
    assert a.calib == b.calib
    for key in (
        "_source_n_frames", "_source_frame_indices", "_pixel_size_axes",
        "_pixel_resample", "_volume_scan_s", "_source_z_index",
        "_source_n_z_planes", "_source_n_channels", "_frame_interval_verification",
        "_frame_range",
    ):
        assert a.meta.__dict__.get(key) == b.meta.__dict__.get(key), key
    for name in ("dtype", "channel", "z_reduction", "axes_override", "raw_axes",
                 "effective_axes", "axis_interpretation_source"):
        assert getattr(a.meta, name) == getattr(b.meta, name), name


# --------------------------------------------------------------------------
# .nd2
# --------------------------------------------------------------------------


def _nd2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: ND2Spec, name: str = "movie.nd2") -> Path:
    """A fake .nd2 whose image chunks are padded the way nd2 expects."""
    module = fake_nd2({name: spec})
    monkeypatch.setitem(sys.modules, "nd2", module)
    path = tmp_path / name
    if spec.chunkmap is None and all(size > 0 for size in spec.sizes.values()):
        loops = [a for a in spec.sizes if a not in ("C", "Y", "X", "S")]
        n_frames = int(np.prod([spec.sizes[a] for a in loops])) if loops else 1
        spec.chunkmap = _nd2_chunks(path, [4072] * n_frames, _nd2_frame_bytes(spec))
    else:
        _touch(path)
    return path


def _regular_ms(interval_ms: float, n_z: int = 1, n_c: int = 1, plane_ms: float = 0.0):
    """Sequential acquisition: each plane ``plane_ms`` after the previous one."""
    def times(t: int, z: int, c: int, p: int) -> float:
        return t * interval_ms + (z * n_c + c) * plane_ms
    return times


TZC = {"T": 4, "Z": 3, "C": 2, "Y": 6, "X": 5}


def test_nd2_reads_the_chosen_channel_and_z_plane(monkeypatch, tmp_path):
    path = _nd2(monkeypatch, tmp_path, ND2Spec(sizes=dict(TZC)))
    movie, _ = _load(path, channel=1, z=2)
    assert movie.frames.shape == (4, 6, 5)
    for t in range(4):
        np.testing.assert_array_equal(movie.frames[t], plane(t, 2, 1, 0, (6, 5)))
    assert movie.meta.raw_axes == "TZCYX"
    assert movie.meta.__dict__["_source_z_index"] == 2
    assert movie.meta.__dict__["_source_n_channels"] == 2


def test_nd2_projects_z_by_maximum(monkeypatch, tmp_path):
    path = _nd2(monkeypatch, tmp_path, ND2Spec(sizes=dict(TZC)))
    movie, _ = _load(path, channel=0)
    for t in range(4):
        np.testing.assert_array_equal(movie.frames[t], plane(t, 2, 0, 0, (6, 5)))


def test_nd2_equals_the_equivalent_ome_tiff(monkeypatch, tmp_path):
    """Same pixels, same calibration fields: the same Movie, number for number."""
    times = _regular_ms(2000.0, n_z=3, n_c=2, plane_ms=50.0)
    spec = ND2Spec(sizes=dict(TZC), calibration=(0.1, 0.13, 0.5), period_ms=2000.0, times_ms=times)
    path = _nd2(monkeypatch, tmp_path, spec)
    data = stack("TZCYX", (4, 3, 2, 6, 5))
    delta = [times(t, z, c, 0) / 1000.0 for t, z, c in itertools.product(range(4), range(3), range(2))]
    ome = _ome_tiff(tmp_path / "movie.ome.tif", data, "TZCYX", x_um=0.1, y_um=0.13,
                    increment_s=2.0, delta_t=delta)
    for kwargs in ({"channel": 1}, {"channel": 0, "z": 1}, {"channel": 1, "z": "mean"},
                   {"channel": 0, "frame_range": (1, 4)}, {"channel": 1, "z": "middle"}):
        got, got_warnings = _load(path, **kwargs)
        want, want_warnings = _load(ome, **kwargs)
        _same_movie(got, want)
        assert len(got_warnings) == len(want_warnings)
    got, _ = _load(path, channel=1)
    assert got.calib.pixel_size_source == "metadata"
    assert got.calib.pixel_size_um == pytest.approx(0.1)
    assert got.meta.__dict__["_pixel_resample"]["axis"] == "Y"
    assert got.meta.__dict__["_pixel_size_axes"]["y_um"] == pytest.approx(0.13)
    assert got.calib.frame_interval_s == pytest.approx(2.0)
    assert got.calib.frame_interval_source == "metadata"
    assert got.meta.__dict__["_frame_interval_verification"]["status"] == "nominal_verified_by_delta_t"
    # Channel 1's planes run from z 0 at 50 ms to z 2 at 250 ms.
    assert got.meta.__dict__["_volume_scan_s"] == pytest.approx(0.2)
    assert got.meta.__dict__["_metadata_fields"] == {
        "pixel_size": "metadata.channels[0].volume.axesCalibration",
        "frame_interval": "experiment TimeLoop periodMs and frame_metadata channels[].time.relativeTimeMs",
    }
    assert got.meta.__dict__["_reader"] == {"format": "Nikon ND2", "package": "nd2", "version": "0.12.0"}
    assert got.meta.__dict__["_series"] == {"index": 0, "name": None, "count": 1}


def test_nd2_reads_only_the_selected_frames(monkeypatch, tmp_path):
    spec = ND2Spec(sizes=dict(TZC))
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, _ = _load(path, channel=0, z=1, frame_range=(1, 3))
    assert movie.frames.shape[0] == 2
    # One read per (T, Z) frame the selection needs: t 1 and 2 at z 1.
    assert sorted(spec.reads) == [1 * 3 + 1, 2 * 3 + 1]


def test_nd2_over_the_decode_budget_is_refused_before_reading(monkeypatch, tmp_path):
    spec = ND2Spec(sizes=dict(TZC))
    path = _nd2(monkeypatch, tmp_path, spec)
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", "64")
    with pytest.raises(ValueError, match="decode budget") as raised:
        load_movie(path, compute_hash=False)
    # A resource limit, as for a TIFF: not an answer about the file.
    assert not isinstance(raised.value, MovieAnswer)
    assert spec.reads == []


def test_nd2_positions_are_never_picked_silently(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 2, "P": 2, "C": 2, "Y": 4, "X": 3}, position_names=["A1", "B2"])
    path = _nd2(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    message = str(raised.value)
    assert "movie.nd2 holds 2 images" in message
    assert '0 (Fiji series 1)  "A1"  axes TCYX  shape 2 x 2 x 4 x 3' in message
    assert '1 (Fiji series 2)  "B2"  axes TCYX  shape 2 x 2 x 4 x 3' in message
    assert "give its index, counted from 0, or its name as series:" in message
    assert "series=" not in message and "--series" not in message
    assert isinstance(raised.value, microscope.MovieAnswer)
    assert raised.value.kind == "choose_series" and raised.value.n_images == 2
    assert spec.reads == []
    for choice in (1, "B2", "movie.nd2 (series 2)"):
        movie, _ = _load(path, series=choice, channel=1)
        np.testing.assert_array_equal(movie.frames[1], plane(1, 0, 1, 1, (4, 3)))
        assert movie.meta.__dict__["_series"] == {"index": 1, "name": "B2", "count": 2}
    with pytest.raises(MovieAnswer, match=r"No image 2 in movie\.nd2: it holds 2 images, counted from 0"):
        load_movie(path, series=2, compute_hash=False)
    with pytest.raises(MovieAnswer, match=r'No image named "C3" in movie\.nd2'):
        load_movie(path, series="C3", compute_hash=False)


def test_nd2_irregular_time_stamps_leave_time_uncalibrated(monkeypatch, tmp_path):
    jitter = [0.0, 2000.0, 4100.0, 5900.0]
    spec = ND2Spec(sizes={"T": 4, "Y": 4, "X": 4}, times_ms=lambda t, z, c, p: jitter[t])
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.calib.source == "assumed"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "conflict"
    assert any("frame timing was not used" in text for text in caught)
    assert movie.meta.__dict__["_metadata_fields"]["frame_interval"] is None


def test_nd2_time_stamps_are_judged_for_the_chosen_channel(monkeypatch, tmp_path):
    """Channel 1 drifts while channel 0 keeps time: only channel 1 loses its interval."""
    drift = [0.0, 2000.0, 4300.0, 6000.0]

    def times(t: int, z: int, c: int, p: int) -> float:
        return drift[t] + 20.0 if c == 1 else 2000.0 * t

    spec = ND2Spec(sizes={"T": 4, "C": 2, "Y": 4, "X": 4}, times_ms=times)
    path = _nd2(monkeypatch, tmp_path, spec)
    steady, _ = _load(path, channel=0)
    drifting, _ = _load(path, channel=1)
    assert steady.calib.frame_interval_s == pytest.approx(2.0)
    assert steady.calib.frame_interval_source == "metadata"
    assert drifting.calib.frame_interval_source == "assumed"
    assert drifting.meta.__dict__["_frame_interval_verification"]["status"] == "conflict"


def test_nd2_time_stamps_supersede_a_contradicting_nominal_period(monkeypatch, tmp_path):
    """The loop asked for 2 s and took 2.5 s: the stamps time the movie, and both values stay."""
    spec = ND2Spec(sizes={"T": 4, "Y": 4, "X": 4}, period_ms=2000.0,
                   times_ms=lambda t, z, c, p: 2500.0 * t)
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "metadata"
    assert movie.calib.frame_interval_s == pytest.approx(2.5)
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "delta_t_supersedes_nominal"
    assert verification["nominal_s"] == pytest.approx(2.0)
    assert verification["delta_t_mean_s"] == pytest.approx(2.5)
    assert verification["nominal_difference_s"] == pytest.approx(-0.5)
    assert not any("frame timing was not used" in text for text in caught)
    assert any(
        "declares 2 s per frame, and its time stamps give 2.5 s" in text for text in caught
    )


def test_nd2_time_stamps_faster_than_the_period_stay_a_conflict(monkeypatch, tmp_path):
    """Hardware can lag a 2 s loop, not beat it: 1 s stamps point to a mix-up and are withheld."""
    spec = ND2Spec(sizes={"T": 4, "Y": 4, "X": 4}, period_ms=2000.0,
                   times_ms=lambda t, z, c, p: 1000.0 * t)
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "conflict"
    assert any(
        "the declared interval 2 s differs from the stamps' mean 1 s" in text for text in caught
    )


def test_nd2_change_of_cadence_part_way_is_withheld(monkeypatch, tmp_path):
    """Every step within 5% of the median, but ten at 0.95 s then ten at 1.05 s: structure."""
    steps = [0.0] + list(np.cumsum([950.0] * 10 + [1050.0] * 10))
    spec = ND2Spec(sizes={"T": 21, "Y": 4, "X": 4}, ne_time_loop=True,
                   times_ms=lambda t, z, c, p: steps[t])
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert any("over a run of 2 or more steps" in text for text in caught)


def test_nd2_time_stamps_alone_calibrate_time(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 5, "Y": 4, "X": 4}, ne_time_loop=True,
                   times_ms=lambda t, z, c, p: 120.0 + 750.0 * t)
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(0.75)
    assert movie.calib.frame_interval_source == "metadata"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "delta_t_regular"


def test_nd2_legacy_file_uses_its_nominal_period(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 5, "Y": 4, "X": 4}, period_ms=900000.0, times_ms=None)
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(900.0)
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "nominal_only"


def test_nd2_uncalibrated_axes_give_no_pixel_size(monkeypatch, tmp_path):
    """nd2 writes 1.0 for an uncalibrated axis; the flag says it is not a measurement."""
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4}, calibrated=(False, False, True),
                   calibration=(1.0, 1.0, 1.0))
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.meta.__dict__["_metadata_fields"]["pixel_size"] is None


def test_nd2_caller_calibration_overrides_the_file(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 4, "Y": 4, "X": 4}, calibration=(0.1, 0.1, 1.0),
                   period_ms=2000.0, times_ms=lambda t, z, c, p: 2000.0 * t)
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, _ = _load(path, pixel_size_um=0.2, frame_interval_s=3.0)
    assert (movie.calib.pixel_size_um, movie.calib.frame_interval_s) == (0.2, 3.0)
    assert movie.calib.source == "user"


def test_nd2_colour_image_is_refused_with_the_tiff_message(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"Y": 4, "X": 4, "S": 3}, rgb=True, dtype=np.uint8)
    path = _nd2(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r"colour \(RGB\) image: each pixel holds 3 colour samples") as raised:
        load_movie(path, compute_hash=False)
    assert raised.value.kind == "layout"
    assert spec.reads == []


def test_nd2_without_its_reader_says_how_to_install(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "nd2", None)
    path = _touch(tmp_path / "cells.nd2")
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    message = str(raised.value)
    assert message.startswith("cells.nd2 is a Nikon ND2 file. mtrack reads it with the nd2 package")
    assert message.endswith('Install it: python -m pip install "nd2>=0.12.0,<0.13"')
    assert "OME-TIFF" not in message and "convert" not in message.lower()


def test_an_old_reader_is_named_with_its_upgrade(monkeypatch, tmp_path):
    module = fake_nd2({"cells.nd2": ND2Spec(sizes={"T": 2, "Y": 4, "X": 4})})
    module.__version__ = "0.9.1"
    monkeypatch.setitem(sys.modules, "nd2", module)
    path = _touch(tmp_path / "cells.nd2")
    with pytest.raises(microscope.MovieAnswer,
                       match=r'version 0\.12\.0 or newer and older than 0\.13; this Python has '
                             r'nd2 0\.9\.1\. Install a version mtrack reads with: '
                             r'python -m pip install "nd2>=0\.12\.0,<0\.13"'):
        load_movie(path, compute_hash=False)


def test_a_newer_nd2_than_mtrack_reads_with_is_refused_naming_the_versions(monkeypatch, tmp_path):
    module = fake_nd2({"cells.nd2": ND2Spec(sizes={"T": 2, "Y": 4, "X": 4})})
    module.__version__ = "0.13.0"
    monkeypatch.setitem(sys.modules, "nd2", module)
    path = _touch(tmp_path / "cells.nd2")
    with pytest.raises(microscope.MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    assert raised.value.kind == "reader"
    assert "older than 0.13; this Python has nd2 0.13.0" in str(raised.value)
    assert 'python -m pip install "nd2>=0.12.0,<0.13"' in str(raised.value)


def test_a_reader_newer_python_is_named(monkeypatch, tmp_path):
    fmt = microscope.Format("Nikon ND2", "nd2", "0.12.0", (3, 99))
    monkeypatch.setitem(microscope.FORMATS, ".nd2", fmt)
    path = _touch(tmp_path / "cells.nd2")
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    message = str(raised.value)
    assert "which needs Python 3.99 or newer; this is Python" in message
    assert message.endswith('then install the reader: python -m pip install "nd2>=0.12.0"')


def test_an_unreadable_nd2_names_the_reason(monkeypatch, tmp_path):
    module = fake_nd2({})
    monkeypatch.setitem(sys.modules, "nd2", module)
    path = _touch(tmp_path / "broken.nd2")
    with pytest.raises(MovieAnswer, match=r"broken\.nd2 is not a readable Nikon ND2 file: "):
        load_movie(path, compute_hash=False)


@pytest.mark.parametrize("held", [20, 13])
def test_an_nd2_whose_loops_describe_another_frame_count_loads_with_a_warning(monkeypatch, tmp_path, held):
    """A wrong Z count, or an acquisition stopped early: the frames load in file order, and the load says so."""
    spec = ND2Spec(sizes={"T": 4, "Z": 4, "Y": 4, "X": 4}, attributes={"sequenceCount": held})
    movie, caught = _load(_nd2(monkeypatch, tmp_path, spec), z=0)
    assert movie.frames.shape == (4, 4, 4)
    found = [text for text in caught if "loops describe" in text]
    assert found == [
        f"movie.nd2: its loops describe 16 frames and the file holds {held}. mtrack takes the "
        "frames in the file's order, so check that the number of time points is the number acquired."
    ], caught


def test_an_nd2_whose_loops_match_its_frame_count_loads_without_that_warning(monkeypatch, tmp_path):
    movie, caught = _load(_nd2(monkeypatch, tmp_path, ND2Spec(sizes={"T": 4, "Z": 4, "Y": 4, "X": 4})), z=0)
    assert not any("loops describe" in text for text in caught), caught


def test_a_legacy_nd2_may_count_one_frame_more_than_its_loops(monkeypatch, tmp_path):
    """Legacy files keep a frame count the loops do not match (a real one reads 50 against 51)."""
    spec = ND2Spec(sizes={"T": 4, "Y": 4, "X": 4}, legacy=True, attributes={"sequenceCount": 5})
    movie, caught = _load(_nd2(monkeypatch, tmp_path, spec))
    assert movie.frames.shape == (4, 4, 4)
    assert not any("loops describe" in text for text in caught), caught


def test_an_axes_override_that_moves_time_drops_the_file_time_base(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 4, "Z": 3, "Y": 4, "X": 4}, period_ms=2000.0,
                   times_ms=_regular_ms(2000.0, n_z=3, plane_ms=10.0))
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, caught = _load(path, axes="ZTYX", z=0)
    assert movie.frames.shape == (3, 4, 4)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.meta.axis_interpretation_source == "user"
    assert any("axes override ZTYX moves the time" in text for text in caught)


# --------------------------------------------------------------------------
# .lsm (tifffile)
# --------------------------------------------------------------------------


def _lsm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: LSMSpec) -> Path:
    monkeypatch.setattr(tifffile, "TiffFile", fake_lsm_tifffile(spec))
    return _touch(tmp_path / "scan.lsm")


def test_lsm_equals_the_equivalent_ome_tiff(monkeypatch, tmp_path):
    stamps = [100.0 + 1.5 * t for t in range(4)]
    spec = LSMSpec(axes="TCYX", shape=(4, 2, 6, 5), voxel_x=0.2e-6, voxel_y=0.25e-6,
                   time_interval=1.5, time_stamps=stamps)
    data = stack("TCYX", (4, 2, 6, 5))
    # The LSM header states metres, so the OME-TIFF does too: both convert alike.
    ome = _ome_tiff(tmp_path / "scan.ome.tif", data, "TCYX", x_um=0.2e-6, y_um=0.25e-6,
                    increment_s=1.5, unit="m",
                    delta_t=[s - stamps[0] for s in stamps for _ in range(2)])
    want, _ = _load(ome, channel=1)
    path = _lsm(monkeypatch, tmp_path, spec)
    got, _ = _load(path, channel=1)
    monkeypatch.undo()
    _same_movie(got, want)
    assert got.calib.pixel_size_um == pytest.approx(0.2)
    assert got.meta.__dict__["_pixel_resample"]["axis"] == "Y"
    assert got.calib.frame_interval_s == pytest.approx(1.5)
    assert got.meta.__dict__["_metadata_fields"] == {
        "pixel_size": "CZ_LSMINFO VoxelSizeX/VoxelSizeY",
        "frame_interval": "CZ_LSMINFO TimeStamps and TimeIntervall",
    }


def test_lsm_irregular_time_stamps_leave_time_uncalibrated(monkeypatch, tmp_path):
    spec = LSMSpec(axes="TYX", shape=(4, 5, 5), time_stamps=[0.0, 1.0, 2.2, 3.0])
    path = _lsm(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert any("frame timing was not used" in text for text in caught)


def test_lsm_time_stamps_supersede_a_shorter_time_intervall(monkeypatch, tmp_path):
    spec = LSMSpec(axes="TYX", shape=(4, 5, 5), time_interval=28.4,
                   time_stamps=[0.0, 29.977, 59.954, 89.931])
    path = _lsm(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(29.977)
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "delta_t_supersedes_nominal"
    assert verification["nominal_difference_s"] == pytest.approx(28.4 - 29.977)
    assert any("declares 28.4 s per frame" in text for text in caught)


def test_lsm_zero_voxel_size_is_uncalibrated(monkeypatch, tmp_path):
    spec = LSMSpec(axes="TYX", shape=(3, 5, 5), voxel_x=0.0, voxel_y=0.0)
    path = _lsm(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.calib.frame_interval_source == "assumed"


def test_lsm_positions_need_series(monkeypatch, tmp_path):
    spec = LSMSpec(axes="PTYX", shape=(2, 3, 4, 4), name="multi")
    path = _lsm(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r'scan\.lsm holds 2 images.*\n  0 \(Fiji series 1\)  "multi position 1"  axes TYX'):
        load_movie(path, compute_hash=False)
    movie, _ = _load(path, series=1)
    np.testing.assert_array_equal(movie.frames[2], plane(2, 0, 0, 1, (4, 4)))


def test_lsm_mosaic_tiles_are_refused(monkeypatch, tmp_path):
    spec = LSMSpec(axes="MTYX", shape=(4, 3, 4, 4))
    path = _lsm(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r"scan\.lsm, image 0: holds 4 mosaic tiles"):
        load_movie(path, compute_hash=False)


def test_a_plain_tiff_named_lsm_is_refused(monkeypatch, tmp_path):
    path = tmp_path / "scan.lsm"
    tifffile.imwrite(path, np.zeros((2, 4, 4), np.uint16))
    with pytest.raises(MovieAnswer, match="without the Zeiss LSM header"):
        load_movie(path, compute_hash=False)


def test_bytes_that_are_not_a_tiff_are_refused_without_quoting_them(tmp_path):
    path = tmp_path / "scan.lsm"
    path.write_bytes(b"This is not a TIFF")
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    assert "does not start with a TIFF header" in str(raised.value)
    assert "This" not in str(raised.value).split(":", 1)[1]


# --------------------------------------------------------------------------
# series on formats that hold one image
# --------------------------------------------------------------------------


def test_series_on_a_tiff_accepts_only_its_one_image(tmp_path):
    path = tmp_path / "movie.tif"
    tifffile.imwrite(path, np.zeros((3, 4, 4), np.uint16), photometric="minisblack")
    baseline = load_movie(path, axes="TYX", compute_hash=False)
    same = load_movie(path, axes="TYX", compute_hash=False, series=0)
    np.testing.assert_array_equal(baseline.frames, same.frames)
    assert "_series" not in same.meta.__dict__
    for value in (1, "first"):
        with pytest.raises(MovieAnswer, match=r"movie\.tif holds one image, so series .* does not apply"):
            load_movie(path, axes="TYX", compute_hash=False, series=value)


@pytest.mark.parametrize("value", [True, -1, 1.0, "", "  ", [0]])
def test_series_must_be_an_index_or_a_name(value, tmp_path):
    path = tmp_path / "movie.tif"
    tifffile.imwrite(path, np.zeros((3, 4, 4), np.uint16), photometric="minisblack")
    with pytest.raises(ValueError, match="series must be an image index counted from 0 or an image name"):
        load_movie(path, axes="TYX", compute_hash=False, series=value)


def test_importing_mtrack_imports_no_reader():
    import subprocess
    code = (
        "import sys, mtrack, mtrack.io, mtrack._microscope; "
        "print(sorted(m for m in ('nd2', 'czifile', 'liffile', 'oiffile') if m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_tracking_an_nd2_equals_tracking_the_equivalent_ome_tiff(monkeypatch, tmp_path):
    """The whole result, not only the Movie: only the file's identity and reader differ."""
    from mtrack import synth
    from mtrack.cli import track
    from mtrack.io import result_to_dict

    movie, _truth = synth.simulate_preset("realistic_tirf")
    frames = np.clip(movie.frames[:16], 0, 65535).astype(np.uint16)
    n, height, width = frames.shape
    spec = ND2Spec(sizes={"T": n, "Y": height, "X": width}, calibration=(0.107, 0.107, 1.0),
                   period_ms=2000.0, times_ms=lambda t, z, c, p: 2000.0 * t, frames=frames)
    path = _nd2(monkeypatch, tmp_path, spec)
    ome = _ome_tiff(tmp_path / "movie.ome.tif", frames, "TYX", x_um=0.107, y_um=0.107,
                    increment_s=2.0, delta_t=[2.0 * t for t in range(n)])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        got = result_to_dict(track(str(path), compute_hash=False))
        want = result_to_dict(track(str(ome), compute_hash=False))
    load = got["params"]["load"]
    assert load.pop("series") == {"index": 0, "name": None, "count": 1}
    assert load.pop("reader") == {"format": "Nikon ND2", "package": "nd2", "version": "0.12.0"}
    assert load.pop("metadata_fields") == {
        "pixel_size": "metadata.channels[0].volume.axesCalibration",
        "frame_interval": "experiment TimeLoop periodMs and frame_metadata channels[].time.relativeTimeMs",
    }
    for doc in (got, want):
        doc.pop("generated_at", None)
        for key in ("filename", "path"):
            doc["source"].pop(key, None)
    # Two digests cover the file's identity and the extra load record, so they differ.
    for doc in (got, want):
        doc.pop("result_id")
        doc["params"]["execution"].pop("parameter_profile_sha256")
    assert got == want



# --------------------------------------------------------------------------
# the decode budget holds for every reader
# --------------------------------------------------------------------------


def test_a_compressed_lsm_is_held_to_the_budget_before_it_is_decoded_whole(monkeypatch, tmp_path):
    """A single-block .lsm decodes every position at once, so all of them count."""
    spec = LSMSpec(axes="PTYX", shape=(2, 4, 64, 64))
    fake = fake_lsm_tifffile(spec)
    decoded: list[bool] = []
    original = fake.series_type.asarray

    def counting(self):
        decoded.append(True)
        return original(self)

    monkeypatch.setattr(fake.series_type, "asarray", counting)
    monkeypatch.setattr(tifffile, "TiffFile", fake)
    path = _touch(tmp_path / "scan.lsm")
    # The selected planes (one position: 32 KiB, plus the 64 KiB float32 copy)
    # fit; decoding both positions whole (64 KiB, plus the copy) does not.
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", str(100_000))
    with pytest.raises(ValueError, match="stores its planes compressed in one block") as raised:
        load_movie(path, series=1, compute_hash=False)
    assert not isinstance(raised.value, MovieAnswer)
    assert decoded == []
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", str(200_000))
    movie = load_movie(path, series=1, compute_hash=False)
    assert decoded == [True]
    np.testing.assert_array_equal(movie.frames[3], plane(3, 0, 0, 1, (64, 64)))


def test_an_lsm_header_claiming_more_than_the_file_can_hold_is_refused(monkeypatch, tmp_path):
    spec = LSMSpec(axes="TYX", shape=(200, 2048, 2048))
    fake = fake_lsm_tifffile(spec)
    monkeypatch.setattr(fake.series_type, "asarray", lambda self: pytest.fail("decoded"))
    monkeypatch.setattr(tifffile, "TiffFile", fake)
    path = _touch(tmp_path / "scan.lsm")
    with pytest.raises(MovieAnswer, match=r"scan\.lsm: the TIFF header declares 1600\.0 MiB of pixels"):
        load_movie(path, frame_range=(0, 1), compute_hash=False)


def test_a_reader_plane_of_another_shape_is_refused(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4}, frames=np.zeros((3, 5, 4), np.uint16))
    path = _nd2(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r"movie\.nd2: the reader returned a plane of shape \(5, 4\) "
                                         r"and type uint16 where the file declares \(4, 4\) and uint16"):
        load_movie(path, compute_hash=False)


def test_a_reader_plane_of_another_type_is_refused(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4}, frames=np.zeros((3, 4, 4), np.float64))
    path = _nd2(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r"type float64 where the file declares \(4, 4\) and uint16"):
        load_movie(path, compute_hash=False)
# --------------------------------------------------------------------------
# .czi (czifile)
# --------------------------------------------------------------------------


def _czi(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Any, name: str = "scan.czi") -> Path:
    from _fake_readers import fake_czifile

    monkeypatch.setitem(sys.modules, "czifile", fake_czifile({name: spec}))
    monkeypatch.setitem(microscope.FORMATS, ".czi", microscope.Format("Zeiss CZI", "czifile", "2026.11.12"))
    return _touch(tmp_path / name)


def test_czi_scenes_are_never_picked_silently(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    scenes = [CZIScene("TYX", (3, 4, 5), name=f"Scene {i}", p=i,
                       starts={"Y": 1000 * i, "X": 500}) for i in range(2)]
    path = _czi(monkeypatch, tmp_path, CZISpec(scenes))
    with pytest.raises(MovieAnswer, match=r'scan\.czi holds 2 images.*\n  0 \(Fiji series 1\)  "Scene 0"'
                                         r'  axes TYX  shape 3 x 4 x 5\n  1 \(Fiji series 2\)  "Scene 1"'):
        load_movie(path, compute_hash=False)
    for choice in (1, "Scene 1", "scan.czi #2"):
        movie, _ = _load(path, series=choice)
        np.testing.assert_array_equal(movie.frames[2], plane(2, 0, 0, 1, (4, 5)))


def test_czi_reads_the_chosen_plane_at_its_file_coordinates(monkeypatch, tmp_path):
    """czifile selects by absolute coordinates; a scene starting at C 3 and Z 2 is offset."""
    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TCZYX", (3, 2, 4, 4, 5), starts={"C": 3, "Z": 2, "Y": 7, "X": 9})
    spec = CZISpec([scene])
    path = _czi(monkeypatch, tmp_path, spec)
    movie, _ = _load(path, channel=1, z=3)
    for t in range(3):
        np.testing.assert_array_equal(movie.frames[t], plane(t, 3, 1, 0, (4, 5)))
    assert spec.selections[-1] == {"T": None, "C": 4, "Z": 5}
    projected, _ = _load(path, channel=0, frame_range=(1, 3))
    np.testing.assert_array_equal(projected.frames[0], plane(1, 3, 0, 0, (4, 5)))
    assert spec.selections[-1] == {"T": [1, 2], "C": 3, "Z": None}


def test_czi_strided_frames_are_read_as_runs(monkeypatch, tmp_path):
    """czifile returns the extent a list spans; a stride reads each run on its own."""
    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TCZYX", (7, 2, 3, 4, 5), starts={"T": 2})
    spec = CZISpec([scene])
    path = _czi(monkeypatch, tmp_path, spec)
    movie, _ = _load(path, channel=1, z=2, frame_range=(0, 7, 3))
    assert movie.frames.shape == (3, 4, 5)
    for i, t in enumerate((0, 3, 6)):
        np.testing.assert_array_equal(movie.frames[i], plane(t, 2, 1, 0, (4, 5)))
    assert [sel["T"] for sel in spec.selections[-3:]] == [[2], [5], [8]]


def test_czi_equals_the_equivalent_ome_tiff(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    def times(c: int, z: int, t: int) -> float:
        return 5.0 * t + 0.2 * (z * 2 + c)

    scene = CZIScene("TCZYX", (4, 2, 3, 6, 5), scale_m=(0.11e-6, 0.13e-6), t_scale_s=5.0,
                     plane_times_s=times)
    path = _czi(monkeypatch, tmp_path, CZISpec([scene]))
    data = stack("TCZYX", (4, 2, 3, 6, 5))
    delta = [times(c, z, t) for t, c, z in itertools.product(range(4), range(2), range(3))]
    ome = _ome_tiff(tmp_path / "scan.ome.tif", data, "TCZYX", x_um=0.11e-6, y_um=0.13e-6,
                    unit="m", increment_s=5.0, delta_t=delta)
    for kwargs in ({"channel": 1}, {"channel": 0, "z": 2}, {"channel": 1, "frame_range": (0, 4, 2)}):
        got, _ = _load(path, **kwargs)
        want, _ = _load(ome, **kwargs)
        _same_movie(got, want)
    got, _ = _load(path, channel=1)
    assert got.calib.frame_interval_s == pytest.approx(5.0)
    assert got.meta.__dict__["_pixel_resample"]["axis"] == "Y"
    assert got.meta.__dict__["_metadata_fields"] == {
        "pixel_size": "Metadata/Scaling/Items/Distance (X, Y)",
        "frame_interval": "T interval metadata and subblock AcquisitionTime",
    }


def test_czi_irregular_subblock_times_leave_time_uncalibrated(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    steps = [0.0, 1.0, 2.3, 3.0]
    scene = CZIScene("TYX", (4, 4, 4), plane_times_s=lambda c, z, t: steps[t])
    path = _czi(monkeypatch, tmp_path, CZISpec([scene], attachment_s=[0.0, 1.0, 2.0, 3.0]))
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert any("frame timing was not used" in text for text in caught)


def test_czi_attachment_times_are_used_without_subblock_times(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TYX", (4, 4, 4))
    path = _czi(monkeypatch, tmp_path, CZISpec([scene], attachment_s=[0.25, 0.75, 1.25, 1.75]))
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(0.5)
    assert movie.meta.__dict__["_metadata_fields"]["frame_interval"] == "TimeStamps attachment"


def test_czi_subblock_times_supersede_a_shorter_t_interval(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TYX", (4, 4, 4), t_scale_s=2.0, plane_times_s=lambda c, z, t: 2.5 * t)
    path = _czi(monkeypatch, tmp_path, CZISpec([scene]))
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(2.5)
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == (
        "delta_t_supersedes_nominal"
    )


def test_czi_attachment_times_never_supersede_the_t_interval(monkeypatch, tmp_path):
    """The TimeStamps attachment is shared by every scene and has no unit: a conflict stays one."""
    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TYX", (4, 4, 4), t_scale_s=0.1)
    path = _czi(monkeypatch, tmp_path, CZISpec([scene], attachment_s=[0.0, 1.0, 2.0, 3.0]))
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "conflict"
    assert any("frame timing was not used" in text for text in caught)


def test_czi_attachment_that_may_be_ole_dates_is_not_used(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    days = [45000.0 + i / 86400.0 for i in range(4)]
    path = _czi(monkeypatch, tmp_path, CZISpec([CZIScene("TYX", (4, 4, 4))], attachment_s=days))
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert any("could be seconds or an OLE date in days" in text for text in caught)


@pytest.mark.parametrize("withheld_by", ["ole-dates", "disagreeing-subblocks"])
def test_a_czi_whose_reader_withholds_the_interval_does_not_fall_back_to_its_declaration(
    monkeypatch, tmp_path, withheld_by
):
    """The reader's refusal stands beside a declared T scale: no interval from the file, and a warning."""
    from _fake_readers import CZIScene, CZISpec

    if withheld_by == "ole-dates":
        days = [45000.0 + 2 * i / 86400.0 for i in range(4)]
        spec = CZISpec([CZIScene("TYX", (4, 4, 4), t_scale_s=2.0)], attachment_s=days)
        reason = "could be seconds or an OLE date in days"
    else:
        # The plane-time reader reports two subblocks of one plane that disagree.
        spec = CZISpec([CZIScene("TYX", (4, 4, 4), t_scale_s=2.0,
                                 plane_times_s=lambda c, z, t: 2.0 * t)])
        reason = "give different acquisition times"

        def disagree(czi, image, starts):
            return None, ("two subblocks of one plane in the CZI give different "
                          "acquisition times, so its time stamps were not used")

        monkeypatch.setattr(microscope, "_czi_plane_times", disagree)
    path = _czi(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    record = movie.meta.__dict__.get("_frame_interval_verification") or {}
    assert record.get("status") != "nominal_only"
    assert any(reason in text and "Pass frame_interval_s" in text for text in caught), caught


def test_czi_mosaic_tiles_are_refused(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    path = _czi(monkeypatch, tmp_path, CZISpec([CZIScene("TYX", (2, 4, 4), mosaic_tiles=4)]))
    with pytest.raises(MovieAnswer, match=r"scan\.czi, image 0: holds 4 mosaic tiles"):
        load_movie(path, compute_hash=False)


def test_czi_axis_mtrack_does_not_model_is_refused_by_name(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    path = _czi(monkeypatch, tmp_path, CZISpec([CZIScene("HTYX", (2, 3, 4, 4))]))
    with pytest.raises(MovieAnswer, match=r"scan\.czi, image 0: has 2 phase planes \(axis H\)"):
        load_movie(path, compute_hash=False)


def test_czi_on_an_old_python_names_the_version(monkeypatch, tmp_path):
    from _fake_readers import CZIScene, CZISpec

    path = _czi(monkeypatch, tmp_path, CZISpec([CZIScene("TYX", (2, 4, 4))]))
    monkeypatch.setitem(microscope.FORMATS, ".czi", microscope.Format("Zeiss CZI", "czifile", "2026.11.12", (3, 12)))
    monkeypatch.setattr(sys, "version_info", (3, 11, 9, "final", 0))
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    message = str(raised.value)
    assert message.startswith("scan.czi is a Zeiss CZI file. mtrack reads it with the czifile package, "
                              "which needs Python 3.12 or newer; this is Python 3.11.9.")
    assert 'python -m pip install "czifile>=2026.11.12"' in message
    assert "mtrack[microscope]" not in message


# --------------------------------------------------------------------------
# .lif (liffile)
# --------------------------------------------------------------------------


def _lif(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, images: list[Any], name: str = "project.lif") -> Path:
    from _fake_readers import fake_liffile

    monkeypatch.setitem(sys.modules, "liffile", fake_liffile({name: images}))
    monkeypatch.setitem(microscope.FORMATS, ".lif", microscope.Format("Leica LIF", "liffile", "2026.11.12"))
    return _touch(tmp_path / name)


def test_lif_images_are_never_picked_silently_and_names_select_them(monkeypatch, tmp_path):
    from _fake_readers import LIFImageSpec

    square = (0.4e-6, 0.3e-6)  # 0.1 um pixels over 5 x 4
    images = [
        LIFImageSpec("TYX", (3, 4, 5), name="Pre", path="FRAP_000/Pre", p=0, length_m=square),
        LIFImageSpec("TYX", (3, 4, 5), name="Post", path="FRAP_000/Post", p=1, length_m=square),
        LIFImageSpec("TYX", (3, 4, 5), name="Pre", path="FRAP_001/Pre", p=2, length_m=square),
    ]
    path = _lif(monkeypatch, tmp_path, images)
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    message = str(raised.value)
    assert "project.lif holds 3 images" in message
    assert '\n  2 (Fiji series 3)  "FRAP_001/Pre"  axes TYX  shape 3 x 4 x 5' in message
    movie, _ = _load(path, series="FRAP_001/Pre")
    np.testing.assert_array_equal(movie.frames[1], plane(1, 0, 0, 2, (4, 5)))
    movie, _ = _load(path, series="Post")
    np.testing.assert_array_equal(movie.frames[1], plane(1, 0, 0, 1, (4, 5)))
    with pytest.raises(MovieAnswer, match=r'No image named "Pre" in project\.lif'):
        load_movie(path, series="Pre", compute_hash=False)


def test_lif_equals_the_equivalent_ome_tiff(monkeypatch, tmp_path):
    from _fake_readers import LIFImageSpec

    def times(c: int, z: int, t: int) -> float:
        return 2.0 * t + 0.1 * z

    # 64 x 48 pixels over Length / (N - 1): 0.1 um along X, 0.12 um along Y.
    spec = LIFImageSpec("TZCYX", (4, 3, 2, 48, 64), length_m=(6.3e-6, 5.64e-6), t_length_s=6.0,
                        plane_times_s=times)
    path = _lif(monkeypatch, tmp_path, [spec])
    data = stack("TZCYX", (4, 3, 2, 48, 64))
    delta = [times(c, z, t) for t, z, c in itertools.product(range(4), range(3), range(2))]
    ome = _ome_tiff(tmp_path / "project.ome.tif", data, "TZCYX", x_um=6.3e-6 / 63, y_um=5.64e-6 / 47,
                    unit="m", increment_s=2.0, delta_t=delta)
    for kwargs in ({"channel": 1}, {"channel": 0, "z": 1}, {"channel": 1, "frame_range": (1, 3)}):
        got, _ = _load(path, **kwargs)
        want, _ = _load(ome, **kwargs)
        _same_movie(got, want)
    got, _ = _load(path, channel=1, z=2, frame_range=(1, 3))
    assert spec.frames_read[-2:] == [{"T": 1, "Z": 2, "C": 1}, {"T": 2, "Z": 2, "C": 1}]
    assert got.calib.pixel_size_um == pytest.approx(0.1)
    assert got.meta.__dict__["_pixel_resample"]["axis"] == "Y"
    assert got.calib.frame_interval_s == pytest.approx(2.0)


def test_lif_jittered_time_stamps_are_timed_by_their_mean(monkeypatch, tmp_path):
    """Steps of 1.627, 1.635 and 1.619 s are one clock with jitter, inside 5% plus 1 ms."""
    from _fake_readers import LIFImageSpec

    stamps = [0.0, 1.627, 3.262, 4.881]
    spec = LIFImageSpec("TYX", (4, 4, 4), t_length_s=4.881, plane_times_s=lambda c, z, t: stamps[t])
    path = _lif(monkeypatch, tmp_path, [spec])
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "metadata"
    assert movie.calib.frame_interval_s == pytest.approx(4.881 / 3)
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "delta_t_within_tolerance"
    assert not any("frame timing was not used" in text for text in caught)


def test_lif_time_stamp_list_never_supersedes_the_t_length(monkeypatch, tmp_path):
    """TimeStampList's plane order is assumed from the dimensions, so a disagreement stays a conflict."""
    from _fake_readers import LIFImageSpec

    spec = LIFImageSpec("TYX", (4, 4, 4), t_length_s=3.0, plane_times_s=lambda c, z, t: 1.5 * t)
    path = _lif(monkeypatch, tmp_path, [spec])
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "conflict"


def test_lif_tile_scan_and_flim_are_refused(monkeypatch, tmp_path):
    from _fake_readers import LIFImageSpec

    path = _lif(monkeypatch, tmp_path, [LIFImageSpec("TMYX", (2, 4, 4, 4))])
    with pytest.raises(MovieAnswer, match=r"project\.lif, image 0: holds 4 mosaic tiles"):
        load_movie(path, compute_hash=False)
    path = _lif(monkeypatch, tmp_path, [LIFImageSpec("TYX", (2, 4, 4), is_flim=True)], name="flim.lif")
    with pytest.raises(MovieAnswer, match=r"flim\.lif, image 0: is a FLIM photon histogram"):
        load_movie(path, compute_hash=False)


# --------------------------------------------------------------------------
# .oib and .oif (oiffile)
# --------------------------------------------------------------------------


def _oif(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spec: Any, name: str = "stack.oib") -> Path:
    from _fake_readers import fake_oiffile

    monkeypatch.setitem(sys.modules, "oiffile", fake_oiffile({name: spec}))
    for suffix, label in ((".oib", "Olympus OIB"), (".oif", "Olympus OIF")):
        monkeypatch.setitem(microscope.FORMATS, suffix, microscope.Format(label, "oiffile", "2026.10.15"))
    if name.endswith(".oif"):
        # An .oif's planes live in this folder; mtrack checks it before the reader opens.
        (tmp_path / (name + ".files")).mkdir(exist_ok=True)
    return _touch(tmp_path / name)


@pytest.mark.parametrize("name", ["stack.oib", "stack.oif"])
def test_oib_and_oif_equal_the_equivalent_ome_tiff(monkeypatch, tmp_path, name):
    from _fake_readers import OIFSpec

    spec = OIFSpec("ZCYX", (4, 2, 6, 5), width_convert=0.1, height_convert=0.12,
                   x_end=0.1 * 4, y_end=0.12 * 5)
    path = _oif(monkeypatch, tmp_path, spec, name)
    data = stack("ZCYX", (4, 2, 6, 5))
    ome = _ome_tiff(tmp_path / "stack.ome.tif", data, "ZCYX", x_um=0.1, y_um=0.12)
    for kwargs in ({"channel": 1}, {"channel": 0, "z": 3}):
        got, _ = _load(path, **kwargs)
        want, _ = _load(ome, **kwargs)
        _same_movie(got, want)
    spec.reads.clear()
    got, _ = _load(path, channel=1, z=2)
    assert spec.reads == ["s_Z003C002.tif"]
    assert got.calib.pixel_size_um == pytest.approx(0.1)
    assert got.meta.__dict__["_pixel_resample"]["axis"] == "Y"


def test_oib_axes_in_different_units_are_each_converted_to_um(monkeypatch, tmp_path):
    """X stated in nm and Y in µm: each axis is converted on its own."""
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (3, 6, 5), width_convert=10.0, height_convert=0.066,
                   x_end=10.0 * 4, y_end=0.066 * 5, x_unit="nm", y_unit="um")
    path = _oif(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.pixel_size_source == "metadata"
    assert movie.calib.pixel_size_um == pytest.approx(0.010)
    axes = movie.meta.__dict__["_pixel_size_axes"]
    assert axes["x_um"] == pytest.approx(0.010) and axes["y_um"] == pytest.approx(0.066)


def test_oib_pixel_size_needs_both_fields_to_agree(monkeypatch, tmp_path):
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (3, 5, 5), width_convert=0.3, height_convert=0.3)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.pixel_size_source == "assumed"


@pytest.mark.parametrize(
    "x, y, warned",
    [
        # Y's direct value edited to ten times its span: a contradiction, not square pixels.
        ((0.066, 0.066), (1.33, 0.132), "HeightConvertValue gives 1.33 µm per pixel along Y, "
                                        "and the Y axis's StartPosition/EndPosition give 0.132 µm"),
        ((0.3, 0.1), (0.1, 0.1), "WidthConvertValue gives 0.3 µm per pixel along X, "
                                 "and the X axis's StartPosition/EndPosition give 0.1 µm"),
    ],
    ids=["y", "x"],
)
def test_oib_axis_whose_two_fields_disagree_leaves_the_movie_uncalibrated(
    monkeypatch, tmp_path, x, y, warned
):
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (3, 6, 5), width_convert=x[0], height_convert=y[0],
                   x_end=x[1] * 4, y_end=y[1] * 5)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.frames.shape == (3, 6, 5)
    assert "_pixel_size_axes" not in movie.meta.__dict__
    assert any(text.startswith("stack.oib: ") and warned in text and "no_calibration" in text
               for text in caught), caught


def test_oib_y_axis_without_its_fields_is_taken_as_equal_to_x(monkeypatch, tmp_path):
    """A missing Y reading is not a contradiction: X stands for both, as for an OME-TIFF."""
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (3, 6, 5), width_convert=0.066, height_convert=None, x_end=0.066 * 4)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.pixel_size_source == "metadata"
    assert movie.calib.pixel_size_um == pytest.approx(0.066)
    assert movie.meta.__dict__["_pixel_size_axes"]["y_source"] == "assumed_equal_to_x"
    assert not any("contradicts" in text for text in caught)


def test_oib_reads_fluoview_comma_decimals(monkeypatch, tmp_path):
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (3, 5, 5), width_convert="0,207.0", height_convert="0,207.0",
                   x_end="0,828.0", y_end="0,828.0")
    path = _oif(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.pixel_size_source == "metadata"
    assert movie.calib.pixel_size_um == pytest.approx(0.207)


def test_oib_time_axis_is_withheld_because_its_span_is_ambiguous(monkeypatch, tmp_path):
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (100, 5, 5), t_end_ms=13024.0)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert any("13.024 s over 100 frames, which is 0.131556 s per frame" in text
               and "0.13024 s if it ends after it" in text for text in caught)


def test_oib_with_a_missing_plane_file_is_refused(monkeypatch, tmp_path):
    from _fake_readers import OIFSpec

    spec = OIFSpec("TCYX", (3, 2, 4, 4), missing=((1, 0),))
    path = _oif(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r"stack\.oib has no plane file for T 1, C 0"):
        load_movie(path, channel=0, compute_hash=False)



def test_an_nd2_header_with_impossible_sizes_is_refused(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 3, "C": 33955496, "Y": 618099016, "X": -1})
    path = _nd2(monkeypatch, tmp_path, spec)
    with pytest.raises(MovieAnswer, match=r"movie\.nd2 is not a readable Nikon ND2 file: its header gives "
                                         r"the sizes T 3, C 33955496, Y 618099016, X -1, which describe no image"):
        load_movie(path, compute_hash=False)
    assert spec.reads == []


def test_a_legacy_nd2_gives_no_calibration(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4}, calibration=(50.0, 50.0, 1.0), period_ms=900000.0,
                   legacy=True)
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.calib.frame_interval_source == "assumed"
    assert any("legacy (version 1) ND2 file" in text for text in caught)


def _nd2_frame_bytes(spec: ND2Spec) -> int:
    planes = [size for axis, size in spec.sizes.items() if axis in ("C", "Y", "X", "S")]
    return int(np.prod(planes)) * np.dtype(spec.dtype).itemsize


def _nd2_chunks(
    path: Path,
    name_lengths: list[int],
    frame_bytes: int,
    payloads: list[int] | None = None,
    metadata: dict[bytes, int] | None = None,
    pixels: list[bytes] | None = None,
) -> dict[bytes, tuple[int, int]]:
    """Write ND2 chunk headers and names at 8192-byte steps; return a chunk map.

    Each payload is a time stamp and one frame of pixels unless ``payloads``
    says otherwise; the pixels themselves come from the fake reader, or, for
    a frame mtrack reads itself, from ``pixels``, written right after each
    frame's name and time stamp. ``metadata`` maps the names of metadata
    chunks, written after the image chunks, to their name lengths: a length
    equal to the name's is unpadded, as the writer of Exception9_e3.nd2 does.
    """
    import struct

    chunkmap, blob = {}, bytearray(8192 * len(name_lengths) + 8192 * 64)
    for seq, name_length in enumerate(name_lengths):
        offset = 8192 * seq
        payload = payloads[seq] if payloads else 8 + frame_bytes
        name = f"ImageDataSeq|{seq}!".encode().ljust(name_length, b"\0")[:name_length]
        blob[offset:offset + 16] = struct.pack("<IIQ", 0x0ABECEDA, name_length, payload)
        blob[offset + 16:offset + 16 + name_length] = name
        if pixels is not None:
            start = offset + 16 + name_length + 8
            blob[start:start + len(pixels[seq])] = pixels[seq]
        chunkmap[f"ImageDataSeq|{seq}!".encode()] = (offset, payload)
    for number, (key, name_length) in enumerate((metadata or {}).items()):
        offset = 8192 * (len(name_lengths) + number)
        blob[offset:offset + 16] = struct.pack("<IIQ", 0x0ABECEDA, name_length, 8)
        blob[offset + 16:offset + 16 + name_length] = key.ljust(name_length, b"\0")
        chunkmap[key] = (offset, 8)
    path.write_bytes(bytes(blob))
    return chunkmap


#: Metadata chunks as a writer that pads every chunk name leaves them, and as
#: one that pads none.
PADDED_WRITER = {b"ImageAttributesLV!": 4072, b"ImageMetadataLV!": 4072}
UNPADDED_WRITER = {b"ImageAttributes!": 16, b"ImageMetadata!": 14}


def test_an_nd2_written_without_name_padding_is_read_from_after_each_name(monkeypatch, tmp_path):
    """nd2 reads pixels 4096 bytes into a chunk; a writer that pads no chunk
    name keeps them right after the name and time stamp."""
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.frames.shape == (3, 4, 4)
    stored = [(plane(t, 0, 0, 0, (4, 4)) + 500).astype("<u2") for t in range(3)]
    spec.chunkmap = _nd2_chunks(path, [15, 15, 15], 32, metadata=UNPADDED_WRITER,
                                pixels=[frame.tobytes() for frame in stored])
    spec.reads.clear()
    movie, _ = _load(path)
    assert spec.reads == []
    np.testing.assert_array_equal(movie.frames, np.stack(stored).astype(np.float32))
    # A payload longer than the time stamp and pixels leaves their start uncertain.
    spec.chunkmap = _nd2_chunks(path, [15, 15, 15], 32, payloads=[40, 42, 40],
                                metadata=UNPADDED_WRITER)
    with pytest.raises(MovieAnswer, match=r"movie\.nd2: frame 1's chunk declares 42 bytes, and its "
                                         r"time stamp and pixels need 40, so the file is damaged"):
        load_movie(path, compute_hash=False)


def test_an_unpadded_nd2_of_two_channels_is_read_in_nd2_s_channel_order(monkeypatch, tmp_path):
    """Each pixel stores its two channel values side by side; channel 1 is
    the second value of each pair."""
    spec = ND2Spec(sizes={"T": 2, "C": 2, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    stored = [np.stack([plane(t, 0, c, 0, (4, 4)) + 700 * c for c in range(2)], axis=-1).astype("<u2")
              for t in range(2)]
    spec.chunkmap = _nd2_chunks(path, [15, 15], 64, metadata=UNPADDED_WRITER,
                                pixels=[frame.tobytes() for frame in stored])
    for channel in (0, 1):
        movie, _ = _load(path, channel=channel)
        expected = np.stack([frame[..., channel] for frame in stored]).astype(np.float32)
        np.testing.assert_array_equal(movie.frames, expected)
    assert spec.reads == []


@pytest.mark.parametrize("width", [5, 6, 7])
def test_an_unpadded_nd2_reads_rows_padded_to_a_4_byte_boundary(monkeypatch, tmp_path, width):
    """8-bit rows of 5, 6 and 7 bytes are stored 8 bytes apart; mtrack reads
    these frames itself, so the padding bytes must be skipped by stride."""
    spec = ND2Spec(sizes={"T": 2, "Y": 3, "X": width}, dtype=np.uint8, attributes={"widthBytes": 8})
    path = _nd2(monkeypatch, tmp_path, spec)
    frames = [(np.arange(3 * width).reshape(3, width) + 10 * t).astype(np.uint8) for t in range(2)]
    rows = [np.pad(frame, ((0, 0), (0, 8 - width)), constant_values=0xEE).tobytes() for frame in frames]
    spec.chunkmap = _nd2_chunks(path, [15, 15], 24, metadata=UNPADDED_WRITER, pixels=rows)
    movie, _ = _load(path)
    np.testing.assert_array_equal(movie.frames, np.stack(frames).astype(np.float32))
    assert spec.reads == []


@pytest.mark.parametrize("width, width_bytes", [(4, 8), (5, 7), (6, 12)],
                         ids=["4 bytes over", "short of the boundary", "a row over"])
def test_an_nd2_row_stride_other_than_the_4_byte_boundary_is_refused(
    monkeypatch, tmp_path, width, width_bytes
):
    spec = ND2Spec(sizes={"T": 2, "Y": 3, "X": width}, dtype=np.uint8,
                   attributes={"widthBytes": width_bytes})
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = _nd2_chunks(path, [15, 15], 3 * width_bytes, metadata=UNPADDED_WRITER)
    with pytest.raises(MovieAnswer, match=rf"movie\.nd2: its header stores rows of {width} bytes of "
                                         rf"pixels {width_bytes} bytes apart\. A row is padded only to "
                                         r"the next multiple of 4 bytes"):
        load_movie(path, compute_hash=False)


@pytest.mark.parametrize("lengths, metadata, wrong", [
    ([4072, 4064, 4072], PADDED_WRITER, "4,064"),
    ([4072, 15, 4072], PADDED_WRITER, "15"),
    ([4072, 15, 4072], None, "15"),
    ([15, 4072, 15], UNPADDED_WRITER, "4,072"),
    ([15, 16, 15], UNPADDED_WRITER, "16"),
], ids=["padded-flipped-bit", "padded-short", "no-metadata-short", "unpadded-padded", "unpadded-long"])
def test_an_nd2_frame_whose_name_length_breaks_the_file_s_layout_is_refused(
    monkeypatch, tmp_path, lengths, metadata, wrong
):
    """A frame whose name length differs from the one its file's layout gives
    would be read from the wrong byte: 8 early for 4064 in a padded file."""
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = _nd2_chunks(path, lengths, 32, metadata=metadata)
    with pytest.raises(MovieAnswer, match=rf"movie\.nd2: frame 1's chunk gives its name {wrong} bytes"):
        load_movie(path, compute_hash=False)
    assert 1 not in spec.reads


def test_an_nd2_with_one_padded_metadata_chunk_is_not_read_as_unpadded(monkeypatch, tmp_path):
    """A writer can pad some metadata chunk names and not others; the file
    counts as unpadded only when every metadata chunk is, so unpadded frames
    in it fit neither layout and are refused."""
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    mixed = {b"ImageAttributes!": 16, b"ImageMetadataLV!": 4072}
    spec.chunkmap = _nd2_chunks(path, [15, 15, 15], 32, metadata=mixed)
    with pytest.raises(MovieAnswer, match=r"movie\.nd2: frame 0's chunk gives its name 15 bytes"):
        load_movie(path, compute_hash=False)


def _swapped(chunkmap: dict[bytes, tuple[int, int]], a: int, b: int) -> dict[bytes, tuple[int, int]]:
    out = dict(chunkmap)
    key_a, key_b = f"ImageDataSeq|{a}!".encode(), f"ImageDataSeq|{b}!".encode()
    out[key_a], out[key_b] = chunkmap[key_b], chunkmap[key_a]
    return out


@pytest.mark.parametrize("compressed", [False, True], ids=["uncompressed", "compressed"])
def test_an_nd2_chunk_map_that_points_a_frame_at_another_frame_s_chunk_is_refused(
    monkeypatch, tmp_path, compressed
):
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4}, compressed=compressed)
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = _swapped(_nd2_chunks(path, [4072] * 3, 32), 0, 1)
    with pytest.raises(MovieAnswer, match=r"movie\.nd2: its chunk map places frame 0 at byte 8,192, "
                                         r"where it finds a chunk named 'ImageDataSeq\|1!', so the "
                                         r"file is damaged"):
        load_movie(path, compute_hash=False)
    assert spec.reads == []


def test_an_nd2_chunk_too_short_for_its_frame_is_refused(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = _nd2_chunks(path, [4072] * 3, 32, payloads=[40, 8, 40])
    with pytest.raises(MovieAnswer, match=r"movie\.nd2: frame 1's chunk declares 8 bytes, and its time "
                                         r"stamp and pixels need 40, so the file is damaged"):
        load_movie(path, compute_hash=False)
    assert spec.reads == [0]
    # A chunk one byte short of its last row is as damaged as one with no pixels.
    spec.chunkmap = _nd2_chunks(path, [4072] * 3, 32, payloads=[40, 40, 39])
    spec.reads.clear()
    with pytest.raises(MovieAnswer, match=r"frame 2's chunk declares 39 bytes"):
        load_movie(path, compute_hash=False)


def test_an_nd2_name_length_that_takes_in_the_time_stamp_is_refused_as_a_name_length(
    monkeypatch, tmp_path
):
    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = _nd2_chunks(path, [4072, 4080, 4072], 32)
    with open(path, "r+b") as handle:  # frame 1's time stamp, now inside its name
        handle.seek(8192 + 16 + 4072)
        handle.write(b"\x07\x00\x00\x00\x00\x40\x8f\x40")
    with pytest.raises(MovieAnswer, match=r"movie\.nd2: frame 1's chunk gives its name 4,080 bytes, "
                                         r"where the nd2 reader expects 4,072"):
        load_movie(path, compute_hash=False)
    # The right length, with something other than NULs after the name.
    spec.chunkmap = _nd2_chunks(path, [4072, 4072, 4072], 32)
    with open(path, "r+b") as handle:
        handle.seek(8192 + 16 + 100)
        handle.write(b"\x01")
    with pytest.raises(MovieAnswer, match=r"frame 1's chunk holds other bytes than padding after its "
                                         r"name, 'ImageDataSeq\|1!'"):
        load_movie(path, compute_hash=False)


@pytest.mark.parametrize("stream, match", [
    (bytes(64), r"frame 1's compressed pixels expand to more than 32 bytes, the frame its header "
                r"describes"),
    (bytes(30), r"frame 1's compressed pixels expand to 30 bytes, and the frame its header describes "
                r"takes 32"),
    (None, r"frame 1's compressed pixels cannot be decompressed"),
], ids=["long", "short", "not-zlib"])
def test_a_compressed_nd2_frame_that_does_not_fill_its_frame_is_refused(monkeypatch, tmp_path, stream, match):
    """nd2 shapes a decompressed frame without checking its length, so a
    longer one loads as the start of the data."""
    import zlib

    spec = ND2Spec(sizes={"T": 3, "Y": 4, "X": 4}, compressed=True)
    path = _nd2(monkeypatch, tmp_path, spec)
    good = zlib.compress(bytes(32))
    streams = [good, b"not a zlib stream" if stream is None else zlib.compress(stream), good]
    spec.chunkmap = _nd2_chunks(path, [4072] * 3, 32, payloads=[8 + len(s) for s in streams],
                                pixels=streams)
    with pytest.raises(MovieAnswer, match=match):
        load_movie(path, compute_hash=False)
    assert spec.reads == [0]
    spec.chunkmap = _nd2_chunks(path, [4072] * 3, 32, payloads=[8 + len(good)] * 3, pixels=[good] * 3)
    spec.reads.clear()
    movie, _ = _load(path)
    assert spec.reads == [0, 1, 2]


@pytest.mark.parametrize("header, dtype, match", [
    # Half the rows: the chunk holds 16 bytes of pixels more than the header's frame.
    ({"Y": 2}, np.uint16, r"frame 0's chunk declares 40 bytes, and its time stamp and pixels need 24"),
    # Half the columns: each 8-byte row would pass as 4 bytes of pixels and 4 of padding.
    ({"X": 2}, np.uint16, r"stores rows of 4 bytes of pixels 8 bytes apart"),
    # 8 bits per value: the same 8-byte rows read as bytes.
    ({}, np.uint8, r"stores rows of 4 bytes of pixels 8 bytes apart"),
], ids=["height", "width", "bits"])
def test_an_nd2_header_that_shrinks_the_frame_is_refused(monkeypatch, tmp_path, header, dtype, match):
    """Chunks written for 4 x 4 16-bit frames, under a header that describes a smaller frame."""
    sizes = {"T": 3, "Y": 4, "X": 4, **header}
    spec = ND2Spec(sizes=sizes, dtype=dtype, attributes={"widthBytes": 8})
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = _nd2_chunks(path, [4072] * 3, 32)
    with pytest.raises(MovieAnswer, match=match):
        load_movie(path, compute_hash=False)
    assert spec.reads == []


def test_an_nd2_chunk_map_entry_that_is_not_a_chunk_or_names_a_frame_twice_is_refused(
    monkeypatch, tmp_path
):
    spec = ND2Spec(sizes={"T": 2, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    chunks = _nd2_chunks(path, [4072] * 2, 32)
    spec.chunkmap = {**chunks, b"ImageDataSeq|1!": (100, 40)}
    with pytest.raises(MovieAnswer, match=r"places frame 1 at byte 100, where it finds no chunk"):
        load_movie(path, compute_hash=False)
    # nd2 reads frame 0 from whichever of the two names sorts last.
    spec.chunkmap = {**chunks, b"ImageDataSeq|00!": chunks[b"ImageDataSeq|1!"]}
    with pytest.raises(MovieAnswer, match=r"lists two image chunks for frame 0"):
        load_movie(path, compute_hash=False)


def test_oib_plane_times_calibrate_time(monkeypatch, tmp_path):
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (100, 5, 5), t_end_ms=13024.0, plane_times_ms=lambda t: 130.24 * t)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(0.13024)
    assert movie.calib.frame_interval_source == "metadata"
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "nominal_verified_by_delta_t"


def test_oib_span_that_ends_at_the_last_plane_calibrates_time(monkeypatch, tmp_path):
    """Planes 131.56 ms apart under a span of 13,024 ms: the span ends at the last of 100 planes."""
    from _fake_readers import OIFSpec

    spec = OIFSpec("TYX", (100, 5, 5), t_end_ms=13024.0, plane_times_ms=lambda t: 13024.0 / 99 * t)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == pytest.approx(13.024 / 99)
    assert movie.calib.frame_interval_source == "metadata"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "nominal_verified_by_delta_t"
    assert movie.meta.__dict__["_metadata_fields"]["frame_interval"].endswith(
        "and the T axis span / (MaxSize - 1)")


def test_oib_plane_times_that_fit_neither_span_reading_supersede_it_or_are_withheld(
    monkeypatch, tmp_path
):
    """Plane times slower than both readings of the span time the movie; faster ones conflict."""
    from _fake_readers import OIFSpec

    # 140 ms planes beside a declared 131.56 ms: the stamps supersede, and both values are kept.
    spec = OIFSpec("TYX", (100, 5, 5), t_end_ms=13024.0, plane_times_ms=lambda t: 140.0 * t)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "metadata"
    assert movie.calib.frame_interval_s == pytest.approx(0.140)
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "delta_t_supersedes_nominal"
    assert verification["nominal_s"] == pytest.approx(13.024 / 99)
    assert verification["delta_t_mean_s"] == pytest.approx(0.140)
    assert any("declares 0.131556 s per frame, and its time stamps give 0.14 s" in text
               for text in caught)
    # 120 ms planes, shorter than the declaration: a conflict, and no interval.
    spec = OIFSpec("TYX", (100, 5, 5), t_end_ms=13024.0, plane_times_ms=lambda t: 120.0 * t)
    (tmp_path / "faster").mkdir()
    path = _oif(monkeypatch, tmp_path / "faster", spec)
    movie, _ = _load(path)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.meta.__dict__["_frame_interval_verification"]["status"] == "conflict"


def test_oib_plane_times_time_the_movie_beside_a_span_one_percent_off(monkeypatch, tmp_path):
    """Plane times 1% off either reading of the span time the movie by their mean."""
    from _fake_readers import OIFSpec

    # 1% slower than the nearer reading (131.56 ms over N - 1), about 2% slower than the other.
    step_ms = 1.01 * 13024.0 / 99
    spec = OIFSpec("TYX", (100, 5, 5), t_end_ms=13024.0, plane_times_ms=lambda t: step_ms * t)
    path = _oif(monkeypatch, tmp_path, spec)
    movie, _ = _load(path)
    assert movie.calib.frame_interval_source == "metadata"
    assert movie.calib.frame_interval_s == pytest.approx(step_ms / 1000)
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "delta_t_within_tolerance"
    assert verification["delta_t_mean_s"] == pytest.approx(step_ms / 1000)
    assert verification["nominal_difference_s"] == pytest.approx(13.024 / 99 - step_ms / 1000)



def test_an_nd2_reader_without_a_chunk_map_is_not_trusted(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 2, "Y": 4, "X": 4})
    path = _nd2(monkeypatch, tmp_path, spec)
    spec.chunkmap = None
    with pytest.raises(MovieAnswer, match=r"this nd2 version keeps no chunk map to check against") as raised:
        load_movie(path, compute_hash=False)
    assert spec.reads == []
    assert str(raised.value).endswith('checked with: python -m pip install "nd2>=0.12.0,<0.13"')


# --------------------------------------------------------------------------
# a TIFF that holds several images
# --------------------------------------------------------------------------


def _two_position_ome_tiff(path: Path) -> Path:
    """Two stage positions that differ in frames, pixel size and interval."""
    with tifffile.TiffWriter(path, ome=True) as writer:
        writer.write(stack("TYX", (5, 4, 4), p=0), photometric="minisblack",
                     metadata={"axes": "TYX", "Name": "Position 1", "PhysicalSizeX": 0.1,
                               "PhysicalSizeY": 0.1, "TimeIncrement": 2.0})
        writer.write(stack("TYX", (7, 4, 4), p=1), photometric="minisblack",
                     metadata={"axes": "TYX", "Name": "Position 2", "PhysicalSizeX": 0.2,
                               "PhysicalSizeY": 0.2, "TimeIncrement": 3.0})
    return path


def test_an_ome_tiff_of_several_images_is_never_opened_by_a_silent_pick(tmp_path):
    path = _two_position_ome_tiff(tmp_path / "positions.ome.tif")
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    message = str(raised.value)
    assert "positions.ome.tif holds 2 images" in message
    assert '\n  0 (Fiji series 1)  "Position 1"  axes TYX  shape 5 x 4 x 4' in message
    assert '\n  1 (Fiji series 2)  "Position 2"  axes TYX  shape 7 x 4 x 4' in message
    for choice in (1, "Position 2"):
        movie, _ = _load(path, series=choice)
        assert movie.frames.shape == (7, 4, 4)
        np.testing.assert_array_equal(movie.frames[6], plane(6, 0, 0, 1, (4, 4)))
        assert movie.meta.__dict__["_series"] == {"index": 1, "name": "Position 2", "count": 2}
        assert (movie.calib.pixel_size_um, movie.calib.frame_interval_s) == (0.2, 3.0)
        assert movie.calib.source == "metadata"
    first, _ = _load(path, series=0)
    assert first.frames.shape == (5, 4, 4)
    assert (first.calib.pixel_size_um, first.calib.frame_interval_s) == (0.1, 2.0)
    with pytest.raises(MovieAnswer, match=r"No image 2 in positions\.ome\.tif"):
        load_movie(path, series=2, compute_hash=False)


def test_an_ome_image_whose_pixels_describe_another_series_gives_no_calibration():
    from mtrack.io import _calib_from_ome

    xml = (
        '<OME><Image><Pixels SizeT="5" SizeY="4" SizeX="4" PhysicalSizeX="0.1" '
        'PhysicalSizeY="0.1" TimeIncrement="2.0"/></Image>'
        '<Image><Pixels SizeT="9" SizeY="4" SizeX="4" PhysicalSizeX="0.2" '
        'PhysicalSizeY="0.2" TimeIncrement="3.0"/></Image></OME>'
    )
    assert _calib_from_ome(xml, image=1)["pixel_size_um"] == 0.2
    with pytest.warns(UserWarning, match="states SizeT=9, but the series being loaded has 7"):
        assert _calib_from_ome(xml, image=1, expected_shape={"T": 7, "Y": 4, "X": 4}) == {}


def test_tracking_records_the_tiff_image_it_measured(tmp_path):
    from mtrack.cli import track

    path = _two_position_ome_tiff(tmp_path / "positions.ome.tif")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        result = track(str(path), series=1, compute_hash=False, frame_interval_s=1.0)
    assert result.params["load"]["series"] == {"index": 1, "name": "Position 2", "count": 2}


def test_every_route_that_reopens_a_result_reopens_the_image_it_measured(tmp_path):
    """A result from image 1 of a two-image file reopens image 1, not image 0."""
    from mtrack import app_tools, biology, compare, gallery, regions
    from mtrack.cli import track
    from mtrack.io import read_result, result_to_dict, write_result

    path = _two_position_ome_tiff(tmp_path / "positions.ome.tif")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        written = track(str(path), series=1)
    write_result(written, tmp_path / "result.json")
    result = read_result(tmp_path / "result.json")
    expected = stack("TYX", (7, 4, 4), p=1).astype(np.float32)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        reopened = {
            "regions": regions._movie_for_result(path, result),
            "biology": biology._load_movie_for(result, path),
            "gallery": gallery._pair_movie(result_to_dict(result), str(path)),
            "app_tools": app_tools.curated_movie(result, str(path)),
            "compare": compare._find_movie([(result, str(tmp_path / "result.json"))], str(path))[0],
        }
    for route, movie in reopened.items():
        frames = movie.frames if hasattr(movie, "frames") else np.asarray(movie)
        # Image 0 has 5 frames and image 1 has 7, so the shape alone tells them apart.
        assert frames.shape == expected.shape, route
        if route != "app_tools":  # it replays the recorded background subtraction
            np.testing.assert_array_equal(frames, expected, err_msg=route)


_SIX = stack("TYX", (6, 20, 24))


def _stack_with(path: Path, extra: Any, *, extra_first: bool = False) -> Path:
    """Six plain 20 x 24 pages, with ``extra`` writing more pages before or after."""
    with tifffile.TiffWriter(path) as writer:
        if extra_first:
            extra(writer)
        for frame in _SIX:
            writer.write(frame, photometric="minisblack", metadata=None, resolution=(50000.0, 50000.0),
                         resolutionunit="CENTIMETER")
        if not extra_first:
            extra(writer)
    return path


def _reduced(writer: Any) -> None:
    writer.write(_SIX[0, ::4, ::4], subfiletype=1, photometric="minisblack", metadata=None,
                 resolution=(12500.0, 12500.0), resolutionunit="CENTIMETER")


def _mask(writer: Any) -> None:
    writer.write((_SIX[0] > 5).astype(np.uint8), photometric="minisblack", metadata=None,
                 extratags=[(254, 4, 1, 4, True)])


def _pyramid_level(writer: Any) -> None:
    # Reduced by 5, a step tifffile does not fold into the base image's levels.
    for frame in _SIX:
        writer.write(frame[::5, ::5], subfiletype=1, photometric="minisblack", metadata=None)


@pytest.mark.parametrize("extra, extra_first", [
    (_reduced, False), (_reduced, True), (_mask, False), (_pyramid_level, False),
], ids=["thumbnail after", "thumbnail first", "mask", "pyramid level"])
def test_a_tiff_with_a_thumbnail_mask_or_pyramid_level_opens_without_series(tmp_path, extra, extra_first):
    path = _stack_with(tmp_path / "movie.tif", extra, extra_first=extra_first)
    with tifffile.TiffFile(path) as tif:
        assert len(tif.series) > 1
    movie, _ = _load(path, axes="TYX")
    assert movie.frames.shape == (6, 20, 24)
    np.testing.assert_array_equal(movie.frames, _SIX.astype(np.float32))
    assert "_series" not in movie.meta.__dict__
    # The stack's pages say 0.2 um per pixel; the thumbnail's say 0.8.
    assert movie.calib.pixel_size_um == pytest.approx(0.2)
    assert movie.calib.pixel_size_source == "metadata"
    movie, _ = _load(path, axes="TYX", series=0)
    assert movie.frames.shape == (6, 20, 24)
    with pytest.raises(MovieAnswer, match=r"movie\.tif holds one image, so series 1 does not apply"):
        load_movie(path, axes="TYX", series=1, compute_hash=False)


def test_a_plain_stack_with_one_page_of_another_size_is_refused_as_damaged(tmp_path):
    """tifffile reads the 20 x 24 pages as one series that skips page 3, so
    frames 4 and 5 would be read as time points 3 and 4."""
    path = tmp_path / "mixed.tif"
    with tifffile.TiffWriter(path) as writer:
        for index, frame in enumerate(_SIX):
            writer.write(frame if index != 3 else frame[:, :20], photometric="minisblack", metadata=None)
    with tifffile.TiffFile(path) as tif:
        assert [[page.index for page in series.pages] for series in tif.series] == [[0, 1, 2, 4, 5], [3]]
    for series in (None, 0, 1):
        with pytest.raises(MovieAnswer, match=r"mixed\.tif: page 3 of its 6 pages \(counting from 0\) is "
                                             r"20 x 20 pixels of uint16 where the pages around it are "
                                             r"20 x 24 pixels of uint16"):
            load_movie(path, axes="TYX", series=series, compute_hash=False)
    # tifffile splits at a page of another pixel type the same way.
    path = tmp_path / "mixed-type.tif"
    with tifffile.TiffWriter(path) as writer:
        for index, frame in enumerate(_SIX):
            writer.write(frame if index != 3 else frame.astype(np.uint8), photometric="minisblack",
                         metadata=None)
    with pytest.raises(MovieAnswer, match=r"page 3 of its 6 pages \(counting from 0\) is 20 x 24 pixels "
                                         r"of uint8 where the pages around it are 20 x 24 pixels of uint16"):
        load_movie(path, axes="TYX", compute_hash=False)
    # A reduced copy between the frames is a thumbnail, not a frame.
    path = tmp_path / "thumbnail-between.tif"
    with tifffile.TiffWriter(path) as writer:
        for index, frame in enumerate(_SIX):
            writer.write(frame, photometric="minisblack", metadata=None)
            if index == 2:
                _reduced(writer)
    movie, _ = _load(path, axes="TYX")
    np.testing.assert_array_equal(movie.frames, _SIX.astype(np.float32))


def test_the_cli_judges_time_or_depth_from_the_stack_not_its_thumbnail(tmp_path):
    """A plain stack opens without series when its first page is a thumbnail;
    the time-or-depth judgment reads the same stack."""
    import argparse

    from mtrack import cli

    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[:40, :48]
    frames = np.stack([
        1000 * np.exp(-((yy - 20) ** 2 + (xx - 5 - 3 * t) ** 2) / 8) + rng.integers(0, 20, (40, 48))
        for t in range(12)
    ]).astype(np.uint16)
    judged = []
    for name, thumbnail in (("plain.tif", False), ("thumbnail-first.tif", True)):
        path = tmp_path / name
        with tifffile.TiffWriter(path) as writer:
            if thumbnail:
                writer.write(frames[0, ::4, ::4], subfiletype=1, photometric="minisblack", metadata=None)
            for frame in frames:
                writer.write(frame, photometric="minisblack", metadata=None)
        with pytest.raises(ValueError) as raised:
            load_movie(path, compute_hash=False)
        with pytest.raises(ValueError) as judgment:
            cli._plain_stack_axis(str(path), argparse.Namespace(axes=None), raised.value)
        judged.append(str(judgment.value).replace(name, "movie.tif"))
    assert "Judged from the data, the image cannot tell: every plane is in focus." in judged[0]
    assert judged[1] == judged[0]


def test_independent_full_resolution_tiff_images_still_need_series(tmp_path):
    def second_stack(writer: Any) -> None:  # another position, cropped differently
        for frame in _SIX[:, 2:] + 1:
            writer.write(frame, photometric="minisblack", metadata=None)

    def full_size_tagged_reduced(writer: Any) -> None:  # 8-bit, so tifffile keeps it apart
        for frame in _SIX + 1:
            writer.write(frame.astype(np.uint8), subfiletype=1, photometric="minisblack",
                         metadata=None)

    for extra in (second_stack, full_size_tagged_reduced):
        path = _stack_with(tmp_path / f"{extra.__name__}.tif", extra)
        with pytest.raises(MovieAnswer, match=r"holds 2 images, and mtrack opens one at a time"):
            load_movie(path, axes="TYX", compute_hash=False)
        movie, _ = _load(path, axes="TYX", series=1)
        expected = _SIX[:, 2:] + 1 if extra is second_stack else (_SIX + 1).astype(np.uint8)
        np.testing.assert_array_equal(movie.frames, expected.astype(np.float32))
    # A thumbnail beside two positions is not a third choice.
    path = tmp_path / "positions.tif"
    with tifffile.TiffWriter(path) as writer:
        for frame in _SIX:
            writer.write(frame, photometric="minisblack", metadata=None)
        _reduced(writer)
        for frame in _SIX[:, 2:] + 1:
            writer.write(frame, photometric="minisblack", metadata=None)
    with pytest.raises(MovieAnswer, match=r"positions\.tif holds 2 images") as raised:
        load_movie(path, axes="TYX", compute_hash=False)
    assert "5 x 6" not in str(raised.value)
    movie, _ = _load(path, axes="TYX", series=1)
    np.testing.assert_array_equal(movie.frames, (_SIX[:, 2:] + 1).astype(np.float32))
    assert movie.meta.__dict__["_series"] == {"index": 1, "name": None, "count": 2}


def test_a_whole_slide_file_s_thumbnail_label_and_macro_are_not_choices(tmp_path):
    """tifffile names an Aperio file's extra pictures; only the slide itself is an image."""
    from mtrack.io import _tiff_series

    path = tmp_path / "slide.tif"
    slide = np.arange(64 * 64, dtype=np.uint8).reshape(64, 64)
    with tifffile.TiffWriter(path) as writer:
        writer.write(slide, tile=(16, 16), photometric="minisblack", metadata=None,
                     description="Aperio Image Library v12.0.0\r\n64x64 |AppMag = 20|MPP = 0.5")
        writer.write(slide[::8, ::8], photometric="minisblack", metadata=None)
        # Untagged, so only its name marks the label; the macro is wider than
        # the slide, so its size cannot mark it as a reduced copy either.
        writer.write(slide[::4, ::4], photometric="minisblack", metadata=None)
        writer.write(np.zeros((32, 96), np.uint8), subfiletype=9, photometric="minisblack", metadata=None)
    with tifffile.TiffFile(path) as tif:
        assert [(series.name, int(series.keyframe.subfiletype)) for series in tif.series] == [
            ("Baseline", 0), ("Thumbnail", 0), ("Label", 0), ("Macro", 9)]
        chosen, record = _tiff_series(tif, path, None)
        assert (chosen.name, record) == ("Baseline", None)


#: (name, pixel size um, interval s, frames) of each image an OME-TIFF test writes.
_OME_IMAGES = [("A", 0.1, 5.0, 6), ("B", 0.3, 7.0, 6), ("C", 0.4, 9.0, 6), ("D", 0.5, 11.0, 6)]


def _ome_images(
    path: Path, images: list[tuple[str, float, float, int]], edit: Any = None,
    edit_root: Any = None,
) -> Path:
    """One OME-TIFF image per entry, each frame tagged with its image; ``edit``
    changes the OME-XML Image elements of the written header in place, and
    ``edit_root`` the root element."""
    import xml.etree.ElementTree as ET

    with tifffile.TiffWriter(path, ome=True) as writer:
        for p, (name, size, step, frames) in enumerate(images):
            writer.write(stack("TYX", (frames, 4, 4), p=p), photometric="minisblack",
                         metadata={"axes": "TYX", "Name": name, "PhysicalSizeX": size,
                                   "PhysicalSizeY": size, "TimeIncrement": step})
    if edit is not None or edit_root is not None:
        with tifffile.TiffFile(path, mode="r+b") as tif:
            root = ET.fromstring(tif.ome_metadata)
            namespace = root.tag.split("}")[0] + "}"
            if edit is not None:
                edit(root.findall(f"{namespace}Image"), namespace)
            if edit_root is not None:
                edit_root(root)
            ET.register_namespace("", namespace[1:-1])
            text = ET.tostring(root, encoding="unicode")
            tif.pages[0].tags["ImageDescription"].overwrite(text.encode("ascii", "xmlcharrefreplace"))
    return path


def _without_planes(index: int) -> Any:
    """Make image ``index`` metadata only: its Pixels name no TIFF pages."""
    def edit(images: list[Any], namespace: str) -> None:
        pixels = images[index].find(f"{namespace}Pixels")
        for data in pixels.findall(f"{namespace}TiffData"):
            pixels.remove(data)
    return edit


@pytest.mark.parametrize("metadata_only, frames", [
    (0, (6, 6, 6, 6)), (1, (6, 6, 6, 6)), (0, (5, 6, 7, 8)), (2, (5, 6, 7, 8)),
], ids=["first, equal shapes", "middle, equal shapes", "first, other shapes", "middle, other shapes"])
def test_each_ome_tiff_image_takes_its_own_calibration(tmp_path, metadata_only, frames):
    """tifffile skips an OME Image with no planes, so series n is not Image n."""
    images = [(name, size, step, n) for (name, size, step, _), n in zip(_OME_IMAGES, frames)]
    path = _ome_images(tmp_path / "positions.ome.tif", images, _without_planes(metadata_only))
    readable = [p for p in range(4) if p != metadata_only]
    with tifffile.TiffFile(path) as tif:
        assert [series.name for series in tif.series] == [images[p][0] for p in readable]
    for choice, p in enumerate(readable):
        name, size, step, n = images[p]
        movie, caught = _load(path, series=choice)
        np.testing.assert_array_equal(movie.frames, stack("TYX", (n, 4, 4), p=p).astype(np.float32))
        assert (movie.calib.pixel_size_um, movie.calib.frame_interval_s) == (size, step), name
        assert movie.calib.source == "metadata"
        assert not any("OME-XML" in text for text in caught)


def test_a_one_image_ome_tiff_with_a_metadata_only_image_takes_its_own_calibration(tmp_path):
    path = _ome_images(tmp_path / "one.ome.tif", _OME_IMAGES[:2], _without_planes(0))
    with tifffile.TiffFile(path) as tif:
        assert len(tif.series) == 1
    movie, _ = _load(path)
    np.testing.assert_array_equal(movie.frames, stack("TYX", (6, 4, 4), p=1).astype(np.float32))
    assert (movie.calib.pixel_size_um, movie.calib.frame_interval_s) == (0.3, 7.0)
    assert "_series" not in movie.meta.__dict__


def test_an_ome_tiff_whose_images_claim_the_same_pages_gives_no_calibration(tmp_path):
    def same_pages(images: list[Any], namespace: str) -> None:
        for image in images[:2]:
            for data in image.find(f"{namespace}Pixels").findall(f"{namespace}TiffData"):
                data.set("IFD", "0")
                data.set("PlaneCount", "6")

    path = _ome_images(tmp_path / "claims.ome.tif", _OME_IMAGES, same_pages)
    movie, caught = _load(path, series=0)
    assert movie.calib.source == "assumed"
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.calib.frame_interval_source == "assumed"
    assert any("claims.ome.tif: its OME-XML header does not say which of its 4 images holds "
               "the planes being loaded" in text for text in caught)
    # Images the header does tell apart keep their own values.
    third, _ = _load(path, series=2)
    assert (third.calib.pixel_size_um, third.calib.frame_interval_s) == (0.4, 9.0)


def test_imagej_metadata_does_not_calibrate_an_image_the_ome_header_cannot_identify(
    tmp_path, monkeypatch
):
    """ImageJ values describe the file, so they cannot stand in for the withheld image's own."""
    def same_pages(images: list[Any], namespace: str) -> None:
        for image in images[:2]:
            for data in image.find(f"{namespace}Pixels").findall(f"{namespace}TiffData"):
                data.set("IFD", "0")
                data.set("PlaneCount", "6")

    path = _ome_images(tmp_path / "claims.ome.tif", _OME_IMAGES, same_pages)
    # tifffile writes no file that is both OME and ImageJ, so the ImageJ side is given here.
    monkeypatch.setattr(tifffile.TiffFile, "is_imagej", property(lambda self: True), raising=False)
    monkeypatch.setattr(tifffile.TiffFile, "imagej_metadata",
                        property(lambda self: {"finterval": 3.0}))
    movie, caught = _load(path, series=0)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.calib.pixel_size_source == "assumed"
    assert any("its OME-XML header does not say which of its 4 images" in text for text in caught)
    # An image the header does identify still takes the ImageJ values, which win over OME.
    third, _ = _load(path, series=2)
    assert third.calib.frame_interval_s == 3.0


def test_an_ome_tiff_that_names_another_file_is_still_refused(tmp_path):
    import xml.etree.ElementTree as ET

    def elsewhere(images: list[Any], namespace: str) -> None:
        data = images[1].find(f"{namespace}Pixels").find(f"{namespace}TiffData")
        uuid = ET.SubElement(data, f"{namespace}UUID", FileName="other.ome.tif")
        uuid.text = "urn:uuid:00000000-0000-0000-0000-000000000001"

    path = _ome_images(tmp_path / "split.ome.tif", _OME_IMAGES[:2], elsewhere)
    with pytest.raises(ValueError, match=r"split\.ome\.tif: its metadata says some planes are stored "
                                         r"in other files \('other\.ome\.tif'\)"):
        load_movie(path, series=0, compute_hash=False)


def _calibrations(path: Path, n_images: int) -> list[tuple[float, float]]:
    """Each image's pixel size and frame interval, failing on the warning
    that the header does not identify the image."""
    found = []
    for choice in range(n_images):
        movie, caught = _load(path, series=choice)
        np.testing.assert_array_equal(movie.frames, stack("TYX", (6, 4, 4), p=choice).astype(np.float32))
        assert not any("OME-XML" in text for text in caught), caught
        found.append((movie.calib.pixel_size_um, movie.calib.frame_interval_s))
    return found


def test_an_ome_tiff_renamed_after_writing_gives_each_image_its_own_calibration(tmp_path):
    """Image A names its pages by a UUID beside the file's new name, image B by
    the same UUID beside its old name; both name pages of this file."""
    import xml.etree.ElementTree as ET

    uuid = "urn:uuid:11111111-1111-1111-1111-111111111111"

    def renamed(images: list[Any], namespace: str) -> None:
        first = images[0].find(f"{namespace}Pixels").find(f"{namespace}TiffData")
        for key in list(first.attrib):  # bare: every page from the first, as tifffile reads it
            del first.attrib[key]
        ET.SubElement(first, f"{namespace}UUID", FileName="renamed.ome.tif").text = uuid
        second = images[1].find(f"{namespace}Pixels").find(f"{namespace}TiffData")
        ET.SubElement(second, f"{namespace}UUID", FileName="old_name.ome.tif").text = uuid

    path = _ome_images(tmp_path / "renamed.ome.tif", _OME_IMAGES[:2], renamed,
                       edit_root=lambda root: root.attrib.pop("UUID", None))
    with tifffile.TiffFile(path) as tif:
        assert [[page.index for page in series.pages] for series in tif.series] == [
            list(range(6)), list(range(6, 12))]
    # Written as A: 0.1 um, 5 s; B: 0.3 um, 7 s.
    assert _calibrations(path, 2) == [(0.1, 5.0), (0.3, 7.0)]


@pytest.mark.parametrize("claim", [{}, {"IFD": "0", "PlaneCount": "12"}], ids=["bare", "oversized"])
def test_an_ome_image_that_claims_more_pages_than_it_has_takes_only_its_own(tmp_path, claim):
    """tifffile gives an Image at most its own SizeZ x SizeC x SizeT pages, so
    image A's claim on B's and C's pages leaves them theirs."""
    def claims(images: list[Any], namespace: str) -> None:
        data = images[0].find(f"{namespace}Pixels").find(f"{namespace}TiffData")
        for key in list(data.attrib):
            del data.attrib[key]
        for key, value in claim.items():
            data.set(key, value)

    path = _ome_images(tmp_path / "claims.ome.tif", _OME_IMAGES[:3], claims)
    assert _calibrations(path, 3) == [(0.1, 5.0), (0.3, 7.0), (0.4, 9.0)]


def test_a_single_image_ome_tiff_calibrates_as_before(tmp_path):
    from mtrack.io import _ome_image_for_series

    path = _ome_tiff(tmp_path / "single.ome.tif", stack("TZCYX", (4, 2, 3, 4, 4)), "TZCYX",
                     x_um=0.2, y_um=0.2, increment_s=0.5,
                     delta_t=[0.5 * t + 0.02 * z + 0.003 * c
                              for t in range(4) for z in range(2) for c in range(3)])
    with tifffile.TiffFile(path) as tif:
        series = tif.series[0]
        assert _ome_image_for_series(tif, series, path, series.axes, series.shape, several=False) == {}
    movie, caught = _load(path, channel=1, z=1)
    # The values the file was written with: 0.2 um pixels, planes 0.5 s apart.
    assert (movie.calib.pixel_size_um, movie.calib.pixel_size_source) == (0.2, "metadata")
    assert movie.calib.frame_interval_s == pytest.approx(0.5)
    assert movie.calib.frame_interval_source == "metadata"
    verification = movie.meta.__dict__["_frame_interval_verification"]
    assert verification["status"] == "nominal_verified_by_delta_t"
    assert verification["delta_t_interval_s"] == pytest.approx(0.5)
    assert not any("OME-XML" in text for text in caught)



def test_a_truncated_nd2_is_refused_instead_of_read_as_zeros(monkeypatch, tmp_path):
    spec = ND2Spec(sizes={"T": 2, "Y": 64, "X": 64})
    path = _nd2(monkeypatch, tmp_path, spec)
    data = path.read_bytes()
    path.write_bytes(data[:8192 + 4096 + 100])  # frame 1's pixels are cut short
    with pytest.raises(MovieAnswer, match=r"movie\.nd2 is truncated: frame 1 ends past the end of the file"):
        load_movie(path, compute_hash=False)


def test_a_table_takes_two_images_of_one_file_as_two_movies(tmp_path):
    """The two images share the file's sha256; they are different acquisitions."""
    from mtrack.cli import track
    from mtrack.io import write_result
    from mtrack.table import stats_table

    path = tmp_path / "positions.ome.tif"
    with tifffile.TiffWriter(path, ome=True) as writer:
        for p in (0, 1):  # same shape and frames: only the image index tells them apart
            writer.write(stack("TYX", (6, 4, 4), p=p), photometric="minisblack",
                         metadata={"axes": "TYX", "Name": f"Position {p + 1}"})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for index in (0, 1):
            write_result(track(str(path), series=index), tmp_path / f"image{index}.json")
        document = stats_table([str(tmp_path / "image0.json"), str(tmp_path / "image1.json")])
    assert len(document["movies"]) == 2



def test_czi_one_frame_selection_keeps_its_time_axis(monkeypatch, tmp_path):
    """czifile squeezes a one-frame selection; the loader restores the axis."""
    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TCYX", (3, 2, 4, 5))
    path = _czi(monkeypatch, tmp_path, CZISpec([scene]))
    movie, _ = _load(path, channel=1, frame_range=(2, 3))
    assert movie.frames.shape == (1, 4, 5)
    np.testing.assert_array_equal(movie.frames[0], plane(2, 0, 1, 0, (4, 5)))


@pytest.mark.parametrize(
    "times, expected",
    [([0.0, 2.0, 4.0, 6.0], 2.0), ([0.0, 2.0, 12.0, 14.0], None), ([0.0, 2.0], None)],
    ids=["regular", "pause", "incomplete"],
)
def test_microscope_channel_without_stamps_is_judged_on_a_stamped_channel(times, expected):
    """Stamps on channel 0 only: channel 1 takes the declared interval only when they verify it."""
    from mtrack._microscope import Calibration

    calib = Calibration(
        nominal_interval_s=2.0,
        stamps_per="plane",
        stamps={(0, 0, t): value for t, value in enumerate(times)},
        interval_field="experiment TimeLoop periodMs and frame_metadata channels[].time.relativeTimeMs",
    )
    from mtrack import io as io_module

    found, _ = io_module._microscope_calibration(
        calib, "TCYX", "TCYX", (4, 2, 5, 5), 1, "max",
        [slice(None), 1, slice(None), slice(None)],
    )
    assert found.get("frame_interval_s") == expected
    status = found["frame_interval_verification"]["status"]
    assert status == ("nominal_verified_by_neighbour_delta_t" if expected else "conflict")


# --------------------------------------------------------------------------
# incomplete stamps: a declared interval stands alone only without stamps
# --------------------------------------------------------------------------


def _one_missing(t: int, value: float):
    """Stamps every 2 s, except none for time point 2."""
    return None if t == 2 else value


def _raise_at_t2(t, z, c, p):
    if t == 2:
        raise KeyError("no time for this frame")
    return 2000.0 * t


@pytest.mark.parametrize("fmt", ["nd2", "lsm", "czi-subblock", "czi-attachment", "lif"])
def test_incomplete_stamps_withhold_the_declared_interval_too(monkeypatch, tmp_path, fmt):
    """One stamp missing: no interval from the file, and the warning says the stamps are incomplete."""
    from _fake_readers import CZIScene, CZISpec, LIFImageSpec, LSMSpec

    if fmt == "nd2":
        # A loop set to 1 ms beside 2 s stamps: the declaration alone is wrong 2000-fold.
        path = _nd2(monkeypatch, tmp_path, ND2Spec(sizes={"T": 4, "Y": 4, "X": 4}, period_ms=1.0,
                                                   times_ms=_raise_at_t2))
    elif fmt == "lsm":
        path = _lsm(monkeypatch, tmp_path, LSMSpec(axes="TYX", shape=(4, 5, 5), time_interval=2.0,
                                                   time_stamps=[0.0, 2.0, 4.0]))
    elif fmt == "czi-subblock":
        scene = CZIScene("TYX", (4, 4, 5), t_scale_s=2.0,
                         plane_times_s=lambda c, z, t: _one_missing(t, 2.0 * t))
        path = _czi(monkeypatch, tmp_path, CZISpec([scene]))
    elif fmt == "czi-attachment":
        scene = CZIScene("TYX", (4, 4, 5), t_scale_s=2.0)
        path = _czi(monkeypatch, tmp_path, CZISpec([scene], attachment_s=[0.0, 2.0, 4.0]))
    else:
        image = LIFImageSpec("TYX", (4, 4, 5), t_length_s=6.0,
                             plane_times_s=lambda c, z, t: _one_missing(t, 2.0 * t))
        path = _lif(monkeypatch, tmp_path, [image])
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed", caught
    assert any("time stamps are incomplete" in text and "Pass frame_interval_s" in text
               for text in caught), caught
    assert movie.meta._metadata_fields["frame_interval"] is None


def _channel_0_only(t, z, c, p):
    """Channel 0 stamped every 2 s; channel 1 carries no time on any frame."""
    return 2000.0 * t if c == 0 else None


def test_an_nd2_whose_stamps_all_lack_one_channel_withholds_the_declared_period(monkeypatch, tmp_path):
    """Stamps seen on every frame of channel 0 and on none of channel 1: the 1 ms loop is not used alone."""
    path = _nd2(monkeypatch, tmp_path, ND2Spec(sizes={"T": 4, "C": 2, "Y": 4, "X": 4}, period_ms=1.0,
                                               times_ms=_channel_0_only))
    movie, caught = _load(path, channel=0)
    assert movie.calib.frame_interval_source == "assumed", caught
    assert any("time stamps are incomplete" in text for text in caught), caught


def test_an_nd2_without_any_frame_stamp_keeps_its_declared_period(monkeypatch, tmp_path):
    """No per-frame times at all: the declared loop period stands alone."""
    path = _nd2(monkeypatch, tmp_path, ND2Spec(sizes={"T": 4, "C": 2, "Y": 4, "X": 4}, period_ms=2000.0))
    movie, _ = _load(path, channel=0)
    assert movie.calib.frame_interval_s == 2.0
    assert movie.calib.frame_interval_source == "metadata"


@pytest.mark.parametrize("failing_t", [0, 2])
def test_a_czi_subblock_that_cannot_be_read_withholds_the_declared_interval(monkeypatch, tmp_path, failing_t):
    """A subblock whose time cannot be read, before or after another gave one: no interval from the file."""
    from _fake_readers import CZIScene, CZISpec

    def times(c, z, t):
        if t == failing_t:
            raise OSError("subblock segment is damaged")
        return 2.0 * t

    scene = CZIScene("TYX", (4, 4, 5), t_scale_s=1e-3, plane_times_s=times)
    path = _czi(monkeypatch, tmp_path, CZISpec([scene]))
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed", caught
    assert any("could not be read" in text for text in caught), caught


def test_a_czi_subblock_time_that_is_not_a_date_withholds_the_declared_interval(monkeypatch, tmp_path):
    """One acquisition time that does not convert to a date: no interval from the file."""
    import types

    from _fake_readers import CZIScene, CZISpec

    scene = CZIScene("TYX", (4, 4, 5), t_scale_s=1e-3, plane_times_s=lambda c, z, t: 2.0 * t)
    path = _czi(monkeypatch, tmp_path, CZISpec([scene]))
    entry_type = type(sys.modules["czifile"].CziFile(path).scenes[0].directory_entries[0])
    real_read = entry_type.read_segment_data

    def read_segment_data(self, czi):
        if self._where.get("T") == 3:
            return types.SimpleNamespace(datetime="not a date")
        return real_read(self, czi)

    monkeypatch.setattr(entry_type, "read_segment_data", read_segment_data)
    movie, caught = _load(path)
    assert movie.calib.frame_interval_source == "assumed", caught
    assert any("could not be read" in text for text in caught), caught


def test_lsm_records_only_the_interval_field_it_used(monkeypatch, tmp_path):
    from _fake_readers import LSMSpec

    path = _lsm(monkeypatch, tmp_path, LSMSpec(axes="TYX", shape=(4, 5, 5), time_interval=2.0))
    movie, _ = _load(path)
    assert movie.calib.frame_interval_s == 2.0
    assert movie.meta._metadata_fields["frame_interval"] == "CZ_LSMINFO TimeIntervall"


def test_a_plane_gallery_counts_the_planes_of_a_microscope_file(monkeypatch, tmp_path):
    """z_planes and channels galleries count planes through the loader's description of the image."""
    from mtrack import gallery

    path = _nd2(monkeypatch, tmp_path, ND2Spec(sizes={"T": 3, "Z": 4, "C": 2, "Y": 4, "X": 4}))
    assert gallery._axis_count(path, "Z", None) == 4
    assert gallery._axis_count(path, "C", None) == 2
    several = _nd2(monkeypatch, tmp_path, ND2Spec(sizes={"P": 2, "T": 3, "Z": 5, "Y": 4, "X": 4}),
                   name="points.nd2")
    with pytest.raises(MovieAnswer, match="points.nd2 holds 2 images"):
        gallery._axis_count(several, "Z", None)
    assert gallery._axis_count(several, "Z", None, "index:1") == 5

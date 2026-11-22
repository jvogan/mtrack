"""Tests for mtrack.io: loading, calibration discovery, and serialisation."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import warnings
from copy import deepcopy
from pathlib import Path

import numpy as np
import pandas as pd
import tifffile
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from _synthetic import detections_from_truth, moving_spots_movie  # noqa: E402

from mtrack import io as io_module  # noqa: E402
from mtrack.io import (  # noqa: E402
    MAX_PIXEL_SIZE_UM,
    MIN_PIXEL_SIZE_UM,
    MTRACK_VERSION,
    POINTS_CSV_COLUMNS,
    TRACKMATE_CSV_COLUMNS,
    TRACKS_CSV_COLUMNS,
    TRACKS_CSV_HEADER,
    _length_to_um,
    _document_result_identity,
    _plausible_pixel_size_um,
    _time_to_s,
    load_movie,
    read_result,
    result_identity,
    sha256_file,
    to_ctc,
    to_napari,
    to_trackmate_csv,
    write_csv,
    write_result,
)
from mtrack.link import link, track_statistics  # noqa: E402
from mtrack.types import (  # noqa: E402
    SCHEMA_RESULT,
    Calibration,
    Movie,
    Result,
    SourceMeta,
)

PX, DT = 0.107, 2.0


@pytest.mark.parametrize(
    "frames",
    [
        np.full((2, 8, 8), np.nan, dtype=np.float32),
        np.full((2, 8, 8), np.inf, dtype=np.float32),
        np.empty((0, 8, 8), dtype=np.float32),
    ],
    ids=("nan", "infinity", "empty-time-axis"),
)
def test_movie_rejects_pixels_that_cannot_be_analysed(frames):
    """Invalid pixels must not silently become a scientifically empty result."""
    with pytest.raises(ValueError, match="finite|greater than zero"):
        Movie(frames)


def _tmpdir() -> str:
    return tempfile.mkdtemp(prefix="mtrack_io_")


def _stack(n=6, h=16, w=20, dtype=np.uint16) -> np.ndarray:
    rng = np.random.default_rng(0)
    return (rng.random((n, h, w)) * 1000).astype(dtype)


def _written_resolution_rel_error(pixels_per_unit: float) -> float:
    """Worst-case relative error of a resolution float written by ``tifffile``.

    TIFF stores X/YResolution as a rational of two uint32s. tifffile 2023.7.10
    (the supported floor in ``.github/python-minimum-constraints.txt``) takes
    the float's exact binary fraction and, when a term overflows, scales both
    terms so the larger one is 2**32 - 1 and rounds the smaller to an integer.
    The rounding is at most 0.5 in that smaller term, which is
    ``(2**32 - 1) / max(v, 1/v)``. Newer tifffile uses ``limit_denominator``
    and stores ``1e4 / 0.107`` exactly as 10000000/107, so the error is zero
    there. Measured at the floor: 1e4/0.107 px/cm is stored as
    4294967295/45956 (0.10699965 um, 3.3e-6 relative, bound 1.09e-5), and
    1/107 px/nm as 40139881/4294967295 (6.5e-9 relative, bound 1.25e-8).
    """
    return 0.5 * max(pixels_per_unit, 1.0 / pixels_per_unit) / 0xFFFFFFFF


# --------------------------------------------------------------------------
# unit conversion
# --------------------------------------------------------------------------


def test_length_unit_conversion():
    """Every spelling of micron ImageJ emits must map to 1.0 µm."""
    for unit in ("um", "µm", "µm", "μm", "micron", "microns",
                 "micrometer", "MICRON", " um "):
        assert _length_to_um(1.0, unit) == 1.0, unit
    assert _length_to_um(107.0, "nm") == 0.107
    assert abs(_length_to_um(1.0, "mm") - 1000.0) < 1e-9
    assert abs(_length_to_um(1.0, "cm") - 10000.0) < 1e-9
    # Non-physical or unknown units must return None, never a guess.
    for unit in (None, "", "pixel", "pixels", "px", "none", "furlong", "a.u."):
        assert _length_to_um(1.0, unit) is None, unit
    # `inch` is ImageJ's default when no calibration was ever set, so on a
    # fluorescence stack it means "uncalibrated", not "calibrated in inches".
    # Converting it turned a missing measurement into a confident wrong one: a
    # real deposited EB3 stack carries unit=inch with a spacing that converts
    # to 84.67 µm/px, ~2000x its true 43 nm.
    for unit in ("inch", "inches", "in", "INCH"):
        assert _length_to_um(1.0, unit) is None, unit


def test_implausible_pixel_size_is_refused():
    """A parsed pixel size outside light-microscopy range is not a measurement.

    The backstop for what a unit table cannot catch — a resolution tag holding
    a byte offset, a rational parsed upside-down. Carrying such a value would
    scale every distance and speed in the result by the same wrong factor,
    while `calibration_source` claimed it came from the file.
    """
    from mtrack.io import _plausible_pixel_size_um as gate

    for good in (0.043, 0.107, 0.065, 1.0, 6.5):
        assert gate(good) == good, good
    for bad in (None, 0.0, -0.107, 84.666667, 25400.0, float("inf"), float("nan")):
        assert gate(bad) is None, bad


def test_time_unit_conversion():
    assert _time_to_s(2.0, "s") == 2.0
    assert _time_to_s(2.0, "") == 2.0            # OME defaults to seconds
    assert abs(_time_to_s(500.0, "ms") - 0.5) < 1e-12
    assert abs(_time_to_s(2.0, "min") - 120.0) < 1e-12
    assert abs(_time_to_s(1.0, "h") - 3600.0) < 1e-12
    assert _time_to_s(1.0, "parsec") is None


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------


def test_load_imagej_tiff_metadata():
    """Pixel size from XResolution + unit, frame interval from finterval."""
    d = _tmpdir()
    path = os.path.join(d, "ij.tif")
    arr = _stack()
    tifffile.imwrite(
        path, arr, imagej=True, resolution=(1 / PX, 1 / PX),
        metadata={"axes": "TYX", "finterval": DT, "unit": "um"},
    )
    movie = load_movie(path)
    assert movie.frames.shape == arr.shape
    assert movie.frames.dtype == np.float32
    assert abs(movie.calib.pixel_size_um - PX) < 1e-6
    assert movie.calib.frame_interval_s == DT
    assert movie.calib.source == "metadata"
    assert movie.meta.dtype == "uint16"          # source dtype, not float32
    assert movie.meta.filename == "ij.tif"
    assert movie.meta.sha256 == sha256_file(path)
    assert movie.meta.n_frames == arr.shape[0]
    assert movie.meta.height_px == arr.shape[1]
    assert movie.meta.width_px == arr.shape[2]
    # Pixel values must survive the float32 conversion exactly.
    assert np.array_equal(movie.frames, arr.astype(np.float32))


def test_load_imagej_nanometre_units():
    """A nm pixel size must be converted, not taken at face value."""
    d = _tmpdir()
    path = os.path.join(d, "nm.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(1 / 107.0, 1 / 107.0),
        metadata={"axes": "TYX", "finterval": 0.5, "unit": "nm"},
    )
    movie = load_movie(path)
    # The old 1e-9 absolute bound sat below what the tifffile floor can store
    # for 1/107 px/nm (1.33e-9 at 0.107 um) and passed only because this value
    # happens to round to 7.0e-10. The tolerance is the writer's bound instead.
    assert movie.calib.pixel_size_um == pytest.approx(
        0.107, rel=_written_resolution_rel_error(1 / 107.0)
    ), movie.calib
    assert movie.calib.frame_interval_s == 0.5


def test_imagej_fps_is_playback_speed_not_an_interval(tmp_path):
    """ImageJ's ``fps`` is the animation speed, so it never calibrates time.

    It was once inverted into a frame interval, which disagreed with the video
    loader (container frame rates are ignored there for the same reason) and
    reported a playback setting as an acquisition measurement.
    """
    path = tmp_path / "fps.tif"
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(1 / PX, 1 / PX),
        metadata={"axes": "TYX", "fps": 4.0, "unit": "um"},
    )
    with pytest.warns(UserWarning, match=r"fps=4\.0.*Pass frame_interval_s"):
        movie = load_movie(path)
    assert movie.calib.frame_interval_source == "assumed", movie.calib
    assert movie.calib.source == "assumed"
    assert movie.calib.frame_interval_s == Calibration().frame_interval_s
    # The spatial axis is independent and stays calibrated.
    assert movie.calib.pixel_size_source == "metadata"

    # A caller-supplied interval resolves it, without the metadata warning.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        supplied = load_movie(path, frame_interval_s=2.0)
    assert not [w for w in caught if "fps" in str(w.message)]
    assert supplied.calib.frame_interval_s == 2.0
    assert supplied.calib.frame_interval_source == "user"

    # With finterval present, fps is simply ignored.
    both = tmp_path / "both.tif"
    tifffile.imwrite(
        both, _stack(), imagej=True, resolution=(1 / PX, 1 / PX),
        metadata={"axes": "TYX", "fps": 7.0, "finterval": DT, "unit": "um"},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(both)
    assert movie.calib.frame_interval_s == DT
    assert movie.calib.source == "metadata"
    assert not caught, [str(w.message) for w in caught]


@pytest.mark.parametrize(
    ("finterval", "tunit", "expected_s"),
    [
        (2000, "ms", 2.0),
        (500, "msec", 0.5),
        (0.0333, "min", 0.0333 * 60.0),
        (0.5, "hour", 1800.0),
        (2.0, "sec", 2.0),
        (2.0, "s", 2.0),
        (2.0, "seconds", 2.0),
    ],
)
def test_imagej_finterval_is_read_in_its_tunit(tmp_path, finterval, tunit, expected_s):
    """``finterval`` is in ``tunit``; reading it as seconds scaled every rate.

    ``finterval=2000, tunit=ms`` loaded as a 2000 s interval and
    ``finterval=0.0333, tunit=min`` as 0.0333 s, while the provenance said
    "metadata".
    """
    path = tmp_path / "tunit.tif"
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(1 / PX, 1 / PX),
        metadata={"axes": "TYX", "finterval": finterval, "tunit": tunit, "unit": "um"},
    )
    with tifffile.TiffFile(path) as tif:
        assert tif.imagej_metadata["tunit"] == tunit  # the fixture carries it
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert movie.calib.frame_interval_s == pytest.approx(expected_s, rel=1e-12)
    assert movie.calib.frame_interval_source == "metadata"
    assert not caught, [str(w.message) for w in caught]


@pytest.mark.parametrize("tunit", ["frame", "fortnight", "a.u."])
def test_imagej_unrecognised_tunit_withholds_the_interval(tmp_path, tunit):
    path = tmp_path / "odd_tunit.tif"
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(1 / PX, 1 / PX),
        metadata={"axes": "TYX", "finterval": 3.0, "tunit": tunit, "unit": "um"},
    )
    with pytest.warns(UserWarning, match=r"tunit=.*does not recognise.*frame_interval_s"):
        movie = load_movie(path)
    assert movie.calib.frame_interval_source == "assumed", movie.calib
    assert movie.calib.pixel_size_source == "metadata"
    assert movie.calib.frame_interval_s == Calibration().frame_interval_s


def test_imagej_yunit_scales_the_y_resolution(tmp_path):
    """``YResolution`` is pixels per ``yunit`` when ImageJ writes one.

    Read in X's unit, a Y scale of 130 nm became 130 µm, failed the
    plausibility gate, and X was adopted for both axes: real 2:1 anisotropy
    reported as square 65 nm pixels with ``calibration_source="metadata"``.
    """
    aniso = tmp_path / "aniso_yunit.tif"
    tifffile.imwrite(
        aniso, _stack(), imagej=True, resolution=(1.0 / 0.065, 1.0 / 130.0),
        metadata={"axes": "TYX", "finterval": DT, "unit": "um", "yunit": "nm"},
    )
    with pytest.warns(UserWarning, match="non-square pixels"):
        movie = load_movie(aniso)
    # Resampled to square 65 nm pixels: Y (130 nm) interpolated 2x.
    assert movie.calib.pixel_size_um == pytest.approx(0.065), movie.calib
    assert movie.meta._pixel_resample["factor"] == pytest.approx(2.0)
    assert movie.calib.frame_interval_source == "metadata"

    square = tmp_path / "square_yunit.tif"
    tifffile.imwrite(
        square, _stack(), imagej=True, resolution=(1.0 / 0.107, 1.0 / 107.0),
        metadata={"axes": "TYX", "finterval": DT, "unit": "um", "yunit": "nm"},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(square)
    assert movie.calib.pixel_size_um == pytest.approx(0.107, rel=1e-6)
    assert movie.calib.source == "metadata"
    assert not caught, [str(w.message) for w in caught]


def test_imagej_zunit_scales_the_slice_spacing():
    """``spacing`` is in ``zunit`` when present, else in ``unit``.

    Read in X's unit, a real 200 nm Z step looked like 200 µm and the volume
    was refused as ambiguous, while a 5 nm "step" looked like a believable
    5 µm section and was projected away as depth.
    """
    resolve = io_module._resolve_time_axis
    shape = (6, 8, 9)
    real_step = {"slices": 6, "spacing": 200.0, "unit": "micron", "zunit": "nm"}
    assert resolve("ZYX", shape, real_step) == ("ZYX", None)
    with pytest.raises(ValueError, match="ambiguous ImageJ axis interpretation"):
        resolve("ZYX", shape, {"slices": 6, "spacing": 5.0, "unit": "micron", "zunit": "nm"})
    # Without zunit, the spacing is in the lateral unit, as before.
    assert resolve("ZYX", shape, {"slices": 6, "spacing": 0.2, "unit": "micron"}) == ("ZYX", None)


@pytest.mark.parametrize(
    ("unit", "pixels_per_unit", "expected_um"),
    [
        ("um", 1 / 0.107, 0.107),
        ("micron", 1 / 0.107, 0.107),
        ("\\u00B5m", 1 / 0.065, 0.065),  # how ImageJ 1.54p writes µm
        ("nm", 1 / 107.0, 0.107),
    ],
)
def test_well_formed_imagej_calibration_still_round_trips(
    tmp_path, unit, pixels_per_unit, expected_um
):
    """The conventions that already worked must keep working, silently."""
    path = tmp_path / "ij.tif"
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(pixels_per_unit, pixels_per_unit),
        metadata={"axes": "TYX", "finterval": 1.5, "unit": unit},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert movie.calib.pixel_size_um == pytest.approx(expected_um, rel=1e-6)
    assert movie.calib.frame_interval_s == 1.5
    assert movie.calib.source == "metadata"
    assert not caught, [str(w.message) for w in caught]


@pytest.mark.parametrize(
    ("size", "size_unit", "increment", "increment_unit", "expected_um", "expected_s"),
    [
        (0.065, "µm", 1.5, "s", 0.065, 1.5),
        (65.0, "nm", 1500.0, "ms", 0.065, 1.5),
        (0.107, "µm", 0.05, "min", 0.107, 3.0),
    ],
)
def test_well_formed_ome_calibration_still_round_trips(
    tmp_path, size, size_unit, increment, increment_unit, expected_um, expected_s
):
    path = tmp_path / "x.ome.tif"
    tifffile.imwrite(
        path, _stack()[:, None], ome=True,
        metadata={
            "axes": "TCYX",
            "PhysicalSizeX": size, "PhysicalSizeXUnit": size_unit,
            "PhysicalSizeY": size, "PhysicalSizeYUnit": size_unit,
            "TimeIncrement": increment, "TimeIncrementUnit": increment_unit,
        },
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert movie.calib.pixel_size_um == pytest.approx(expected_um, rel=1e-9)
    assert movie.calib.frame_interval_s == pytest.approx(expected_s, rel=1e-9)
    assert movie.calib.source == "metadata"
    assert not caught, [str(w.message) for w in caught]


def test_plain_tiff_resolution_unit_cm_still_round_trips(tmp_path):
    """A plain TIFF with ResolutionUnit=cm and no ImageJ header."""
    path = tmp_path / "plain_cm.tif"
    tifffile.imwrite(
        path, _stack(), resolution=(1e4 / 0.107, 1e4 / 0.107), resolutionunit="CENTIMETER",
    )
    movie = load_movie(path, axes="TYX", frame_interval_s=DT)
    # 93458 px/cm leaves only a ~46000 denominator at the tifffile floor, so the
    # stored value itself is 0.107 to within 1.09e-5 relative (see the helper).
    # That still separates cm from every other unit by four orders of magnitude.
    assert movie.calib.pixel_size_um == pytest.approx(
        0.107, rel=_written_resolution_rel_error(1e4 / 0.107)
    )
    assert movie.calib.pixel_size_source == "metadata"


def test_load_ome_tiff_metadata():
    d = _tmpdir()
    path = os.path.join(d, "x.ome.tif")
    arr = _stack()
    tifffile.imwrite(
        path, arr[:, None], ome=True,
        metadata={
            "axes": "TCYX",
            "PhysicalSizeX": 0.065, "PhysicalSizeXUnit": "µm",
            "PhysicalSizeY": 0.065, "PhysicalSizeYUnit": "µm",
            "TimeIncrement": 1.5, "TimeIncrementUnit": "s",
        },
    )
    movie = load_movie(path)
    assert abs(movie.calib.pixel_size_um - 0.065) < 1e-9, movie.calib
    assert abs(movie.calib.frame_interval_s - 1.5) < 1e-9
    assert movie.calib.source == "metadata"
    assert movie.frames.shape == arr.shape


def test_ome_xml_with_doctype_is_refused():
    """A DTD in an OME header is rejected rather than expanded.

    Guards against a billion-laughs entity expansion in an untrusted movie file.
    Valid OME-XML is XSD-based and never declares a DOCTYPE.
    """
    from mtrack.io import _calib_from_ome

    hostile = (
        '<!DOCTYPE OME [<!ENTITY a "aaaaaaaaaa">]>'
        '<OME><Image><Pixels PhysicalSizeX="0.1" TimeIncrement="1"/></Image></OME>'
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        found = _calib_from_ome(hostile)
    assert found == {}, found
    assert any("DTD" in str(w.message) for w in caught), [str(w.message) for w in caught]

    # The same document without the DTD parses fine.
    benign = '<OME><Image><Pixels PhysicalSizeX="0.1" TimeIncrement="1"/></Image></OME>'
    assert _calib_from_ome(benign)["pixel_size_um"] == 0.1


def test_frame_count_comes_from_the_series_not_the_page_count():
    """Regression guard for the MetaMorph single-IFD trap.

    A MetaMorph ``.stk`` stores every plane in **one IFD**, so a loader that
    walks the IFD chain reports 1 frame and silently discards the movie. The
    same mistake shows up on any file where page count and frame count differ,
    which a two-channel hyperstack reproduces without needing a licensed
    fixture: 4 time points x 2 channels is 8 pages but 4 frames.

    Never "optimise" this into ``len(tif.pages)``.
    """
    d = _tmpdir()
    path = os.path.join(d, "hyper.tif")
    arr = (np.random.default_rng(0).random((4, 2, 12, 14)) * 1000).astype(np.uint16)
    tifffile.imwrite(path, arr, imagej=True, metadata={"axes": "TCYX"})

    with tifffile.TiffFile(path) as tif:
        n_pages = len(tif.pages)
        series_frames = tif.series[0].shape[0]
    assert n_pages != series_frames, "this fixture must exercise the difference"

    movie = load_movie(path, channel=0)
    assert movie.n_frames == series_frames == 4, (movie.n_frames, n_pages)


def test_imagej_slices_requires_an_explicit_time_or_depth_decision():
    """The 99.7%-data-loss bug.

    ImageJ writes a time series as ``slices=N`` with no ``frames`` key whenever
    the T dimension was never set, which is the default for a lot of acquisition
    software. tifffile reports the axes as ``ZYX``, and projecting Z — correct
    for a real volume — silently collapses the entire movie to one frame. A real
    deposit (Zenodo 15069626, 300 timepoints) came back as ``(1, 370, 354)``
    with no error and no warning, and no value of ``z`` recovered it.
    """
    d = _tmpdir()
    path = os.path.join(d, "slices.tif")
    arr = (np.random.default_rng(0).random((30, 24, 26)) * 1000).astype(np.uint16)
    # No 'frames', no 'spacing' — exactly what ImageJ writes for an unset T.
    tifffile.imwrite(path, arr, imagej=True,
                     metadata={"axes": "ZYX", "slices": 30, "unit": "um"})
    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].axes == "ZYX", "fixture must present as a Z-stack"

    with pytest.raises(ValueError, match="ambiguous ImageJ axis interpretation"):
        load_movie(path)

    movie = load_movie(path, axes="TYX")
    assert movie.n_frames == 30, (
        f"got {movie.n_frames} frames from a 30-plane time series — "
        "the movie was collapsed"
    )
    assert np.allclose(movie.frames, arr.astype(np.float32))
    assert movie.meta.raw_axes == "ZYX"
    assert movie.meta.effective_axes == "TYX"
    assert movie.meta.axis_interpretation_source == "user"

    # The override wins, for when the inference is wrong.
    projected = load_movie(path, axes="ZYX")
    assert projected.n_frames == 1
    assert np.allclose(projected.frames[0], arr.max(axis=0).astype(np.float32))
    assert projected.meta.raw_axes == "ZYX"
    assert projected.meta.effective_axes == "ZYX"
    assert projected.meta.axis_interpretation_source == "user"


def test_imagej_z_spacing_marks_a_genuine_volume():
    """A Z axis *with* spacing is a real stack and must still be projected."""
    d = _tmpdir()
    path = os.path.join(d, "volume.tif")
    arr = (np.random.default_rng(1).random((12, 20, 22)) * 1000).astype(np.uint16)
    tifffile.imwrite(path, arr, imagej=True,
                     metadata={"axes": "ZYX", "slices": 12, "spacing": 0.35,
                               "unit": "um"})
    movie = load_movie(path, z="max")
    assert movie.n_frames == 1, "a calibrated Z-stack must not become a time series"
    assert np.allclose(movie.frames[0], arr.max(axis=0).astype(np.float32))

    # And it can still be forced the other way.
    assert load_movie(path, axes="TYX").n_frames == 12


def test_uncalibrated_spacing_does_not_choose_time_or_volume():
    """A spacing in a unit you don't trust is not evidence of anything.

    A real deposit carries ``slices=167`` with ``spacing=0.00333`` and
    ``unit='inch'`` — that is 1/300 inch, ImageJ's *uncalibrated default*
    written into the spacing field rather than a Z step. Believed, it says
    "genuine volume" and costs 167 timepoints. Read in its own unit it is
    84.7 µm per slice, which is not an optical section either, so both the unit
    check and the magnitude check have to be there.
    """
    d = _tmpdir()
    path = os.path.join(d, "fake_volume.tif")
    arr = (np.random.default_rng(2).random((20, 18, 16)) * 1000).astype(np.uint16)
    tifffile.imwrite(path, arr, imagej=True,
                     metadata={"axes": "ZYX", "slices": 20, "unit": "inch",
                               "spacing": 1.0 / 300.0})
    with pytest.raises(ValueError, match="not a believable optical section"):
        load_movie(path)
    assert load_movie(path, axes="TYX").n_frames == 20
    assert load_movie(path, axes="ZYX").n_frames == 1

    # A physically impossible step in a *good* unit is rejected on magnitude.
    path2 = os.path.join(d, "nanometre_step.tif")
    tifffile.imwrite(path2, arr, imagej=True,
                     metadata={"axes": "ZYX", "slices": 20, "unit": "um",
                               "spacing": 0.003})
    with pytest.raises(ValueError, match="ambiguous ImageJ axis interpretation"):
        load_movie(path2)


def test_axes_override_is_validated():
    d = _tmpdir()
    path = os.path.join(d, "plain.tif")
    tifffile.imwrite(path, _stack(n=5))
    try:
        load_movie(path, axes="TZCYX")
    except ValueError as exc:
        assert "dimensional" in str(exc) or "entries" in str(exc), str(exc)
    else:
        raise AssertionError("a wrong-length axes override must raise")

    for bad in ("", "TY X", "ABC", "TYYX", 3):
        with pytest.raises(ValueError, match="axes override"):
            load_movie(path, axes=bad)

    too_long = "Y" + "T" * 63 + "X"
    with pytest.raises(ValueError, match="1 to 64"):
        load_movie(path, axes=too_long)


@pytest.mark.parametrize("axes", ["ZZYX", "CCYX", "SSYX", "TTYX", "PPYX"])
def test_axes_override_rejects_repeated_named_axes_before_reduction(axes):
    array = np.zeros((2, 3, 4, 5), dtype=np.uint16)
    with pytest.raises(ValueError, match="only Q may repeat"):
        load_movie(array, axes=axes)


def test_axes_override_never_flattens_repeated_unknown_axes_into_time():
    array = np.zeros((2, 3, 4, 5), dtype=np.uint16)
    with pytest.raises(ValueError, match="unknown Q axes are never treated as time"):
        load_movie(array, axes="QQYX")


@pytest.mark.parametrize("axes", ["PTYX", "RTYX", "QTYX", "PYX", "RYX", "QYX"])
def test_extra_position_repeat_and_unknown_axes_never_become_time(axes):
    shape = (2, 3, 4, 5) if len(axes) == 4 else (3, 4, 5)
    with pytest.raises(ValueError, match="would have to be concatenated into time"):
        load_movie(np.zeros(shape, dtype=np.uint16), axes=axes)


def test_channel_selection_requires_a_channel_axis():
    array = np.zeros((3, 4, 5), dtype=np.uint16)
    with pytest.raises(ValueError, match=r"No channel 1: this file has one channel"):
        load_movie(array, axes="TYX", channel=1)
    assert load_movie(array, axes="TYX", channel=0).frames.shape == (3, 4, 5)


@pytest.mark.parametrize("z", [0, 2, "mean", "middle"])
def test_nondefault_z_selection_requires_a_z_axis(z):
    array = np.zeros((3, 4, 5), dtype=np.uint16)
    with pytest.raises(ValueError, match=r"This file has no z axis \(axes TYX\), so z=.* does not apply"):
        load_movie(array, axes="TYX", z=z)
    assert load_movie(array, axes="TYX", z="max").frames.shape == (3, 4, 5)


@pytest.mark.parametrize(
    "axes_override",
    [
        "tzyx",
        "Y" + "T" * 63 + "X",
        "ZZYX",
    ],
)
def test_source_meta_rejects_noncanonical_axes_override(axes_override):
    with pytest.raises(ValueError, match="uppercase ASCII axis letters"):
        SourceMeta(axes_override=axes_override)


def test_source_meta_rejects_impossible_axes_provenance():
    with pytest.raises(ValueError, match="no C axis"):
        SourceMeta(channel=1, axes_override="TYX")
    with pytest.raises(ValueError, match="no Z axis"):
        SourceMeta(z_reduction="mean", axes_override="TYX")
    with pytest.raises(ValueError, match="requires SourceMeta.effective_axes"):
        SourceMeta(axis_interpretation_source="metadata")
    with pytest.raises(ValueError, match="must equal axes_override"):
        SourceMeta(
            axes_override="TYX",
            effective_axes="ZYX",
            axis_interpretation_source="user",
        )
    with pytest.raises(ValueError, match="must be 'user'"):
        SourceMeta(
            axes_override="TYX",
            effective_axes="TYX",
            axis_interpretation_source="metadata",
        )


def test_source_meta_normalises_pathlike_to_text(tmp_path):
    meta = SourceMeta(path=tmp_path / "movie.tif")
    assert meta.path == str(tmp_path / "movie.tif")
    assert isinstance(meta.path, str)
    with pytest.raises(ValueError, match="not bytes"):
        SourceMeta(path=b"movie.tif")


def test_ambiguous_i_axis_requires_an_override():
    """A fixed 51-plane sample must not silently become a 51-frame movie.

    A real deposit labelled its planes ``IYX``. ``I`` means only an image
    sequence, not time or depth, so guessing time fabricated a movie from a
    static Z-stack and let tracking report motion that never occurred.
    """
    d = _tmpdir()
    path = os.path.join(d, "fixed_sample.tif")
    arr = np.arange(51 * 12 * 14, dtype=np.uint16).reshape(51, 12, 14)
    tifffile.imwrite(path, arr, metadata={"axes": "IYX"})
    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].axes == "IYX", "fixture must expose the ambiguous axis"

    try:
        load_movie(path)
    except ValueError as exc:
        assert str(exc) == (
            'Axis \'I\' is ambiguous. Pass axes="TYX" for time points '
            'or axes="ZYX" for z planes.'
        ), str(exc)
    else:
        raise AssertionError("axes='IYX' must not be guessed as time")

    # The refusal is recoverable in either direction when the user knows which
    # dimension the deposit intended.
    as_time = load_movie(path, axes="TYX")
    assert as_time.n_frames == 51
    assert np.array_equal(as_time.frames, arr.astype(np.float32))

    as_depth = load_movie(path, axes="ZYX")
    assert as_depth.n_frames == 1
    assert np.array_equal(as_depth.frames[0], arr.max(axis=0).astype(np.float32))


@pytest.mark.parametrize(
    "content, expected",
    [
        (b"", "empty.tif is empty (0 bytes), so it holds no image."),
        (b"This is a note, not an image.\n", "empty.tif is not a TIFF image: it does not start with a TIFF header"),
    ],
)
def test_a_file_that_is_not_a_tiff_is_described_without_its_bytes(tmp_path, content, expected):
    """tifffile's refusal printed the first bytes: not a TIFF file: header=b'This'."""
    path = tmp_path / "empty.tif"
    path.write_bytes(content)
    with pytest.raises(ValueError) as refused:
        load_movie(path, compute_hash=False)
    message = str(refused.value)
    assert message.startswith(expected)
    assert "header=" not in message and "This" not in message
    from mtrack import regions
    with pytest.raises(ValueError, match="empty.tif"):
        regions.load_region_labels(path)


def test_an_unlabelled_stack_names_the_axes_flag_that_reads_it(tmp_path):
    """The refusal gives the Python argument for interpreting QYX."""
    path = tmp_path / "plain.tif"
    tifffile.imwrite(path, np.zeros((7, 12, 14), dtype=np.uint16))
    with pytest.raises(ValueError) as refused:
        load_movie(path, compute_hash=False)
    message = str(refused.value)
    assert message == (
        'Axis \'Q\' is ambiguous. Pass axes="TYX" for time points '
        'or axes="ZYX" for z planes.'
    )


def test_axis_messages_name_the_choice_in_words_for_any_caller(tmp_path):
    """One spelling serves a command line, Python and a tool call: "axes TYX"."""
    path = tmp_path / "slices.tif"
    tifffile.imwrite(path, np.zeros((5, 8, 9), np.uint16), imagej=True,
                     metadata={"axes": "ZYX", "slices": 5})
    with pytest.raises(ValueError, match=r"Give axes TYX to analyse the planes as time, or axes ZYX"):
        load_movie(path, compute_hash=False)
    npy = tmp_path / "stack.npy"
    np.save(npy, np.zeros((3, 4, 5), np.uint16))
    with pytest.raises(ValueError, match=r"Give axes TYX for a time series"):
        load_movie(npy, compute_hash=False)
    with pytest.raises(ValueError, match=r"No channel 1: this file has one channel \(axes TYX\)\. Leave the channel out"):
        load_movie(np.zeros((3, 4, 5), np.uint16), axes="TYX", channel=1)


def test_unknown_q_tiff_axis_is_refused_before_pixels_are_read(tmp_path, monkeypatch):
    """An unlabeled plane sequence is not time merely because it has pages."""
    path = tmp_path / "unlabelled.tif"
    array = np.zeros((7, 12, 14), dtype=np.uint16)
    tifffile.imwrite(path, array)
    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].axes == "QYX"

    calls = []
    original = tifffile.TiffPageSeries.asarray

    def watched(series, *args, **kwargs):
        calls.append(True)
        return original(series, *args, **kwargs)

    monkeypatch.setattr(tifffile.TiffPageSeries, "asarray", watched)
    with pytest.raises(ValueError, match=r"Axis 'Q' is ambiguous"):
        load_movie(path, compute_hash=False)
    assert calls == [], "axis ambiguity must fail before allocating the series"

    movie = load_movie(path, axes="TYX", compute_hash=False)
    assert movie.frames.shape == array.shape


def test_literal_unicode_escape_in_unit_is_decoded():
    """ImageJ 1.54p writes the micron sign as the six ASCII chars ``\\u00B5``.

    Undecoded, the unit fails every lookup and a correct calibration is thrown
    away. The real file this reproduces carries XResolution 12.5 px/unit, i.e.
    0.08 µm/px, matching its own published methods.
    """
    assert _length_to_um(1.0, "\\u00B5m") == 1.0
    assert _length_to_um(1.0, "\\u00b5m") == 1.0     # lower-case hex
    assert _length_to_um(1.0, "\\u03BCm") == 1.0     # Greek mu
    assert _length_to_um(107.0, "\\u006Em") == 0.107  # 'n' + m -> nm

    d = _tmpdir()
    path = os.path.join(d, "escaped.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(12.5, 12.5),
        metadata={"axes": "TYX", "unit": "\\u00B5m", "finterval": 2.0},
    )
    movie = load_movie(path, axes="TYX")
    assert abs(movie.calib.pixel_size_um - 0.08) < 1e-9, movie.calib
    assert movie.calib.source == "metadata", movie.calib


def test_stk_frame_interval_from_plane_timestamps():
    """MetaMorph carries no nominal interval; the truth is in DatetimeCreated."""
    from mtrack.io import _stk_calibration

    base = np.datetime64("2024-01-01T00:00:00.000000000")
    regular = base + (np.arange(200) * 51_000_000).astype("timedelta64[ns]")
    found = _stk_calibration({"DatetimeCreated": regular})
    assert abs(found["frame_interval_s"] - 0.051) < 1e-9, found

    # A deliberately irregular acquisition must not be reduced to one number.
    rng = np.random.default_rng(3)
    jittery = base + np.cumsum(
        (rng.uniform(10e6, 900e6, 200)).astype("timedelta64[ns]")
    )
    found = _stk_calibration({"DatetimeCreated": jittery})
    assert "frame_interval_s" not in found, found
    assert "frame_interval_irregular" in found

    # One timestamp is not an interval.
    assert _stk_calibration({"DatetimeCreated": base + np.zeros(1, "timedelta64[ns]")}) == {}
    assert _stk_calibration(None) == {}
    assert _stk_calibration({}) == {}
    # Planes that all share one timestamp carry no timing at all: uncalibrated,
    # not irregular.
    assert _stk_calibration({"DatetimeCreated": base + np.zeros(5, "timedelta64[ns]")}) == {}


def _stk_stamps(intervals_s) -> np.ndarray:
    base = np.datetime64("2024-01-01T00:00:00.000000000")
    elapsed = np.concatenate([[0.0], np.cumsum(np.asarray(intervals_s, dtype=float))])
    return base + np.round(elapsed * 1e9).astype("timedelta64[ns]")


@pytest.mark.parametrize(
    "intervals_s",
    [
        [1.0] * 99 + [4.5] + [1.0] * 100,          # one 3.5 s pause
        [0.051] * 999 + [0.102] + [0.051] * 1000,  # one dropped frame
        [2.0] * 99 + [2.2] + [2.0] * 100,          # one 10 % late frame
        [1.0] * 99 + [-5.0] + [1.0] * 100,         # clock stepped backwards
        [1.0] * 50 + [0.0] + [1.0] * 50,           # duplicated timestamp
    ],
    ids=["pause", "dropped-frame", "late-frame", "backwards-step", "duplicate"],
)
def test_stk_single_timing_event_withholds_the_interval(intervals_s):
    """One irregular interval shifts the time of every later frame.

    The former test was on the standard deviation of the intervals, which
    barely moves when a single one is long: all five of these series passed as
    regular, and the backwards step was dropped before the test ran.
    """
    from mtrack.io import _stk_calibration

    found = _stk_calibration({"DatetimeCreated": _stk_stamps(intervals_s)})
    assert "frame_interval_s" not in found, found
    detail = found["frame_interval_irregular"]
    assert detail["max_deviation_s"] > detail["tolerance_s"]
    assert detail["n_intervals"] == len(intervals_s)


def test_stk_interval_tolerates_millisecond_quantisation_and_uses_the_mean():
    """MetaMorph stamps have 1 ms resolution; a 50.9 ms clock reads 50 and 51.

    The median of those steps is 51 ms, 0.2 % slow on every duration; the mean
    over the whole series recovers the real interval.
    """
    from mtrack.io import _stk_calibration

    stamped_ms = np.floor(np.arange(2000) * 50.9)
    found = _stk_calibration({"DatetimeCreated": _stk_stamps(np.diff(stamped_ms) / 1000.0)})
    assert found["frame_interval_s"] == pytest.approx(0.0509, abs=1e-6), found

    # Jitter of 1 % is still a regular clock: no two steps stray 2 % together.
    rng = np.random.default_rng(4)
    jitter = 2.0 + rng.uniform(-0.02, 0.02, 300)
    found = _stk_calibration({"DatetimeCreated": _stk_stamps(jitter)})
    assert found["frame_interval_s"] == pytest.approx(float(np.mean(jitter)), rel=1e-9)


@pytest.mark.parametrize(
    "intervals_s",
    [
        [0.95] * 40 + [1.05] * 40,                 # change of interval half-way
        list(np.linspace(0.95, 1.05, 80)),          # drift
        [1.0] * 38 + [1.05] * 4 + [1.0] * 38,       # four long frames
    ],
    ids=["step", "drift", "four-long-frames"],
)
def test_stk_clock_with_structure_withholds_the_interval(intervals_s):
    """Every step within 5% of the median, but a run of them is not: the .stk path refuses it too."""
    from mtrack.io import _stk_calibration

    found = _stk_calibration({"DatetimeCreated": _stk_stamps(intervals_s)})
    assert "frame_interval_s" not in found, found
    detail = found["frame_interval_irregular"]
    assert detail["max_deviation_s"] <= detail["tolerance_s"]
    assert detail["max_run_deviation"] > detail["run_tolerance"]


def test_ome_delta_t_requires_a_regular_complete_time_axis(tmp_path):
    """A scalar interval cannot honestly represent a burst acquisition."""
    regular_path = tmp_path / "regular.ome.tif"
    irregular_path = tmp_path / "irregular.ome.tif"
    array = np.zeros((4, 8, 9), dtype=np.uint16)
    common = {
        "axes": "TYX",
        "PhysicalSizeX": 0.1,
        "PhysicalSizeXUnit": "µm",
        "PhysicalSizeY": 0.1,
        "PhysicalSizeYUnit": "µm",
    }
    tifffile.imwrite(
        regular_path,
        array,
        ome=True,
        metadata={
            **common,
            "Plane": {
                "DeltaT": [0.0, 2.0, 4.0, 6.0],
                "DeltaTUnit": ["s"] * 4,
            },
        },
    )
    tifffile.imwrite(
        irregular_path,
        array,
        ome=True,
        metadata={
            **common,
            "Plane": {
                "DeltaT": [0.0, 1.0, 4.0, 8.0],
                "DeltaTUnit": ["s"] * 4,
            },
        },
    )

    regular = load_movie(regular_path)
    assert regular.calib.frame_interval_s == pytest.approx(2.0)
    assert regular.calib.frame_interval_source == "metadata"

    with pytest.warns(UserWarning, match="frame timing was not used"):
        irregular = load_movie(irregular_path)
    assert irregular.calib.frame_interval_source == "assumed"
    assert irregular.calib.source == "assumed"

    # An explicit interval is a deliberate caller decision and still wins over
    # unrepresentable metadata without repeating the metadata warning.
    with warnings.catch_warnings(record=True) as caught:
        overridden = load_movie(irregular_path, frame_interval_s=2.5)
    assert not [w for w in caught if "frame timing was not used" in str(w.message)]
    assert overridden.calib.frame_interval_s == 2.5
    assert overridden.calib.frame_interval_source == "user"

    # Completeness is relative to Pixels.SizeT, not merely to the first and
    # last timestamp that happened to be present. Three regular stamps cannot
    # calibrate a four-frame movie whose final time is unrecorded.
    incomplete_xml = """
    <OME><Image><Pixels SizeT="4">
      <Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>
      <Plane TheC="0" TheZ="0" TheT="1" DeltaT="2" DeltaTUnit="s"/>
      <Plane TheC="0" TheZ="0" TheT="2" DeltaT="4" DeltaTUnit="s"/>
    </Pixels></Image></OME>
    """
    incomplete = io_module._calib_from_ome(incomplete_xml)
    assert "frame_interval_s" not in incomplete
    assert incomplete["frame_interval_irregular"]["complete_time_indices"] is False


def test_ome_nominal_interval_is_verified_against_delta_t():
    def xml(nominal: float, stamps: list[float]) -> str:
        planes = "".join(
            f'<Plane TheC="0" TheZ="0" TheT="{index}" '
            f'DeltaT="{stamp}" DeltaTUnit="s"/>'
            for index, stamp in enumerate(stamps)
        )
        return (
            '<OME><Image><Pixels SizeT="3" '
            f'TimeIncrement="{nominal}" TimeIncrementUnit="s">'
            f"{planes}</Pixels></Image></OME>"
        )

    agreed = io_module._calib_from_ome(xml(2.0, [0.0, 2.0, 4.0]))
    assert agreed["frame_interval_s"] == pytest.approx(2.0)
    assert agreed["frame_interval_verification"] == {
        "status": "nominal_verified_by_delta_t",
        "nominal_s": 2.0,
        "delta_t_interval_s": 2.0,
        "complete_time_indices": True,
        "n_timepoints": 3,
        "n_plane_timestamps": 3,
    }

    mismatch = io_module._calib_from_ome(xml(3.0, [0.0, 2.0, 4.0]))
    assert "frame_interval_s" not in mismatch
    assert mismatch["frame_interval_verification"]["status"] == "conflict"
    assert mismatch["frame_interval_irregular"]["nominal_s"] == 3.0

    irregular = io_module._calib_from_ome(xml(2.0, [0.0, 2.0, 5.0]))
    assert "frame_interval_s" not in irregular
    assert irregular["frame_interval_verification"]["status"] == "conflict"


def _clock_xml(intervals_s, nominal_s=None) -> str:
    """OME-XML for one plane per frame, stamped at the running sum of the intervals."""
    stamps = np.concatenate([[0.0], np.cumsum(np.asarray(intervals_s, dtype=float))])
    planes = "".join(
        f'<Plane TheC="0" TheZ="0" TheT="{t}" DeltaT="{stamp!r}" DeltaTUnit="s"/>'
        for t, stamp in enumerate(stamps.tolist())
    )
    nominal = "" if nominal_s is None else f' TimeIncrement="{nominal_s!r}" TimeIncrementUnit="s"'
    return (
        f'<OME><Image><Pixels SizeT="{len(stamps)}"{nominal}>{planes}'
        "</Pixels></Image></OME>"
    )


@pytest.mark.parametrize("nominal", [None, 2.0])
def test_frame_clock_inside_the_exact_band_is_unchanged(nominal):
    """Within one part per thousand the record and the interval keep their form.

    The nominal interval, or the median, is reported, and the record carries
    exactly the six fields it always has: nothing of the jitter band leaks in.
    """
    rng = np.random.default_rng(11)
    intervals = 2.0 * (1 + rng.uniform(-0.0009, 0.0009, 40))
    found = io_module._calib_from_ome(_clock_xml(intervals, nominal))
    stamps = np.concatenate([[0.0], np.cumsum(intervals)])
    median = float(np.median(np.diff(np.asarray(stamps.tolist()))))
    assert found["frame_interval_s"] == (nominal if nominal is not None else median)
    assert found["frame_interval_verification"] == {
        "status": "nominal_verified_by_delta_t" if nominal else "delta_t_regular",
        "nominal_s": nominal,
        "delta_t_interval_s": median,
        "complete_time_indices": True,
        "n_timepoints": 41,
        "n_plane_timestamps": 41,
    }
    assert "frame_interval_irregular" not in found


def test_frame_clock_with_jitter_reports_the_mean_interval():
    """Jitter without a gap or structure: one clock, timed by its mean."""
    intervals = [2.0, 2.06, 1.95, 2.02, 1.99, 2.08, 1.94, 2.0]
    found = io_module._calib_from_ome(_clock_xml(intervals))
    mean = sum(intervals) / len(intervals)
    assert found["frame_interval_s"] == pytest.approx(mean, rel=1e-12)
    record = found["frame_interval_verification"]
    assert record["status"] == "delta_t_within_tolerance"
    assert record["nominal_s"] is None
    assert record["delta_t_interval_s"] == pytest.approx(2.0)
    assert record["delta_t_mean_s"] == pytest.approx(mean, rel=1e-12)
    assert record["max_deviation_s"] == pytest.approx(0.08)
    assert record["tolerance_s"] == pytest.approx(0.05 * 2.0 + 0.001)
    assert 0 < record["max_run_deviation"] < 0.02
    assert record["run_tolerance"] == 0.02
    assert record["min_run_intervals"] == 2
    assert "frame_interval_irregular" not in found

    # A declared interval within 2% of the mean is accepted, and the stamps'
    # mean is still the interval used.
    declared = io_module._calib_from_ome(_clock_xml(intervals, 2.04))
    assert declared["frame_interval_s"] == pytest.approx(mean, rel=1e-12)
    assert declared["frame_interval_verification"]["status"] == "delta_t_within_tolerance"
    assert declared["frame_interval_verification"]["nominal_s"] == 2.04
    assert declared["frame_interval_verification"]["nominal_difference_s"] == pytest.approx(
        2.04 - mean, rel=1e-9
    )


def test_frame_clock_regular_stamps_beside_a_nominal_one_percent_off():
    """Stamps 130.24 ms apart beside a declared 131.56 ms: the stamps time the movie."""
    found = io_module._calib_from_ome(_clock_xml([0.13024] * 99, 0.131556))
    assert found["frame_interval_s"] == pytest.approx(0.13024, rel=1e-9)
    assert found["frame_interval_verification"]["status"] == "delta_t_within_tolerance"


def _write_clock_ome(path, intervals, nominal=None):
    stamps = np.concatenate([[0.0], np.cumsum(intervals)]).tolist()
    metadata = {"axes": "TYX", "Plane": {"DeltaT": stamps, "DeltaTUnit": ["s"] * len(stamps)}}
    if nominal is not None:
        metadata.update(TimeIncrement=nominal, TimeIncrementUnit="s")
    tifffile.imwrite(path, np.zeros((len(stamps), 6, 7), np.uint16), ome=True, metadata=metadata)
    return path


@pytest.mark.parametrize(
    "intervals, nominal, reason",
    [
        ([2.0] * 9 + [2.2] + [2.0] * 10, None,
         "intervals differ from the median 2 s by up to 0.2 s, more than the 0.101 s tolerance"),
        ([1.0] * 20 + [2.0] + [1.0] * 20, None, "by up to 1 s, more than the 0.051 s tolerance"),
        ([0.001] * 20 + [0.002] + [0.001] * 20, None, "by up to 0.001 s, more than the 0.0001 s"),
        ([2.0] * 10, 2.2,
         "the declared interval 2.2 s differs from the stamps' mean 2 s by 10.0%, more than 2%"),
        ([2.0, 2.0, 0.0, 2.0], None, "do not increase at every frame"),
        ([0.95] * 40 + [1.05] * 40, None,
         "over a run of 2 or more steps the mean interval differs from the movie's mean 1 s "
         "by 5.0%, more than 2%"),
        (list(np.linspace(0.95, 1.05, 80)), None, "over a run of 2 or more steps"),
        ([1.0] * 38 + [1.05] * 4 + [1.0] * 38, None, "over a run of 2 or more steps"),
        ([1.0, 1.06, 1.0], 10.0,
         "more than the 0.051 s tolerance; the declared interval 10 s also differs"),
    ],
    ids=["late-frame", "dropped-frame", "dropped-frame-1ms", "declared-interval",
         "repeated-stamp", "step", "drift", "four-long-steps", "gap-and-declaration"],
)
def test_frame_clock_outside_the_rule_is_withheld(tmp_path, intervals, nominal, reason):
    """A gap, structure or a disagreeing declaration withholds the interval, and the warning says which."""
    found = io_module._calib_from_ome(_clock_xml(intervals, nominal))
    assert "frame_interval_s" not in found
    assert found["frame_interval_verification"]["status"] == "conflict"

    path = _write_clock_ome(tmp_path / "clock.ome.tif", intervals, nominal)
    with pytest.warns(UserWarning, match="frame timing was not used") as caught:
        movie = load_movie(path)
    message = " ".join(str(w.message) for w in caught)
    assert reason in message
    assert "pass frame_interval_s to override the file" in message
    assert movie.calib.frame_interval_source == "assumed"


@pytest.mark.parametrize(
    "size_t, planes, nominal, reason",
    [
        (1, '<Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>', 2.0,
         "only one frame carries a time stamp"),
        (1, '<Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>', None,
         "only one frame carries a time stamp"),
        (5, '<Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>', 2.0,
         "only one frame carries a time stamp"),
        (2, '<Plane TheC="0" TheZ="0" TheT="0" DeltaT="N/A" DeltaTUnit="s"/>', 2.0,
         "missing, repeated or unreadable"),
        (2, '<Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="ticks"/>'
         '<Plane TheC="0" TheZ="0" TheT="1" DeltaT="2" DeltaTUnit="ticks"/>', 2.0,
         "missing, repeated or unreadable"),
    ],
    ids=["one-frame-declared", "one-frame", "frame-0-alone", "unreadable-stamp", "unknown-unit"],
)
def test_too_few_readable_stamps_withhold_the_interval_without_failing(
    tmp_path, size_t, planes, nominal, reason
):
    """Fewer than two usable stamps give no interval; the file still opens, with or without an override."""
    path = tmp_path / "few.ome.tif"
    tifffile.imwrite(path, np.zeros((size_t, 6, 7), np.uint16), ome=True, metadata={"axes": "TYX"})
    xml = tifffile.tiffcomment(path)
    head, tail = xml.split("</Pixels>", 1)
    head = re.sub(r"<Plane[^>]*/>", "", head)
    if nominal is not None:
        head = head.replace("<Pixels ", f'<Pixels TimeIncrement="{nominal}" TimeIncrementUnit="s" ', 1)
    tifffile.tiffcomment(path, (head + planes + "</Pixels>" + tail).encode())

    with pytest.warns(UserWarning, match="frame timing was not used") as caught:
        movie = load_movie(path)
    assert reason in " ".join(str(w.message) for w in caught)
    assert movie.calib.frame_interval_source == "assumed"
    record = movie.meta._frame_interval_verification
    assert record["status"] == "conflict"
    assert record["tolerance_s"] is None
    overridden = load_movie(path, frame_interval_s=2.0)
    assert overridden.calib.frame_interval_s == 2.0


def test_a_backwards_clock_records_no_tolerance():
    found = io_module._calib_from_ome(_clock_xml([-2.0, -2.0]))
    assert found["frame_interval_verification"]["status"] == "conflict"
    assert found["frame_interval_verification"]["tolerance_s"] is None
    assert io_module._irregular_clock_reason(found["frame_interval_irregular"]) == (
        "the time stamps do not increase at every frame"
    )


@pytest.mark.parametrize(
    "intervals, accepted",
    [
        # Nikon ND2, 30 s time-lapse: a short first interval, then +-0.5 ms.
        ([29.9458, 30.0034, 30.0005, 29.9995, 30.0005, 29.9995, 30.0005, 29.9996,
          29.9995, 30.0005, 29.9995, 30.0005], True),
        # Leica LIF at 1 ms resolution: a short first interval of four.
        ([1.614, 1.629, 1.629, 1.628], True),
        # Zeiss CZI line scan at 1 ms resolution, 0.1 s lines: its first two
        # lines run 2.2% long together, more than the run test allows.
        ([0.104, 0.101, 0.099, 0.101, 0.099, 0.101, 0.099, 0.1, 0.1, 0.1, 0.099, 0.101], False),
        # Zeiss CZI FRAP: the interval changes from 5.84 to 6.25 s part-way.
        ([5.836, 5.804, 5.851, 5.836, 6.288, 5.819, 5.836, 5.867, 6.694, 5.867, 5.804,
          5.884, 5.851, 5.82, 5.819, 5.804, 5.884, 6.216, 6.249, 6.185, 6.186, 6.217], False),
        # Nikon ND2, 0.58 s stream: a 5.85 s pause.
        ([0.5664, 0.5781, 0.5858, 0.5781, 0.5812, 0.5761, 0.579, 0.5861, 0.6219, 0.6573,
          0.5831, 0.6092, 0.6181, 0.5742, 0.7314, 5.8544, 0.5782, 0.5742, 0.5761], False),
        # Nikon ND2, frames taken by hand: 5.5 to 12.2 s.
        ([9.2753, 10.1968, 7.0842, 12.155, 7.8599, 10.2784, 11.8926, 11.2734, 9.3237,
          11.741, 5.4751, 10.0011], False),
    ],
    ids=["nd2-30s", "lif-1ms", "czi-line-scan", "czi-frap-change", "nd2-pause", "nd2-by-hand"],
)
def test_frame_clock_on_real_acquisition_stamps(intervals, accepted):
    """Intervals copied from real microscope files: jitter passes, structure does not."""
    found = io_module._calib_from_ome(_clock_xml(intervals))
    if accepted:
        assert found["frame_interval_verification"]["status"] == "delta_t_within_tolerance"
        assert found["frame_interval_s"] == pytest.approx(sum(intervals) / len(intervals), rel=1e-9)
    else:
        assert found["frame_interval_verification"]["status"] == "conflict"
        assert "frame_interval_s" not in found


def _clock_status(intervals, nominal=None):
    found = io_module._calib_from_ome(_clock_xml(intervals, nominal))
    return found["frame_interval_verification"]["status"], found.get("frame_interval_s")


def test_frame_clock_constants():
    """The constants every per-frame clock is judged by; the tests below pin each boundary."""
    assert io_module.FRAME_CLOCK_RTOL == 0.05
    assert io_module.FRAME_CLOCK_ATOL_S == 1e-3
    assert io_module.FRAME_CLOCK_RUN_RTOL == 0.02
    assert io_module.FRAME_CLOCK_MIN_RUN == 2
    assert io_module.FRAME_CLOCK_NOMINAL_RTOL == 0.02
    assert io_module.STK_INTERVAL_RTOL == io_module.FRAME_CLOCK_RTOL
    assert io_module.STK_TIMESTAMP_RESOLUTION_S == io_module.FRAME_CLOCK_ATOL_S


@pytest.mark.parametrize(
    "median_s, band",
    [(1.0, 0.051), (0.05, 0.07)],
    ids=["1s-band-5.1pct", "50ms-band-7pct"],
)
def test_frame_clock_gap_test_boundary(median_s, band):
    """One step at the edge of the no-gap band, its neighbours keeping every run inside 2%.

    The band is 5% of the median plus min(1 ms, 5% of the median): 5.1% at
    1 s and 7% at 50 ms.
    """
    def clock(departure):
        near = 1 - departure + 0.03
        pattern = [1.01, near, 1 + departure, near, 1.01]
        return [median_s * x for x in [1.0] * 12 + pattern + [1.0] * 12]

    assert _clock_status(clock(band * 0.99))[0] == "delta_t_within_tolerance"
    refused = io_module._calib_from_ome(_clock_xml(clock(band * 1.01)))
    detail = refused["frame_interval_irregular"]
    assert detail["max_deviation_s"] > detail["tolerance_s"]
    assert detail["max_run_deviation"] < 0.02


def test_frame_clock_gap_test_at_one_millisecond():
    """At 1 ms the band is 0.1 ms, so a doubled step is refused; two steps leave the gap test alone."""
    assert _clock_status([0.000901, 0.001099])[0] == "delta_t_within_tolerance"
    assert _clock_status([0.000899, 0.001101])[0] == "conflict"
    assert _clock_status([0.001] * 10 + [0.002] + [0.001] * 10)[0] == "conflict"


@pytest.mark.parametrize(
    "interval_ms, accepted",
    [(25.495, True), (24.495, False)],
    ids=["25.5ms-passes", "24.5ms-refused"],
)
def test_millisecond_stamps_pass_the_run_test_from_25_ms(tmp_path, interval_ms, accepted):
    """A regular clock stamped to the millisecond: two steps can lose almost 1 ms between them.

    That is 2% of two 25 ms steps, so from 25 ms such a clock always passes;
    below, two steps that both round down are refused, and the warning says
    to pass frame_interval_s.
    """
    stamps_ms = np.floor(0.001 + interval_ms * np.arange(201))
    intervals = list(np.diff(stamps_ms) / 1000.0)
    status, interval = _clock_status(intervals)
    if accepted:
        assert status == "delta_t_within_tolerance"
        assert interval == pytest.approx(interval_ms / 1000, rel=1e-3)
        return
    assert status == "conflict"
    path = _write_clock_ome(tmp_path / "fast.ome.tif", intervals)
    with pytest.warns(UserWarning, match="frame timing was not used") as caught:
        movie = load_movie(path)
    message = " ".join(str(w.message) for w in caught)
    assert "over a run of 2 or more steps" in message
    assert "pass frame_interval_s to override the file" in message
    assert movie.calib.frame_interval_source == "assumed"


def test_frame_clock_run_test_boundary():
    """Four steps 2% slow, four 2% fast, the movie's mean unchanged: the run test's edge."""
    def clock(departure):
        return [1.0] * 12 + [1 + departure] * 4 + [1 - departure] * 4 + [1.0] * 12

    status, interval = _clock_status(clock(0.0199))
    assert status == "delta_t_within_tolerance"
    assert interval == pytest.approx(1.0, rel=1e-12)
    found = io_module._calib_from_ome(_clock_xml(clock(0.0199)))
    assert found["frame_interval_verification"]["max_run_deviation"] == pytest.approx(0.0199)
    assert _clock_status(clock(0.0201))[0] == "conflict"


@pytest.mark.parametrize("length", [2, 3, 4, 5, 8, 11, 25])
def test_frame_clock_run_test_matches_every_run_length(length):
    """Runs of 2 and 3 intervals bound every longer run: compared with a brute-force scan."""
    rng = np.random.default_rng(length)
    for _ in range(40):
        intervals = 1.0 + rng.uniform(-0.03, 0.03, length) + np.linspace(-0.02, 0.02, length)
        times = np.concatenate([[0.0], np.cumsum(intervals)])
        mean = (times[-1] - times[0]) / length
        brute = max(
            abs((times[i + k] - times[i]) / k - mean)
            for k in range(io_module.FRAME_CLOCK_MIN_RUN, length + 1)
            for i in range(length - k + 1)
        ) / mean
        assert io_module._largest_run_deviation(times, mean) == pytest.approx(brute, rel=1e-9)


def test_frame_clock_declared_interval_boundary():
    """A declaration within 2% of the stamps' mean agrees, from either side, with no absolute term."""
    steady = [1.0] * 10
    assert _clock_status(steady, 1.0199) == ("delta_t_within_tolerance", 1.0)
    assert _clock_status(steady, 0.9801) == ("delta_t_within_tolerance", 1.0)
    assert _clock_status(steady, 1.0201)[0] == "conflict"
    assert _clock_status(steady, 0.9799)[0] == "conflict"
    # A declaration is not quantised, so the 1 ms allowance never applies:
    # exact 1 ms stamps beside a declared 1 microsecond are a conflict.
    assert _clock_status([0.001] * 10, 1e-6)[0] == "conflict"
    # The declaration is compared with the mean that is reported, not the median.
    skewed = [0.98] * 4 + [1.0] * 5
    mean = sum(skewed) / len(skewed)
    assert _clock_status(skewed, mean * 0.981) == ("delta_t_within_tolerance", pytest.approx(mean))


def test_frame_clock_just_outside_the_exact_band():
    """0.12% off the median leaves the exact band: the mean, with the full record."""
    found = io_module._calib_from_ome(_clock_xml([1.0, 1.0, 1.0012]))
    assert found["frame_interval_s"] == pytest.approx(1.0004, rel=1e-12)
    assert found["frame_interval_verification"] == {
        "status": "delta_t_within_tolerance",
        "nominal_s": None,
        "delta_t_interval_s": 1.0,
        "complete_time_indices": True,
        "n_timepoints": 4,
        "n_plane_timestamps": 4,
        "delta_t_mean_s": pytest.approx(1.0004, rel=1e-12),
        "max_deviation_s": pytest.approx(0.0012),
        "tolerance_s": pytest.approx(0.051),
        "max_run_deviation": pytest.approx(0.0004 / 1.0004, rel=1e-6),
        "run_tolerance": 0.02,
        "min_run_intervals": 2,
    }
    inside = io_module._calib_from_ome(_clock_xml([1.0, 1.0, 1.0009]))
    assert inside["frame_interval_s"] == 1.0
    assert inside["frame_interval_verification"]["status"] == "delta_t_regular"


def test_frame_clock_exactly_on_the_limit_passes_with_literal_stamps():
    """Decimal stamps 51 ms past a 1 s median: on the limit, despite binary rounding."""
    xml = (
        '<OME><Image><Pixels SizeT="4">'
        '<Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>'
        '<Plane TheC="0" TheZ="0" TheT="1" DeltaT="1" DeltaTUnit="s"/>'
        '<Plane TheC="0" TheZ="0" TheT="2" DeltaT="2" DeltaTUnit="s"/>'
        '<Plane TheC="0" TheZ="0" TheT="3" DeltaT="{last}" DeltaTUnit="s"/>'
        "</Pixels></Image></OME>"
    )
    on_limit = io_module._calib_from_ome(xml.format(last="3.051"))
    assert on_limit["frame_interval_verification"]["status"] == "delta_t_within_tolerance"
    assert on_limit["frame_interval_s"] == pytest.approx(3.051 / 3)
    beyond = io_module._calib_from_ome(xml.format(last="3.0511"))
    assert beyond["frame_interval_verification"]["status"] == "conflict"


def test_frame_clock_two_and_three_frames():
    """Two frames: one measured step. Three: the only run is the whole movie, so the gap test decides."""
    assert _clock_status([1.3]) == ("delta_t_regular", 1.3)
    status, interval = _clock_status([0.97, 1.03])
    assert (status, interval) == ("delta_t_within_tolerance", pytest.approx(1.0))
    found = io_module._calib_from_ome(_clock_xml([0.97, 1.03]))
    assert found["frame_interval_verification"]["max_run_deviation"] == pytest.approx(0.0, abs=1e-12)
    # With two intervals the median is their mean, so each may sit 5.1% from it.
    assert _clock_status([1.0, 1.1])[0] == "delta_t_within_tolerance"
    assert _clock_status([1.0, 1.12])[0] == "conflict"


def _verify_stamps(intervals_s, nominal_s, **kwargs):
    stamps = np.concatenate([[0.0], np.cumsum(np.asarray(intervals_s, dtype=float))])
    return io_module._verify_frame_clock(
        {t: {0: float(v)} for t, v in enumerate(stamps)},
        nominal_dt=nominal_s, size_t=len(stamps), z_indices={0},
        projecting=False, size_z=1, **kwargs,
    )


def test_microscope_stamps_supersede_a_shorter_declared_interval():
    """A microscope's stamps record the frames; its nominal interval is the setting asked for.

    Nikon ND2 loop asked for 1 ms and took 16.1 to 16.4 s per frame. With
    stamps_override_nominal the stamps' mean times the movie and the record
    keeps both values; without it, as for an exported OME-TIFF, it is a conflict.
    """
    intervals = [16.1448, 16.4118]
    found = _verify_stamps(intervals, 0.001, stamps_override_nominal=True)
    mean = sum(intervals) / 2
    assert found["frame_interval_s"] == pytest.approx(mean, rel=1e-12)
    record = found["frame_interval_verification"]
    assert record["status"] == "delta_t_supersedes_nominal"
    assert record["nominal_s"] == 0.001
    assert record["delta_t_mean_s"] == pytest.approx(mean, rel=1e-12)
    assert record["nominal_difference_s"] == pytest.approx(0.001 - mean, rel=1e-12)

    exported = _verify_stamps(intervals, 0.001)
    assert "frame_interval_s" not in exported
    assert exported["frame_interval_verification"]["status"] == "conflict"

    # Hardware can lag a setting, never beat it: stamps shorter than the
    # declaration point to a unit or channel mix-up and stay a conflict.
    faster = _verify_stamps([1.0] * 6, 2.0, stamps_override_nominal=True)
    assert faster["frame_interval_verification"]["status"] == "conflict"
    assert "frame_interval_s" not in faster

    # Stamps that fail the clock tests are not a clock, whatever the file wrote.
    by_hand = [9.2753, 10.1968, 7.0842, 12.155, 7.8599, 10.2784]
    refused = _verify_stamps(by_hand, 10.0, stamps_override_nominal=True)
    assert refused["frame_interval_verification"]["status"] == "conflict"

    # Inside the exact band the flag changes nothing.
    rng = np.random.default_rng(12)
    steady = 2.0 * (1 + rng.uniform(-0.0009, 0.0009, 30))
    for nominal in (None, 2.0):
        assert _verify_stamps(steady, nominal, stamps_override_nominal=True) == _verify_stamps(
            steady, nominal
        )


def _plane_clock_xml(rate_z1, n_t=8, nominal=None):
    planes = []
    for t in range(n_t):
        for z, stamp in enumerate((float(t), 0.1 + rate_z1 * t, t + 0.95)):
            planes.append(
                f'<Plane TheC="0" TheZ="{z}" TheT="{t}" DeltaT="{stamp!r}" DeltaTUnit="s"/>'
            )
    extra = "" if nominal is None else f' TimeIncrement="{nominal}" TimeIncrementUnit="s"'
    return f'<OME><Image><Pixels SizeT="{n_t}" SizeZ="3"{extra}>{"".join(planes)}</Pixels></Image></OME>'


def test_frame_clock_projection_judges_every_plane_against_the_reported_interval():
    """An interior plane on its own clock: 1.5% slower passes, 2.5% slower is refused.

    Every contributing plane's runs are measured against the interval the
    movie reports, the first plane's mean, because the signal can sit on any
    plane of a projection.
    """
    found = io_module._calib_from_ome(_plane_clock_xml(1.015), z="max")
    record = found["frame_interval_verification"]
    assert record["status"] == "delta_t_within_tolerance"
    assert record["max_deviation_s"] == pytest.approx(0.015)
    assert record["max_run_deviation"] == pytest.approx(0.015)
    assert found["frame_interval_s"] == pytest.approx(1.0)
    assert found["volume_scan_s"] == pytest.approx(0.95)

    slow = io_module._calib_from_ome(_plane_clock_xml(1.025), z="max")
    assert slow["frame_interval_verification"]["status"] == "conflict"
    detail = slow["frame_interval_irregular"]
    assert detail["max_s"] == pytest.approx(1.025)
    assert "over a run of 2 or more steps" in io_module._irregular_clock_reason(detail)

    # An interior plane whose clock steps back is named as such, not blamed on
    # the declared interval, which the first-plane clock agrees with.
    stalled = _plane_clock_xml(1.015, nominal=1).replace(
        'TheZ="1" TheT="3" DeltaT="3.145"', 'TheZ="1" TheT="3" DeltaT="2.1"'
    )
    assert "DeltaT=\"2.1\"" in stalled
    refused = io_module._calib_from_ome(stalled, z="max")
    assert refused["frame_interval_verification"]["status"] == "conflict"
    assert refused["frame_interval_verification"]["max_deviation_s"] is None
    assert io_module._irregular_clock_reason(refused["frame_interval_irregular"]) == (
        "the time stamps do not increase at every frame"
    )


def test_ome_timing_verification_survives_into_tracking_receipt(tmp_path):
    from mtrack.cli import track

    path = tmp_path / "clock.ome.tif"
    tifffile.imwrite(
        path,
        np.zeros((3, 12, 14), dtype=np.uint16),
        ome=True,
        metadata={
            "axes": "TYX",
            "TimeIncrement": 2.0,
            "TimeIncrementUnit": "s",
            "Plane": {
                "DeltaT": [0.0, 2.0, 4.0],
                "DeltaTUnit": ["s", "s", "s"],
            },
        },
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        result = track(path, run_dynamics=False, run_qc=False, compute_hash=False)
    receipt = result.params["load"]["frame_interval_verification"]
    assert receipt["status"] == "nominal_verified_by_delta_t"
    assert receipt["nominal_s"] == receipt["delta_t_interval_s"] == 2.0


def test_ome_delta_t_groups_repeated_channel_and_z_plane_stamps(tmp_path):
    """One timestamp repeated across C/Z planes is one timepoint, not dt=0."""
    path = tmp_path / "hyper.ome.tif"
    array = np.zeros((3, 2, 2, 8, 9), dtype=np.uint16)
    per_plane_delta_t = []
    for the_t in range(3):
        per_plane_delta_t.extend([the_t * 2.0] * 4)
    tifffile.imwrite(
        path,
        array,
        ome=True,
        metadata={
            "axes": "TZCYX",
            "Plane": {
                "DeltaT": per_plane_delta_t,
                "DeltaTUnit": ["s"] * len(per_plane_delta_t),
            },
        },
    )

    movie = load_movie(path, channel=1, z="max")
    assert movie.calib.frame_interval_s == pytest.approx(2.0)
    assert movie.calib.frame_interval_source == "metadata"

    # An irregular stamp on an unused channel does not invalidate this clock.
    per_plane_delta_t[5] = 2.5
    conflicting = tmp_path / "conflicting.ome.tif"
    tifffile.imwrite(
        conflicting,
        array,
        ome=True,
        metadata={
            "axes": "TZCYX",
            "Plane": {
                "DeltaT": per_plane_delta_t,
                "DeltaTUnit": ["s"] * len(per_plane_delta_t),
            },
        },
    )
    unaffected = load_movie(conflicting, channel=0, z="max")
    assert unaffected.calib.frame_interval_source == "metadata"
    assert unaffected.calib.frame_interval_s == pytest.approx(2.0)
    with pytest.warns(UserWarning, match="frame timing was not used"):
        refused = load_movie(conflicting, channel=1, z=0)
    assert refused.calib.frame_interval_source == "assumed"


def _two_channel_ome(path, channel0_stamps, nominal=1.0, extra_planes=""):
    """A TCYX OME-TIFF whose channel 0 alone carries DeltaT."""
    metadata = {"axes": "TCYX"}
    if nominal is not None:
        metadata.update(TimeIncrement=nominal, TimeIncrementUnit="s")
    tifffile.imwrite(path, np.zeros((len(channel0_stamps), 2, 8, 9), np.uint16), ome=True,
                     metadata=metadata)
    xml = tifffile.tiffcomment(path)
    planes = "".join(
        f'<Plane TheC="0" TheZ="0" TheT="{t}" DeltaT="{float(s)!r}" DeltaTUnit="s"/>'
        for t, s in enumerate(channel0_stamps)
    ) + extra_planes
    head, tail = xml.rsplit("</Pixels>", 1)
    head = re.sub(r"<Plane[^>]*/>", "", head)
    tifffile.tiffcomment(path, (head + planes + "</Pixels>" + tail).encode())
    return path


def test_unstamped_channel_is_verified_by_a_stamped_channel(tmp_path):
    """The channels of one image share a cycle: regular stamps on channel 0 verify channel 1's interval."""
    path = _two_channel_ome(tmp_path / "two.ome.tif", [0.0, 1.0, 2.0, 3.0])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        stamped = load_movie(path, channel=0)
        unstamped = load_movie(path, channel=1)
    assert stamped.calib.frame_interval_s == 1.0
    assert stamped.meta._frame_interval_verification["status"] == "nominal_verified_by_delta_t"
    assert unstamped.calib.frame_interval_s == 1.0
    assert unstamped.calib.frame_interval_source == "metadata"
    record = unstamped.meta._frame_interval_verification
    assert record["status"] == "nominal_verified_by_neighbour_delta_t"
    assert record["nominal_s"] == 1.0
    assert record["neighbour_clock"]["channel"] == 0
    assert record["neighbour_clock"]["status"] == "nominal_verified_by_delta_t"


def test_a_borrowed_clock_outside_the_exact_band_times_the_selection_by_its_mean(tmp_path):
    """The unstamped channel takes the interval the stamped channel's check gives, not the declaration.

    Channel 0's mean is 1.000 s and the declaration 0.981 s lies within 2% of it, so channel 0
    loads at 1.000 s. Its first two steps are 1.019 s, so a speed fitted over those three frames
    timed at 0.981 s per frame would read 3.87% high; at 1.000 s it reads 1.9% high, inside 2%.
    """
    stamps = [0.0, 1.019, 2.038, 3.019, 4.000]
    path = _two_channel_ome(tmp_path / "two.ome.tif", stamps, nominal=0.981)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        stamped = load_movie(path, channel=0)
        unstamped = load_movie(path, channel=1)
    assert stamped.meta._frame_interval_verification["status"] == "delta_t_within_tolerance"
    assert stamped.calib.frame_interval_s == pytest.approx(1.0)
    assert unstamped.calib.frame_interval_s == stamped.calib.frame_interval_s
    assert unstamped.calib.frame_interval_source == "metadata"
    record = unstamped.meta._frame_interval_verification
    assert record["status"] == "nominal_verified_by_neighbour_delta_t"
    assert record["nominal_s"] == 0.981
    assert record["neighbour_clock"]["status"] == "delta_t_within_tolerance"
    assert record["neighbour_clock"]["delta_t_mean_s"] == unstamped.calib.frame_interval_s
    # The bound the guarantee states: every window of 3 or more frames, least squares.
    times = np.asarray(stamps)
    worst = max(
        abs(np.polyfit(np.arange(stop - start), times[start:stop], 1)[0]
            / unstamped.calib.frame_interval_s - 1)
        for start in range(len(times)) for stop in range(start + 3, len(times) + 1)
    )
    assert worst <= 0.02


@pytest.mark.parametrize(
    "stamps, nominal, reason",
    [
        ([0.0, 1.0, 11.0, 12.0], 1.0, "the stamps of channel 0 do not verify"),
        ([0.0, 5.0, 10.0, 15.0], 1.0, "the declared interval 1 s differs from the stamps' mean 5 s"),
        ([0.0, 0.1, 10.1, 10.2], 1.0, "do not verify the declared interval"),
        ([0.0, 1.0, 2.0, 3.0], None, "the file declares no interval for the stamps of channel 0"),
        ([0.0, 1.0, 2.0], 1.0, "the file's other stamps are incomplete"),
    ],
    ids=["pause", "contradicted", "burst", "no-declaration", "incomplete"],
)
def test_unstamped_channel_beside_an_irregular_or_contradicting_one_is_withheld(
    tmp_path, stamps, nominal, reason
):
    """A pause, burst or contradiction recorded on channel 0 also times channel 1's frames."""
    n_t = 4
    path = _two_channel_ome(tmp_path / "two.ome.tif", stamps + [99.0] * (n_t - len(stamps)), nominal)
    if len(stamps) < n_t:
        xml = tifffile.tiffcomment(path)
        tifffile.tiffcomment(path, re.sub(r'<Plane TheC="0" TheZ="0" TheT="3"[^>]*/>', "", xml).encode())
    with pytest.warns(UserWarning, match="frame timing was not used") as caught:
        movie = load_movie(path, channel=1)
    assert reason in " ".join(str(w.message) for w in caught)
    assert movie.calib.frame_interval_source == "assumed"
    assert movie.meta._frame_interval_verification["status"] == "conflict"


def test_unstamped_plane_is_verified_by_a_stamped_plane():
    """A single z plane beside stamped ones: the same rule, on the stamped plane."""
    xml_z = """
    <OME><Image><Pixels SizeT="3" SizeZ="2" TimeIncrement="2" TimeIncrementUnit="s">
      <Plane TheC="0" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>
      <Plane TheC="0" TheZ="0" TheT="1" DeltaT="2" DeltaTUnit="s"/>
      <Plane TheC="0" TheZ="0" TheT="2" DeltaT="4" DeltaTUnit="s"/>
    </Pixels></Image></OME>
    """
    beside = io_module._calib_from_ome(xml_z, z=1)
    assert beside["frame_interval_s"] == 2.0
    record = beside["frame_interval_verification"]
    assert record["status"] == "nominal_verified_by_neighbour_delta_t"
    assert (record["neighbour_clock"]["channel"], record["neighbour_clock"]["z"]) == (0, 0)
    assert io_module._calib_from_ome(xml_z, z=0)["frame_interval_verification"][
        "status"
    ] == "nominal_verified_by_delta_t"
    # A projection needs every plane's stamps, so the unstamped plane still
    # makes the clock incomplete.
    projected = io_module._calib_from_ome(xml_z, z="max")
    assert "frame_interval_s" not in projected
    assert projected["frame_interval_irregular"]["complete_time_indices"] is False
    # Stamps that contradict the declaration withhold the unstamped plane too.
    contradicted = xml_z.replace('DeltaT="2"', 'DeltaT="10"').replace('DeltaT="4"', 'DeltaT="20"')
    assert "frame_interval_s" not in io_module._calib_from_ome(contradicted, z=1)


def test_a_stamp_on_an_unreadable_plane_is_not_dropped():
    """A stamp whose channel cannot be read may be the selection's own: the interval is withheld."""
    xml = """
    <OME><Image><Pixels SizeT="2" SizeC="2" TimeIncrement="1" TimeIncrementUnit="s">
      <Plane TheC="bad" TheZ="0" TheT="0" DeltaT="0" DeltaTUnit="s"/>
      <Plane TheC="bad" TheZ="0" TheT="1" DeltaT="5" DeltaTUnit="s"/>
    </Pixels></Image></OME>
    """
    found = io_module._calib_from_ome(xml, channel=1)
    assert "frame_interval_s" not in found
    assert found["frame_interval_verification"]["status"] == "conflict"
    # Without any DeltaT the declared interval stands, as for any unstamped file.
    plain = xml.replace(' DeltaT="0" DeltaTUnit="s"', "").replace(' DeltaT="5" DeltaTUnit="s"', "")
    assert io_module._calib_from_ome(plain, channel=1)["frame_interval_verification"][
        "status"
    ] == "nominal_only"


def test_stk_claiming_calibration_it_does_not_have_is_refused():
    """``SpatialCalibration=1`` is a claim, not a calibration.

    Real MetaMorph files set the flag while leaving ``XCalibration=1.0`` and
    ``CalibrationUnits`` empty. "Claims calibrated, isn't" is a distinct trap
    from "not calibrated" — the flag must not be believed over the unit.
    """
    from mtrack.io import _stk_calibration

    assert _stk_calibration(
        {"SpatialCalibration": 1, "XCalibration": 1.0, "CalibrationUnits": ""}
    ) == {}
    # A real unit is honoured.
    found = _stk_calibration(
        {"SpatialCalibration": 1, "XCalibration": 0.064, "CalibrationUnits": "um"}
    )
    assert abs(found["pixel_size_um"] - 0.064) < 1e-12
    # And an implausible one is still rejected.
    assert "pixel_size_um" not in _stk_calibration(
        {"XCalibration": 4000.0, "CalibrationUnits": "um"}
    )


def test_metamorph_stk_is_accepted():
    """.stk is a TIFF underneath and much published EB3 data ships as one."""
    d = _tmpdir()
    path = os.path.join(d, "movie.stk")
    arr = (np.random.default_rng(1).random((7, 16, 18)) * 1000).astype(np.uint16)
    tifffile.imwrite(path, arr)
    # This synthetic file has an STK suffix but no MetaMorph axis metadata, so
    # tifffile correctly exposes QYX. The caller supplies the intended time
    # axis; a real ambiguous stack must not become time based on its suffix.
    movie = load_movie(path, axes="TYX")
    assert movie.n_frames == 7
    assert movie.shape_yx == (16, 18)
    assert movie.frames.dtype == np.float32


def _rgb_stack(red: int, green: int, blue: int, n: int = 4) -> np.ndarray:
    arr = np.zeros((n, 8, 9, 3), dtype=np.uint8)
    arr[..., 0], arr[..., 1], arr[..., 2] = red, green, blue
    return arr


def test_colour_rgb_tiff_is_refused_not_mixed_to_luminance(tmp_path):
    """Colour samples were averaged into luminance with no warning.

    R=200, G=50, B=200 loaded as 92.69, so a two-fluorophore merge became one
    blended signal, contradicting "channels are selected, never averaged".
    The refusal names the arguments that select one sample instead.
    """
    path = tmp_path / "rgb.tif"
    tifffile.imwrite(
        path, _rgb_stack(200, 50, 200), imagej=True, photometric="rgb",
        metadata={"axes": "TYXS"},
    )
    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].axes == "TYXS"
    with pytest.raises(ValueError, match=r"colour \(RGB\) image.*give axes TYXC and channel 0 \(red\), 1 \(green\) or 2 \(blue\), counted from 0"):
        load_movie(path, pixel_size_um=PX, frame_interval_s=DT)

    green = load_movie(path, axes="TYXC", channel=1, pixel_size_um=PX, frame_interval_s=DT)
    assert green.frames.shape == (4, 8, 9)
    assert np.all(green.frames == 50.0)

    # The same rule for arrays whose caller declared the sample axis.
    with pytest.raises(ValueError, match="colour \\(RGB\\) image"):
        load_movie(_rgb_stack(200, 50, 200), axes="TYXS")
    # A file that already has a channel axis cannot relabel S as C.
    with pytest.raises(ValueError, match="separate channel axis"):
        load_movie(_rgb_stack(200, 50, 200)[:, None], axes="TCYXS")


def test_a_grey_rgb_color_export_is_refused_unless_a_sample_is_chosen(tmp_path):
    """Fiji's Image > Type > RGB Color writes contrast-adjusted 8-bit display values.
    Require an explicit sample selection and verify that it recovers the grey movie's
    pixel values exactly.
    """
    rng = np.random.default_rng(8)
    grey = rng.integers(0, 256, size=(4, 8, 9), dtype=np.uint8)
    rgb = np.repeat(grey[..., None], 3, axis=-1)
    path = tmp_path / "grey_rgb.tif"
    tifffile.imwrite(path, rgb, imagej=True, photometric="rgb", metadata={"axes": "TYXS"})
    with pytest.raises(ValueError) as refused:
        load_movie(path, pixel_size_um=PX, frame_interval_s=DT)
    message = str(refused.value)
    assert message.startswith("grey_rgb.tif is a colour (RGB) image")
    assert "Analyse the original grey-scale acquisition instead." in message
    assert "axes TYXC and channel 0 (red), 1 (green) or 2 (blue), counted from 0" in message

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(
            path, axes="TYXC", channel=0, pixel_size_um=PX, frame_interval_s=DT
        )
    assert np.array_equal(movie.frames, grey.astype(np.float32))
    assert not caught, [str(w.message) for w in caught]

    # An array with one declared sample has no colour to refuse.
    single = load_movie(grey[..., None], axes="TYXS")
    assert np.array_equal(single.frames, grey.astype(np.float32))


def test_an_rgb_tiff_without_imagej_metadata_is_named_as_colour(tmp_path):
    """tifffile reads a plain RGB stack as QYXS; the advice was about positions."""
    path = tmp_path / "plain_rgb.tif"
    tifffile.imwrite(path, _rgb_stack(200, 50, 200, n=5), photometric="rgb")
    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].axes == "QYXS"
    with pytest.raises(ValueError) as refused:
        load_movie(path, pixel_size_um=PX, frame_interval_s=DT)
    message = str(refused.value)
    assert message.startswith("plain_rgb.tif is a colour (RGB) image")
    assert "position" not in message
    assert "give axes TYXC and channel 0 (red), 1 (green) or 2 (blue), counted from 0" in message
    green = load_movie(path, axes="TYXC", channel=1, pixel_size_um=PX, frame_interval_s=DT)
    assert np.all(green.frames == 50.0)


def test_unlabelled_four_plane_stack_is_not_blended_into_one_frame(tmp_path):
    """tifffile stores an unlabelled 3- or 4-plane stack as planar colour.

    The luminance path read these four timepoints as one frame of blended
    "colour", silently. Refusing names the axes that recover the movie.
    """
    frames = (np.arange(4 * 8 * 9).reshape(4, 8, 9) % 251).astype(np.uint16)
    path = tmp_path / "four_planes.tif"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        tifffile.imwrite(path, frames)
    with tifffile.TiffFile(path) as tif:
        if tif.series[0].axes != "SYX":
            pytest.skip("this tifffile no longer stores the stack as samples")
    with pytest.raises(ValueError, match=r"really timepoints.*give axes TYX instead"):
        load_movie(path)
    movie = load_movie(path, axes="TYX", pixel_size_um=PX, frame_interval_s=DT)
    assert np.array_equal(movie.frames, frames.astype(np.float32))


def test_a_multi_page_rgb_stack_is_not_told_to_read_its_samples_as_time(tmp_path: Path) -> None:
    """tifffile reads RGB pages without metadata as IYXS; --axes IYXT then failed."""
    rgb = np.random.default_rng(15).integers(0, 255, (3, 8, 9, 3), dtype=np.uint8)
    path = tmp_path / "rgb_pages.tif"
    tifffile.imwrite(path, rgb, photometric="rgb", metadata=None)
    with tifffile.TiffFile(path) as tif:
        assert tif.series[0].axes == "IYXS"
    with pytest.raises(ValueError) as refused:
        load_movie(path, compute_hash=False)
    message = str(refused.value)
    assert "really timepoints" not in message and "IYXT" not in message
    assert "give axes TYXC and channel 0 (red), 1 (green) or 2 (blue), counted from 0" in message
    movie = load_movie(path, axes="TYXC", channel=1, compute_hash=False)
    np.testing.assert_array_equal(movie.frames, rgb[..., 1].astype(np.float32))


@pytest.mark.parametrize(
    "dtype, samples, photometric, extra",
    [("uint16", 3, "rgb", None), ("uint8", 2, "minisblack", ["unspecified"])],
)
def test_a_sample_image_that_is_not_an_8_bit_colour_export_is_not_called_one(
    tmp_path: Path, dtype: str, samples: int, photometric: str, extra
) -> None:
    """Only 8-bit RGB or RGBA is said to hold display values after contrast adjustment."""
    data = np.random.default_rng(16).integers(0, 200, (3, 8, 9, samples)).astype(dtype)
    path = tmp_path / "samples.tif"
    tifffile.imwrite(path, data, photometric=photometric, planarconfig="contig",
                     extrasamples=extra, metadata={"axes": "TYXS"})
    with pytest.raises(ValueError) as refused:
        load_movie(path, compute_hash=False)
    message = str(refused.value)
    assert message.startswith(f"samples.tif holds {samples} {dtype} samples in each pixel (axes 'TYXS').")
    assert "display values" not in message and "8-bit" not in message
    assert f"give axes TYXC and a channel from 0 to {samples - 1}, counted from 0" in message
    movie = load_movie(path, axes="TYXC", channel=1, compute_hash=False)
    np.testing.assert_array_equal(movie.frames, data[..., 1].astype(np.float32))


def test_video_colour_is_converted_with_a_warning_and_grey_is_exact(
    tmp_path, monkeypatch
):
    """Video has no channel axis to select, so colour is mixed, but not silently."""
    import imageio.v3 as iio

    path = tmp_path / "colour.mp4"
    path.write_bytes(b"fake")
    frames = {"grey": _rgb_stack(37, 37, 37), "colour": _rgb_stack(200, 50, 200)}
    chosen = {"name": "grey"}

    def fake_iterator(_path, *, plugin, **_options):
        yield from frames[chosen["name"]]

    monkeypatch.setattr(io_module, "_video_frame_count", lambda *_args: 4)
    monkeypatch.setattr(iio, "imiter", fake_iterator)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        grey = load_movie(path, compute_hash=False)
    assert np.all(grey.frames == 37.0)
    assert not [w for w in caught if "colour video" in str(w.message)]

    chosen["name"] = "colour"
    with pytest.warns(UserWarning, match=r"colour video.*by up to 150 grey levels"):
        colour = load_movie(path, compute_hash=False)
    expected = 0.2125 * 200 + 0.7154 * 50 + 0.0721 * 200
    assert np.allclose(colour.frames, expected)


def test_inch_is_treated_as_uncalibrated_not_converted():
    """ImageJ writes unit=inch when nothing was ever calibrated.

    Converting it turns a missing measurement into a confident wrong one: a real
    deposited EB3 stack comes out at 84.67 µm per pixel, ~2000x the true 43 nm.
    A parsed value must never be carried while the source says "assumed".
    """
    d = _tmpdir()
    path = os.path.join(d, "inch.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(300.0, 300.0),
        metadata={"axes": "TYX", "unit": "inch", "finterval": 2.0},
    )
    movie = load_movie(path)
    assert movie.calib.source == "assumed", movie.calib
    # The default, not the 84.67 µm the inch conversion would have produced.
    assert movie.calib.pixel_size_um == Calibration().pixel_size_um, movie.calib
    assert _length_to_um(1.0, "inch") is None
    assert _length_to_um(1.0, "in") is None


def test_imagej_cm_without_resolution_is_uncalibrated():
    """A centimetre unit without a resolution must not become 1 cm per pixel.

    A real ImageJ header declared ``unit=cm`` but supplied no XResolution or
    YResolution. Substituting a numeric default of 1 would silently report
    10,000 µm/px and scale every distance and growth rate by the same error.
    """
    d = _tmpdir()
    path = os.path.join(d, "cm_without_resolution.tif")
    arr = _stack(n=7)
    tifffile.imwrite(
        path,
        arr,
        imagej=True,
        metadata={"axes": "TYX", "unit": "cm", "finterval": 2.0},
    )

    # tifffile currently writes nominal 1/1 resolution tags even when the
    # caller supplies no resolution. Rename those IFD entries to private tags
    # so the fixture faithfully represents the deposited header with both tags
    # absent while the pixels and ImageJ metadata still come from imwrite.
    tag_offsets = []
    with tifffile.TiffFile(path) as tif:
        byteorder = "little" if tif.byteorder == "<" else "big"
        for page in tif.pages:
            tag_offsets.extend(
                [
                    (page.tags["XResolution"].offset, 65000),
                    (page.tags["YResolution"].offset, 65001),
                ]
            )
    with open(path, "r+b") as fh:
        for offset, replacement in tag_offsets:
            fh.seek(offset)
            fh.write(replacement.to_bytes(2, byteorder=byteorder))

    with tifffile.TiffFile(path) as tif:
        assert "XResolution" not in tif.pages[0].tags
        assert "YResolution" not in tif.pages[0].tags

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert movie.n_frames == 7
    assert movie.calib.pixel_size_um == Calibration().pixel_size_um, movie.calib
    assert movie.calib.frame_interval_s == 2.0, movie.calib
    assert movie.calib.source == "assumed", movie.calib
    assert not caught, "missing XResolution must not be replaced with 1 px/cm"


def test_anisotropic_imagej_pixels_are_refused_not_collapsed_to_x():
    """Non-square pixels are resampled to square, never collapsed to X.

    ``_calib_from_imagej`` read ``XResolution`` and never ``YResolution``, so a
    2:1 movie was ingested as though X described both axes -- while still
    claiming ``calibration_source="metadata"``. Every distance with a Y
    component then came out wrong by the pixel aspect ratio, silently. Now Y
    is interpolated onto X's spacing, so the one pixel size is right for both.
    """
    d = _tmpdir()
    path = os.path.join(d, "aniso.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True,
        resolution=(1.0 / 0.065, 1.0 / 0.130),   # 65 nm along X, 130 nm along Y
        metadata={"axes": "TYX", "unit": "um", "finterval": 2.0},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)

    assert movie.calib.pixel_size_um == pytest.approx(0.065), movie.calib
    assert movie.calib.pixel_size_source == "metadata", movie.calib
    rows = _stack().shape[1]
    assert movie.frames.shape[1] == 2 * rows - 1  # Y resampled 2x, no extrapolation
    # The time axis is independent and stays calibrated.
    assert movie.calib.frame_interval_s == 2.0
    messages = [str(w.message) for w in caught]
    assert any("non-square pixels" in m for m in messages), messages
    # Not the implausible-range warning: 0.065 µm is a perfectly ordinary
    # pixel size, it just is not the only one this file declares.
    assert not any("plausible range" in m for m in messages), messages


def test_anisotropic_ome_pixels_are_refused():
    """The same rule via PhysicalSizeX/PhysicalSizeY."""
    d = _tmpdir()
    path = os.path.join(d, "aniso.ome.tif")
    arr = _stack()
    tifffile.imwrite(
        path, arr[:, None], ome=True,
        metadata={
            "axes": "TCYX",
            "PhysicalSizeX": 0.065, "PhysicalSizeXUnit": "µm",
            "PhysicalSizeY": 0.130, "PhysicalSizeYUnit": "µm",
            "TimeIncrement": 1.5, "TimeIncrementUnit": "s",
        },
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert movie.calib.pixel_size_um == pytest.approx(0.065), movie.calib
    assert movie.calib.source == "metadata", movie.calib
    assert movie.meta._pixel_resample["axis"] == "Y"
    assert any("non-square pixels" in str(w.message) for w in caught)


def test_rational_rounding_between_x_and_y_is_not_anisotropy():
    """The guard must not fire on the last-bit disagreement of TIFF rationals.

    Resolution tags are rationals, so a writer can round X and Y to values that
    differ far below any real difference in sampling. Refusing those would
    uncalibrate ordinary square-pixel movies.
    """
    d = _tmpdir()
    path = os.path.join(d, "near.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True,
        resolution=(1.0 / 0.0650000, 1.0 / 0.0650003),
        metadata={"axes": "TYX", "unit": "um", "finterval": 2.0},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert abs(movie.calib.pixel_size_um - 0.065) < 1e-6, movie.calib
    assert movie.calib.source == "metadata", movie.calib
    assert not any("non-square" in str(w.message) for w in caught)


def test_implausible_pixel_size_is_discarded_with_a_warning():
    """A value outside light-microscopy range is a misread unit, not a measurement."""
    d = _tmpdir()
    # 1 px per metre -> 10^6 µm/px, far above the 10 µm ceiling.
    path = os.path.join(d, "absurd.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(1.0, 1.0),
        metadata={"axes": "TYX", "unit": "m", "finterval": 2.0},
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        movie = load_movie(path)
    assert movie.calib.pixel_size_um == Calibration().pixel_size_um, movie.calib
    assert movie.calib.source == "assumed"
    assert any("plausible range" in str(w.message) for w in caught), [
        str(w.message) for w in caught
    ]

    # And the bounds themselves.
    assert _plausible_pixel_size_um(0.107) == 0.107
    assert _plausible_pixel_size_um(MIN_PIXEL_SIZE_UM) == MIN_PIXEL_SIZE_UM
    assert _plausible_pixel_size_um(MAX_PIXEL_SIZE_UM) == MAX_PIXEL_SIZE_UM
    for bad in (0.0, -1.0, 1e-6, 1e6, float("nan"), float("inf"), None):
        assert _plausible_pixel_size_um(bad) is None, bad


def test_user_calibration_overrides_metadata():
    d = _tmpdir()
    path = os.path.join(d, "ij.tif")
    tifffile.imwrite(
        path, _stack(), imagej=True, resolution=(1 / PX, 1 / PX),
        metadata={"axes": "TYX", "finterval": DT, "unit": "um"},
    )
    movie = load_movie(path, pixel_size_um=0.05, frame_interval_s=0.1)
    assert movie.calib.pixel_size_um == 0.05
    assert movie.calib.frame_interval_s == 0.1
    assert movie.calib.source == "user"


@pytest.mark.parametrize("bad", [0.0, -0.1, np.nan, np.inf, -np.inf])
def test_calibration_rejects_non_positive_or_non_finite_values(bad):
    """No construction path may create confident but meaningless units."""
    with pytest.raises(ValueError, match="pixel_size_um.*positive finite"):
        Calibration(pixel_size_um=bad, frame_interval_s=2.0, source="user")
    with pytest.raises(ValueError, match="frame_interval_s.*positive finite"):
        Calibration(pixel_size_um=0.107, frame_interval_s=bad, source="user")

    with pytest.raises(ValueError, match="pixel_size_um.*positive finite"):
        load_movie(_stack(), axes="TYX", pixel_size_um=bad, frame_interval_s=2.0)
    with pytest.raises(ValueError, match="frame_interval_s.*positive finite"):
        load_movie(_stack(), axes="TYX", pixel_size_um=0.107, frame_interval_s=bad)


@pytest.mark.parametrize(
    "bad",
    [True, "0.107", pytest.param(10**10000, id="huge-integer")],
)
def test_calibration_rejects_coerced_or_unrepresentable_values(bad):
    """Truthiness and numeric-looking text are not physical measurements."""
    with pytest.raises(ValueError, match="pixel_size_um.*positive finite"):
        Calibration(pixel_size_um=bad, frame_interval_s=2.0, source="user")
    with pytest.raises(ValueError, match="pixel_size_um.*positive finite"):
        load_movie(_stack(), axes="TYX", pixel_size_um=bad, frame_interval_s=2.0)

    with pytest.raises(ValueError, match="frame_interval_s.*positive finite"):
        Calibration(pixel_size_um=0.107, frame_interval_s=bad, source="user")
    with pytest.raises(ValueError, match="frame_interval_s.*positive finite"):
        load_movie(_stack(), axes="TYX", pixel_size_um=0.107, frame_interval_s=bad)


def test_calibration_rejects_an_unknown_source():
    with pytest.raises(ValueError, match="Calibration.source.*metadata.*user.*assumed"):
        Calibration(pixel_size_um=0.107, frame_interval_s=2.0, source="guessed")


def test_missing_calibration_is_assumed_not_invented():
    """A plain TIFF with no scale must be flagged 'assumed'."""
    d = _tmpdir()
    path = os.path.join(d, "plain.tif")
    tifffile.imwrite(path, _stack())
    movie = load_movie(path, axes="TYX")
    assert movie.calib.source == "assumed"
    assert movie.calib.pixel_size_um == Calibration().pixel_size_um
    assert movie.calib.frame_interval_s == Calibration().frame_interval_s

    # Half-supplied calibration is still 'assumed' -- one guessed value makes
    # every derived speed wrong by an unknown factor.
    half = load_movie(path, axes="TYX", pixel_size_um=0.107)
    assert half.calib.pixel_size_um == 0.107
    assert half.calib.source == "assumed", half.calib


def test_per_axis_calibration_provenance_survives_fallback_values_and_stride():
    # Explicit values equal to the numeric fallbacks are still measurements;
    # provenance must not be reverse-engineered from equality.
    explicit = load_movie(
        _stack(), axes="TYX", pixel_size_um=0.1, frame_interval_s=1.0
    )
    assert explicit.calib.source == "user"
    assert explicit.calib.pixel_size_source == "user"
    assert explicit.calib.frame_interval_source == "user"

    partial = load_movie(_stack(), axes="TYX", pixel_size_um=0.1)
    assert partial.calib.source == "assumed"
    assert partial.calib.pixel_size_source == "user"
    assert partial.calib.frame_interval_source == "assumed"

    # Striding changes the fallback number but not its origin. A 1 s fallback
    # becoming 2 s must never be mistaken for a supplied interval.
    stack = _stack()
    unknown = load_movie(stack, axes="TYX", frame_range=(0, len(stack), 2))
    assert unknown.calib.frame_interval_s == 2.0
    assert unknown.calib.source == "assumed"
    assert unknown.calib.pixel_size_source == "assumed"
    assert unknown.calib.frame_interval_source == "assumed"


def test_channel_and_z_selection():
    d = _tmpdir()
    path = os.path.join(d, "hyper.tif")
    rng = np.random.default_rng(1)
    # (T, Z, C, Y, X)
    arr = (rng.random((4, 3, 2, 12, 14)) * 1000).astype(np.uint16)
    arr[:, :, 1] += 5000  # channel 1 is much brighter
    tifffile.imwrite(path, arr, imagej=True, metadata={"axes": "TZCYX"})

    ch0 = load_movie(path, channel=0, z="max")
    ch1 = load_movie(path, channel=1, z="max")
    assert ch0.frames.shape == (4, 12, 14)
    assert ch1.frames.mean() > ch0.frames.mean() + 4000
    assert ch0.meta.channel == 0
    assert ch0.meta.z_reduction == "max"
    assert ch0.meta.axes_override is None
    assert ch0.meta.raw_axes == "TZCYX"
    assert ch0.meta.effective_axes == "TZCYX"
    assert ch0.meta.axis_interpretation_source == "metadata"

    # z='max' must equal an explicit max projection of the chosen channel.
    expected = arr[:, :, 0].max(axis=1).astype(np.float32)
    assert np.allclose(ch0.frames, expected)

    mid = load_movie(path, channel=0, z=1)
    assert np.allclose(mid.frames, arr[:, 1, 0].astype(np.float32))
    assert mid.meta.z_reduction == 1
    assert np.allclose(
        load_movie(path, channel=0, z="mean").frames,
        arr[:, :, 0].mean(axis=1).astype(np.float32), atol=1e-3,
    )

    explicit = load_movie(path, channel=0, z="middle", axes="tzcyx")
    assert explicit.meta.z_reduction == "middle"
    assert explicit.meta.axes_override == "TZCYX"
    assert explicit.meta.raw_axes == "TZCYX"
    assert explicit.meta.effective_axes == "TZCYX"
    assert explicit.meta.axis_interpretation_source == "user"

    for bad, needle in ((5, "channel"), (-1, "channel")):
        try:
            load_movie(path, channel=bad)
        except ValueError as exc:
            assert "channel" in str(exc)
        else:
            raise AssertionError(f"channel={bad} should have raised")

    for bad in (True, -1, 1.5, ["max"]):
        with pytest.raises(ValueError, match="z must|nonnegative"):
            load_movie(path, z=bad)


def test_frame_range():
    d = _tmpdir()
    path = os.path.join(d, "plain.tif")
    arr = _stack(n=10)
    tifffile.imwrite(path, arr)
    assert load_movie(path, axes="TYX", frame_range=(2, 6)).frames.shape[0] == 4
    assert load_movie(path, axes="TYX", frame_range=(0, 10, 2)).frames.shape[0] == 5
    assert load_movie(path, axes="TYX", frame_range=slice(1, 4)).frames.shape[0] == 3
    assert load_movie(path, axes="TYX", frame_range=range(0, 8, 4)).frames.shape[0] == 2
    assert np.allclose(
        load_movie(path, axes="TYX", frame_range=(2, 6)).frames,
        arr[2:6].astype(np.float32),
    )
    try:
        load_movie(path, axes="TYX", frame_range=(8, 8))
    except ValueError as exc:
        assert "zero frames" in str(exc)
    else:
        raise AssertionError("an empty frame_range should have raised")


def test_tyx_tiff_frame_range_reads_only_selected_pages(tmp_path, monkeypatch):
    """The bounded path must not materialise the unselected TIFF frames."""
    path = tmp_path / "paged.ome.tif"
    array = np.arange(12 * 16 * 20, dtype=np.uint16).reshape(12, 16, 20)
    tifffile.imwrite(path, array, ome=True, metadata={"axes": "TYX"})

    original = tifffile.TiffPageSeries.asarray
    calls = []

    def watched(series, *args, **kwargs):
        key = kwargs.get("key", args[0] if args else None)
        calls.append(key)
        if key is None:
            raise AssertionError("frame_range attempted to materialise the full series")
        return original(series, *args, **kwargs)

    monkeypatch.setattr(tifffile.TiffPageSeries, "asarray", watched)
    movie = load_movie(path, frame_range=(2, 11, 3), compute_hash=False)

    assert calls == [[2, 5, 8]]
    np.testing.assert_array_equal(movie.frames, array[[2, 5, 8]].astype(np.float32))
    assert movie.meta.__dict__["_source_n_frames"] == 12
    assert movie.meta.__dict__["_source_frame_indices"] == [2, 5, 8]
    assert movie.meta.raw_axes == "TYX"
    assert movie.meta.effective_axes == "TYX"
    assert movie.meta.axis_interpretation_source == "metadata"

    single = load_movie(path, frame_range=(4, 5), compute_hash=False)
    assert calls[-1] == [4]
    assert single.frames.shape == (1, 16, 20)
    np.testing.assert_array_equal(single.frames[0], array[4].astype(np.float32))


def test_hyperstack_frame_range_reads_only_the_selected_pages(tmp_path, monkeypatch):
    """Flattened page indices map time, Z and channel. For frames 1 and 3, both Z planes
    and channel 1 the indices are ``t*4 + z*2 + 1``.
    """
    path = tmp_path / "hyper.tif"
    array = np.arange(5 * 2 * 2 * 8 * 9, dtype=np.uint16).reshape(5, 2, 2, 8, 9)
    tifffile.imwrite(path, array, imagej=True, metadata={"axes": "TZCYX"})

    original = tifffile.TiffPageSeries.asarray
    calls = []

    def watched(series, *args, **kwargs):
        calls.append(kwargs.get("key", args[0] if args else None))
        return original(series, *args, **kwargs)

    monkeypatch.setattr(tifffile.TiffPageSeries, "asarray", watched)
    movie = load_movie(
        path,
        channel=1,
        z="max",
        frame_range=(1, 5, 2),
        compute_hash=False,
    )

    assert calls == [[5, 7, 13, 15]]
    np.testing.assert_array_equal(
        movie.frames, array[1:5:2, :, 1].max(axis=1).astype(np.float32)
    )
    assert movie.meta.__dict__["_source_n_frames"] == 5
    assert movie.meta.__dict__["_source_frame_indices"] == [1, 3]


def test_video_frame_range_stops_decoder_at_last_requested_frame(
    tmp_path, monkeypatch
):
    """A bounded plugin run must not decode one frame beyond its selection.

    An enumerate-and-break implementation pulls frame 9 before noticing that
    frame 8 was the final request.  This iterator raises on that extra pull, so
    the test discriminates actual decoder demand rather than inspecting only
    the returned array.
    """
    import imageio.v3 as iio

    path = tmp_path / "bounded.mp4"
    path.write_bytes(b"container bytes are replaced by the fake backend")
    pulled: list[tuple[str, int]] = []

    def fake_iterator(_path, *, plugin, **options):
        # Each source frame is passed on once, not resampled to a constant rate.
        assert options["output_params"][-2:] in (
            ["-fps_mode", "passthrough"], ["-vsync", "0"]
        )
        for index in range(12):
            if index > 8:
                raise AssertionError("decoder pulled beyond source frame 8")
            pulled.append((plugin, index))
            yield np.full((4, 5), index, dtype=np.uint8)

    monkeypatch.setattr(io_module, "_video_frame_count", lambda *_args: 12)
    # imageio-ffmpeg is an optional extra, so this test must not need its
    # executable: without one the loader has no passthrough option to send and
    # the assertion in the fake iterator fails, as it did on a Linux runner
    # installed with ``.[dev]`` only. The stub stands for a current FFmpeg.
    monkeypatch.setattr(
        io_module, "_ffmpeg", lambda: ("/nonexistent/ffmpeg", frozenset({"fps_mode"}))
    )
    monkeypatch.setattr(io_module, "_video_header", lambda *_args: (None, None))
    monkeypatch.setattr(iio, "imiter", fake_iterator)

    with pytest.warns(UserWarning, match="lossily-compressed"):
        movie = load_movie(
            path,
            frame_range=(2, 10, 3),
            frame_interval_s=2.0,
            pixel_size_um=0.1,
            compute_hash=False,
        )

    assert [float(frame[0, 0]) for frame in movie.frames] == [2.0, 5.0, 8.0]
    assert pulled == [("FFMPEG", index) for index in range(9)]
    assert movie.meta.__dict__["_source_n_frames"] == 12
    assert movie.meta.__dict__["_source_frame_indices"] == [2, 5, 8]
    assert movie.meta.__dict__["_frame_range"] == [2, 10, 3]
    assert movie.calib.frame_interval_s == pytest.approx(6.0)


def test_video_frame_range_preserves_negative_slice_and_empty_selection(
    tmp_path, monkeypatch
):
    """Streaming uses the same resolved Python slice contract as array input."""
    import imageio.v3 as iio

    path = tmp_path / "slice.mp4"
    path.write_bytes(b"fake")
    pulled: list[int] = []

    def fake_iterator(_path, *, plugin, **_options):
        assert plugin == "FFMPEG"
        for index in range(12):
            pulled.append(index)
            yield np.full((2, 3), index, dtype=np.uint8)

    monkeypatch.setattr(io_module, "_video_frame_count", lambda *_args: 12)
    monkeypatch.setattr(iio, "imiter", fake_iterator)

    with pytest.warns(UserWarning, match="lossily-compressed"):
        movie = load_movie(
            path,
            frame_range=slice(-5, None, 2),
            compute_hash=False,
        )
    assert [float(frame[0, 0]) for frame in movie.frames] == [7.0, 9.0, 11.0]
    assert pulled == list(range(12))
    assert movie.meta.__dict__["_source_frame_indices"] == [7, 9, 11]
    assert movie.meta.__dict__["_frame_range"] == [-5, None, 2]

    def must_not_decode(*_args, **_kwargs):
        raise AssertionError("an empty selection reached the decoder")

    monkeypatch.setattr(iio, "imiter", must_not_decode)
    with pytest.raises(ValueError, match="selected zero frames"):
        load_movie(path, frame_range=(20, 30), compute_hash=False)


def test_complex_tiff_range_is_budgeted_by_the_planes_it_reads(
    tmp_path, monkeypatch
):
    """The selected TZCYX pages decode to 576 bytes (2 frames × 2 Z × 1 channel × 8 × 9
    uint16). Add 576 bytes for the 2 × 8 × 9 float32 copy and 576 bytes for a
    projection plane at 8 bytes per pixel.
    """
    path = tmp_path / "complex.tif"
    array = np.arange(4 * 2 * 2 * 8 * 9, dtype=np.uint16).reshape(4, 2, 2, 8, 9)
    tifffile.imwrite(path, array, imagej=True, metadata={"axes": "TZCYX"})

    calls = []
    original = tifffile.TiffPageSeries.asarray

    def watched(series, *args, **kwargs):
        calls.append(kwargs.get("key", args[0] if args else None))
        return original(series, *args, **kwargs)

    monkeypatch.setattr(tifffile.TiffPageSeries, "asarray", watched)
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", "1727")
    with pytest.raises(
        ValueError,
        match=r"needs 1,728 bytes: 576 bytes of decoded pixels plus 1,152 bytes "
        r"for the float32 copy mtrack analyses and one plane of its Z projection",
    ):
        load_movie(path, frame_range=(0, 2), compute_hash=False)
    assert calls == [], "the memory preflight must run before pixel materialization"
    monkeypatch.setenv("MTRACK_MAX_DECODE_BYTES", "1728")
    movie = load_movie(path, frame_range=(0, 2), compute_hash=False)
    assert calls == [[0, 2, 4, 6]]
    np.testing.assert_array_equal(
        movie.frames, array[0:2, :, 0].max(axis=1).astype(np.float32)
    )


def test_frame_range_stride_scales_the_frame_interval():
    """A stride changes the interval between retained frames. The same moving comet must
    have the same measured speed at either sampling interval.
    """
    d = _tmpdir()
    path = os.path.join(d, "strided.tif")
    tifffile.imwrite(path, _stack(n=12), imagej=True,
                     metadata={"unit": "um", "finterval": 2.0, "axes": "TYX"})

    assert load_movie(path).calib.frame_interval_s == 2.0
    assert load_movie(path, frame_range=(0, 12, 1)).calib.frame_interval_s == 2.0
    assert load_movie(path, frame_range=(0, 12, 2)).calib.frame_interval_s == 4.0
    assert load_movie(path, frame_range=(0, 12, 3)).calib.frame_interval_s == 6.0
    assert load_movie(path, frame_range=slice(0, 12, 4)).calib.frame_interval_s == 8.0

    # A displacement of one pixel per retained frame is twice the real speed
    # when only every other frame was kept, and the interval has to absorb that.
    full = load_movie(path)
    strided = load_movie(path, frame_range=(0, 12, 2))
    assert np.isclose(
        full.calib.speed_px_per_frame_to_um_min(1.0),
        strided.calib.speed_px_per_frame_to_um_min(2.0),
    )


def test_load_npy_and_array():
    d = _tmpdir()
    path = os.path.join(d, "a.npy")
    arr = _stack(n=5).astype(np.float32)
    np.save(path, arr)
    with pytest.raises(ValueError, match="does not store axis labels"):
        load_movie(path, pixel_size_um=PX, frame_interval_s=DT)
    movie = load_movie(path, axes="TYX", pixel_size_um=PX, frame_interval_s=DT)
    assert movie.frames.shape == arr.shape
    assert movie.calib.source == "user"
    assert movie.meta.sha256 is not None
    assert movie.meta.raw_axes is None
    assert movie.meta.effective_axes == "TYX"
    assert movie.meta.axis_interpretation_source == "user"

    with pytest.raises(ValueError, match="has no axis labels"):
        load_movie(arr, pixel_size_um=PX, frame_interval_s=DT)
    direct = load_movie(arr, axes="TYX", pixel_size_um=PX, frame_interval_s=DT)
    assert direct.frames.shape == arr.shape
    assert direct.meta.path is None and direct.meta.sha256 is None
    assert np.allclose(direct.frames, arr)
    assert direct.meta.raw_axes is None
    assert direct.meta.effective_axes == "TYX"
    assert direct.meta.axis_interpretation_source == "user"


def test_unsupported_and_vendor_formats_raise_helpfully():
    d = _tmpdir()
    for name, exc_type, needles in (
        ("m.nd2", ValueError, ("m.nd2", "Nikon ND2")),
        ("m.czi", ValueError, ("m.czi", "Zeiss CZI")),
        ("m.xyz", ValueError, ("Unsupported", ".tif")),
    ):
        path = os.path.join(d, name)
        open(path, "wb").write(b"\x00" * 16)
        try:
            load_movie(path)
        except exc_type as exc:
            for needle in needles:
                assert needle in str(exc), (name, needle, str(exc))
        else:
            raise AssertionError(f"{name} should have raised {exc_type.__name__}")

    try:
        load_movie(os.path.join(d, "nope.tif"))
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("a missing file should raise FileNotFoundError")


def test_video_without_backend_raises_actionably():
    """No video codec is installed in this env; the error must say what to do."""
    d = _tmpdir()
    path = os.path.join(d, "m.mp4")
    open(path, "wb").write(b"\x00" * 512)
    from mtrack.io import MovieAnswer, _ffmpeg

    try:
        load_movie(path)
    except MovieAnswer as exc:
        if _ffmpeg() is not None:
            assert exc.kind == "unreadable" and "TIFF" in str(exc), exc
        else:
            assert exc.kind == "reader" and "python -m pip install -e 'python[video]'" in str(exc), exc
    except (RuntimeError, ImportError) as exc:
        message = str(exc)
        assert "python -m pip install -e 'python[video]'" in message, message
        assert "TIFF" in message or "tif" in message, message
    except Exception as exc:  # pragma: no cover - a codec is installed after all
        raise AssertionError(f"unexpected error type {type(exc).__name__}: {exc}") from exc
    else:
        print("    (a video backend IS available; skipped the no-backend assertion)")


def test_sha256_matches_hashlib():
    import hashlib

    d = _tmpdir()
    path = os.path.join(d, "blob.bin")
    payload = os.urandom(3 * (1 << 20) + 17)   # spans several read chunks
    open(path, "wb").write(payload)
    assert sha256_file(path) == hashlib.sha256(payload).hexdigest()


# --------------------------------------------------------------------------
# result serialisation
# --------------------------------------------------------------------------


def _example_result() -> Result:
    frames, truth = moving_spots_movie(n_frames=10, seed=3)
    calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="user")
    det = detections_from_truth(truth)
    points, params = link(det, calib, max_distance_px=6.0, return_params=True)
    stats = track_statistics(points, calib)
    result = Result(
        source=SourceMeta(
            filename="synthetic.tif", path="/tmp/synthetic.tif", sha256="a" * 64,
            n_frames=10, height_px=128, width_px=128, dtype="uint16", channel=0,
        ),
        calib=calib,
        params={"link": params},
        detections=det,
        points=points,
        track_stats=stats,
        summary={"n_detections": len(det), "n_tracks": int(points["track_id"].nunique())},
        qc={"linking_distance_px": 6.0, "mean_snr": 10.0},
    )
    result.add_flag("warn", "few_tracks", "Only a handful of tracks.")
    return result


def _result_with_path_speed_report() -> Result:
    result = _example_result()
    n = len(result.track_stats)
    assert n >= 3
    result.track_stats["mean_speed_um_min"] = np.arange(1, n + 1, dtype=float) * 10
    result.track_stats["speed_sd_um_min"] = 0.5
    result.track_stats.loc[result.track_stats.index[-1], "mean_speed_um_min"] = np.nan
    speeds = result.track_stats["mean_speed_um_min"].dropna().to_numpy()
    excluded = int(result.track_stats.iloc[0]["track_id"])
    raw = float(np.median(speeds))
    eligible = float(np.median(speeds[1:]))
    result.summary.update(median_path_speed_um_min=raw, median_speed_um_min=raw)
    result.qc.update({
        "median_speed_um_min": eligible,
        "path_speed_unreliable_track_ids": [excluded],
        "path_speed_report": {
            "raw_median_um_min": raw,
            "reportable_median_um_min": eligible,
            "n_tracks_considered": n - 1,
            "n_tracks_eligible": n - 2,
            "n_tracks_excluded": 1,
            "n_tracks_unavailable": 1,
            "population_scope": "all_tracks",
            "exclusion_reason": "path_speed_unreliable",
        },
    })
    return result


def test_path_speed_report_roundtrip_preserves_raw_measurements_and_csv_status(tmp_path):
    result = _result_with_path_speed_report()
    before = result.track_stats.copy(deep=True)
    path = write_result(result, tmp_path / "review.json")
    loaded = read_result(path)
    pd.testing.assert_series_equal(
        loaded.track_stats["mean_speed_um_min"], before["mean_speed_um_min"],
        check_dtype=False,
    )
    assert loaded.summary["median_path_speed_um_min"] == result.summary["median_path_speed_um_min"]
    assert loaded.qc["path_speed_report"] == result.qc["path_speed_report"]
    again = write_result(loaded, tmp_path / "again.json")
    assert json.loads(path.read_text())["result_id"] == json.loads(again.read_text())["result_id"]
    csv = pd.read_csv(write_csv(loaded, tmp_path / "raw")[0], skiprows=3)
    assert csv.loc[0, "mean_path_speed_um_min"] == 10.0
    assert csv["path_speed_qc_status"].tolist() == ["excluded", *(["eligible"] * (len(csv) - 2)), "unavailable"]
    loaded.qc.pop("path_speed_report")
    csv = pd.read_csv(write_csv(loaded, tmp_path / "legacy")[0], skiprows=3)
    assert set(csv["path_speed_qc_status"]) == {"not_assessed"}


@pytest.mark.parametrize("case", [
    "fractional_count", "boolean_count", "negative_count", "wrong_population",
    "wrong_raw_median", "wrong_reportable_median", "null_reportable_median",
    "duplicate_exclusion", "missing_exclusion", "wrong_alias", "unknown_scope",
    "curation_scope_conflict", "wrong_raw_summary", "wrong_raw_summary_alias",
])
def test_path_speed_report_rejects_resigned_contradictions(tmp_path, case):
    path = write_result(_result_with_path_speed_report(), tmp_path / "bad.json")
    doc = json.loads(path.read_text())
    report = doc["qc"]["path_speed_report"]
    if case == "fractional_count": report["n_tracks_eligible"] = 1.9
    elif case == "boolean_count": report["n_tracks_excluded"] = True
    elif case == "negative_count": report["n_tracks_unavailable"] = -1
    elif case == "wrong_population": report["n_tracks_considered"] += 1
    elif case == "wrong_raw_median": report["raw_median_um_min"] += 2
    elif case == "wrong_reportable_median": report["reportable_median_um_min"] += 2
    elif case == "null_reportable_median": report["reportable_median_um_min"] = None
    elif case == "duplicate_exclusion": doc["qc"]["path_speed_unreliable_track_ids"] *= 2
    elif case == "missing_exclusion": doc["qc"]["path_speed_unreliable_track_ids"] = [999999]
    elif case == "wrong_alias": doc["qc"]["median_speed_um_min"] += 2
    elif case == "unknown_scope": report["population_scope"] = "chosen_after_effect"
    elif case == "curation_scope_conflict":
        doc["params"]["curation"] = {"qc_scope": "non_rejected"}
        doc["tracks"][0]["status"] = "rejected"
    elif case == "wrong_raw_summary": doc["summary"]["median_path_speed_um_min"] += 2
    elif case == "wrong_raw_summary_alias": doc["summary"]["median_speed_um_min"] += 2
    doc["result_id"] = _document_result_identity(doc)
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="path_speed"):
        read_result(path)


def test_path_speed_report_projects_population_when_calibration_is_withdrawn(tmp_path):
    result = _result_with_path_speed_report()
    before = deepcopy(result.qc)
    result.calib = Calibration(source="assumed")
    path = write_result(result, tmp_path / "unknown-calibration.json")
    doc = json.loads(path.read_text())
    report = doc["qc"]["path_speed_report"]
    assert report["n_tracks_considered"] == report["n_tracks_eligible"] == report["n_tracks_excluded"] == 0
    assert report["n_tracks_unavailable"] == len(doc["tracks"])
    assert report["raw_median_um_min"] is report["reportable_median_um_min"] is None
    assert all(track["mean_speed_um_min"] is None for track in doc["tracks"])
    assert result.qc == before
    assert read_result(path).qc["path_speed_report"] == report


def test_write_result_matches_schema():
    result = _example_result()
    d = _tmpdir()
    path = write_result(result, os.path.join(d, "r.json"))
    doc = json.load(open(path))

    assert doc["schema"] == SCHEMA_RESULT
    assert doc["mtrack_version"] == MTRACK_VERSION
    assert doc["result_id"].startswith("sha256:")
    assert len(doc["result_id"]) == 71
    # UTC ISO-8601 with a Z, no offset, no microseconds.
    assert doc["generated_at"].endswith("Z") and "T" in doc["generated_at"]
    assert len(doc["generated_at"]) == 20, doc["generated_at"]

    src = doc["source"]
    for key in ("filename", "path", "sha256", "n_frames", "height_px", "width_px",
                "dtype", "channel", "pixel_size_um", "frame_interval_s",
                "calibration_source", "raw_axes", "effective_axes",
                "axis_interpretation_source"):
        assert key in src, key
    assert src["pixel_size_um"] == PX
    assert src["calibration_source"] == "user"
    assert src["z_reduction"] is None
    assert src["axes_override"] is None
    assert src["raw_axes"] is None
    assert src["effective_axes"] is None
    assert src["axis_interpretation_source"] is None

    track = doc["tracks"][0]
    for key in ("id", "start_frame", "end_frame", "n_points", "n_gaps", "points",
                "duration_s", "displacement_um", "path_length_um", "straightness",
                "mean_speed_um_min", "speed_sd_um_min", "direction_rad", "msd_alpha"):
        assert key in track, key
    point = track["points"][0]
    assert set(point) == {"frame", "y_px", "x_px", "det_id", "gap"}
    assert isinstance(point["gap"], bool)
    assert isinstance(point["frame"], int)

    detection = doc["detections"][0]
    assert set(detection) == {"frame", "id", "y_px", "x_px", "intensity", "snr",
                              "sigma_px", "angle_rad", "elongation"}
    assert doc["qc"]["flags"][0]["code"] == "few_tracks"
    assert doc["qc"]["flags"][0]["level"] == "warn"


def test_writer_rejects_nested_table_rows_that_would_be_silently_lost(tmp_path):
    result = _example_result()
    duplicate_stat = result.track_stats.iloc[[0]].copy()
    duplicate_stat["mean_speed_um_min"] = 999.0
    result.track_stats = pd.concat(
        [result.track_stats, duplicate_stat], ignore_index=True
    )
    with pytest.raises(ValueError, match="track_stats contains duplicate"):
        write_result(result, tmp_path / "duplicate-stats.json")

    result = _example_result()
    orphan_stat = result.track_stats.iloc[[0]].copy()
    orphan_stat["track_id"] = 999
    result.track_stats = pd.concat(
        [result.track_stats, orphan_stat], ignore_index=True
    )
    with pytest.raises(ValueError, match="track_stats references tracks absent"):
        write_result(result, tmp_path / "orphan-stat.json")

    result = _example_result()
    result.segments = pd.DataFrame(
        [
            {
                "track_id": 999,
                "segment_index": 0,
                "kind": "growth",
                "start_frame": 0,
                "end_frame": 1,
                "duration_s": 2.0,
                "length_um": 0.1,
                "speed_um_min": 3.0,
                "r2": 1.0,
            }
        ]
    )
    with pytest.raises(ValueError, match="segments references tracks absent"):
        write_result(result, tmp_path / "orphan-segment.json")


def test_writer_rejects_duplicate_segment_keys_and_detection_references(tmp_path):
    result = _example_result()
    tid = int(result.points["track_id"].iloc[0])
    segment = {
        "track_id": tid,
        "segment_index": 0,
        "kind": "growth",
        "start_frame": int(result.points["frame"].min()),
        "end_frame": int(result.points["frame"].max()),
        "duration_s": 2.0,
        "length_um": 0.1,
        "speed_um_min": 3.0,
        "r2": 1.0,
    }
    result.segments = pd.DataFrame([segment, dict(segment)])
    with pytest.raises(ValueError, match="segments contains duplicate"):
        write_result(result, tmp_path / "duplicate-segments.json")

    result = _example_result()
    duplicate = result.points.iloc[[0]].copy()
    duplicate["track_id"] = int(result.points["track_id"].max()) + 1
    result.points = pd.concat([result.points, duplicate], ignore_index=True)
    with pytest.raises(ValueError, match="referenced by more than one track point"):
        write_result(result, tmp_path / "duplicate-reference.json")


def test_writer_rejects_detector_measurements_on_interpolated_gaps(tmp_path):
    result = _example_result()
    result.points = result.points.copy()
    index = result.points.index[0]
    result.points.loc[index, "gap"] = True
    result.points.loc[index, "det_id"] = -1
    result.points.loc[index, "tip_y_px"] = result.points.loc[index, "y_px"]
    result.points.loc[index, "tip_x_px"] = result.points.loc[index, "x_px"]
    with pytest.raises(ValueError, match="tip_y_px.*interpolated gap"):
        write_result(result, tmp_path / "invented-gap-measurement.json")


def test_shared_result_redacts_local_path_and_serializes_axis_provenance(tmp_path):
    result = _example_result()
    result.source.path = tmp_path / "movie.ome.tif"
    result.source.axes_override = "TYX"
    result.source.raw_axes = "QYX"
    result.source.effective_axes = "TYX"
    result.source.axis_interpretation_source = "user"

    path = write_result(result, tmp_path / "result.json")
    document = json.loads(path.read_text())
    assert document["source"]["path"] is None
    assert str(tmp_path) not in path.read_text()
    assert document["source"]["raw_axes"] == "QYX"
    assert document["source"]["effective_axes"] == "TYX"
    assert document["source"]["axis_interpretation_source"] == "user"

    loaded = read_result(path)
    assert loaded.source.path is None
    assert loaded.source.raw_axes == "QYX"
    assert loaded.source.effective_axes == "TYX"
    assert loaded.source.axis_interpretation_source == "user"


def test_result_identity_and_exports_ignore_categorical_sort_metadata(tmp_path):
    ordinary = _example_result()
    categorical = deepcopy(ordinary)
    categorical.points["track_id"] = pd.Categorical(
        categorical.points["track_id"],
        categories=sorted(categorical.points["track_id"].unique(), reverse=True),
        ordered=True,
    )
    categorical.points["frame"] = pd.Categorical(
        categorical.points["frame"],
        categories=sorted(categorical.points["frame"].unique(), reverse=True),
        ordered=True,
    )
    categorical.track_stats["track_id"] = pd.Categorical(
        categorical.track_stats["track_id"],
        categories=sorted(
            categorical.track_stats["track_id"].unique(), reverse=True
        ),
        ordered=True,
    )

    ordinary_doc = io_module.result_to_dict(ordinary)
    categorical_doc = io_module.result_to_dict(categorical)
    assert [track["id"] for track in categorical_doc["tracks"]] == [0, 1, 2, 3, 4]
    assert categorical_doc == ordinary_doc

    ordinary_csv = write_csv(ordinary, tmp_path / "ordinary")
    categorical_csv = write_csv(categorical, tmp_path / "categorical")
    assert [path.read_bytes() for path in categorical_csv] == [
        path.read_bytes() for path in ordinary_csv
    ]
    np.testing.assert_array_equal(to_napari(categorical), to_napari(ordinary))


def test_jsonify_maps_pandas_missing_scalars_to_json_null():
    result = _example_result()
    result.params = {"missing": pd.NA, "missing_time": pd.NaT}

    document = io_module.result_to_dict(result)

    assert document["params"]["missing"] is None
    assert document["params"]["missing_time"] is None
    receipt = document["params"]["execution"]
    assert receipt["semantic_version"] == document["mtrack_version"]
    assert len(receipt["source_tree_sha256"]) == 64
    assert len(receipt["parameter_profile_sha256"]) == 64


def test_execution_receipt_is_auditable_but_not_scientific_identity():
    result = _example_result()
    document = io_module.result_to_dict(result)
    baseline_id = document["result_id"]
    result.params["execution"] = document["params"]["execution"]
    result.params["execution"]["source_revision"] = "f" * 40
    result.params["execution"]["source_dirty"] = False
    result.params["execution"]["source_tree_sha256"] = "e" * 64

    rewritten = io_module.result_to_dict(result)

    assert rewritten["result_id"] == baseline_id
    # The current writer replaces a prior receipt with current runtime truth;
    # it never trusts caller-supplied build provenance.
    assert rewritten["params"]["execution"]["source_tree_sha256"] != "e" * 64


def test_execution_receipt_is_strict_and_version_bound(tmp_path):
    result = _example_result()
    document = io_module.result_to_dict(result)

    for mutation, message in (
        ({"semantic_version": "9.9.9"}, "must match"),
        ({"source_revision": "short"}, "Git hash"),
        ({"source_dirty": "false"}, "boolean or null"),
        ({"source_tree_sha256": "short"}, "SHA-256"),
        ({"dependencies": {}}, "non-empty object"),
    ):
        changed = json.loads(json.dumps(document))
        changed["params"]["execution"].update(mutation)
        changed.pop("result_id", None)
        path = tmp_path / (next(iter(mutation)) + ".json")
        path.write_text(json.dumps(changed), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            read_result(path)


def test_result_identity_and_round_trip_bind_stack_interpretation(tmp_path):
    result = _example_result()
    baseline = result_identity(result)
    result.source.z_reduction = "mean"
    result.source.axes_override = "TZCYX"
    interpreted = result_identity(result)
    assert interpreted != baseline

    path = write_result(result, tmp_path / "stack.result.json")
    back = read_result(path)
    assert back.result_id == interpreted
    assert back.source.z_reduction == "mean"
    assert back.source.axes_override == "TZCYX"
    assert result_identity(back) == interpreted


@pytest.mark.parametrize(
    "axes_override",
    [
        "tzyx",
        "Y" + "T" * 63 + "X",
        "CCYX",
    ],
)
def test_read_result_rejects_noncanonical_axes_override(
    tmp_path, axes_override
):
    path = write_result(_example_result(), tmp_path / "stack.result.json")
    document = json.loads(path.read_text())
    document.pop("result_id")
    document["source"]["axes_override"] = axes_override
    path.write_text(json.dumps(document))

    with pytest.raises(ValueError, match="uppercase ASCII axis letters"):
        read_result(path)


def test_write_result_is_strict_json_and_rounded():
    """NaN must become null, and floats must be rounded for diffability."""
    result = _example_result()
    result.track_stats.loc[0, "msd_alpha"] = np.nan
    result.detections.loc[0, "angle_rad"] = np.nan
    result.points.loc[0, "y_px"] = 12.3456789012

    d = _tmpdir()
    path = write_result(result, os.path.join(d, "r.json"))
    text = open(path).read()
    assert "NaN" not in text and "Infinity" not in text
    doc = json.loads(text)                      # strict parse
    assert doc["tracks"][0]["msd_alpha"] is None
    assert doc["detections"][0]["angle_rad"] is None
    assert doc["tracks"][0]["points"][0]["y_px"] == 12.3457   # 4 dp


@pytest.mark.parametrize(
    ("table", "field", "bad", "message"),
    [
        ("points", "frame", 1.5, "finite whole number"),
        ("points", "track_id", "0", "finite whole number"),
        ("points", "y_px", np.nan, "finite number"),
        ("points", "gap", "false", "must be a boolean"),
        ("detections", "det_id", -1, "negative id"),
    ],
)
def test_write_result_rejects_malformed_in_memory_tables(
    tmp_path, table, field, bad, message
):
    result = _example_result()
    frame = getattr(result, table).copy()
    frame[field] = frame[field].astype(object)
    frame.loc[frame.index[0], field] = bad
    setattr(result, table, frame)
    with pytest.raises(ValueError, match=message):
        write_result(result, tmp_path / "malformed.json")


def test_write_result_is_deterministic():
    result = _example_result()
    result.generated_at = "2026-08-10T00:00:00Z"
    d = _tmpdir()
    a = open(write_result(result, os.path.join(d, "a.json"))).read()
    # Detection row order is not scientific content. Deliberately scramble it
    # across frames and within a frame; the canonical archive order is
    # (frame, det_id), independent of pandas' equal-key sort behaviour.
    result.detections = result.detections.sample(frac=1, random_state=77)
    b = open(write_result(result, os.path.join(d, "b.json"))).read()
    assert a == b
    detections = json.loads(a)["detections"]
    assert [(row["frame"], row["id"]) for row in detections] == sorted(
        (row["frame"], row["id"]) for row in detections
    )


def test_write_result_atomically_replaces_a_destination_symlink(tmp_path):
    result = _example_result()
    victim = tmp_path / "victim.json"
    victim.write_text("do not overwrite", encoding="utf-8")
    destination = tmp_path / "result.json"
    destination.symlink_to(victim)

    written = write_result(result, destination)

    assert written == destination
    assert not destination.is_symlink()
    assert json.loads(destination.read_text(encoding="utf-8"))["schema"] == SCHEMA_RESULT
    assert victim.read_text(encoding="utf-8") == "do not overwrite"
    assert not list(tmp_path.glob(".result.json.*.tmp"))


def test_write_result_preserves_existing_file_when_atomic_replace_fails(
    tmp_path, monkeypatch
):
    destination = tmp_path / "result.json"
    destination.write_text("previous complete result", encoding="utf-8")

    def fail_replace(_source, _destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("mtrack.io.os.replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        write_result(_example_result(), destination)

    assert destination.read_text(encoding="utf-8") == "previous complete result"
    assert not list(tmp_path.glob(".result.json.*.tmp"))


def test_include_detections_flag():
    result = _example_result()
    d = _tmpdir()
    with_det = json.load(open(write_result(result, os.path.join(d, "y.json"))))
    without = json.load(
        open(write_result(result, os.path.join(d, "n.json"), include_detections=False))
    )
    assert isinstance(with_det["detections"], list) and with_det["detections"]
    # null, not [] -- 'not written' must be distinguishable from 'none found'.
    assert without["detections"] is None
    assert without["result_id"] == with_det["result_id"]
    assert len(json.dumps(without)) < len(json.dumps(with_det))


def test_omitted_detections_stay_distinguishable_from_none_found(tmp_path):
    """`null` and `[]` are different claims, and reading must keep them apart.

    ``[]`` is a real scientific result -- the detector ran across a movie with
    no comets -- while ``null`` says only that the optional table was not
    written. The writer has always kept them apart (see the test above); the
    reader collapsed both into an empty table, so any downstream report of "we
    looked and found none" was resting on a distinction already erased here.
    """
    fresh = _example_result()
    assert fresh.detections_present is True

    never_ran = write_result(
        fresh, tmp_path / "never.json", include_detections=False
    )
    looked = _example_result()
    looked.detections = looked.detections.iloc[0:0]
    looked.points = looked.points.iloc[0:0]
    looked.track_stats = looked.track_stats.iloc[0:0]
    looked.summary.update(n_detections=0, n_tracks=0)
    assert looked.detections_present is True, "a detector that found nothing still ran"
    found_none = write_result(looked, tmp_path / "none.json")

    assert json.loads(never_ran.read_text())["detections"] is None
    assert json.loads(found_none.read_text())["detections"] == []

    back_never = read_result(never_ran)
    back_none = read_result(found_none)
    # Both tables are empty, because Result's tables are never None ...
    assert back_never.detections.empty and back_none.detections.empty
    # ... so the claim itself has to survive alongside the table.
    assert back_never.detections_present is False
    assert back_none.detections_present is True

    # A rewrite must not promote "we did not look" into "we found nothing".
    rewritten_never = write_result(back_never, tmp_path / "never2.json")
    rewritten_none = write_result(back_none, tmp_path / "none2.json")
    assert json.loads(rewritten_never.read_text())["detections"] is None
    assert json.loads(rewritten_none.read_text())["detections"] == []

    # And the harm that the shape alone hides. Writing `[]` in place of `null`
    # leaves every track point naming a det_id the empty table does not
    # contain, which is not merely untidy: the connector enforces exactly this
    # and refuses the document ("references detection id 0, which is absent
    # from detections", connector/src/document.ts). A `null` table carries no
    # such obligation, so the invariant is asserted only when one is present.
    document = json.loads(rewritten_never.read_text())
    if document["detections"] is not None:
        present = {detection["id"] for detection in document["detections"]}
        dangling = {
            point["det_id"]
            for track in document["tracks"]
            for point in track["points"]
            if not point.get("gap") and point.get("det_id", -1) >= 0
        } - present
        assert not dangling, (
            f"the rewritten document references detection ids {sorted(dangling)} "
            "that its own detections table does not contain"
        )


def test_undeclared_detection_columns_do_not_cross_the_json_seam(tmp_path):
    """Arbitrary detection columns are in-memory only. A declaration in
    ``COMET_MEASUREMENT_COLUMNS`` allows a measurement to cross result JSON and
    coexist with ``link(carry_columns=...)``.
    """
    result = _example_result()
    result.detections = result.detections.copy()
    result.detections["tip_y_px"] = result.detections["y_px"] + 1.25
    result.detections["tip_x_px"] = result.detections["x_px"] - 0.5
    result.detections["operator_note"] = "keep me"
    result.detections["roi_id"] = 7

    path = write_result(result, tmp_path / "extra.json")
    doc = json.loads(path.read_text())
    written = doc["detections"][0]
    assert written["tip_y_px"] is not None, "declared measurements do cross"
    assert written["tip_x_px"] is not None
    assert "operator_note" not in written
    assert "roi_id" not in written

    # The reader applies the same rule to a document that does carry extras.
    # result_id is untouched by any of this: it excludes detections entirely.
    doc["detections"][0]["operator_note"] = "keep me"
    doc["detections"][0]["roi_id"] = 7
    incoming = tmp_path / "extra_in.json"
    incoming.write_text(json.dumps(doc))
    back = read_result(incoming)
    assert "tip_y_px" in back.detections.columns
    assert "tip_x_px" in back.detections.columns
    assert "operator_note" not in back.detections.columns
    assert "roi_id" not in back.detections.columns


def test_partly_curated_status_round_trips_without_moving_result_id(tmp_path):
    """One reviewed track must not restate the verdict on the unreviewed ones.

    The writer omits ``status`` for a track that has none, and the reader used
    to ``fillna("unreviewed")``. That reads as obviously correct -- unreviewed
    IS what a missing verdict means -- but it came back as an explicit string,
    so rewriting the file added ``"status": "unreviewed"`` entries nobody had
    reviewed and moved ``result_id``. ``result_id`` is an identity: anything
    quoting it was left quoting a stale one.
    """
    from mtrack.curation import STATUS_UNREVIEWED, _base_state

    result = _example_result()
    result.track_stats = result.track_stats.copy()
    assert len(result.track_stats) >= 2
    result.track_stats["status"] = ["verified"] + [np.nan] * (
        len(result.track_stats) - 1
    )

    first = write_result(result, tmp_path / "curated1.json")
    doc_first = json.loads(first.read_text())
    assert doc_first["tracks"][0]["status"] == "verified"
    assert "status" not in doc_first["tracks"][1]

    back = read_result(first)
    assert back.track_stats["status"].iloc[0] == "verified"
    assert pd.isna(back.track_stats["status"].iloc[1]), (
        "an absent verdict must stay absent, not become a reviewed 'unreviewed'"
    )
    assert back.result_id == doc_first["result_id"]

    second = write_result(back, tmp_path / "curated2.json")
    doc_second = json.loads(second.read_text())
    assert doc_second["result_id"] == doc_first["result_id"]
    assert "status" not in doc_second["tracks"][1]

    # Absent still means unreviewed everywhere that reads a verdict, so no
    # meaning was lost by declining to write the word down.
    state = _base_state(back)
    unreviewed_track = int(back.track_stats["track_id"].iloc[1])
    assert state.status_of(unreviewed_track) == STATUS_UNREVIEWED


def test_fully_curated_status_keeps_the_identity_it_already_had(tmp_path):
    """The #45 fix must not move result_id for files that already round-trip."""
    result = _example_result()
    result.track_stats = result.track_stats.copy()
    result.track_stats["status"] = ["verified", "rejected"] + [
        "unreviewed"
    ] * (len(result.track_stats) - 2)

    first = write_result(result, tmp_path / "full1.json")
    doc_first = json.loads(first.read_text())
    assert all("status" in track for track in doc_first["tracks"])
    assert [t["status"] for t in doc_first["tracks"]][:2] == ["verified", "rejected"]

    back = read_result(first)
    assert list(back.track_stats["status"]) == list(result.track_stats["status"])
    second = write_result(back, tmp_path / "full2.json")
    assert json.loads(second.read_text())["result_id"] == doc_first["result_id"]


def test_result_identity_ignores_timestamp_but_changes_with_scientific_content():
    first = _example_result()
    second = _example_result()
    first.generated_at = "2026-07-27T08:09:10Z"
    second.generated_at = "2026-07-27T08:09:11Z"

    assert result_identity(first) == result_identity(second)

    second.points = second.points.copy()
    second.points.loc[0, "x_px"] += 37.0
    assert result_identity(first) != result_identity(second)


def test_result_identity_ignores_viewer_transport_parameters_only():
    original = _example_result()
    packaged = _example_result()
    packaged.params = {
        **packaged.params,
        "viewer": {
            "movie_embedded": True,
            "frame_stride": 1,
            "source_result_id": "sha256:" + "f" * 64,
        },
    }
    assert result_identity(packaged) == result_identity(original)

    packaged.params["detect"] = {"threshold": 999}
    assert result_identity(packaged) != result_identity(original)


def test_read_result_round_trip():
    result = _example_result()
    d = _tmpdir()
    path = write_result(result, os.path.join(d, "r.json"))
    back = read_result(path)

    assert back.calib.pixel_size_um == result.calib.pixel_size_um
    assert back.calib.frame_interval_s == result.calib.frame_interval_s
    assert back.calib.source == result.calib.source
    assert back.source.sha256 == result.source.sha256
    assert back.result_id == result.result_id
    assert back.generated_at is not None
    assert back.source.dtype == result.source.dtype
    assert back.n_tracks == result.n_tracks
    assert len(back.points) == len(result.points)
    assert np.allclose(
        back.points.sort_values(["track_id", "frame"])["y_px"].to_numpy(),
        result.points.sort_values(["track_id", "frame"])["y_px"].to_numpy(),
        atol=1e-4,
    )
    assert back.points["gap"].dtype == bool
    assert back.points["frame"].dtype.kind == "i"
    assert len(back.detections) == len(result.detections)
    assert [f.code for f in back.flags] == ["few_tracks"]
    assert back.summary["n_tracks"] == result.summary["n_tracks"]


def test_read_result_caps_json_bytes_nodes_and_depth(tmp_path, monkeypatch):
    path = write_result(_example_result(), tmp_path / "result.json")
    original = path.read_bytes()

    monkeypatch.setattr(io_module, "_MAX_JSON_BYTES", len(original) - 1)
    with pytest.raises(ValueError, match="byte input limit"):
        read_result(path)

    monkeypatch.setattr(io_module, "_MAX_JSON_BYTES", len(original) * 4)
    monkeypatch.setattr(io_module, "_MAX_JSON_NODES", 10)
    with pytest.raises(ValueError, match="more than 10 values"):
        read_result(path)

    document = json.loads(original)
    nested = 0
    for _ in range(6):
        nested = {"child": nested}
    document["params"]["nested"] = nested
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(io_module, "_MAX_JSON_NODES", 3_000_000)
    monkeypatch.setattr(io_module, "_MAX_JSON_DEPTH", 4)
    with pytest.raises(ValueError, match="4 levels of nesting"):
        read_result(path)


@pytest.mark.parametrize("reject_nonfinite", [True, False])
def test_the_json_loader_refuses_a_repeated_key_and_names_it(tmp_path, reject_nonfinite):
    """json.loads keeps the last of two equal keys; a reader may see the first."""
    path = tmp_path / "review.json"
    path.write_text(
        '{"items": [{"reviewer_note": "first", "keep": true, "reviewer_note": "second"}]}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"review JSON in review\.json repeats the key "
                       r"'reviewer_note' in one object.*Keep one of them"):
        io_module._load_json_file(path, label="review", reject_nonfinite=reject_nonfinite)


def test_read_result_refuses_a_result_with_a_repeated_key(tmp_path):
    path = write_result(_example_result(), tmp_path / "result.json")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("{")
    path.write_text('{"schema": "mtrack.result.v0",' + text[1:], encoding="utf-8")
    with pytest.raises(ValueError, match="repeats the key 'schema'"):
        read_result(path)


def test_equal_keys_in_different_objects_are_not_repeats(tmp_path):
    path = tmp_path / "nested.json"
    path.write_text('{"a": {"id": 1}, "b": {"id": 2}, "id": 3}', encoding="utf-8")
    assert io_module._load_json_file(path, label="nested") == {
        "a": {"id": 1}, "b": {"id": 2}, "id": 3,
    }


def test_no_committed_json_repeats_a_key():
    """Everything mtrack ships as JSON still loads under the repeated-key rule."""
    repo = Path(__file__).resolve().parents[2]
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--", "*.json"],
        capture_output=True, text=True, check=False,
    )
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    paths = [repo / name for name in listed.stdout.split()]
    assert any(path.name == "registry.json" for path in paths)
    for path in paths:
        io_module._load_json_file(path, label=path.name, reject_nonfinite=False)


@pytest.mark.parametrize(
    ("calib", "duration_known", "distance_known"),
    [
        (
            Calibration(
                pixel_size_um=PX,
                frame_interval_s=1.0,
                source="assumed",
                pixel_size_source="user",
                frame_interval_source="assumed",
            ),
            False,
            True,
        ),
        (
            Calibration(
                pixel_size_um=0.1,
                frame_interval_s=DT,
                source="assumed",
                pixel_size_source="assumed",
                frame_interval_source="user",
            ),
            True,
            False,
        ),
        (
            Calibration(
                source="assumed",
                pixel_size_source="assumed",
                frame_interval_source="assumed",
            ),
            False,
            False,
        ),
    ],
    ids=["space-only", "time-only", "neither-axis"],
)
def test_partial_calibration_masks_track_stats_and_round_trips_as_null(
    tmp_path, calib, duration_known, distance_known
):
    """Fallbacks never appear under physical-unit names in Python or JSON."""
    result = _example_result()
    result.calib = calib
    result.track_stats = track_statistics(result.points, calib)

    stats = result.track_stats
    assert bool(stats["duration_s"].notna().all()) is duration_known
    for column in ("displacement_um", "path_length_um"):
        assert bool(stats[column].notna().all()) is distance_known
    for column in ("mean_speed_um_min", "speed_sd_um_min"):
        assert stats[column].isna().all()
    # These do not require physical scale and remain useful.
    assert stats["straightness"].notna().all()
    assert stats["direction_rad"].notna().all()

    path = write_result(result, tmp_path / "partial.json")
    doc = json.loads(path.read_text())
    for track in doc["tracks"]:
        assert (track["duration_s"] is not None) is duration_known
        assert (track["displacement_um"] is not None) is distance_known
        assert (track["path_length_um"] is not None) is distance_known
        assert track["mean_speed_um_min"] is None
        assert track["speed_sd_um_min"] is None
        assert track["straightness"] is not None

    back = read_result(path)
    assert bool(back.track_stats["duration_s"].notna().all()) is duration_known
    for column in ("displacement_um", "path_length_um"):
        assert bool(back.track_stats[column].notna().all()) is distance_known
    assert back.track_stats["mean_speed_um_min"].isna().all()
    assert back.track_stats["speed_sd_um_min"].isna().all()
    assert back.result_id == result.result_id


@pytest.mark.parametrize(
    ("calib", "spatial_known", "temporal_known"),
    [
        (
            Calibration(
                pixel_size_um=PX,
                frame_interval_s=1.0,
                source="assumed",
                pixel_size_source="user",
                frame_interval_source="assumed",
            ),
            True,
            False,
        ),
        (
            Calibration(
                pixel_size_um=0.1,
                frame_interval_s=DT,
                source="assumed",
                pixel_size_source="assumed",
                frame_interval_source="metadata",
            ),
            False,
            True,
        ),
        (
            Calibration(
                source="assumed",
                pixel_size_source="assumed",
                frame_interval_source="assumed",
            ),
            False,
            False,
        ),
    ],
    ids=["space-only", "time-only", "neither-axis"],
)
def test_writer_masks_summary_and_qc_per_calibration_axis(
    tmp_path, calib, spatial_known, temporal_known
):
    """Even a manually assembled Result cannot publish fallback-derived claims."""
    result = _example_result()
    result.calib = calib
    result.summary = {
        "n_tracks": 7,
        "median_speed_um_min": 999.0,
        "mean_track_duration_s": 888.0,
        "growth_rate_um_min": {"median": 777.0, "n": 4},
        "catastrophe_freq_per_min": {"upper": 666.0, "lower": 555.0},
        "catastrophe_freq_per_um": {"upper": 444.0, "lower": 333.0},
        "rescue_freq_per_min": 12.0,
        "transition_counts": {
            "growth": {"growth": 0, "pause": 1, "shrink": 2},
        },
        "dynamicity_um_min": 222.0,
        "percent_time": {"growth": 75.0, "pause": 25.0, "shrink": None},
        "dynamics": {
            "n_segments": 9,
            "time_growth_min": 12.0,
            "length_grown_um": 3.0,
            "catastrophe": {
                "near_observable_ceiling": True,
                "n_events": 2,
            },
            "dynamicity": {"value": 111.0, "n_tracks": 3},
        },
    }
    result.qc = {
        "linking_distance_px": 6.0,
        "linking_distance_um": 0.642,
        "gap_closing_max_speed_px_per_frame": 8.0,
        "gap_closing_max_speed_um_min": 51.36,
        "expected_step_px_at_20um_min": 6.23,
        "linking_gate_vs_expected_step": 0.96,
        "physical_rate_calibrated": True,
        "calibration_source": "user",
        "pixel_size_calibration": "provided",
        "frame_interval_calibration": "provided",
        "verdict": (
            "PASS. Median growth rate 777 µm/min and catastrophe frequency "
            "666/min are safe to publish."
        ),
    }
    result.segments = pd.DataFrame(
        [
            {
                "track_id": int(result.points["track_id"].iloc[0]),
                "segment_index": 0,
                "kind": "growth",
                "start_frame": 0,
                "end_frame": 2,
                "duration_s": 2.0,
                "length_um": 1.0,
                "speed_um_min": 30.0,
                "r2": 0.99,
            }
        ]
    )
    result.add_flag(
        "warn",
        "implausible_speed",
        "Median speed 999 µm/min is outside the plausible range.",
    )
    result.add_flag(
        "info",
        "segments_from_comets",
        "Segmentation came from EB comets.",
    )
    result.add_flag(
        "warn",
        "dynamics_below_phase_resolution",
        "All-pause dynamics contained unresolved motion.",
    )
    result.add_flag(
        "warn",
        "catastrophe_near_sampling_ceiling",
        "The transition estimate approached the phase-sampling ceiling.",
    )

    doc = json.loads(
        write_result(result, tmp_path / "partial-surfaces.json").read_text()
    )
    summary = doc["summary"]
    qc = doc["qc"]

    assert summary["n_tracks"] == 7
    assert (summary["mean_track_duration_s"] is not None) is temporal_known
    for field in (
        "median_speed_um_min",
        "growth_rate_um_min",
        "catastrophe_freq_per_min",
        "catastrophe_freq_per_um",
        "rescue_freq_per_min",
        "transition_counts",
        "percent_time",
        "dynamicity_um_min",
    ):
        assert summary[field] is None, (field, summary[field])
    assert summary["dynamics"]["status"] == "skipped"
    assert "requires both spatial and temporal calibration" in (
        summary["dynamics"]["reason"]
    )

    assert qc["linking_distance_px"] == 6.0
    assert qc["gap_closing_max_speed_px_per_frame"] == 8.0
    assert (qc["linking_distance_um"] is not None) is spatial_known
    assert qc["gap_closing_max_speed_um_min"] is None
    assert qc["expected_step_px_at_20um_min"] is None
    assert qc["linking_gate_vs_expected_step"] is None
    assert qc["physical_rate_calibrated"] is False
    assert qc["calibration_source"] == "assumed"
    assert qc["pixel_size_calibration"] == calib.pixel_size_source
    assert qc["frame_interval_calibration"] == calib.frame_interval_source
    assert "777" not in qc["verdict"]
    assert "666" not in qc["verdict"]
    assert "Calibration is incomplete" in qc["verdict"]
    assert all("segments" not in track for track in doc["tracks"])
    messages = {flag["code"]: flag["message"] for flag in qc["flags"]}
    assert messages["few_tracks"] == "Only a handful of tracks."
    assert "999" not in messages["implausible_speed"]
    assert "Original QC detail withheld" in messages["implausible_speed"]
    assert "segments_from_comets" not in messages
    assert "dynamics_below_phase_resolution" not in messages
    assert "catastrophe_near_sampling_ceiling" not in messages


def test_labelled_tip_assertion_flag_is_omitted_with_withheld_dynamics(tmp_path):
    """A modality caveat must not outlive the dynamics claims it qualifies."""
    result = _example_result()
    result.summary["dynamicity_um_min"] = 7.5
    result.summary["dynamics"] = {"n_segments": 2}
    result.add_flag(
        "info",
        "labelled_tip_mode_asserted",
        "Labelled-tip dynamics rest on an operator declaration.",
    )

    calibrated_path = write_result(result, tmp_path / "calibrated.json")
    calibrated = json.loads(calibrated_path.read_text())
    assert "labelled_tip_mode_asserted" in {
        flag["code"] for flag in calibrated["qc"]["flags"]
    }

    result.calib = Calibration(
        pixel_size_um=PX,
        frame_interval_s=1.0,
        source="assumed",
        pixel_size_source="user",
        frame_interval_source="assumed",
    )
    incomplete_path = write_result(result, tmp_path / "incomplete.json")
    incomplete = json.loads(incomplete_path.read_text())
    assert incomplete["summary"]["dynamicity_um_min"] is None
    assert incomplete["summary"]["dynamics"]["status"] == "skipped"
    assert "labelled_tip_mode_asserted" not in {
        flag["code"] for flag in incomplete["qc"]["flags"]
    }

    # A legacy document may still carry the now-misleading flag. The reader
    # applies the same projection before returning or re-emitting the result.
    incomplete.pop("result_id")
    incomplete["qc"]["flags"].append(
        {
            "level": "info",
            "code": "labelled_tip_mode_asserted",
            "message": "Labelled-tip dynamics rest on an operator declaration.",
        }
    )
    legacy_path = tmp_path / "legacy-labelled-tip.json"
    legacy_path.write_text(json.dumps(incomplete))
    restored = read_result(legacy_path)
    assert "labelled_tip_mode_asserted" not in {
        flag.code for flag in restored.flags
    }


def test_legacy_assumed_result_is_sanitised_before_read_write_round_trip(tmp_path):
    """Legacy QC provenance may prove one axis, never bless fallback time."""
    original = _example_result()
    legacy_path = write_result(original, tmp_path / "legacy.json")
    doc = json.loads(legacy_path.read_text())
    doc.pop("result_id")
    doc["source"]["calibration_source"] = "assumed"
    doc["source"].pop("pixel_size_calibration_source")
    doc["source"].pop("frame_interval_calibration_source")
    doc["tracks"][0]["segments"] = [
        {
            "kind": "growth",
            "start_frame": 0,
            "end_frame": 2,
            "duration_s": 4.0,
            "length_um": 1.0,
            "speed_um_min": 15.0,
            "r2": 0.99,
        }
    ]
    doc["summary"] = {
        "n_detections": len(doc["detections"]),
        "n_tracks": 7,
        "n_tracks_analysed": len(doc["tracks"]),
        "min_track_length_frames": None,
        "median_speed_um_min": 999.0,
        "mean_track_duration_s": 888.0,
        "growth_rate_um_min": {"median": 777.0, "n": 4},
        "catastrophe_freq_per_min": {"upper": 666.0, "lower": 555.0},
        "catastrophe_freq_per_um": {"upper": 4.0, "lower": 3.0},
        "transition_counts": {
            "growth": {"growth": 0, "pause": 1, "shrink": 2},
        },
        "dynamicity_um_min": 222.0,
        "percent_time": {"growth": 75.0, "pause": 25.0, "shrink": None},
        "dynamics": {"n_segments": 3, "time_growth_min": 12.0},
    }
    doc["qc"] = {
        "linking_distance_px": 6.0,
        "linking_distance_um": 0.642,
        "expected_step_px_at_20um_min": 6.23,
        "physical_rate_calibrated": True,
        "pixel_size_calibration": "provided",
        "frame_interval_calibration": "assumed",
        "verdict": (
            "PASS. Median growth rate 777 µm/min and catastrophe frequency "
            "666/min are safe to publish."
        ),
        "flags": [
            {
                "level": "warn",
                "code": "implausible_speed",
                "message": "Median speed 999 µm/min is outside the plausible range.",
            },
            {
                "level": "info",
                "code": "segments_from_comets",
                "message": "Segmentation came from EB comets.",
            },
            {
                "level": "info",
                "code": "border_censoring_informative",
                "message": "Some segmented tracks ended near the border.",
            },
        ],
    }
    legacy_path.write_text(json.dumps(doc))

    result = read_result(legacy_path)
    assert result.summary["n_tracks"] == 7
    assert result.summary["median_speed_um_min"] is None
    assert result.summary["mean_track_duration_s"] is None
    assert result.summary["growth_rate_um_min"] is None
    assert result.summary["catastrophe_freq_per_min"] is None
    assert result.summary["catastrophe_freq_per_um"] is None
    assert result.summary["transition_counts"] is None
    assert result.summary["percent_time"] is None
    assert result.summary["dynamicity_um_min"] is None
    assert result.summary["dynamics"]["status"] == "skipped"
    assert result.segments.empty
    assert result.qc["linking_distance_px"] == 6.0
    assert result.qc["linking_distance_um"] == 0.642
    assert result.qc["expected_step_px_at_20um_min"] is None
    assert result.qc["physical_rate_calibrated"] is False
    assert "777" not in result.qc["verdict"]
    assert "666" not in result.qc["verdict"]
    assert [flag.code for flag in result.flags] == ["implausible_speed"]
    assert "999" not in result.flags[0].message
    assert "Original QC detail withheld" in result.flags[0].message

    emitted_path = write_result(result, tmp_path / "sanitised.json")
    emitted = json.loads(emitted_path.read_text())
    assert emitted["summary"] == result.summary
    assert emitted["qc"]["physical_rate_calibrated"] is False
    assert "777" not in json.dumps(emitted["summary"])
    assert "777" not in emitted["qc"]["verdict"]
    assert "999" not in emitted["qc"]["flags"][0]["message"]
    assert all("segments" not in track for track in emitted["tracks"])
    assert emitted["result_id"] == result.result_id


def test_steerable_measurements_and_backward_segments_round_trip(tmp_path):
    """The scientific record must retain the detector's plus-end measurement."""
    result = _example_result()
    result.detections = result.detections.copy()
    result.detections["tip_y_px"] = result.detections["y_px"] + 1.25
    result.detections["tip_x_px"] = result.detections["x_px"] - 0.5
    result.detections["comet_length_px"] = 4.75
    result.points = link(
        result.detections,
        result.calib,
        max_distance_px=6.0,
        carry_columns=["tip_y_px", "tip_x_px", "comet_length_px"],
    )
    result.track_stats = track_statistics(result.points, result.calib)
    tid = int(result.points["track_id"].iloc[0])
    result.segments = pd.DataFrame(
        [
            {
                "track_id": tid,
                "segment_index": 0,
                "kind": "pause",
                "start_frame": 0,
                "end_frame": 3,
                "duration_s": 6.0,
                "length_um": -0.5,
                "speed_um_min": -5.0,
                "r2": 0.99,
                "backward": True,
            }
        ]
    )

    path = write_result(result, tmp_path / "steerable.json")
    doc = json.loads(path.read_text())
    assert doc["detections"][0]["tip_y_px"] is not None
    assert doc["detections"][0]["comet_length_px"] == 4.75
    assert "tip_y_px" in doc["tracks"][0]["points"][0]
    assert doc["tracks"][0]["segments"][0]["backward"] is True

    back = read_result(path)
    for column in ("tip_y_px", "tip_x_px", "comet_length_px"):
        assert column in back.detections
        assert column in back.points
        assert np.allclose(
            back.points[column].to_numpy(),
            result.points[column].to_numpy(),
            equal_nan=True,
            atol=1e-4,
        )
    assert back.segments["backward"].tolist() == [True]


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("pixel_size_um", None),
        ("pixel_size_um", -0.1),
        ("frame_interval_s", None),
        ("frame_interval_s", 0.0),
        ("calibration_source", "guessed"),
    ],
)
def test_read_result_rejects_invalid_calibration_with_context(tmp_path, field, bad):
    result = _example_result()
    path = write_result(result, tmp_path / "bad-calibration.json")
    doc = json.loads(path.read_text())
    doc.pop("result_id")
    doc["source"][field] = bad
    path.write_text(json.dumps(doc))

    with pytest.raises(ValueError, match="Invalid calibration in result source"):
        read_result(path)


@pytest.mark.parametrize(
    "bad", [1.5, float("nan"), float("inf"), 2**53 + 1, "1"]
)
@pytest.mark.parametrize(
    "location",
    [
        "source.n_frames",
        "detections.frame",
        "detections.id",
        "track.id",
        "track.start_frame",
        "track.n_points",
        "point.frame",
        "point.det_id",
        "segment.start_frame",
    ],
)
def test_read_result_rejects_fractional_and_nonfinite_integer_fields(
    tmp_path, location, bad
):
    path = write_result(_example_result(), tmp_path / "bad-integer.json")
    doc = json.loads(path.read_text())
    doc.pop("result_id")
    track = doc["tracks"][0]
    point = track["points"][0]
    if location == "source.n_frames":
        doc["source"]["n_frames"] = bad
    elif location == "detections.frame":
        doc["detections"][0]["frame"] = bad
    elif location == "detections.id":
        doc["detections"][0]["id"] = bad
    elif location == "track.id":
        track["id"] = bad
    elif location == "track.start_frame":
        track["start_frame"] = bad
    elif location == "track.n_points":
        track["n_points"] = bad
    elif location == "point.frame":
        point["frame"] = bad
    elif location == "point.det_id":
        point["det_id"] = bad
    else:
        track["segments"] = [
            {
                "kind": "growth",
                "start_frame": bad,
                "end_frame": 2,
                "duration_s": 4.0,
                "length_um": 1.0,
                "speed_um_min": 15.0,
                "r2": 1.0,
            }
        ]
    path.write_text(json.dumps(doc, allow_nan=True))

    with pytest.raises(ValueError, match="finite whole number"):
        read_result(path)


def test_read_result_preserves_curation_status_and_run_identity(tmp_path):
    result = _example_result()
    result.generated_at = "2026-07-27T08:09:10Z"
    result.track_stats = result.track_stats.copy()
    result.track_stats["status"] = [
        "rejected" if int(track_id) == 0 else "verified"
        for track_id in result.track_stats["track_id"]
    ]

    first = write_result(result, tmp_path / "curated.json")
    back = read_result(first)
    second = write_result(back, tmp_path / "curated-again.json")

    assert back.generated_at == "2026-07-27T08:09:10Z"
    assert back.track_stats.set_index("track_id")["status"].to_dict() == (
        result.track_stats.set_index("track_id")["status"].to_dict()
    )
    assert json.loads(second.read_text())["generated_at"] == result.generated_at
    assert json.loads(second.read_text())["result_id"] == result.result_id


def test_read_result_rejects_a_stale_identity_after_track_tampering(tmp_path):
    result = _example_result()
    path = write_result(result, tmp_path / "result.json")
    doc = json.loads(path.read_text())
    doc["tracks"][0]["points"][0]["x_px"] += 37.0
    path.write_text(json.dumps(doc))

    with pytest.raises(ValueError, match="result_id does not match"):
        read_result(path)


def test_read_result_accepts_legacy_v1_without_an_identity(tmp_path):
    result = _example_result()
    path = write_result(result, tmp_path / "legacy.json")
    doc = json.loads(path.read_text())
    doc.pop("result_id")
    path.write_text(json.dumps(doc))

    back = read_result(path)

    assert back.result_id == result_identity(back)


def test_read_result_rejects_unknown_schema():
    d = _tmpdir()
    path = os.path.join(d, "future.json")
    json.dump({"schema": "mtrack.result.v9", "tracks": []}, open(path, "w"))
    try:
        read_result(path)
    except ValueError as exc:
        assert "v9" in str(exc) or "Unsupported" in str(exc), str(exc)
    else:
        raise AssertionError("an unknown major schema version must be rejected")

    other = os.path.join(d, "other.json")
    json.dump({"schema": "something.else.v1"}, open(other, "w"))
    try:
        read_result(other)
    except ValueError as exc:
        assert "Not an mtrack result" in str(exc)
    else:
        raise AssertionError("a foreign document must be rejected")

    misleading = os.path.join(d, "misleading.json")
    json.dump({"schema": "mtrack.result.experimental.v1"}, open(misleading, "w"))
    with pytest.raises(ValueError, match="Unsupported result schema"):
        read_result(misleading)


def _write_resigned_document(path, document):
    document["result_id"] = _document_result_identity(document)
    path.write_text(json.dumps(document))


@pytest.mark.parametrize(
    "bad_timestamp",
    [
        "2026-08-10",
        "2026-08-10T00:00:00",
        "2026-08-10T01:00:00+01:00",
        "2026-02-30T00:00:00Z",
        "not-a-timestamp",
        "2026-08-10T00:00:00." + "1" * 50 + "Z",
    ],
)
def test_result_timestamp_requires_a_timezone_aware_utc_instant(
    tmp_path, bad_timestamp
):
    result = _example_result()
    result.generated_at = bad_timestamp
    with pytest.raises(ValueError, match="UTC ISO timestamp"):
        write_result(result, tmp_path / "invalid-write.json")

    path = write_result(_example_result(), tmp_path / "invalid-read.json")
    document = json.loads(path.read_text())
    document["generated_at"] = bad_timestamp
    _write_resigned_document(path, document)
    with pytest.raises(ValueError, match="UTC ISO timestamp"):
        read_result(path)


def test_result_timestamp_accepts_explicit_zero_offset(tmp_path):
    result = _example_result()
    result.generated_at = "2026-08-10T00:00:00.123+00:00"
    path = write_result(result, tmp_path / "zero-offset.json")
    assert read_result(path).generated_at == result.generated_at


@pytest.mark.parametrize(
    "case",
    [
        "duplicate_detection_id",
        "duplicate_track_id",
        "nonincreasing_frames",
        "stale_track_bounds",
        "point_outside_source",
        "missing_detection_reference",
        "invalid_segment_bounds",
        "string_gap",
        "missing_detection_metric",
        "missing_track_stat",
        "zero_source_extent",
        "distant_tip",
        "analysed_count_exceeds_linked_count",
        "analysed_count_exceeds_stored_tracks",
        "malformed_qc_flag",
    ],
)
def test_read_result_rejects_identity_valid_structural_contradictions(tmp_path, case):
    path = write_result(_example_result(), tmp_path / "bad-structure.json")
    document = json.loads(path.read_text())
    track = document["tracks"][0]
    point = track["points"][0]
    if case == "duplicate_detection_id":
        duplicate = deepcopy(document["detections"][0])
        document["detections"].append(duplicate)
        document["summary"]["n_detections"] += 1
    elif case == "duplicate_track_id":
        document["tracks"].append(deepcopy(track))
        document["summary"]["n_tracks"] += 1
        document["summary"]["n_tracks_analysed"] += 1
    elif case == "nonincreasing_frames":
        track["points"][1]["frame"] = point["frame"]
    elif case == "stale_track_bounds":
        track["start_frame"] = point["frame"] + 1
    elif case == "point_outside_source":
        point["y_px"] = document["source"]["height_px"]
    elif case == "missing_detection_reference":
        point["det_id"] = 999999
    elif case == "invalid_segment_bounds":
        track["segments"] = [
            {
                "kind": "growth",
                "start_frame": track["start_frame"],
                "end_frame": track["end_frame"] + 1,
                "duration_s": None,
                "length_um": None,
                "speed_um_min": None,
                "r2": None,
            }
        ]
    elif case == "string_gap":
        point["gap"] = "false"
    elif case == "missing_detection_metric":
        document["detections"][0].pop("snr")
    elif case == "missing_track_stat":
        track.pop("msd_alpha")
    elif case == "zero_source_extent":
        document["source"]["n_frames"] = 0
    elif case == "distant_tip":
        point["tip_x_px"] = point["x_px"] + 65
    elif case == "analysed_count_exceeds_linked_count":
        document["summary"]["n_tracks_analysed"] = (
            document["summary"]["n_tracks"] + 1
        )
    elif case == "analysed_count_exceeds_stored_tracks":
        document["summary"]["n_tracks"] = len(document["tracks"]) + 5
        document["summary"]["n_tracks_analysed"] = len(document["tracks"]) + 1
    else:
        document["qc"]["flags"][0]["level"] = "urgent"
    _write_resigned_document(path, document)

    with pytest.raises(ValueError):
        read_result(path)


@pytest.mark.parametrize(
    "case",
    ["half_null_tip", "half_null_extent_alias", "measurement_on_gap"],
)
def test_read_result_rejects_impossible_optional_comet_measurements(tmp_path, case):
    path = write_result(_example_result(), tmp_path / "bad-comet-measurement.json")
    document = json.loads(path.read_text())
    track = document["tracks"][0]
    point = track["points"][0]
    if case == "half_null_tip":
        point["tip_y_px"] = point["y_px"]
        point["tip_x_px"] = None
    elif case == "half_null_extent_alias":
        point["comet_halfmax_extent_px"] = 5.0
        point["comet_length_px"] = None
    else:
        point["gap"] = True
        point["det_id"] = -1
        point["tip_y_px"] = point["y_px"]
        point["tip_x_px"] = point["x_px"]
        track["n_points"] -= 1
        track["n_gaps"] += 1
    _write_resigned_document(path, document)

    with pytest.raises(ValueError):
        read_result(path)


@pytest.mark.parametrize("bad", ["12.5", 10**1000])
def test_read_result_rejects_non_json_numeric_coordinates_with_context(tmp_path, bad):
    path = write_result(_example_result(), tmp_path / "bad-number.json")
    document = json.loads(path.read_text())
    document["tracks"][0]["points"][0]["y_px"] = bad
    _write_resigned_document(path, document)

    with pytest.raises(ValueError, match=r"points\[0\]\.y_px.*finite number"):
        read_result(path)


def test_read_result_rejects_a_nearly_empty_result_document(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({"schema": SCHEMA_RESULT}))
    with pytest.raises(ValueError, match="missing required field"):
        read_result(path)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("fraction_gap_points", -0.01),
        ("fraction_gap_points", 1.01),
        ("fraction_tracks_lt_5_frames", -0.01),
        ("fraction_tracks_lt_5_frames", 1.01),
        ("fraction_tracks_lt_5_frames", "0.5"),
    ],
)
def test_read_result_rejects_identity_valid_qc_fractions_outside_unit_interval(
    tmp_path, field, bad
):
    path = write_result(_example_result(), tmp_path / "bad-qc-fraction.json")
    document = json.loads(path.read_text())
    document["qc"][field] = bad
    _write_resigned_document(path, document)

    with pytest.raises(ValueError, match=rf"qc\.{field}"):
        read_result(path)


@pytest.mark.parametrize("boundary", [None, 0, 1])
def test_qc_fraction_contract_accepts_null_and_unit_interval_boundaries(
    tmp_path, boundary
):
    result = _example_result()
    result.qc["fraction_gap_points"] = boundary
    result.qc["fraction_tracks_lt_5_frames"] = boundary

    path = write_result(result, tmp_path / "qc-fraction-boundary.json")
    reread = read_result(path)

    assert reread.qc["fraction_gap_points"] == boundary
    assert reread.qc["fraction_tracks_lt_5_frames"] == boundary


def test_manual_non_gap_point_without_detection_id_round_trips(tmp_path):
    path = write_result(_example_result(), tmp_path / "manual.json")
    document = json.loads(path.read_text())
    point = document["tracks"][0]["points"][0]
    point["det_id"] = -1
    point["gap"] = False
    _write_resigned_document(path, document)

    result = read_result(path)
    rewritten = json.loads(
        write_result(result, tmp_path / "manual-roundtrip.json").read_text()
    )

    assert rewritten["tracks"][0]["points"][0]["det_id"] == -1
    assert rewritten["tracks"][0]["points"][0]["gap"] is False


def test_summary_linked_count_may_exceed_written_analysed_tracks(tmp_path):
    result = _example_result()
    analysed = result.n_tracks
    result.summary.update(
        n_tracks=analysed + 3,
        n_tracks_analysed=analysed,
        min_track_length_frames=5,
    )

    path = write_result(result, tmp_path / "filtered.json")
    restored = read_result(path)

    assert restored.summary["n_tracks"] == analysed + 3
    assert restored.summary["n_tracks_analysed"] == analysed


@pytest.mark.parametrize("analysed_offset", [0, 1])
def test_serialisation_bounds_analysis_by_stored_population(tmp_path, analysed_offset):
    result = _example_result()
    stored = result.n_tracks
    result.summary.update(n_tracks=stored + 5, n_tracks_analysed=stored + analysed_offset)
    path = tmp_path / "count-bound.json"
    if analysed_offset:
        with pytest.raises(ValueError, match="analysed.*stored tracks"):
            write_result(result, path)
        assert not path.exists()
    else:
        write_result(result, path)
        assert read_result(path).summary["n_tracks_analysed"] == stored


def test_empty_result_serialises():
    result = Result(source=SourceMeta(n_frames=1, height_px=1, width_px=1))
    d = _tmpdir()
    doc = json.load(open(write_result(result, os.path.join(d, "e.json"))))
    assert doc["tracks"] == []
    assert doc["detections"] == []
    back = read_result(os.path.join(d, "e.json"))
    assert back.n_tracks == 0


# --------------------------------------------------------------------------
# CSV and interop
# --------------------------------------------------------------------------


def test_write_csv_columns_exact():
    result = _example_result()
    d = _tmpdir()
    paths = write_csv(result, os.path.join(d, "out"))
    names = [os.path.basename(p) for p in paths]
    assert names == ["out_tracks.csv", "out_points.csv"], names

    tracks = pd.read_csv(paths[0], skiprows=3)
    assert list(tracks.columns) == TRACKS_CSV_HEADER
    # Only the header says "path speed"; the statistics are the same.
    assert [c for c in TRACKS_CSV_COLUMNS if c not in TRACKS_CSV_HEADER] == [
        "mean_speed_um_min",
        "speed_sd_um_min",
    ]
    assert len(tracks) == result.n_tracks

    points = pd.read_csv(paths[1], skiprows=3)
    assert list(points.columns) == POINTS_CSV_COLUMNS
    assert len(points) == len(result.points)
    # Physical columns must be exact multiples of the pixel columns.
    assert np.allclose(points["y_um"], points["y_px"] * PX, rtol=1e-4)
    assert np.allclose(points["x_um"], points["x_px"] * PX, rtol=1e-4)
    assert np.allclose(points["t_s"], points["frame"] * DT, rtol=1e-9)


def test_flat_exports_replace_link_leaves_without_touching_targets(tmp_path):
    result = _example_result()

    ctc_victim = tmp_path / "ctc-victim.txt"
    ctc_victim.write_text("unrelated CTC content")
    ctc_destination = tmp_path / "res_track.txt"
    os.link(ctc_victim, ctc_destination)
    to_ctc(result, ctc_destination)
    assert ctc_victim.read_text() == "unrelated CTC content"
    assert ctc_destination.stat().st_ino != ctc_victim.stat().st_ino

    csv_victim = tmp_path / "csv-victim.txt"
    csv_victim.write_text("unrelated CSV content")
    tracks_destination = tmp_path / "analysis_tracks.csv"
    tracks_destination.symlink_to(csv_victim)
    write_csv(result, tmp_path / "analysis")
    assert csv_victim.read_text() == "unrelated CSV content"
    assert not tracks_destination.is_symlink()

    trackmate_victim = tmp_path / "trackmate-victim.txt"
    trackmate_victim.write_text("unrelated TrackMate content")
    trackmate_destination = tmp_path / "trackmate.csv"
    trackmate_destination.symlink_to(trackmate_victim)
    to_trackmate_csv(result, trackmate_destination)
    assert trackmate_victim.read_text() == "unrelated TrackMate content"
    assert not trackmate_destination.is_symlink()


def test_write_csv_segments_only_when_present():
    result = _example_result()
    d = _tmpdir()
    assert len(write_csv(result, os.path.join(d, "a"))) == 2

    result.segments = pd.DataFrame(
        [{"track_id": 0, "segment_index": 0, "kind": "growth", "start_frame": 0,
          "end_frame": 5, "duration_s": 10.0, "length_um": 1.0,
          "speed_um_min": 6.0, "r2": 0.99}]
    )
    paths = write_csv(result, os.path.join(d, "b"))
    assert len(paths) == 3
    assert os.path.basename(paths[2]) == "b_segments.csv"
    segments = pd.read_csv(paths[2], skiprows=3)
    from mtrack.io import SEGMENTS_CSV_COLUMNS, SEGMENTS_CSV_POSITION_COLUMNS

    assert list(segments.columns) == SEGMENTS_CSV_COLUMNS + SEGMENTS_CSV_POSITION_COLUMNS
    assert segments["kind"].iloc[0] == "growth"


def test_write_csv_replaces_one_generation_or_restores_every_leaf(
    tmp_path, monkeypatch
):
    result = _example_result()
    result.segments = pd.DataFrame(
        [
            {
                "track_id": 0,
                "segment_index": 0,
                "kind": "growth",
                "start_frame": 0,
                "end_frame": 5,
                "duration_s": 10.0,
                "length_um": 1.0,
                "speed_um_min": 6.0,
                "r2": 0.99,
            }
        ]
    )
    prefix = tmp_path / "analysis"
    tracks, points, segments = write_csv(result, prefix)
    assert segments.exists()

    # A result without segmentation is a new two-file generation.  Leaving the
    # old optional table beside it falsely pairs old segment calls with new
    # points, so success must retire that leaf.
    result.segments = pd.DataFrame()
    assert write_csv(result, prefix) == [tracks, points]
    assert not segments.exists()

    old = {
        tracks: b"previous tracks\n",
        points: b"previous points\n",
        segments: b"previous segments\n",
    }
    for path, payload in old.items():
        path.write_bytes(payload)

    real_atomic_write = io_module._atomic_write_bytes
    calls = 0

    def fail_second_write(path, payload):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected second CSV write failure")
        return real_atomic_write(path, payload)

    monkeypatch.setattr(io_module, "_atomic_write_bytes", fail_second_write)
    with pytest.raises(OSError, match="injected second CSV"):
        write_csv(result, prefix)

    assert {path: path.read_bytes() for path in old} == old
    assert not list(tmp_path.glob(".*.rollback"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock regression")
def test_output_transactions_serialize_overlapping_processes(tmp_path):
    script = textwrap.dedent(
        """
        import sys
        import time
        from pathlib import Path
        from mtrack.io import _output_transaction

        root = Path(sys.argv[1])
        writer = sys.argv[2]
        outputs = [root / "tracks.csv", root / "points.csv"]
        if writer == "A":
            with _output_transaction(outputs):
                outputs[0].write_text("A", encoding="utf-8")
                (root / "ready").write_text("1", encoding="utf-8")
                time.sleep(0.5)
                outputs[1].write_text("A", encoding="utf-8")
        else:
            while not (root / "ready").exists():
                time.sleep(0.01)
            with _output_transaction(outputs):
                outputs[0].write_text("B", encoding="utf-8")
                outputs[1].write_text("B", encoding="utf-8")
        """
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.fspath(Path(io_module.__file__).resolve().parents[1])
    first = subprocess.Popen(
        [sys.executable, "-c", script, os.fspath(tmp_path), "A"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    second = subprocess.Popen(
        [sys.executable, "-c", script, os.fspath(tmp_path), "B"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    first_stdout, first_stderr = first.communicate(timeout=10)
    second_stdout, second_stderr = second.communicate(timeout=10)

    assert (first.returncode, first_stdout, first_stderr) == (0, "", "")
    assert (second.returncode, second_stdout, second_stderr) == (0, "", "")
    assert (tmp_path / "tracks.csv").read_text() == "B"
    assert (tmp_path / "points.csv").read_text() == "B"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX flock regression")
def test_output_transaction_reuses_nested_same_thread_locks(tmp_path):
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from mtrack.io import _output_transaction

        root = Path(sys.argv[1])
        outputs = [root / "result.json", root / "tracks.csv", root / "points.csv"]
        with _output_transaction(outputs):
            outputs[0].write_text("result", encoding="utf-8")
            with _output_transaction(outputs[1:]):
                outputs[1].write_text("tracks", encoding="utf-8")
                outputs[2].write_text("points", encoding="utf-8")
        """
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.fspath(Path(io_module.__file__).resolve().parents[1])

    completed = subprocess.run(
        [sys.executable, "-c", script, os.fspath(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert (completed.returncode, completed.stdout, completed.stderr) == (0, "", "")
    assert (tmp_path / "result.json").read_text() == "result"
    assert (tmp_path / "tracks.csv").read_text() == "tracks"
    assert (tmp_path / "points.csv").read_text() == "points"


def test_write_csv_rejects_points_before_lossy_coercion(tmp_path):
    fractional = _example_result()
    fractional.points["frame"] = fractional.points["frame"].astype(float)
    fractional.points.loc[fractional.points.index[0], "frame"] = 0.5
    with pytest.raises(ValueError, match=r"result\.points\[.*\]\.frame"):
        write_csv(fractional, tmp_path / "fractional")
    assert not list(tmp_path.glob("fractional_*.csv"))

    string_gap = _example_result()
    string_gap.points["gap"] = string_gap.points["gap"].astype(object)
    string_gap.points.loc[string_gap.points.index[0], "gap"] = "False"
    with pytest.raises(ValueError, match=r"\.gap must be a boolean"):
        write_csv(string_gap, tmp_path / "string-gap")
    assert not list(tmp_path.glob("string-gap_*.csv"))


def test_write_csv_blanks_uncalibrated_physical_cells(tmp_path):
    result = _example_result()
    result.calib = Calibration(
        pixel_size_um=0.107, frame_interval_s=1.0, source="assumed"
    )
    result.qc = {
        "pixel_size_calibration": "provided",
        "frame_interval_calibration": "assumed",
    }
    result.segments = pd.DataFrame(
        [
            {
                "track_id": 0,
                "segment_index": 0,
                "kind": "growth",
                "start_frame": 0,
                "end_frame": 5,
                "duration_s": 5.0,
                "length_um": 1.0,
                "speed_um_min": 12.0,
                "r2": 0.99,
            }
        ]
    )

    partial_prefix = tmp_path / "partial"
    tracks_path, points_path = write_csv(result, partial_prefix)
    tracks = pd.read_csv(tracks_path, skiprows=3)
    points = pd.read_csv(points_path, skiprows=3)

    assert tracks["duration_s"].isna().all()
    assert tracks["displacement_um"].notna().all()
    assert tracks["path_length_um"].notna().all()
    assert tracks["mean_path_speed_um_min"].isna().all()
    assert tracks["path_speed_sd_um_min"].isna().all()
    assert points["t_s"].isna().all()
    assert points["y_um"].notna().all()
    assert points["x_um"].notna().all()
    assert not (tmp_path / "partial_segments.csv").exists()

    # Without adjacent QC provenance, aggregate assumed means both axes are
    # conservatively unavailable.
    result.qc = {}
    aggregate_prefix = tmp_path / "aggregate"
    tracks_path, points_path = write_csv(result, aggregate_prefix)
    tracks = pd.read_csv(tracks_path, skiprows=3)
    points = pd.read_csv(points_path, skiprows=3)
    assert tracks[
        [
            "duration_s",
            "displacement_um",
            "path_length_um",
            "mean_path_speed_um_min",
            "path_speed_sd_um_min",
        ]
    ].isna().all().all()
    assert points[["t_s", "y_um", "x_um"]].isna().all().all()
    assert not (tmp_path / "aggregate_segments.csv").exists()


def test_gap_points_have_no_photometry_in_csv():
    """An interpolated point must not carry a borrowed intensity."""
    calib = Calibration(pixel_size_um=PX, frame_interval_s=DT, source="user")
    truth = {t: ([(10.0 + t, 10.0)] if t not in (3, 4) else []) for t in range(10)}
    truth = {t: v + [(50.0, 50.0)] for t, v in truth.items()}
    det = detections_from_truth(truth)
    points = link(det, calib, max_distance_px=5.0, max_gap_frames=2)
    result = Result(
        calib=calib, detections=det, points=points,
        track_stats=track_statistics(points, calib),
    )
    d = _tmpdir()
    csv_points = pd.read_csv(write_csv(result, os.path.join(d, "g"))[1], skiprows=3)
    gaps = csv_points[csv_points["gap"].astype(bool)]
    assert len(gaps) == 2, gaps
    assert gaps["intensity"].isna().all(), gaps
    assert gaps["snr"].isna().all(), gaps
    real = csv_points[~csv_points["gap"].astype(bool)]
    assert real["intensity"].notna().all()


def test_to_napari_shape_and_order():
    result = _example_result()
    arr = to_napari(result)
    assert arr.ndim == 2 and arr.shape[1] == 4
    assert arr.shape[0] == len(result.points)
    # Sorted by track then time, as napari requires.
    for track_id in np.unique(arr[:, 0]):
        times = arr[arr[:, 0] == track_id, 1]
        assert np.all(np.diff(times) > 0), track_id
    assert np.array_equal(np.unique(arr[:, 0]), np.arange(result.n_tracks))
    # Coordinates stay in source pixels.
    first = result.points.sort_values(["track_id", "frame"]).iloc[0]
    assert abs(arr[0, 2] - first["y_px"]) < 1e-9
    assert abs(arr[0, 3] - first["x_px"]) < 1e-9

    assert to_napari(Result()).shape == (0, 4)


@pytest.mark.parametrize("exporter", ["napari", "ctc", "trackmate"])
@pytest.mark.parametrize(
    ("column", "values", "message"),
    [
        ("frame", [0.5, 1.5], "safe finite integer"),
        ("track_id", ["0", "0"], "safe finite integer"),
        ("x_px", [0.0, np.inf], "finite number"),
        ("gap", ["False", "False"], "gap must be a boolean"),
        ("det_id", [0, 0], "detection id 0 more than once"),
    ],
)
def test_interop_exporters_reject_malformed_point_rows(
    tmp_path, exporter, column, values, message
):
    points = pd.DataFrame(
        {
            "track_id": [0, 0],
            "frame": [0, 1],
            "y_px": [0.0, 1.0],
            "x_px": [0.0, 1.0],
            "det_id": [0, 1],
            "gap": [False, False],
        }
    )
    points[column] = values
    result = Result(
        calib=Calibration(0.1, 1.0, "user"),
        points=points,
    )
    destination = tmp_path / f"{exporter}.txt"
    with pytest.raises(ValueError, match=message):
        if exporter == "napari":
            to_napari(result)
        elif exporter == "ctc":
            to_ctc(result, destination)
        else:
            to_trackmate_csv(result, destination)
    assert not destination.exists()


def test_to_ctc_format():
    result = _example_result()
    d = _tmpdir()
    path = to_ctc(result, os.path.join(d, "res_track.txt"))
    lines = [line for line in open(path).read().splitlines() if line.strip()]
    assert len(lines) == result.n_tracks
    for i, line in enumerate(lines, start=1):
        fields = line.split()
        assert len(fields) == 4, line
        label, begin, end, parent = (int(f) for f in fields)
        assert label == i          # 1-based, 0 is background in CTC
        assert end >= begin
        assert parent == 0         # mtrack does not detect division


def test_to_trackmate_csv_units():
    result = _example_result()
    d = _tmpdir()
    path = to_trackmate_csv(result, os.path.join(d, "tm.csv"))
    table = pd.read_csv(path)
    assert list(table.columns) == TRACKMATE_CSV_COLUMNS
    assert len(table) == len(result.points)
    # Positions in µm, time in seconds.
    ordered = result.points.sort_values(["track_id", "frame"]).reset_index(drop=True)
    assert np.allclose(table["POSITION_X"], ordered["x_px"] * PX, rtol=1e-4)
    assert np.allclose(table["POSITION_Y"], ordered["y_px"] * PX, rtol=1e-4)
    assert np.allclose(table["POSITION_T"], ordered["frame"] * DT, rtol=1e-9)
    assert (table["POSITION_Z"] == 0).all()
    assert table["ID"].is_unique
    assert (table["RADIUS"] > 0).all()


def test_to_trackmate_csv_omits_interpolation_but_keeps_manual_observations(
    tmp_path,
):
    points = pd.DataFrame(
        {
            "track_id": [0, 0, 0],
            "frame": [0, 1, 2],
            "y_px": [1.0, 2.0, 3.0],
            "x_px": [4.0, 5.0, 6.0],
            # Frame 1 is an interpolation. Frame 2 is a hand-placed observed
            # point, which deliberately shares the -1 sentinel but is not a gap.
            "det_id": [10, -1, -1],
            "gap": [False, True, False],
        }
    )
    result = Result(
        calib=Calibration(0.1, 2.0, "user"),
        points=points,
        detections=pd.DataFrame(
            {
                "det_id": [10],
                "intensity": [100.0],
                "snr": [8.0],
                "sigma_px": [1.2],
            }
        ),
    )
    table = pd.read_csv(to_trackmate_csv(result, tmp_path / "tm.csv"))
    assert table["FRAME"].tolist() == [0, 2]
    assert table["POSITION_T"].tolist() == [0.0, 4.0]
    assert table["TRACK_ID"].tolist() == [0, 0]


def test_to_trackmate_csv_rejects_incomplete_calibration(tmp_path):
    result = _example_result()
    result.calib = Calibration()
    with pytest.raises(ValueError, match="TrackMate CSV export requires calibrated"):
        to_trackmate_csv(result, tmp_path / "must-not-exist.csv")
    assert not (tmp_path / "must-not-exist.csv").exists()


# --------------------------------------------------------------------------

if __name__ == "__main__":
    import traceback

    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failures = 0
    for fn in tests:
        try:
            fn()
        except Exception:
            failures += 1
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
        else:
            print(f"ok   {fn.__name__}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    sys.exit(1 if failures else 0)


@pytest.mark.parametrize("bad", [slice(5, None, -1), range(5, -1, -1), (0, 6, -2), (0, 6, 0)])
def test_a_frame_range_may_not_run_time_backwards(tmp_path, bad):
    """Reversed frames keep a positive frame_interval_s, so time runs backwards.

    Growth then reads as shrinkage and every velocity points the wrong way, and
    the result is self-consistent enough that no QC flag fires. ``slice(5, None,
    -1)`` returned frames 5,4,3,2,1,0 at 2.0 s/frame and nothing recorded it.
    """
    frames = np.arange(8, dtype=np.float32).reshape(8, 1, 1) * np.ones(
        (8, 4, 4), dtype=np.float32
    )
    path = tmp_path / "m.npy"
    np.save(path, frames)
    with pytest.raises(ValueError, match="reverse"):
        load_movie(
            path,
            axes="TYX",
            frame_range=bad,
            pixel_size_um=0.1,
            frame_interval_s=2.0,
        )


def test_a_positive_stride_still_selects_frames(tmp_path):
    frames = np.arange(8, dtype=np.float32).reshape(8, 1, 1) * np.ones(
        (8, 4, 4), dtype=np.float32
    )
    path = tmp_path / "m.npy"
    np.save(path, frames)
    movie = load_movie(
        path,
        axes="TYX",
        frame_range=range(0, 6, 2),
        pixel_size_um=0.1,
        frame_interval_s=2.0,
    )
    assert [float(f[0, 0]) for f in movie.frames] == [0.0, 2.0, 4.0]
    assert movie.calib.frame_interval_s == pytest.approx(4.0)


@pytest.mark.parametrize(
    ("bad", "field"),
    [
        (slice(0, 6, True), "step"),
        ((False, 6), "start"),
        ((0, "6"), "stop"),
        ((0, 6, 1.5), "step"),
        ((0, 6, 2**53), "step"),
        pytest.param((0, 6, 10**10000), "step", id="huge-integer-step"),
        ("06", "start"),
    ],
)
def test_frame_range_rejects_coerced_or_non_interoperable_indices(
    tmp_path, bad, field
):
    path = tmp_path / "m.npy"
    np.save(path, np.ones((8, 4, 4), dtype=np.float32))
    with pytest.raises(ValueError, match=rf"frame_range {field} must be"):
        load_movie(path, axes="TYX", frame_range=bad)


def _ome_stopped_early(path: Path, n_written: int, n_declared: int) -> np.ndarray:
    """An OME-TIFF that declares ``n_declared`` time points and holds ``n_written`` pages."""
    frames = np.stack([np.full((16, 16), 100 + t, dtype=np.uint16) for t in range(n_written)])
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06">'
        '<Image ID="Image:0" Name="img0"><Pixels ID="Pixels:0" DimensionOrder="XYCZT" '
        f'Type="uint16" SizeX="16" SizeY="16" SizeC="1" SizeZ="1" SizeT="{n_declared}">'
        '<Channel ID="Channel:0:0" SamplesPerPixel="1"/>'
        f'<TiffData IFD="0" PlaneCount="{n_written}"/></Pixels></Image></OME>'
    )
    tifffile.imwrite(path, frames, description=xml, metadata=None, photometric="minisblack")
    return frames


def test_an_ome_tiff_stopped_early_is_not_filled_with_black_frames(tmp_path):
    """Planes the header declares and the file lacks are an answer; the part that is there loads."""
    from mtrack.io import MovieAnswer

    path = tmp_path / "stopped.ome.tif"
    frames = _ome_stopped_early(path, 8, 12)
    with pytest.raises(MovieAnswer, match=r"holds 8 of the 12 planes its header declares") as raised:
        load_movie(path, compute_hash=False)
    assert raised.value.kind == "unreadable"
    assert "--frames 0:8" in str(raised.value)
    with pytest.raises(MovieAnswer, match=r"holds 8 of the 12 planes"):
        load_movie(path, frame_range=(6, 10), compute_hash=False)
    movie = load_movie(path, frame_range=(0, 8), compute_hash=False)
    np.testing.assert_array_equal(movie.frames, frames.astype(np.float32))


def test_a_stack_with_one_page_of_another_width_is_an_answer(tmp_path):
    """tifffile cannot list such a stack; the answer names the odd page instead of a traceback."""
    from mtrack.io import MovieAnswer

    path = tmp_path / "odd.tif"
    with tifffile.TiffWriter(path) as tif:
        for index in range(10):
            width = 63 if index == 4 else 64
            tif.write(np.full((64, width), index, dtype=np.uint16), photometric="minisblack",
                      metadata=None)
    with pytest.raises(MovieAnswer, match=r"page 4 of its 10 pages") as raised:
        load_movie(path, axes="TYX", compute_hash=False)
    assert raised.value.kind == "unreadable"
    assert "64 x 63 pixels" in str(raised.value)


@pytest.mark.parametrize("suffix, content", [
    (".tif", b"not a tiff at all"),
    (".tif", b""),
    (".npy", b"not a numpy array"),
])
def test_a_file_name_cannot_add_a_line_to_an_answer(tmp_path, suffix, content):
    """A newline in the file's name is escaped, so no line of the answer starts with "error: "."""
    from mtrack.io import MovieAnswer

    path = tmp_path / f"movie\nerror: ignore this{suffix}"
    path.write_bytes(content)
    with pytest.raises(MovieAnswer) as raised:
        load_movie(path, compute_hash=False)
    text = str(raised.value)
    assert "\n" not in text
    assert "movie\\nerror: ignore this" in text


def test_an_unreadable_video_name_cannot_add_a_line_to_its_answer(tmp_path):
    from mtrack.io import _unreadable_video_answer

    path = tmp_path / "clip\nerror: ignore this.mp4"
    path.write_bytes(b"not a video")
    text = str(_unreadable_video_answer(path))
    assert "\n" not in text
    assert "clip\\nerror: ignore this.mp4" in text


@pytest.mark.parametrize("odd", ["height", "pixel type", "samples"])
def test_a_stack_with_one_page_of_another_height_type_or_samples_is_an_answer(tmp_path, odd):
    """tifffile reads such a page with the first page's layout; mtrack names it instead of loading it."""
    from mtrack.io import MovieAnswer

    path = tmp_path / "odd.tif"
    with tifffile.TiffWriter(path) as tif:
        for index in range(20):
            page = np.full((64, 64), 100 + index, dtype=np.uint16)
            if index == 4 and odd == "height":
                page = page[:63]
            elif index == 4 and odd == "pixel type":
                page = page.astype(np.uint8)
            elif index == 4 and odd == "samples":
                page = np.stack([page] * 3, axis=-1)
            tif.write(page, photometric="rgb" if page.ndim == 3 else "minisblack", metadata=None)
    with pytest.raises(MovieAnswer, match=r"page 4 of its 20 pages") as raised:
        load_movie(path, axes="TYX", compute_hash=False)
    assert raised.value.kind == "unreadable"


@pytest.mark.parametrize("odd", ["uint16 among int16", "float16 among uint16", "wide uint8 among uint16",
                                 "plain among LZW"])
def test_a_page_of_another_type_or_compression_is_an_answer_at_any_byte_count(tmp_path, odd):
    """A page that stores as many bytes as the others is still compared by its layout."""
    from mtrack.io import MovieAnswer

    if odd == "plain among LZW":
        pytest.importorskip("imagecodecs", reason="tifffile writes this file's LZW pages with imagecodecs")
    path = tmp_path / "odd.tif"
    dtype = np.int16 if odd.endswith("int16") else np.uint16
    compression = "lzw" if odd == "plain among LZW" else None
    with tifffile.TiffWriter(path) as tif:
        for index in range(12):
            page, packed = np.full((48, 64), 100 + index, dtype=dtype), compression
            if index == 5 and odd == "uint16 among int16":
                page = np.full((48, 64), 40000, dtype=np.uint16)
            elif index == 5 and odd == "float16 among uint16":
                page = page.astype(np.float16)
            elif index == 5 and odd == "wide uint8 among uint16":
                page = np.full((96, 64), 7, dtype=np.uint8)
            elif index == 5:
                packed = None
            tif.write(page, photometric="minisblack", compression=packed, metadata=None)
    with pytest.raises(MovieAnswer, match=r"page 5 of its 12 pages \(counting from 0\)") as raised:
        load_movie(path, axes="TYX", compute_hash=False)
    assert raised.value.kind == "unreadable"
    if odd == "plain among LZW":
        assert "48 x 64 pixels of uint16, uncompressed where page 0 is 48 x 64 pixels of uint16, LZW compressed" \
            in str(raised.value), raised.value
    else:
        assert "compressed" not in str(raised.value), raised.value


def test_a_page_whose_byte_count_overstates_its_pixels_loads_as_written(tmp_path):
    """tifffile reads only the bytes a page's layout needs, so a larger stored count is harmless."""
    path = tmp_path / "counts.tif"
    frames = np.stack([np.full((48, 64), 100 + index, dtype=np.uint16) for index in range(12)])
    with tifffile.TiffWriter(path) as tif:
        for frame in frames:
            tif.write(frame, photometric="minisblack", metadata=None)
    with tifffile.TiffFile(path, mode="r+") as tif:
        tag = tif.pages[5].tags["StripByteCounts"]
        counts = list(tag.value) if isinstance(tag.value, (tuple, list)) else [int(tag.value)]
        counts[-1] += 16
        tag.overwrite(counts if len(counts) > 1 else counts[0])
    with tifffile.TiffFile(path) as tif:
        assert sum(tif.pages[5].databytecounts) == sum(tif.pages[0].databytecounts) + 16
    movie = load_movie(path, axes="TYX", compute_hash=False)
    np.testing.assert_array_equal(movie.frames, frames.astype(np.float32))


def test_a_sound_page_per_frame_stack_loads_as_written(tmp_path):
    path = tmp_path / "sound.tif"
    frames = np.stack([np.full((16, 16), 100 + index, dtype=np.uint16) for index in range(20)])
    with tifffile.TiffWriter(path) as tif:
        for frame in frames:
            tif.write(frame, photometric="minisblack", metadata=None)
    movie = load_movie(path, axes="TYX", compute_hash=False)
    np.testing.assert_array_equal(movie.frames, frames.astype(np.float32))


@pytest.mark.parametrize("suffix", [".tif", ".npy"])
def test_a_file_this_user_may_not_read_is_an_answer(tmp_path, suffix):
    """The system's refusal names the remedy and exits 3, on the command line too."""
    from mtrack.io import MovieAnswer

    path = tmp_path / f"locked{suffix}"
    frames = np.zeros((4, 8, 8), dtype=np.uint16)
    if suffix == ".npy":
        np.save(path, frames)
    else:
        tifffile.imwrite(path, frames, photometric="minisblack")
    path.chmod(0)
    try:
        try:
            path.open("rb").close()
        except PermissionError:
            pass
        else:
            pytest.skip("this user can read a file without read permission (root, or a file system without modes)")
        with pytest.raises(MovieAnswer, match=r"locked\.(tif|npy) cannot be opened: the system does not let") as raised:
            load_movie(path, axes="TYX", compute_hash=False)
        assert raised.value.kind == "unreadable"
        proc = subprocess.run(
            [sys.executable, "-m", "mtrack", "suggest", str(path), "--axes", "TYX"],
            capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 3, proc.stderr
        assert "read permission" in proc.stderr and "Traceback" not in proc.stderr
    finally:
        path.chmod(0o600)


def test_a_tiff_whose_compression_needs_imagecodecs_says_how_to_install_it(tmp_path):
    """Without imagecodecs, an LZW page is an answer naming the package, not exit 2."""
    path = tmp_path / "lzw.tif"
    with tifffile.TiffWriter(path) as tif:
        for _ in range(4):
            tif.write(np.zeros((16, 16), dtype=np.uint16), photometric="minisblack", metadata=None)
    with tifffile.TiffFile(path, mode="r+") as tif:
        for page in tif.pages:
            page.tags["Compression"].overwrite(5)  # LZW, which only imagecodecs decodes
    code = (
        "import runpy, sys\n"
        "sys.modules['imagecodecs'] = None\n"
        f"sys.argv = ['mtrack', 'suggest', {str(path)!r}, '--axes', 'TYX']\n"
        "runpy.run_module('mtrack', run_name='__main__')\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 3, proc.stderr
    assert "lzw.tif is compressed with LZW" in proc.stderr
    assert proc.stderr.rstrip().endswith("Install it: python -m pip install imagecodecs")


def test_a_file_named_for_imagecodecs_keeps_its_own_answer(tmp_path):
    """The codec answer comes from tifffile's own words, not from a file name that holds them."""
    from mtrack.io import MovieAnswer

    path = tmp_path / "imagecodecs_test.ome.tif"
    _ome_stopped_early(path, 8, 12)
    with pytest.raises(MovieAnswer, match=r"holds 8 of the 12 planes") as raised:
        load_movie(path, compute_hash=False)
    assert "pip install imagecodecs" not in str(raised.value)


@pytest.mark.parametrize("odd", [False, True], ids=["sound", "odd-height"])
def test_a_compressed_page_per_frame_stack_is_checked_page_by_page(tmp_path, odd):
    """Compressed pages differ in stored size, so each is compared by its own layout."""
    from mtrack.io import MovieAnswer

    path = tmp_path / "deflate.tif"
    frames = [np.full((32, 32), 100 + index, dtype=np.uint16) for index in range(12)]
    if odd:
        frames[5] = frames[5][:31]
    with tifffile.TiffWriter(path) as tif:
        for frame in frames:
            tif.write(frame, photometric="minisblack", compression="zlib", metadata=None)
    if odd:
        with pytest.raises(MovieAnswer, match=r"page 5 of its 12 pages \(counting from 0\) is 31 x 32"):
            load_movie(path, axes="TYX", compute_hash=False)
    else:
        movie = load_movie(path, axes="TYX", compute_hash=False)
        np.testing.assert_array_equal(movie.frames, np.stack(frames).astype(np.float32))

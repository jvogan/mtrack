"""Real microscope files, checked against values Bio-Formats reads from them.

Each file is public and fetched at test time into a cache, never into the
repository, and checked against its pinned SHA-256 before use. The expected
shape, pixel size, frame steps and pixel checksum come from Bio-Formats 8.5.0,
an independent reader. A test skips, saying why, when its file is not cached
and fetching is off, or when the reader package is not installed.

``MTRACK_SAMPLE_CACHE``  folder holding the files at their ``file`` paths
                         (default: ``~/.cache/mtrack/samples``).
``MTRACK_FETCH_SAMPLES`` set to 1 to download missing files.

``pixels`` is the SHA-256 of the image as a little-endian (T, Z, C, Y, X)
array in its own dtype; ``frame0`` hashes the (Z, C, Y, X) block of the first
time point, used where the whole image is large. ``step_s`` is the median
frame step Bio-Formats reports; ``step_tol_s`` widens the match where
Bio-Formats rounds per-plane times to milliseconds. ``clock`` is the
frame-clock status mtrack records for a time series, and ``bf_delta_t_ends``
the first and last per-plane DeltaT Bio-Formats reports for the first channel
and plane, from which the expected interval of an accepted clock is computed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import sys
import urllib.request
import warnings
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pytest
import tifffile

from mtrack._microscope import FORMATS
from mtrack.io import MovieAnswer, load_movie

CACHE = Path(
    os.environ.get("MTRACK_SAMPLE_CACHE")
    or Path.home() / ".cache" / "mtrack" / "samples"
).expanduser()
FETCH = os.environ.get("MTRACK_FETCH_SAMPLES") == "1"

#: Whole-image checksums are computed below this many pixels; above it, the
#: first time point only.
WHOLE_IMAGE_PIXELS = 40_000_000

OME = "https://downloads.openmicroscopy.org/images"
ZENODO = "https://zenodo.org/records"

SAMPLES: list[dict[str, Any]] = [
    {
        "file": "nd2/BF007.nd2",
        "url": f"{OME}/ND2/maxime/BF007.nd2",
        "sha256": "e3f449796ac2ce82d5734a607d8899a3ec5a9a575161a3eded2e22eedc1dce92",
        "images": [{
            "shape": (1, 1, 1, 156, 164), "dtype": "uint16",
            "pixel_um": (0.158389678930686, 0.158389678930686), "step_s": None,
            "pixels": "622378014f3a8bd38dd02a31119bb7f8c334b8d709db268ccfbe39b958586bcd",
        }],
    },
    {
        "file": "nd2/but3_cont200-1.nd2",
        "url": f"{OME}/ND2/aryeh/but3_cont200-1.nd2",
        "sha256": "7e8dcd14c990aae7fe3d3a59be6b7db3f0e45e648948e47d5765ffe9f69003ce",
        "legacy": True,
        "n_images": 5,
        "images": [
            {"index": 0, "shape": (1, 1, 2, 1040, 1392), "dtype": "uint16",
             "pixel_um": None, "step_s": None,
             "pixels": "e2ebc85fd0d2e2c1ffe94f37a9fa4292e7add0734b2df0d5c59079e478dc5996"},
            {"index": 1, "shape": (1, 1, 2, 1040, 1392), "dtype": "uint16",
             "pixel_um": None, "step_s": None,
             "pixels": "4b4370085345cd33a024ca26b14b840b8a557c2e90f9f5dd349bc490e5b3504e"},
        ],
    },
    {
        "file": "nd2/JJ_RNAi_hmr-1_001_CropCyan.nd2",
        "url": f"{OME}/ND2/jonas/movieSize/JJ_RNAi_hmr-1_001_CropCyan.nd2",
        "sha256": "d8032faec0d47cc52d3b4e68448f0e06599b0dee6a160a7f405ccd1d1bb62937",
        "images": [{
            "shape": (57, 19, 1, 66, 164), "dtype": "uint16",
            "pixel_um": (0.257988505747128, 0.257988505747128), "step_s": 30.000468449000095,
            "clock": "delta_t_within_tolerance", "bf_delta_t_ends": (0.125035748, 1680.072438389),
            "interval_field": "frame_metadata channels[].time.relativeTimeMs",
            "pixels": "90814c7eb461acfc489fdbb3ab7f94791ebe30e9a5236a8d915b4557a4878ad8",
        }],
    },
    {
        "file": "nd2/MeOh_high_fluo_003.nd2",
        "url": f"{OME}/ND2/aryeh/MeOh_high_fluo_003.nd2",
        "sha256": "8e23bb594cd18314f9c18e70d736088ae46f8bc696ab7dc047784be416d7a706",
        "images": [{
            "shape": (13, 1, 1, 600, 800), "dtype": "uint16",
            "pixel_um": (0.37, 0.37), "step_s": 10.098941673499997, "irregular": True,
            "clock": "conflict",
            "pixels": "3dca1d9b522f948dc5169eb3b4b02b2a840e1cd659b6b2c344c4fe52247b31fa",
        }],
    },
    {
        "file": "czi/T=3_Z=5_CH=2.czi",
        "url": f"{ZENODO}/7015307/files/T%3D3_Z%3D5_CH%3D2.czi?download=1",
        "sha256": "fa940d1a7816be6628f0b508c39258a69b83f29f98b950692f819fbe7cee5427",
        "images": [{
            "shape": (3, 5, 2, 256, 256), "dtype": "uint16",
            "pixel_um": (0.09999999999999999, 0.09999999999999999),
            "step_s": 2.525999904, "step_tol_s": 0.0015,
            "clock": "delta_t_within_tolerance", "bf_delta_t_ends": (0.4150002, 5.467000008),
            "interval_field": "subblock AcquisitionTime",
            "pixels": "6874744dae4cde29adf76745c8766694f6cc0b04b04717203ef422b3453db84a",
        }],
    },
    {
        "file": "czi/S=2_T=3_CH=1.czi",
        "url": f"{ZENODO}/7015307/files/S%3D2_T%3D3_CH%3D1.czi?download=1",
        "sha256": "ec998a0739b5e663769397fd482baad96be3a1dbad1ccd97fb8f74b8badf4d52",
        "n_images": 2,
        "images": [
            {"index": 0, "shape": (3, 1, 1, 256, 256), "dtype": "uint16",
             "pixel_um": (0.09999999999999999, 0.09999999999999999),
             "step_s": 0.401000023, "step_tol_s": 0.0015,
             "clock": "delta_t_within_tolerance", "bf_delta_t_ends": (0.106999874, 0.90899992),
             "interval_field": "subblock AcquisitionTime",
             "pixels": "833e7a036e744675d5ac1f30235e8ed6f98260d38f382222b39c36fe4676d15b"},
            {"index": 1, "shape": (3, 1, 1, 256, 256), "dtype": "uint16",
             "pixel_um": (0.09999999999999999, 0.09999999999999999),
             "step_s": 0.4020000695, "step_tol_s": 0.0015,
             "clock": "delta_t_within_tolerance", "bf_delta_t_ends": (0.306999922, 1.111000061),
             "interval_field": "subblock AcquisitionTime",
             "pixels": "46c9b34e4590e34dd29daca114e830cec3880afc0f0c011eff264efd89689268"},
        ],
    },
    {
        "file": "czi/P1_32_50nM_JFX549_SF650_FRAP-0001-02.czi",
        "url": f"{ZENODO}/7017487/files/P1_32_50nM_JFX549_SF650_FRAP-0001-02.czi?download=1",
        "sha256": "349b10a7776bb8e8b661d8c048f3cfaa23a132b83451b5e5274bc28d0f7ebf1c",
        "images": [{
            "shape": (97, 13, 1, 114, 114), "dtype": "uint16",
            "pixel_um": (0.10534560084421575, 0.10534560084421575),
            "step_s": 6.248999834000017, "step_tol_s": 0.0015, "irregular": True,
            "clock": "conflict",
            "pixels": "4b6ff1601c9b5a0a15eec6f776674cb80ad12a73a9b2301046ea8560e04d17a6",
        }],
    },
    {
        "file": "lif/150519_FRAP_test_ROIs_chromagreen.lif",
        "url": f"{OME}/Leica-LIF/seanwarren/150519_FRAP_test_ROIs_chromagreen/150519_FRAP_test_ROIs_chromagreen.lif",
        "sha256": "65d934d1366e548d59245ebd95bfb6a07792f37ecf0fa6135811c1fadcbd2771",
        "n_images": 8,
        "images": [
            {"index": 0, "name": "FRAP_000/FRAP Pre Series01", "shape": (5, 1, 1, 448, 448),
             "dtype": "uint8", "pixel_um": (0.20640246085011185, 0.20640246085011185),
             "step_s": 1.6284999844999999, "step_tol_s": 0.0015,
             "clock": "delta_t_within_tolerance", "bf_delta_t_ends": (0.0, 6.50799942),
             "interval_field": "DimensionDescription T Length / (NumberOfElements - 1) and TimeStampList",
             "pixels": "2de0690f65bdb4214c15975c186365cd52f97c3dc5a9c958b79481e496fe05d0"},
            {"index": 2, "name": "FRAP 001/FRAP Pre Series01", "shape": (5, 1, 1, 448, 448),
             "dtype": "uint8", "pixel_um": (0.20640246085011185, 0.20640246085011185),
             "step_s": 1.6284999844999999, "step_tol_s": 0.0015,
             "clock": "delta_t_within_tolerance", "bf_delta_t_ends": (0.0, 6.50799942),
             "interval_field": "DimensionDescription T Length / (NumberOfElements - 1) and TimeStampList",
             "pixels": "8d5dfc7e659b6307a5384655857db6d05a7198b41ca9ee797d79d363e62933da"},
        ],
    },
    {
        "file": "oib/20220824_4492_cord_dapi__iba568_60x.oib",
        "url": f"{OME}/Olympus-FluoView/imagesc-71616/20220824_4492_cord_dapi__iba568_60x.oib",
        "sha256": "580d36a9d0dcac1c77ccd6780ad988e94e10cf90d065b9da14fe0e1de83c01af",
        "images": [{
            "shape": (1, 6, 2, 1024, 1024), "dtype": "uint16",
            "pixel_um": (0.207, 0.207), "step_s": None,
            "pixels": "d789ee2d0facc7ead42e97e2821d5c4b5bb5c8d8c01edc6eb83db928b9582a5c",
        }],
    },
    {
        "file": "oib/rics_220622_h4-45-mov-1.oib",
        "url": f"{ZENODO}/11075037/files/220622%20raw%20oib%20dataset.zip?download=1",
        "archive_sha256": "c405fd283a05ed0becc69d8f7fdfb770f5661b811a34dd669370bf8caae8b966",
        "archive_member": "220622/h4-45-mov-1.oib",
        "sha256": "725789da56d98e0a79204e120493b21187f1f7894428ad2f6a9d6e5b510e648b",
        "images": [{
            "shape": (100, 1, 1, 64, 64), "dtype": "uint16",
            "pixel_um": (0.066, 0.066), "step_s": 0.13024000000000013,
            "clock": "nominal_verified_by_delta_t", "bf_delta_t_ends": (0.0, 12.89376),
            "interval_s": 0.13024, "interval_field": (
                "each plane's .pty [Axis n Parameters] AbsPositionValue for T and the "
                "T axis span / MaxSize"),
            "pixels": "b2888f5989bf880d17bc537615619b2074ba33380255b23b7250e9ea37ea14d7",
        }],
    },
    {
        "file": "lsm/180829-3_z0.7_dg800_L3_1320.lsm",
        "url": "https://zenodo.org/records/5781661/files/180829-3_z0.7_dg800_L3_1320.lsm?download=1",
        "sha256": "0e4a291baced74f7e520dd841f3b36531a8e5c968f26d11d173a5d5e9af10770",
        "images": [{
            "shape": (1, 1, 2, 512, 512), "dtype": "uint16",
            "pixel_um": (0.6214805864803327, 0.6214805864803327), "step_s": None,
            "pixels": "5c6b1594969b4cf8d52fb8c657447c61692429bc12f82a683e5d2fcbc2bdce1b",
        }],
    },
    {
        "file": "lsm/PC3 stack.lsm",
        "url": "https://zenodo.org/records/14771563/files/PC3%20stack.lsm?download=1",
        "sha256": "2d2ed2cf5bf47ecccd0b95e876a366e6f1622cb2682c8d1de7a72a29a84300e3",
        "images": [{
            "shape": (1, 10, 3, 512, 512), "dtype": "uint8",
            "pixel_um": (0.2315615596822633, 0.2315615596822633), "step_s": None,
            "pixels": "2d1b2e0797a0ae471a34be87e0b1bbcb7f1cd1a253e39c3690e5b4116fc069d9",
        }],
    },
    {
        "file": "lsm/180404-3a_z0.7_dg800_L5_1432_time_1-43.lsm",
        "url": "https://zenodo.org/records/5781661/files/180404-3a_z0.7_dg800_L5_1432_time_1-43.lsm?download=1",
        "sha256": "d4388f75a18650e0aead2eb1f6c979d932ddd8241a6a36c36de47052afe98226",
        "images": [{
            "shape": (43, 1, 2, 512, 512), "dtype": "uint16",
            "pixel_um": (0.6214805864803327, 0.6214805864803327), "step_s": 29.977031320000037,
            "clock": "nominal_verified_by_delta_t", "bf_delta_t_ends": (0.0, 1259.03413264),
            "interval_s": 29.97700731, "interval_field": "CZ_LSMINFO TimeStamps and TimeIntervall",
            "frame0": "5307d8cec1102457790887aa911ab4b947743b11064d3a48f3bf404a2e41118b",
            "pixels": "9c240e80e89db2d72f00ff05aa59224a44d0e9f8a675a356bf50b8df01e09244",
        }],
    },
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _cached(sample: dict[str, Any]) -> Path:
    path = CACHE / sample["file"]
    if not path.exists():
        if not FETCH:
            pytest.skip(
                f"{sample['file']} is not in {CACHE}; set MTRACK_FETCH_SAMPLES=1 to "
                "download it"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        download = path.with_name(path.name + (".zip" if "archive_member" in sample else ""))
        partial = download.with_name(download.name + ".part")
        with urllib.request.urlopen(sample["url"], timeout=120) as response, open(partial, "wb") as out:
            for block in iter(lambda: response.read(1 << 20), b""):
                out.write(block)
        partial.replace(download)
        if "archive_member" in sample:
            import zipfile

            assert _sha256(download) == sample["archive_sha256"], (
                f"{download} does not match its pinned SHA-256"
            )
            with zipfile.ZipFile(download) as archive:
                path.write_bytes(archive.read(sample["archive_member"]))
    assert _sha256(path) == sample["sha256"], (
        f"{path} does not match its pinned SHA-256; delete it and fetch it again"
    )
    return path


def _reader_or_skip(suffix: str) -> None:
    fmt = FORMATS[suffix]
    if fmt.package is None:
        return
    if sys.version_info[:2] < fmt.min_python:
        pytest.skip(f"{fmt.package} needs Python {fmt.min_python[0]}.{fmt.min_python[1]} or newer")
    if importlib.util.find_spec(fmt.package) is None:
        pytest.skip(f"{fmt.package} is not installed ({fmt.install_command()})")


def _has_imagecodecs() -> bool:
    try:
        import imagecodecs  # noqa: F401
    except ImportError:
        return False
    return True


def _legacy_pixels_or_skip(file: str) -> None:
    """nd2 decodes a legacy (version 1) file's pixels with imagecodecs, which
    the microscope extra installs; without it the file gives an answer,
    checked by the tests that hide imagecodecs."""
    if not _has_imagecodecs():
        pytest.skip(f"{file} is a legacy ND2 file, whose pixels nd2 decodes with "
                    "imagecodecs, which is not installed")


def _load(path: Path, **kwargs: Any):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_movie(path, compute_hash=False, **kwargs)


def _rebuild(path: Path, image: dict[str, Any], series: Optional[int], frames: Optional[int]) -> np.ndarray:
    """The image as (T, Z, C, Y, X) in its own dtype, one channel and z plane at a time."""
    n_t, n_z, n_c, n_y, n_x = image["shape"]
    n_t = n_t if frames is None else frames
    dtype = np.dtype(image["dtype"])
    out = np.empty((n_t, n_z, n_c, n_y, n_x), dtype=dtype)
    for c in range(n_c):
        for z in range(n_z):
            kwargs: dict[str, Any] = {"series": series, "pixel_size_um": 1.0, "frame_interval_s": 1.0}
            if n_c > 1:
                kwargs["channel"] = c
            if n_z > 1:
                kwargs["z"] = z
            if frames is not None and image["shape"][0] > 1:
                kwargs["frame_range"] = (0, frames)
            movie = _load(path, **kwargs)
            assert movie.frames.shape == (n_t, n_y, n_x)
            values = movie.frames.astype(dtype)
            assert np.array_equal(values.astype(np.float32), movie.frames), "values do not fit the file's dtype"
            out[:, z, c] = values
    return out


def _digest(array: np.ndarray) -> str:
    little = np.ascontiguousarray(array.astype(array.dtype.newbyteorder("<")))
    return hashlib.sha256(little.tobytes()).hexdigest()


CASES = [
    pytest.param(sample, image, id=f"{sample['file']}[{image.get('index', 0)}]")
    for sample in SAMPLES
    for image in sample["images"]
]


@pytest.mark.parametrize(("sample", "image"), CASES)
def test_a_real_file_matches_bio_formats(sample: dict[str, Any], image: dict[str, Any]):
    suffix = Path(sample["file"]).suffix.lower()
    _reader_or_skip(suffix)
    if sample.get("legacy"):
        _legacy_pixels_or_skip(sample["file"])
    path = _cached(sample)
    n_images = sample.get("n_images", 1)
    series = image.get("index", 0) if n_images > 1 else None
    movie = _load(path, series=series)
    if "name" in image:
        assert movie.meta.__dict__["_series"]["name"] == image["name"]
        by_name = _load(path, series=image["name"], frame_range=(0, 1))
        np.testing.assert_array_equal(by_name.frames[0], movie.frames[0])
    n_t, n_z, n_c, n_y, n_x = image["shape"]
    assert movie.frames.shape == (n_t, n_y, n_x)

    calib = movie.calib
    if image["pixel_um"] is None:
        assert calib.pixel_size_source == "assumed"
    else:
        x_um, y_um = image["pixel_um"]
        assert calib.pixel_size_source == "metadata"
        assert calib.pixel_size_um == pytest.approx(min(x_um, y_um), rel=1e-6)

    # Every time series pins the clock's status. An accepted clock also pins
    # the interval and the field it came from; an image without
    # "bf_delta_t_ends" has its interval withheld.
    fields = movie.meta.__dict__.get("_metadata_fields") or {}
    verification = movie.meta.__dict__.get("_frame_interval_verification") or {}
    if n_t >= 2:
        assert verification.get("status") == image["clock"]
    if image.get("bf_delta_t_ends") is None:
        assert calib.frame_interval_source == "assumed"
        assert fields.get("frame_interval") is None
    else:
        # The expected interval is Bio-Formats' mean step: its last DeltaT minus
        # its first over the number of steps, for the first channel and plane.
        # Bio-Formats rounds each stamp to a millisecond, so the two agree to
        # 2 ms over the steps, or 0.1%, whichever is larger.
        first, last = image["bf_delta_t_ends"]
        expected = (last - first) / (n_t - 1)
        assert calib.frame_interval_source == "metadata"
        assert calib.frame_interval_s == pytest.approx(
            expected, abs=max(0.002 / (n_t - 1), 1e-3 * expected))
        assert fields["frame_interval"] == image["interval_field"]
        if "interval_s" in image:  # the interval the file declares, which the stamps verify
            assert calib.frame_interval_s == pytest.approx(image["interval_s"], rel=1e-6)
    # The diagnostic median of the stamps, read whether or not the interval is used.
    if image["step_s"] is None:
        assert verification.get("delta_t_interval_s") is None
    elif calib.frame_interval_source != "metadata":
        tolerance = image.get("step_tol_s", 1e-6 * image["step_s"])
        assert verification["delta_t_interval_s"] == pytest.approx(image["step_s"], abs=tolerance)

    whole = math.prod(image["shape"]) <= WHOLE_IMAGE_PIXELS or "frame0" not in image
    rebuilt = _rebuild(path, image, series, None if whole else 1)
    assert _digest(rebuilt) == (image["pixels"] if whole else image["frame0"])


def test_a_real_multi_position_file_lists_its_images():
    sample = next(s for s in SAMPLES if s["file"] == "nd2/but3_cont200-1.nd2")
    _reader_or_skip(".nd2")
    path = _cached(sample)
    with pytest.raises(MovieAnswer) as raised:
        _load(path)
    message = str(raised.value)
    assert "but3_cont200-1.nd2 holds 5 images" in message
    for index in range(5):
        assert f"\n  {index} (Fiji series {index + 1})  " in message
    assert "axes CYX  shape 2 x 1040 x 1392" in message


def test_a_real_line_scan_is_refused_by_name():
    sample = {
        "file": "czi/xt-scan-lsm980.czi",
        "url": f"{ZENODO}/8305531/files/xt-scan-lsm980.czi?download=1",
        "sha256": "6889961b43efebc586175fbb41be39c10e6e60de15158fc7fd782ce4bdd20404",
    }
    _reader_or_skip(".czi")
    path = _cached(sample)
    with pytest.raises(MovieAnswer, match=r"has axes TX and no Y axis\. It is a line scan"):
        _load(path)


def test_a_real_tile_scan_is_refused():
    sample = {
        "file": "lif/PR2729_frameOrderCombinedScanTypes.lif",
        "url": f"{OME}/Leica-LIF/michael/PR2729_frameOrderCombinedScanTypes.lif",
        "sha256": "17994bb1bdf93dd1a34a19ed53e5a3d7f672470a8057e2998e25d2474437a052",
    }
    _reader_or_skip(".lif")
    path = _cached(sample)
    with pytest.raises(MovieAnswer, match=r"image 0: holds 4 mosaic tiles"):
        _load(path)


def test_a_real_oif_matches_the_oib_it_was_written_from():
    """An .oif keeps its planes in a folder beside it; the same data as the .oib."""
    _reader_or_skip(".oif")
    sample = next(x for x in SAMPLES if x["file"].endswith(".oib"))
    oib = _cached(sample)
    folder = CACHE / "oif"
    oif = folder / (oib.stem + ".oif")
    if not oif.exists():
        import oiffile

        folder.mkdir(parents=True, exist_ok=True)
        oiffile.oib2oif(oib, location=str(folder), verbose=0)
    image = sample["images"][0]
    got = _load(oif)
    assert got.calib.pixel_size_um == pytest.approx(0.207)
    assert got.calib.pixel_size_source == "metadata"
    assert _digest(_rebuild(oif, image, None, None)) == image["pixels"]


NEGATIVE = {
    "Exception9_e3.nd2": {
        "file": "nd2/Exception9_e3.nd2",
        "url": f"{OME}/ND2/jonas/jonas_nd2Test/Exception9_e3.nd2",
        "sha256": "6b3319a42c11406f4807da828ec5d634e3ae5ef4c0516db10666555782c75f20",
    },
    "290110.tranMgc005cr.nd2": {
        "file": "nd2/290110.tranMgc005cr.nd2",
        "url": f"{OME}/ND2/jonas/divisionByZero/290110.tranMgc005cr.nd2",
        "sha256": "63157e38374fb9713d1681b606d5a89ac8e19cba457be0ede8493e563a510655",
    },
    "control002.nd2": {
        "file": "nd2/control002.nd2",
        "url": f"{OME}/ND2/jonas/control002.nd2",
        "sha256": "28bf0498f7d3a36b6800a5441025f3a68477640f76c1f5fa39abae6c39bc24d7",
    },
    "b16_14_12.nd2": {
        "file": "nd2/b16_14_12.nd2",
        "url": f"{OME}/ND2/aryeh/b16_14_12.nd2",
        "sha256": "0ec63250700580fa2777d342aa85c0175259e127580ecc760c39e2fd78f0634b",
    },
}


def test_a_real_nd2_whose_pixels_nd2_misreads_matches_bio_formats():
    """nd2 reads this file's frames 4096 bytes into each chunk, where its pixels
    are not; mtrack reads them after each chunk's unpadded name instead."""
    _reader_or_skip(".nd2")
    path = _cached(NEGATIVE["Exception9_e3.nd2"])
    image = {"shape": (9, 16, 1, 372, 82), "dtype": "uint16"}
    rebuilt = _rebuild(path, image, None, None)
    # Bio-Formats 8.5.0: the whole image, then each time point's (Z, C, Y, X) block.
    assert _digest(rebuilt) == "80cf6c91ce7542c02e6fa0d0e5f447bca7375c498930e946ba404a8953b4b43a"
    assert _digest(rebuilt[4]) == "3fc9fdbd9ccdb80be2c7363f9d49716296fff808860a56a59382d44b62d1e432"
    assert _digest(rebuilt[8]) == "c9358525a93b1e4249128943c0a5f55423f830ee905eb705b5755dbd57700814"
    movie = _load(path, z=0)
    # Bio-Formats: 0.1 um pixels, planes 0.03 s apart.
    assert (movie.calib.pixel_size_um, movie.calib.pixel_size_source) == (0.1, "metadata")
    assert movie.calib.frame_interval_s == pytest.approx(0.03)
    assert movie.calib.frame_interval_source == "metadata"


def _sample(file: str) -> dict[str, Any]:
    return next(sample for sample in SAMPLES if sample["file"] == file)


def test_a_real_nd2_whose_chunk_map_swaps_two_frames_is_refused(tmp_path):
    """Frame 0's map entry pointing at frame 1's chunk would return frame 1's pixels."""
    import struct

    _reader_or_skip(".nd2")
    data = bytearray(_cached(_sample("nd2/MeOh_high_fluo_003.nd2")).read_bytes())
    chunk_map = struct.unpack_from("<Q", data, len(data) - 8)[0]
    a, b = (data.index(name, chunk_map) + len(name) for name in (b"ImageDataSeq|0!", b"ImageDataSeq|1!"))
    data[a:a + 16], data[b:b + 16] = data[b:b + 16], data[a:a + 16]
    damaged = tmp_path / "swapped.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=r"swapped\.nd2: its chunk map places frame 0 at byte [\d,]+, "
                                         r"where it finds a chunk named 'ImageDataSeq\|1!'"):
        _load(damaged, frame_range=(0, 2))


def test_a_real_nd2_chunk_too_short_for_its_frame_is_refused(tmp_path):
    import struct

    _reader_or_skip(".nd2")
    data = bytearray(_cached(_sample("nd2/BF007.nd2")).read_bytes())
    chunk_map = struct.unpack_from("<Q", data, len(data) - 8)[0]
    entry = data.index(b"ImageDataSeq|0!", chunk_map) + len(b"ImageDataSeq|0!")
    offset = struct.unpack_from("<Q", data, entry)[0]
    struct.pack_into("<Q", data, offset + 8, 8)  # the chunk header's payload length
    damaged = tmp_path / "short.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=r"short\.nd2: frame 0's chunk declares 8 bytes, and its time "
                                         r"stamp and pixels need 51,176"):
        _load(damaged)


def _chunk_offset(data: bytearray, name: bytes) -> int:
    """Where an ND2 file's chunk map places the chunk ``name``."""
    import struct

    chunk_map = struct.unpack_from("<Q", data, len(data) - 8)[0]
    entry = data.index(name, chunk_map) + len(name)
    return struct.unpack_from("<Q", data, entry)[0]


def _set_attribute(data: bytearray, name: str, value: int) -> None:
    """Rewrite one 32-bit field of an ND2 file's binary image attributes."""
    import struct

    start = _chunk_offset(data, b"ImageAttributesLV!")
    tag = name.encode("utf-16-le") + b"\0\0"
    struct.pack_into("<I", data, data.index(tag, start, start + 8192) + len(tag), value)


@pytest.mark.parametrize("field, value", [
    ("uiHeight", 78), ("uiWidth", 82), ("uiBpcInMemory", 8),
], ids=["half-height", "half-width", "8-bit"])
def test_a_real_nd2_whose_header_shrinks_the_frame_is_refused(tmp_path, field, value):
    """BF007 holds 156 x 164 16-bit pixels; a header field that describes a
    smaller frame would load a crop of it, or its bytes as 8-bit values."""
    _reader_or_skip(".nd2")
    data = bytearray(_cached(_sample("nd2/BF007.nd2")).read_bytes())
    _set_attribute(data, field, value)
    damaged = tmp_path / "shrunk.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=r"shrunk\.nd2: "):
        _load(damaged)


def test_a_real_unpadded_nd2_whose_header_narrows_the_frame_is_refused(tmp_path):
    """Exception9 holds rows of 82 pixels; a header of 80 would read each
    164-byte row as 160 bytes of pixels and 4 of padding, a silent crop."""
    _reader_or_skip(".nd2")
    data = bytearray(_cached(NEGATIVE["Exception9_e3.nd2"]).read_bytes())
    field = b'<uiWidth runtype="lx_uint32" value="82"/>'
    at = data.index(field)
    data[at:at + len(field)] = field.replace(b'"82"', b'"80"')
    damaged = tmp_path / "narrow.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=r"narrow\.nd2: its header stores rows of 160 bytes of "
                                         r"pixels 164 bytes apart"):
        _load(damaged, z=0)


@pytest.mark.parametrize("name_length", [4073, 4064, 4040, 4008, 3944, 3816, 3560, 3048, 2024])
def test_a_real_nd2_frame_with_a_damaged_name_length_is_refused(tmp_path, name_length):
    """Each length is MeOh frame 6's 4072 with one bit flipped. Read from after
    such a name, the frame would start with time-stamp or padding bytes."""
    import struct

    _reader_or_skip(".nd2")
    data = bytearray(_cached(_sample("nd2/MeOh_high_fluo_003.nd2")).read_bytes())
    struct.pack_into("<I", data, _chunk_offset(data, b"ImageDataSeq|6!") + 4, name_length)
    damaged = tmp_path / "flipped.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=rf"flipped\.nd2: frame 6's chunk gives its name "
                                         rf"{name_length:,} bytes, where the nd2 reader expects 4,072"):
        _load(damaged, frame_range=(6, 7))
    assert _load(damaged, frame_range=(5, 6)).frames.shape == (1, 600, 800)


def test_a_real_nd2_frame_with_an_unpadded_name_in_a_padded_file_is_refused(tmp_path):
    """BF007 pads every chunk name; a frame name of exactly its 15 characters
    would be read from inside the old padding, which is zeros."""
    import struct

    _reader_or_skip(".nd2")
    data = bytearray(_cached(_sample("nd2/BF007.nd2")).read_bytes())
    struct.pack_into("<I", data, _chunk_offset(data, b"ImageDataSeq|0!") + 4, 15)
    damaged = tmp_path / "short-name.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=r"short-name\.nd2: frame 0's chunk gives its name 15 bytes"):
        _load(damaged)


@pytest.mark.parametrize("name_length", [4073, 4080, 8168])
def test_a_real_nd2_name_length_that_runs_into_the_time_stamp_is_named_as_such(tmp_path, name_length):
    """BF007 frame 0's name read at these lengths takes in its time stamp; the
    chunk is still frame 0's own, so the refusal names the length, not a
    misplaced chunk."""
    import struct

    _reader_or_skip(".nd2")
    data = bytearray(_cached(_sample("nd2/BF007.nd2")).read_bytes())
    struct.pack_into("<I", data, _chunk_offset(data, b"ImageDataSeq|0!") + 4, name_length)
    damaged = tmp_path / "long-name.nd2"
    damaged.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=rf"long-name\.nd2: frame 0's chunk gives its name "
                                         rf"{name_length:,} bytes, where the nd2 reader expects 4,072"):
        _load(damaged)


def _lossless(data: bytearray) -> None:
    """Rewrite BF007 as a lossless ND2: frame 0's payload becomes its time
    stamp and a zlib stream of its pixels."""
    import struct
    import zlib

    offset = _chunk_offset(data, b"ImageDataSeq|0!")
    _, name_length, payload = struct.unpack_from("<IIQ", data, offset)
    start = offset + 16 + name_length + 8
    stream = zlib.compress(bytes(data[start:offset + 16 + name_length + payload]))
    data[start:start + len(stream)] = stream
    struct.pack_into("<Q", data, offset + 8, 8 + len(stream))
    chunk_map = struct.unpack_from("<Q", data, len(data) - 8)[0]
    entry = data.index(b"ImageDataSeq|0!", chunk_map) + len(b"ImageDataSeq|0!")
    struct.pack_into("<Q", data, entry + 8, 8 + len(stream))
    _set_attribute(data, "eCompression", 0)


@pytest.mark.parametrize("field, value", [
    (None, None), ("uiHeight", 78), ("uiWidth", 82), ("uiBpcInMemory", 8),
], ids=["undamaged", "half-height", "half-width", "8-bit"])
def test_a_real_compressed_nd2_whose_header_shrinks_the_frame_is_refused(tmp_path, field, value):
    _reader_or_skip(".nd2")
    import nd2

    source = _cached(_sample("nd2/BF007.nd2"))
    data = bytearray(source.read_bytes())
    _lossless(data)
    if field is not None:
        _set_attribute(data, field, value)
    path = tmp_path / "lossless.nd2"
    path.write_bytes(bytes(data))
    with nd2.ND2File(path) as handle:
        assert handle.attributes.compressionType == "lossless"
    if field is None:
        np.testing.assert_array_equal(_load(path).frames, _load(source).frames)
        return
    with pytest.raises(MovieAnswer, match=r"lossless\.nd2: "):
        _load(path)


def _without_name_padding(source: Path, data: bytearray, frames_only: bool) -> None:
    """Rewrite an ND2 file's chunks with unpadded names, the layout of
    Exception9_e3.nd2: each payload follows its name directly."""
    import struct

    import nd2

    with nd2.ND2File(source) as handle:
        chunks = dict(handle._rdr.chunkmap)
    for key, (offset, _size) in chunks.items():
        if frames_only and not key.startswith(b"ImageDataSeq|"):
            continue
        magic, name_length, payload_length = struct.unpack_from("<IIQ", data, offset)
        start = offset + 16 + name_length
        payload = bytes(data[start:start + payload_length])
        data[offset:start + payload_length] = bytes([0xA5]) * (16 + name_length + payload_length)
        data[offset:offset + 16] = struct.pack("<IIQ", magic, len(key), payload_length)
        data[offset + 16:offset + 16 + len(key)] = key
        data[offset + 16 + len(key):offset + 16 + len(key) + payload_length] = payload


def test_a_real_nd2_rewritten_without_name_padding_matches_bio_formats(tmp_path):
    """mtrack reads the frames of an unpadded file itself; rewritten so,
    BF007 still gives Bio-Formats' pixels. Frames rewritten in a file whose
    metadata chunks stay padded fit neither layout and are refused."""
    _reader_or_skip(".nd2")
    sample = _sample("nd2/BF007.nd2")
    source = _cached(sample)
    data = bytearray(source.read_bytes())
    _without_name_padding(source, data, frames_only=False)
    path = tmp_path / "unpadded.nd2"
    path.write_bytes(bytes(data))
    image = sample["images"][0]
    assert _digest(_rebuild(path, image, None, None)) == image["pixels"]
    data = bytearray(source.read_bytes())
    _without_name_padding(source, data, frames_only=True)
    path.write_bytes(bytes(data))
    with pytest.raises(MovieAnswer, match=r"unpadded\.nd2: frame 0's chunk gives its name 15 bytes, "
                                         r"where the nd2 reader expects 4,072"):
        _load(path)


def test_a_real_nd2_with_rows_padded_to_4_bytes_reads_as_nd2_does(tmp_path):
    """control002.nd2 stores each row of 247 16-bit pixels, 494 bytes, in 496.
    nd2 reads it; rewritten without name padding, mtrack reads it itself, and
    both give nd2's pixels."""
    _reader_or_skip(".nd2")
    import nd2

    path = _cached(NEGATIVE["control002.nd2"])
    with nd2.ND2File(path) as handle:
        assert (handle.attributes.widthPx, handle.attributes.widthBytes) == (247, 496)
        seq = {(int(c["T"]), int(c.get("Z", 0))): n for n, c in enumerate(handle.loop_indices)}
        expected = np.stack([np.asarray(handle.read_frame(seq[t, 4])) for t in range(3)])
    movie = _load(path, z=4, frame_range=(0, 3))
    assert movie.frames.shape == (3, 152, 247)
    np.testing.assert_array_equal(movie.frames, expected.astype(np.float32))
    data = bytearray(path.read_bytes())
    _without_name_padding(path, data, frames_only=False)
    unpadded = tmp_path / "unpadded.nd2"
    unpadded.write_bytes(bytes(data))
    np.testing.assert_array_equal(_load(unpadded, z=4, frame_range=(0, 3)).frames,
                                  expected.astype(np.float32))


def test_a_real_nd2_with_a_damaged_header_is_refused_before_allocating():
    _reader_or_skip(".nd2")
    path = _cached(NEGATIVE["290110.tranMgc005cr.nd2"])
    with pytest.raises(MovieAnswer, match=r"is not a readable Nikon ND2 file: its header gives the sizes"):
        _load(path)


def test_a_real_legacy_nd2_gives_no_calibration():
    """The legacy reader's calibration is not dependable (50 um pixels on another file)."""
    _reader_or_skip(".nd2")
    _legacy_pixels_or_skip("nd2/b16_14_12.nd2")
    path = _cached(NEGATIVE["b16_14_12.nd2"])
    movie = _load(path, frame_range=(0, 2))
    assert movie.calib.pixel_size_source == "assumed"
    assert movie.calib.frame_interval_source == "assumed"


def test_a_real_legacy_nd2_without_imagecodecs_says_what_to_install(monkeypatch):
    """nd2 reads a legacy file with imagecodecs; nd2 installed without the extra lacks it."""
    _reader_or_skip(".nd2")
    path = _cached(NEGATIVE["b16_14_12.nd2"])
    monkeypatch.setitem(sys.modules, "imagecodecs", None)
    with pytest.raises(MovieAnswer) as raised:
        _load(path, frame_range=(0, 2))
    assert raised.value.kind == "reader"
    assert str(raised.value) == (
        "b16_14_12.nd2 is a Nikon ND2 file. The nd2 package reads it with the imagecodecs "
        "package, which is not installed in this Python. Install it: pip install imagecodecs"
    )


@pytest.mark.parametrize("file, series", [("nd2/but3_cont200-1.nd2", 0), ("nd2/b16_14_12.nd2", None)])
def test_a_real_legacy_nd2_where_imagecodecs_is_missing_gives_the_install_answer(file, series):
    """Runs only in a Python without imagecodecs, where nd2 was installed
    without the microscope extra: the answer, with no pixels."""
    _reader_or_skip(".nd2")
    if _has_imagecodecs():
        pytest.skip("imagecodecs is installed; the test above checks the answer with it hidden")
    sample = _sample(file) if file in {item["file"] for item in SAMPLES} else NEGATIVE[Path(file).name]
    path = _cached(sample)
    with pytest.raises(MovieAnswer) as raised:
        _load(path, series=series, frame_range=(0, 1))
    assert raised.value.kind == "reader"
    assert str(raised.value) == (
        f"{path.name} is a Nikon ND2 file. The nd2 package reads it with the imagecodecs "
        "package, which is not installed in this Python. Install it: pip install imagecodecs"
    )


def _oif_copy(tmp_path: Path) -> Path:
    """A private copy of the real .oif and its plane folder, safe to change."""
    import shutil

    _reader_or_skip(".oif")
    sample = next(x for x in SAMPLES if x["file"].endswith(".oib"))
    oib = _cached(sample)
    folder = CACHE / "oif"
    oif = folder / (oib.stem + ".oif")
    if not oif.exists():
        import oiffile

        folder.mkdir(parents=True, exist_ok=True)
        oiffile.oib2oif(oib, location=str(folder), verbose=0)
    copy = tmp_path / oif.name
    shutil.copy2(oif, copy)
    shutil.copytree(oif.with_name(oif.name + ".files"), copy.with_name(copy.name + ".files"))
    return copy


def test_a_real_oif_source_hash_covers_its_plane_files(tmp_path):
    from mtrack.io import OIF_SOURCE_RULE, movie_sha256, sha256_file

    oif = _oif_copy(tmp_path)
    before = load_movie(oif, frame_range=(0, 2))
    assert before.meta.sha256 == movie_sha256(oif) != sha256_file(oif)
    record = before.meta.__dict__["_source_files"]
    planes = sorted(oif.with_name(oif.name + ".files").glob("*.tif"))
    settings = sorted(oif.with_name(oif.name + ".files").glob("*.pty"))
    assert record == {"rule": OIF_SOURCE_RULE, "folder": oif.name + ".files",
                      "n_files": 1 + len(planes) + len(settings)}
    # Change every pixel of the first plane; the .oif file itself is untouched.
    first = planes[0]
    data = tifffile.imread(first)
    tifffile.imwrite(first, (data + 1).astype(data.dtype))
    after = load_movie(oif, frame_range=(0, 2))
    assert not np.array_equal(after.frames[0], before.frames[0])
    assert after.meta.sha256 != before.meta.sha256
    # A run without the hash computes no digest and records no file list.
    unhashed = load_movie(oif, frame_range=(0, 2), compute_hash=False)
    assert unhashed.meta.sha256 is None and "_source_files" not in unhashed.meta.__dict__


def test_a_real_oif_whose_plane_folder_is_a_link_is_refused(tmp_path):
    oif = _oif_copy(tmp_path)
    folder = oif.with_name(oif.name + ".files")
    moved = folder.rename(tmp_path / "elsewhere")
    folder.symlink_to(moved, target_is_directory=True)
    with pytest.raises(MovieAnswer, match=r"\.oif\.files is a link or not a folder"):
        load_movie(oif, compute_hash=False)


def test_a_real_oif_plane_that_links_outside_its_folder_is_refused(tmp_path):
    oif = _oif_copy(tmp_path)
    plane = sorted(oif.with_name(oif.name + ".files").glob("*.tif"))[0]
    outside = tmp_path / "outside.tif"
    plane.rename(outside)
    plane.symlink_to(outside)
    with pytest.raises(MovieAnswer, match=r"is a link or not a regular file"):
        load_movie(oif, compute_hash=False)


def test_a_real_oif_plane_larger_than_its_settings_is_refused_before_decoding(tmp_path, monkeypatch):
    oif = _oif_copy(tmp_path)
    plane = sorted(oif.with_name(oif.name + ".files").glob("*.tif"))[0]
    data = tifffile.imread(plane)
    tifffile.imwrite(plane, np.zeros((data.shape[0] * 2, data.shape[1] * 2), data.dtype))
    decoded: list[str] = []
    import oiffile

    real = oiffile.OifFile.asarray

    def counting(self, *args, **kwargs):
        decoded.append(str(args[:1]))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(oiffile.OifFile, "asarray", counting)
    with pytest.raises(MovieAnswer, match=r"declares \((\d+), (\d+)\) pixels of type .* where the settings"):
        load_movie(oif, frame_range=(0, 1), compute_hash=False)
    assert decoded == []


@pytest.mark.parametrize(("sample", "image"), CASES)
def test_a_real_file_reads_the_same_pixels_by_frame_range_plane_and_channel(
    sample: dict[str, Any], image: dict[str, Any]
):
    """Every partial read equals the matching slice of the whole image.

    The whole image is rebuilt one channel and z plane at a time and held to
    Bio-Formats' checksum by the test above; here one time point, the last
    time point, a strided frame range, the last channel, the last z plane and
    a z projection each read only their planes and must give that slice.
    """
    suffix = Path(sample["file"]).suffix.lower()
    _reader_or_skip(suffix)
    if sample.get("legacy"):
        _legacy_pixels_or_skip(sample["file"])
    path = _cached(sample)
    n_t, n_z, n_c, n_y, n_x = image["shape"]
    if math.prod(image["shape"]) > WHOLE_IMAGE_PIXELS:
        pytest.skip("too large to rebuild whole")
    series = image.get("index", 0) if sample.get("n_images", 1) > 1 else None
    whole = _rebuild(path, image, series, None).astype(np.float32)
    c, z = n_c - 1, n_z - 1
    base: dict[str, Any] = {"series": series, "pixel_size_um": 1.0, "frame_interval_s": 1.0}
    if n_c > 1:
        base["channel"] = c
    plane = dict(base, **({"z": z} if n_z > 1 else {}))

    def check(kwargs: dict[str, Any], want: np.ndarray) -> None:
        got = _load(path, **kwargs).frames
        assert got.shape == want.shape, kwargs
        np.testing.assert_array_equal(got, want, err_msg=str(kwargs))

    if n_t > 1:
        check(dict(plane, frame_range=(0, 1)), whole[0:1, z, c])
        check(dict(plane, frame_range=(n_t - 1, n_t)), whole[n_t - 1:n_t, z, c])
    if n_t > 2:
        check(dict(plane, frame_range=(0, n_t, 2)), whole[0:n_t:2, z, c])
    if n_z > 1:
        check(dict(base, z="max"), whole[:, :, c].max(axis=1))
        check(dict(base, z=0), whole[:, 0, c])
        if n_t > 1:
            check(dict(base, z="max", frame_range=(n_t - 1, n_t)),
                  whole[n_t - 1:n_t, :, c].max(axis=1))

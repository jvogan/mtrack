"""Tests for ``mtrack.viewer``.

These build :class:`~mtrack.types.Result` objects by hand rather than running the
pipeline: the viewer's contract is with ``types.py`` and ``docs/CONTRACT.md``, not
with any particular detector or linker, and the tests must keep passing while the
sibling modules are still being written.
"""

from __future__ import annotations

import base64
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mtrack import viewer
from mtrack.types import (
    SCHEMA_RESULT,
    SCHEMA_VIEWER,
    Calibration,
    Movie,
    Result,
    SourceMeta,
)

# The page guard lives with the end-to-end script that also applies it.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from scripts.e2e_smoke import without_namespace_literals  # noqa: E402

PIXEL_SIZE_UM = 0.107
FRAME_INTERVAL_S = 2.0


# ─────────────────────────────────────────────────────────────────────────────
# fixtures / builders
# ─────────────────────────────────────────────────────────────────────────────


def make_frames(n_frames=8, size=48, seed=0, n_spots=3):
    """A small movie of moving Gaussian spots, built directly with numpy."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    frames = np.zeros((n_frames, size, size), dtype=np.float32)
    starts = rng.uniform(8, size - 8, (n_spots, 2))
    steps = rng.uniform(-1.5, 1.5, (n_spots, 2))
    for t in range(n_frames):
        img = np.full((size, size), 100.0, dtype=np.float32)
        for s in range(n_spots):
            y = starts[s, 0] + steps[s, 0] * t
            x = starts[s, 1] + steps[s, 1] * t
            img += 800.0 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.6**2))
        frames[t] = img + rng.normal(0, 5, (size, size))
    return frames


def make_result(n_tracks=3, n_frames=8, size=48, with_movie=True, with_segments=True):
    calib = Calibration(
        pixel_size_um=PIXEL_SIZE_UM, frame_interval_s=FRAME_INTERVAL_S, source="user"
    )
    rng = np.random.default_rng(1)
    points, stats, segments, detections = [], [], [], []
    det_id = 0
    for tid in range(n_tracks):
        y0, x0 = rng.uniform(6, size - 6, 2)
        dy, dx = rng.uniform(-1.2, 1.2, 2)
        frames = list(range(n_frames))
        ys = [float(y0 + dy * f) for f in frames]
        xs = [float(x0 + dx * f) for f in frames]

        def shift_inside(values):
            low, high = min(values), max(values)
            if low < 0:
                return [value - low for value in values]
            if high >= size:
                # Result coordinates are rounded to four decimals, so leave
                # enough room that a valid subpixel endpoint cannot round up
                # onto the exclusive image bound.
                return [value + (size - 1e-3 - high) for value in values]
            return values

        ys = shift_inside(ys)
        xs = shift_inside(xs)
        for f, y, x in zip(frames, ys, xs):
            gap = f == 2
            points.append(
                {
                    "track_id": tid,
                    "frame": f,
                    "y_px": y,
                    "x_px": x,
                    "det_id": -1 if gap else det_id,
                    "gap": gap,  # one gap-filled point per track
                }
            )
            if not gap:
                detections.append(
                    {
                        "frame": f,
                        "det_id": det_id,
                        "y_px": y,
                        "x_px": x,
                        "intensity": 800.0,
                        "snr": 6.0,
                        "sigma_px": 1.6,
                        "angle_rad": float("nan"),
                        "elongation": float("nan"),
                    }
                )
                det_id += 1
        step_um = math.hypot(dy, dx) * PIXEL_SIZE_UM
        path_um = step_um * (n_frames - 1)
        stats.append(
            {
                "track_id": tid,
                "start_frame": 0,
                "end_frame": n_frames - 1,
                "n_points": n_frames - 1,
                "n_gaps": 1,
                "duration_s": (n_frames - 1) * FRAME_INTERVAL_S,
                "displacement_um": path_um,
                "path_length_um": path_um,
                "straightness": 1.0,
                "mean_speed_um_min": step_um * 60.0 / FRAME_INTERVAL_S,
                "speed_sd_um_min": 0.5,
                "direction_rad": float(math.atan2(dy, dx)),
                "msd_alpha": 1.9,
            }
        )
        if with_segments:
            segments.append(
                {
                    "track_id": tid,
                    "segment_index": 0,
                    "kind": "growth",
                    "start_frame": 0,
                    "end_frame": n_frames - 1,
                    "duration_s": (n_frames - 1) * FRAME_INTERVAL_S,
                    "length_um": path_um,
                    "speed_um_min": step_um * 60.0 / FRAME_INTERVAL_S,
                    "r2": 0.99,
                }
            )

    result = Result(
        source=SourceMeta(
            filename="unit.tif", n_frames=n_frames, height_px=size, width_px=size,
            dtype="uint16",
        ),
        calib=calib,
        params={"detect": {"method": "dog"}},
        detections=pd.DataFrame(detections),
        points=pd.DataFrame(points),
        track_stats=pd.DataFrame(stats),
        segments=pd.DataFrame(segments) if with_segments else Result().segments,
        summary={"n_tracks": n_tracks, "median_speed_um_min": 12.0},
        qc={"linking_distance_px": 7.0, "mean_snr": 6.0},
    )
    result.add_flag("info", "segments_from_comets", "Comets mark growth only.")
    if with_movie:
        result.movie = Movie(frames=make_frames(n_frames, size), calib=calib)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# sheet geometry
# ─────────────────────────────────────────────────────────────────────────────


def test_sheet_geometry_matches_contract_fields():
    movie = viewer.encode_movie(make_frames(8, 48))
    for key in (
        "encoding", "n_frames", "tile_w_px", "tile_h_px",
        "source_h_px", "source_w_px", "display_scale",
        "cols", "rows", "frames_per_sheet", "sheets", "contrast", "bytes",
    ):
        assert key in movie, f"missing contract field {key}"
    assert set(movie) == {
        "encoding", "n_frames", "tile_w_px", "tile_h_px",
        "source_h_px", "source_w_px", "display_scale",
        "cols", "rows", "frames_per_sheet", "sheets", "contrast", "bytes",
    }, "encode_movie must emit exactly the contract's movie fields"

    assert movie["encoding"] == "jpeg"
    assert movie["n_frames"] == 8
    assert movie["tile_w_px"] == 48 and movie["tile_h_px"] == 48
    assert movie["source_h_px"] == 48 and movie["source_w_px"] == 48
    assert movie["display_scale"] == 1.0
    assert isinstance(movie["cols"], int) and isinstance(movie["rows"], int)
    assert movie["frames_per_sheet"] == movie["cols"] * movie["rows"]
    assert movie["contrast"]["mode"] == "percentile"
    assert movie["contrast"]["invert"] is False
    assert movie["bytes"] > 0


def test_jpeg_sheet_uses_stable_progressive_stream(monkeypatch):
    from PIL import Image

    original = Image.Image.save
    parameters = []

    def record_save(image, fp, format=None, **params):
        parameters.append(params.copy())
        return original(image, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", record_save)
    viewer._encode_sheet(np.arange(256, dtype=np.uint8).reshape(16, 16), "jpeg", 85)

    assert len(parameters) == 1
    assert parameters[0]["optimize"] is False
    assert parameters[0]["progressive"] is True
    assert parameters[0]["subsampling"] == 0


def test_jpeg_sheet_encoding_is_exact_across_fresh_processes(tmp_path):
    """The supported Pillow-10.1 floor must not choose a process-local JPEG.

    With ``optimize=True``, this exact movie alternated between two sheet byte
    streams in fresh Python 3.10 processes.  The decoded pixels differed too,
    so comparing only the document's semantic JSON would conceal a real viewer
    presentation change.  Persist the raw frames once, then make four clean
    interpreters encode and decode those identical bytes.
    """
    from mtrack import synth

    movie, _ = synth.simulate_preset(
        "realistic_tirf",
        n_frames=60,
        pixel_size_um=0.107,
        frame_interval_s=2.0,
        growth_rate_um_min=15.0,
        seed=20260724,
    )
    frames_path = tmp_path / "frames.npy"
    np.save(frames_path, movie.frames, allow_pickle=False)

    source_root = Path(__file__).resolve().parents[1] / "src"
    script = r"""
import base64
import hashlib
import io
import json
import sys

import numpy as np

sys.path.insert(0, sys.argv[2])
from mtrack import viewer
from PIL import Image

frames = np.load(sys.argv[1], allow_pickle=False)
encoded = viewer.encode_movie(frames)
binary = hashlib.sha256()
pixels = hashlib.sha256()
for sheet in encoded["sheets"]:
    payload = base64.b64decode(sheet.split(",", 1)[1])
    binary.update(len(payload).to_bytes(8, "big"))
    binary.update(payload)
    pixels.update(np.asarray(Image.open(io.BytesIO(payload))).tobytes())
print(json.dumps({
    "raw": hashlib.sha256(frames.tobytes()).hexdigest(),
    "sheets": len(encoded["sheets"]),
    "bytes": encoded["bytes"],
    "binary": binary.hexdigest(),
    "pixels": pixels.hexdigest(),
}, sort_keys=True))
"""
    records = []
    for _ in range(4):
        completed = subprocess.run(
            [sys.executable, "-c", script, str(frames_path), str(source_root)],
            cwd=Path(__file__).resolve().parents[2],
            check=True,
            capture_output=True,
            text=True,
        )
        records.append(json.loads(completed.stdout))

    assert len({record["raw"] for record in records}) == 1
    assert len({json.dumps(record, sort_keys=True) for record in records}) == 1, records


def test_sheets_never_exceed_the_canvas_limit():
    # 700 px frames force a small grid: 4096 // 700 == 5 tiles per axis.
    movie = viewer.encode_movie(make_frames(40, 700, n_spots=1), max_side_px=4096)
    assert movie["tile_w_px"] == 700
    assert movie["cols"] * movie["tile_w_px"] <= viewer.MAX_SHEET_SIDE_PX
    assert movie["rows"] * movie["tile_h_px"] <= viewer.MAX_SHEET_SIDE_PX
    assert movie["cols"] == 5 and movie["rows"] == 5


def test_frame_to_tile_mapping_round_trips_across_sheets():
    """The contract's mapping must recover each frame's pixels exactly."""
    from PIL import Image

    n_frames = 20
    size = 40
    frames = make_frames(n_frames, size, n_spots=2)
    # Force several sheets: a 3x3 grid holds 9 frames, so 20 frames need 3 sheets.
    movie = viewer.encode_movie(frames, max_side_px=size, encoding="png")
    per_sheet = movie["frames_per_sheet"]
    cols = movie["cols"]
    assert len(movie["sheets"]) == math.ceil(n_frames / per_sheet)

    decoded = []
    for data_url in movie["sheets"]:
        head, _, payload = data_url.partition(",")
        assert head == "data:image/png;base64"
        decoded.append(np.asarray(Image.open(_bytes_io(base64.b64decode(payload)))))

    for i in range(n_frames):
        sheet = i // per_sheet
        within = i % per_sheet
        col = within % cols
        row = within // cols
        tile = decoded[sheet][
            row * movie["tile_h_px"] : (row + 1) * movie["tile_h_px"],
            col * movie["tile_w_px"] : (col + 1) * movie["tile_w_px"],
        ]
        expected = _expected_uint8(frames[i], movie["contrast"])
        # PNG is lossless, so the tile must match the mapped frame exactly.
        assert np.array_equal(tile, expected), f"frame {i} landed in the wrong tile"


def _bytes_io(data):
    import io

    return io.BytesIO(data)


def _expected_uint8(frame, contrast):
    lo, hi = contrast["lo"], contrast["hi"]
    scaled = (frame - lo) * (255.0 / (hi - lo))
    return np.clip(scaled, 0, 255).astype(np.uint8)


def test_last_sheet_is_cropped_to_the_rows_it_needs():
    from PIL import Image

    frames = make_frames(11, 40, n_spots=1)
    movie = viewer.encode_movie(frames, max_side_px=40, encoding="png")
    per_sheet = movie["frames_per_sheet"]
    cols, tile_h = movie["cols"], movie["tile_h_px"]
    tail = 11 - (11 // per_sheet) * per_sheet if 11 % per_sheet else per_sheet
    last = movie["sheets"][-1]
    img = Image.open(_bytes_io(base64.b64decode(last.partition(",")[2])))
    assert img.height == math.ceil(tail / cols) * tile_h


def test_single_frame_movie():
    movie = viewer.encode_movie(make_frames(1, 32))
    assert movie["n_frames"] == 1
    assert movie["cols"] == 1 and movie["rows"] == 1
    assert movie["frames_per_sheet"] == 1
    assert len(movie["sheets"]) == 1


def test_two_dimensional_input_is_treated_as_one_frame():
    movie = viewer.encode_movie(make_frames(1, 32)[0])
    assert movie["n_frames"] == 1


def test_zero_frames_is_an_error():
    with pytest.raises(ValueError, match="zero frames"):
        viewer.encode_movie(np.zeros((0, 8, 8), dtype=np.float32))


def test_downscaling_sets_display_scale_and_keeps_tracks_in_source_pixels():
    result = make_result(n_tracks=2, n_frames=6, size=64)
    bundle = viewer.build_bundle(result, max_side_px=32)
    assert bundle["movie"]["display_scale"] == pytest.approx(0.5)
    assert bundle["movie"]["tile_w_px"] == 32
    # Coordinates must NOT be pre-scaled — the viewer multiplies by display_scale.
    source_x = float(result.points.iloc[0]["x_px"])
    assert bundle["result"]["tracks"][0]["points"][0]["x_px"] == pytest.approx(source_x)


# A 4:1 movie whose short axis rounds to a tile the nominal scale cannot
# describe. Every other movie in this file is square, and the one downscale
# above is 64 -> 32, where both axes come out at exactly 0.5 — precisely the
# fixture in which this class of defect is invisible.
_ANISOTROPIC_H = 375
_ANISOTROPIC_W = 1500
_ANISOTROPIC_MAX_SIDE = 65


def _anisotropic_frames(n_frames=3):
    frames = np.full((n_frames, _ANISOTROPIC_H, _ANISOTROPIC_W), 100.0, dtype=np.float32)
    # A bright spot one pixel in from the bottom-right corner: the region the
    # nominal scale cannot address.
    frames[:, -3:, -3:] = 900.0
    return frames


def test_non_square_downscale_publishes_the_geometry_the_inverse_transform_needs():
    """A single scale scalar cannot invert two independently rounded axes.

    ``viewer/src/view.js`` turns a click into the ``y_px``/``x_px`` written into
    a curation record with ``(cssY - ty) / (scale * displayScale)``. With one
    scalar for two axes that inverse is wrong wherever the rounding disagrees,
    and it is wrong silently — the bottom rows of the movie simply cannot be
    pointed at. The bundle must therefore carry the source geometry so the
    per-axis mapping is recoverable exactly.
    """
    movie = viewer.encode_movie(_anisotropic_frames(), max_side_px=_ANISOTROPIC_MAX_SIDE)

    assert movie["source_h_px"] == _ANISOTROPIC_H
    assert movie["source_w_px"] == _ANISOTROPIC_W

    tile_h, tile_w = movie["tile_h_px"], movie["tile_w_px"]
    scale_y = tile_h / movie["source_h_px"]
    scale_x = tile_w / movie["source_w_px"]

    # Fixture integrity: if the two axes ever agree here, this test has stopped
    # being able to observe the defect it exists for and the constants above
    # must be re-chosen.
    assert scale_y != pytest.approx(scale_x, abs=1e-9), (
        "the fixture must be a movie whose rounded axes disagree; "
        f"scale_y={scale_y} scale_x={scale_x}"
    )
    assert scale_y != pytest.approx(movie["display_scale"], abs=1e-9)

    # The two candidate inverses, written the way view.js writes them: image px
    # back to source px, at view.scale == 1 and no pan.
    def uy_per_axis(image_y):
        return image_y * movie["source_h_px"] / tile_h

    def uy_nominal(image_y):
        return image_y / movie["display_scale"]

    # The published geometry addresses the whole source; the scalar leaves a
    # band at the bottom of the movie that no click can reach.
    assert uy_per_axis(tile_h) == pytest.approx(_ANISOTROPIC_H)
    unreachable = _ANISOTROPIC_H - uy_nominal(tile_h)
    assert unreachable > 5.0, (
        "the scalar should be visibly wrong here, otherwise the fixture proves "
        f"nothing: the nominal inverse reaches source row {uy_nominal(tile_h)} "
        f"of {_ANISOTROPIC_H}"
    )

    # A comet on the last row is drawn at `row * scale_y` in the tile. Clicking
    # exactly on it has to record that row, not one several pixels away.
    worst_row = _ANISOTROPIC_H - 1
    drawn_at = worst_row * scale_y
    assert uy_per_axis(drawn_at) == pytest.approx(worst_row, abs=1e-6)
    assert abs(uy_nominal(drawn_at) - worst_row) > 5.0

    # The long axis was always exact in the rounding — round(W * max_side/W) is
    # max_side — so only the short axis carries a real error. What is left on x
    # is the emitted scalar's own 6-decimal rounding, which is a hundredth of a
    # source pixel across the whole width; x is unharmed either way.
    worst_col = _ANISOTROPIC_W - 1
    assert (worst_col * scale_x) * movie["source_w_px"] / tile_w == pytest.approx(
        worst_col, abs=1e-6
    )
    assert abs((worst_col * scale_x) / movie["display_scale"] - worst_col) < 0.1


def test_non_square_source_geometry_survives_into_the_bundle():
    """The report and the movie block must agree with the array that was packed."""
    calib = Calibration(pixel_size_um=PIXEL_SIZE_UM, frame_interval_s=FRAME_INTERVAL_S,
                        source="user")
    frames = _anisotropic_frames(2)
    result = Result(
        source=SourceMeta(filename="wide.tif", n_frames=2,
                          height_px=_ANISOTROPIC_H, width_px=_ANISOTROPIC_W, dtype="uint16"),
        calib=calib,
        movie=Movie(frames=frames, calib=calib),
    )
    bundle = viewer.build_bundle(result, max_side_px=_ANISOTROPIC_MAX_SIDE)
    movie = bundle["movie"]
    report = bundle["result"]["params"]["viewer"]

    assert movie["source_h_px"] == report["source_h_px"] == _ANISOTROPIC_H
    assert movie["source_w_px"] == report["source_w_px"] == _ANISOTROPIC_W
    assert report["display_scale_y"] == pytest.approx(movie["tile_h_px"] / _ANISOTROPIC_H)
    assert report["display_scale_x"] == pytest.approx(movie["tile_w_px"] / _ANISOTROPIC_W)
    assert report["display_scale_y"] != pytest.approx(report["display_scale_x"], abs=1e-9)


# ─────────────────────────────────────────────────────────────────────────────
# contrast
# ─────────────────────────────────────────────────────────────────────────────


def test_contrast_is_global_not_per_frame():
    """A stack that dims over time must dim on screen too."""
    frames = np.zeros((4, 16, 16), dtype=np.float32)
    for t in range(4):
        frames[t] = 1000.0 / (t + 1)
    movie = viewer.encode_movie(frames, encoding="png", max_side_px=16)
    from PIL import Image

    sheet = np.asarray(Image.open(_bytes_io(base64.b64decode(movie["sheets"][0].partition(",")[2]))))
    cols, tw, th = movie["cols"], movie["tile_w_px"], movie["tile_h_px"]
    means = []
    for i in range(4):
        r, c = divmod(i, cols)
        means.append(float(sheet[r * th : (r + 1) * th, c * tw : (c + 1) * tw].mean()))
    assert means[0] > means[1] > means[2] >= means[3], (
        f"per-frame autoscaling would flatten these: {means}"
    )


def test_minmax_and_manual_contrast():
    frames = make_frames(3, 24)
    mm = viewer.encode_movie(frames, contrast="minmax")
    assert mm["contrast"]["mode"] == "minmax"
    assert mm["contrast"]["lo"] == pytest.approx(float(frames.min()))
    assert mm["contrast"]["hi"] == pytest.approx(float(frames.max()))

    manual = viewer.encode_movie(frames, contrast="manual", lo=50.0, hi=500.0)
    assert manual["contrast"] == {"mode": "manual", "lo": 50.0, "hi": 500.0, "invert": False}

    with pytest.raises(ValueError, match="manual"):
        viewer.encode_movie(frames, contrast="manual")
    with pytest.raises(ValueError, match="percentile"):
        viewer.encode_movie(frames, contrast="nonsense")


def test_percentile_contrast_is_canonical_at_display_precision(monkeypatch):
    """Supported-stack percentile drift must not enter committed artifacts."""
    values = iter((77.98905181884766, 309.2472229003906))
    monkeypatch.setattr(np, "percentile", lambda *_args, **_kwargs: next(values))
    lo, hi = viewer._stack_percentiles(np.arange(16, dtype=np.float32), 1.0, 99.7)
    assert (lo, hi) == (77.989, 309.25)


def test_all_nan_frames_still_encode():
    frames = np.full((3, 16, 16), np.nan, dtype=np.float32)
    movie = viewer.encode_movie(frames)
    assert movie["n_frames"] == 3
    assert movie["contrast"]["hi"] > movie["contrast"]["lo"]
    assert movie["bytes"] > 0


def test_flat_frames_still_encode():
    movie = viewer.encode_movie(np.full((2, 16, 16), 7.0, dtype=np.float32))
    assert movie["contrast"]["hi"] > movie["contrast"]["lo"]


def test_invert_flips_the_mapping():
    frames = make_frames(2, 24)
    normal = viewer.encode_movie(frames, encoding="png", max_side_px=24)
    inverted = viewer.encode_movie(frames, encoding="png", max_side_px=24, invert=True)
    assert inverted["contrast"]["invert"] is True
    from PIL import Image

    def mean_of(movie):
        payload = movie["sheets"][0].partition(",")[2]
        return float(np.asarray(Image.open(_bytes_io(base64.b64decode(payload)))).mean())

    assert mean_of(inverted) > mean_of(normal)


# ─────────────────────────────────────────────────────────────────────────────
# byte budget
# ─────────────────────────────────────────────────────────────────────────────


def test_byte_budget_is_respected_by_degrading():
    frames = make_frames(24, 256, n_spots=6)
    movie, report = viewer.encode_movie_with_report(
        frames, byte_budget_mb=0.08, max_side_px=256
    )
    assert movie["bytes"] <= 0.08 * 1024 * 1024, report["degradation"]
    assert report["degradation"], "degrading was required but nothing was recorded"
    # Downscaling comes first, then quality, then stride.
    assert report["degradation"][0].startswith("downscale")


def test_generous_budget_needs_no_degradation():
    movie, report = viewer.encode_movie_with_report(make_frames(6, 48), byte_budget_mb=64)
    assert report["degradation"] == []
    assert report["frame_stride"] == 1
    assert movie["bytes"] == report["bytes"]


def test_max_frames_applies_a_stride_and_never_truncates():
    frames = make_frames(20, 32)
    movie, report = viewer.encode_movie_with_report(frames, max_frames=5)
    assert report["frame_stride"] == 4
    assert movie["n_frames"] == 5
    # A stride, not a truncation: the last encoded frame comes from the end of
    # the source, not from frame 4.
    assert report["n_source_frames"] == 20
    assert report["n_encoded_frames"] == 5


def test_subsampling_remaps_frame_indices_and_records_the_stride():
    result = make_result(n_tracks=2, n_frames=20, size=32)
    bundle = viewer.build_bundle(result, max_frames=5)
    viewer_params = bundle["result"]["params"]["viewer"]
    assert viewer_params["frame_stride"] == 4
    assert viewer_params["frames_remapped"] is True
    assert viewer_params["source_result_id"].startswith("sha256:")
    assert bundle["result"]["qc"]["viewer_adaptation"] == {
        "frame_stride": viewer_params["frame_stride"],
        "source_result_id": viewer_params["source_result_id"],
        "n_source_frames": viewer_params["n_source_frames"],
        "n_encoded_frames": viewer_params["n_encoded_frames"],
    }

    movie_frames = bundle["movie"]["n_frames"]
    assert bundle["result"]["source"]["n_frames"] == movie_frames
    for track in bundle["result"]["tracks"]:
        assert track["end_frame"] < movie_frames
        assert track["start_frame"] == track["points"][0]["frame"]
        assert track["end_frame"] == track["points"][-1]["frame"]
        assert track["n_points"] + track["n_gaps"] == len(track["points"])
        for point in track["points"]:
            assert 0 <= point["frame"] < movie_frames
        # The remap is many-to-one; each displayed track has at most one point
        # per frame, choosing the source point nearest the encoded image.
        point_frames = [point["frame"] for point in track["points"]]
        assert point_frames == sorted(set(point_frames))
        assert len(track["points"]) == movie_frames
    for det in bundle["result"]["detections"]:
        assert 0 <= det["frame"] < movie_frames

    codes = [f["code"] for f in bundle["result"]["qc"]["flags"]]
    assert "viewer_frames_subsampled" in codes


def test_encode_report_is_json_safe_and_complete():
    _, report = viewer.encode_movie_with_report(make_frames(4, 32))
    json.dumps(report)  # must not raise
    for key in ("frame_stride", "display_scale", "n_sheets", "degradation", "quality"):
        assert key in report


# ─────────────────────────────────────────────────────────────────────────────
# bundle structure
# ─────────────────────────────────────────────────────────────────────────────


def test_bundle_matches_the_viewer_schema():
    bundle = viewer.build_bundle(make_result())
    assert bundle["schema"] == SCHEMA_VIEWER
    assert set(bundle) == {"schema", "result", "movie"}
    result = bundle["result"]
    assert result["schema"] == SCHEMA_RESULT
    for key in (
        "mtrack_version",
        "generated_at",
        "result_id",
        "source",
        "params",
        "tracks",
        "summary",
        "qc",
    ):
        assert key in result

    track = result["tracks"][0]
    for key in (
        "id", "start_frame", "end_frame", "n_points", "n_gaps", "points",
        "duration_s", "displacement_um", "path_length_um", "straightness",
        "mean_speed_um_min", "speed_sd_um_min", "direction_rad", "msd_alpha",
        "segments",
    ):
        assert key in track, f"track is missing {key}"
    assert isinstance(track["id"], int)
    assert isinstance(track["start_frame"], int)
    assert isinstance(track["n_points"], int)
    assert isinstance(track["duration_s"], float)

    point = track["points"][0]
    assert set(point) == {"frame", "y_px", "x_px", "det_id", "gap"}
    assert isinstance(point["frame"], int)
    assert isinstance(point["y_px"], float)
    assert isinstance(point["gap"], bool)

    segment = track["segments"][0]
    assert segment["kind"] in ("growth", "pause", "shrink")
    assert isinstance(segment["start_frame"], int)
    assert isinstance(segment["speed_um_min"], float)

    source = result["source"]
    for key in ("filename", "n_frames", "height_px", "width_px",
                "pixel_size_um", "frame_interval_s", "calibration_source"):
        assert key in source


def test_result_bundle_preserves_identity_and_analysis_timestamp():
    from mtrack.io import _document_result_identity, result_identity

    result = make_result(with_movie=False)
    result.generated_at = "2026-07-24T12:34:56Z"
    expected_id = result_identity(result)

    bundled = viewer.build_bundle(result, movie=False)["result"]

    assert bundled["result_id"] == expected_id
    assert bundled["result_id"] == _document_result_identity(bundled)
    assert bundled["generated_at"] == "2026-07-24T12:34:56Z"


def test_strided_bundle_has_valid_display_identity_and_names_source_identity():
    from mtrack.io import _document_result_identity, result_identity

    result = make_result(n_tracks=1, n_frames=20, size=32)
    source_id = result_identity(result)
    bundled = viewer.build_bundle(result, max_frames=5)["result"]

    assert bundled["params"]["viewer"]["source_result_id"] == source_id
    assert bundled["result_id"] != source_id
    assert bundled["result_id"] == _document_result_identity(bundled)


def test_a_movie_of_the_wrong_size_is_refused_not_rendered():
    """The movie block is outside ``result_id``. Explicitly refuse a 16×32 movie paired
    with a result from a 100×100 source.
    """
    result = make_result(n_tracks=1, n_frames=4, size=100, with_movie=False)

    for label, frames in (
        ("both axes", np.zeros((4, 16, 32), dtype=np.float32)),
        ("height only", np.zeros((4, 99, 100), dtype=np.float32)),
        ("width only", np.zeros((4, 100, 99), dtype=np.float32)),
    ):
        with pytest.raises(ValueError, match="does not match the result it illustrates"):
            viewer.build_bundle(result, movie=frames)
        assert label  # names the case in a failure report

    # The matching movie still builds.
    bundle = viewer.build_bundle(result, movie=np.zeros((4, 100, 100), dtype=np.float32))
    assert bundle["movie"]["source_h_px"] == 100
    assert bundle["movie"]["source_w_px"] == 100


def test_frame_count_mismatch_is_still_refused():
    result = make_result(n_tracks=1, n_frames=4, size=24, with_movie=False)
    with pytest.raises(ValueError, match="n_frames"):
        viewer.build_bundle(result, movie=np.zeros((5, 24, 24), dtype=np.float32))


def test_a_same_shaped_movie_from_another_file_is_refused():
    """Geometry cannot separate two movies of the same size; the digest can.

    ``Movie.meta.sha256`` and ``result.source.sha256`` are both the digest of
    the file the pixels came from, so the comparison is free — no pass over the
    frames — and it is the only thing standing between a result and a
    same-shaped movie of a completely different experiment.
    """
    calib = Calibration(pixel_size_um=PIXEL_SIZE_UM, frame_interval_s=FRAME_INTERVAL_S,
                        source="user")
    result = make_result(n_tracks=1, n_frames=4, size=24, with_movie=False)
    result.source.sha256 = "a" * 64

    stranger = Movie(
        frames=make_frames(4, 24, seed=7),
        calib=calib,
        meta=SourceMeta(filename="other.tif", sha256="b" * 64, dtype="uint16"),
    )
    with pytest.raises(ValueError, match="sha256"):
        viewer.build_bundle(result, movie=stranger)

    same_file = Movie(
        frames=make_frames(4, 24, seed=7),
        calib=calib,
        meta=SourceMeta(filename="unit.tif", sha256="a" * 64, dtype="uint16"),
    )
    assert viewer.build_bundle(result, movie=same_file)["movie"]["n_frames"] == 4


def test_a_different_channel_of_the_same_file_is_refused():
    """Same file, same shape, same digest — different pixels."""
    calib = Calibration(pixel_size_um=PIXEL_SIZE_UM, frame_interval_s=FRAME_INTERVAL_S,
                        source="user")
    result = make_result(n_tracks=1, n_frames=4, size=24, with_movie=False)
    result.source.sha256 = "a" * 64
    result.source.channel = 0

    other_channel = Movie(
        frames=make_frames(4, 24, seed=3),
        calib=calib,
        meta=SourceMeta(filename="unit.tif", sha256="a" * 64, dtype="uint16",
                        channel=1, axes_override="TCYX"),
    )
    with pytest.raises(ValueError, match="channel"):
        viewer.build_bundle(result, movie=other_channel)


def test_an_undeclared_source_geometry_is_not_treated_as_a_mismatch():
    """A zero source extent is not a valid ``mtrack.result.v1`` geometry."""
    result = make_result(n_tracks=1, n_frames=4, size=24, with_movie=False)
    result.source.height_px = 0
    result.source.width_px = 0

    with pytest.raises(ValueError, match="source.height_px"):
        viewer.build_bundle(result, movie=make_frames(4, 24))


def test_viewer_refuses_to_resign_a_tampered_declared_result():
    from mtrack.io import result_to_dict

    doc = result_to_dict(make_result(with_movie=False))
    doc["tracks"][0]["points"][0]["x_px"] += 1

    with pytest.raises(ValueError, match="result_id does not match"):
        viewer.build_bundle(doc, movie=False)


def test_direct_result_bundle_preserves_optional_comet_measurements():
    result = make_result(n_tracks=1, with_movie=False)
    for frame in result.points["frame"]:
        mask = (result.points["frame"] == frame) & ~result.points["gap"]
        result.points.loc[mask, "tip_y_px"] = 10.25 + frame
        result.points.loc[mask, "tip_x_px"] = 11.5 + frame
        result.points.loc[mask, "comet_length_px"] = 3.75
    result.detections["tip_y_px"] = result.detections["y_px"] + 0.25
    result.detections["tip_x_px"] = result.detections["x_px"] + 0.5
    result.detections["comet_length_px"] = 3.75

    bundled = viewer.build_bundle(result, movie=False)["result"]

    point = bundled["tracks"][0]["points"][0]
    detection = bundled["detections"][0]
    assert point["tip_y_px"] == pytest.approx(10.25)
    assert point["tip_x_px"] == pytest.approx(11.5)
    assert point["comet_length_px"] == pytest.approx(3.75)
    assert detection["tip_y_px"] == pytest.approx(result.detections.iloc[0]["y_px"] + 0.25)
    assert detection["tip_x_px"] == pytest.approx(result.detections.iloc[0]["x_px"] + 0.5)
    assert detection["comet_length_px"] == pytest.approx(3.75)


def test_browser_curation_log_strictly_replays_on_the_result():
    """The default Python → viewer JS → strict Python seam is one identity."""
    from mtrack.curation import apply_curation

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required to exercise the browser curation producer")

    result = make_result(n_tracks=1, with_movie=False)
    result.generated_at = "2026-07-24T12:34:56Z"
    bundle = viewer.build_bundle(result, movie=False)
    repo = Path(__file__).resolve().parents[2]
    script = """
import { buildModel } from './viewer/src/model.js';
import { createCuration } from './viewer/src/curate.js';
let text = '';
for await (const chunk of process.stdin) text += chunk;
const model = buildModel(JSON.parse(text));
const curation = createCuration(model, { now: () => '2026-07-24T12:35:00Z' });
curation.toggleVerify(model.tracks[0].id);
process.stdout.write(JSON.stringify(curation.doc('browser-roundtrip-test')));
"""
    completed = subprocess.run(
        [node, "--input-type=module", "--eval", script],
        cwd=repo,
        input=json.dumps(bundle),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    log = json.loads(completed.stdout)

    assert log["source_result"]["result_id"] == bundle["result"]["result_id"]
    assert log["source_result"]["generated_at"] == "2026-07-24T12:34:56Z"
    curated = apply_curation(result, log, strict=True)
    assert curated.track_stats.loc[0, "status"] == "verified"


def test_gap_points_are_counted_not_dropped():
    result = make_result(n_tracks=1, n_frames=8)
    track = viewer.build_bundle(result, movie=False)["result"]["tracks"][0]
    assert len(track["points"]) == 8
    assert track["n_gaps"] == 1
    assert sum(1 for p in track["points"] if p["gap"]) == 1


def test_flags_travel_under_qc():
    bundle = viewer.build_bundle(make_result(), movie=False)
    flags = bundle["result"]["qc"]["flags"]
    assert {"level": "info", "code": "segments_from_comets",
            "message": "Comets mark growth only."} in flags


def test_zero_tracks_bundle():
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=1.0)
    empty = Result(source=SourceMeta(filename="e.tif", n_frames=4, height_px=16, width_px=16),
                   calib=calib, movie=Movie(frames=make_frames(4, 16, n_spots=0), calib=calib))
    bundle = viewer.build_bundle(empty)
    assert bundle["result"]["tracks"] == []
    assert bundle["movie"]["n_frames"] == 4


def test_no_movie_attached_gives_a_tracks_only_bundle():
    result = make_result(with_movie=False)
    bundle = viewer.build_bundle(result)
    assert bundle["movie"] is None
    assert bundle["result"]["params"]["viewer"] == {"movie_embedded": False, "frame_stride": 1}
    assert len(bundle["result"]["tracks"]) == 3


def test_movie_false_forces_tracks_only_even_when_one_is_attached():
    bundle = viewer.build_bundle(make_result(with_movie=True), movie=False)
    assert bundle["movie"] is None


def test_include_detections_false_omits_them():
    bundle = viewer.build_bundle(make_result(), movie=False, include_detections=False)
    assert bundle["result"]["detections"] is None


def test_result_without_segments():
    bundle = viewer.build_bundle(make_result(with_segments=False), movie=False)
    assert "segments" not in bundle["result"]["tracks"][0]


def test_non_finite_values_become_null_not_nan():
    result = make_result(n_tracks=1, with_movie=False)
    result.track_stats.loc[0, "msd_alpha"] = float("nan")
    result.track_stats.loc[0, "straightness"] = float("inf")
    bundle = viewer.build_bundle(result)
    track = bundle["result"]["tracks"][0]
    assert track["msd_alpha"] is None
    assert track["straightness"] is None
    text = json.dumps(bundle)  # allow_nan defaults True here, so check the text
    assert "NaN" not in text and "Infinity" not in text


def test_accepts_a_prebuilt_result_document():
    doc = viewer.result_to_dict(make_result(with_movie=False))
    bundle = viewer.build_bundle(doc, movie=False)
    assert bundle["result"]["tracks"] == doc["tracks"]


def test_rejects_a_foreign_document():
    with pytest.raises(ValueError, match="mtrack.result.v1"):
        viewer.build_bundle({"schema": "something.else"})
    with pytest.raises(TypeError):
        viewer.build_bundle(["not", "a", "result"])


def test_building_a_bundle_does_not_mutate_the_caller_document():
    # Match the movie's 48 px size to the source geometry from `make_result`.
    doc = viewer.result_to_dict(make_result(n_frames=20, with_movie=False))
    before = json.dumps(doc)
    viewer.build_bundle(doc, movie=make_frames(20, 48), max_frames=5)
    assert json.dumps(doc) == before


# ─────────────────────────────────────────────────────────────────────────────
# writers
# ─────────────────────────────────────────────────────────────────────────────


def test_write_bundle_is_valid_json(tmp_path):
    path, size = viewer.write_bundle(make_result(), tmp_path / "b.json")
    assert path.exists() and size > 0
    loaded = json.loads(path.read_text())
    assert loaded["schema"] == SCHEMA_VIEWER
    assert loaded["movie"]["n_frames"] == 8


def test_viewer_writers_replace_destination_symlinks_without_following_them(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("do not overwrite", encoding="utf-8")

    bundle_path = tmp_path / "bundle.json"
    bundle_path.symlink_to(victim)
    viewer.write_bundle(make_result(), bundle_path)
    assert not bundle_path.is_symlink()
    assert json.loads(bundle_path.read_text(encoding="utf-8"))["schema"] == SCHEMA_VIEWER

    html_path = tmp_path / "viewer.html"
    html_path.symlink_to(victim)
    viewer.write_html(make_result(), html_path)
    assert not html_path.is_symlink()
    assert "<!DOCTYPE html>" in html_path.read_text(encoding="utf-8")

    assert victim.read_text(encoding="utf-8") == "do not overwrite"
    assert not list(tmp_path.glob(".*.tmp"))


def test_write_html_is_self_contained(tmp_path):
    path, size = viewer.write_html(make_result(), tmp_path / "v.html", title="unit test")
    html = path.read_text(encoding="utf-8")
    assert size == len(html.encode("utf-8"))

    # No external references of any kind. The two XML namespace names a script
    # passes to createElementNS are identifiers, not addresses: the guard reads
    # the page without them (and without anything else that looks like one).
    guarded = without_namespace_literals(html)
    for needle in ("http://", "https://", "//cdn", "src=", "@import", "url("):
        assert needle not in guarded, f"HTML must not contain {needle!r}"

    # Exactly two script elements (the JSON bundle and the viewer) and one style.
    assert html.count("<script") == 2
    assert html.count("</script>") == 2
    assert html.count("<style>") == 1

    # Classic script, never a module: ES modules are blocked by CORS on file://,
    # which is exactly how a scientist opens a downloaded artifact.
    assert 'type="module"' not in html
    assert "import " not in html.split("<script>")[-1].split("\n")[0]
    assert 'id="mtrack-bundle"' in html
    assert 'type="application/json"' in html
    assert 'data-theme="light"' in html
    assert 'http-equiv="Content-Security-Policy"' in html
    assert "connect-src 'none'" in html
    assert "object-src 'none'" in html
    assert "base-uri 'none'" in html

    # The inlined JSON must be parseable and must not break out of the element.
    start = html.index('id="mtrack-bundle">') + len('id="mtrack-bundle">')
    end = html.index("</script>", start)
    bundle = json.loads(html[start:end])
    assert bundle["schema"] == SCHEMA_VIEWER
    assert "<" not in html[start:end], "'<' must be escaped inside the JSON payload"


def test_inlined_js_cannot_close_its_own_script_element(tmp_path):
    """The failure that broke every emitted file once.

    A literal `</script>` inside a JavaScript *string* terminates the script
    element in the HTML parser: the file still greps clean, the page still
    loads, and nothing runs. viewer/build.mjs refuses to emit such a bundle, and
    write_html neutralises it again on the way in — this checks the second line
    of defence, because the assets are not always the ones build.mjs produced.
    """
    hostile = "var TRAP = 'a </script> b'; var C = '<!-- x'; var D = ']]>';\n"
    assert viewer._escape_js_for_script(hostile) == (
        "var TRAP = 'a <\\/script> b'; var C = '<\\!-- x'; var D = ']\\]>';\n"
    )

    original = viewer._load_assets
    viewer._load_assets = lambda: (hostile, "body{color:red}", "testhash")
    try:
        path, _ = viewer.write_html(make_result(with_movie=False), tmp_path / "trap.html")
    finally:
        viewer._load_assets = original

    html = path.read_text(encoding="utf-8")
    assert html.count("</script>") == 2, "the trap string closed the script element"
    assert "<\\/script>" in html
    assert "<\\!--" in html


def test_inlined_css_cannot_close_its_own_style_element(tmp_path):
    hostile = 'body::after { content: "a </StYlE><script>window.TRAP=1</script> b"; }\n'
    assert viewer._escape_css_for_style(hostile) == (
        'body::after { content: "a <\\/StYlE><script>window.TRAP=1</script> b"; }\n'
    )

    original = viewer._load_assets
    viewer._load_assets = lambda: ("void 0;\n", hostile, "testhash")
    try:
        path, _ = viewer.write_html(make_result(with_movie=False), tmp_path / "style-trap.html")
    finally:
        viewer._load_assets = original

    html = path.read_text(encoding="utf-8")
    assert html.count("</style>") == 1, "the trap string closed the style element"
    assert "<\\/StYlE>" in html


def test_write_html_escapes_a_hostile_title(tmp_path):
    nasty = 'a<script>alert(1)</script>"&x'
    result = make_result(with_movie=False)
    result.source.filename = nasty
    path, _ = viewer.write_html(result, tmp_path / "x.html")
    html = path.read_text(encoding="utf-8")
    assert "<script>alert(1)" not in html
    assert "&lt;script&gt;alert(1)" in html
    assert html.count("<script") == 2


def _html_open_tag(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("<html"):
            return line
    raise AssertionError("no <html> tag found")


def test_write_html_theme_choices(tmp_path):
    for theme in ("dark", "light"):
        path, _ = viewer.write_html(
            make_result(with_movie=False), tmp_path / f"{theme}.html", theme=theme
        )
        assert _html_open_tag(path) == f'<html lang="en" data-theme="{theme}">'
    path, _ = viewer.write_html(make_result(with_movie=False), tmp_path / "auto.html", theme="auto")
    assert _html_open_tag(path) == '<html lang="en" data-theme="auto">'
    with pytest.raises(ValueError, match="theme"):
        viewer.write_html(make_result(with_movie=False), tmp_path / "bad.html", theme="neon")


def test_write_html_creates_missing_directories(tmp_path):
    path, _ = viewer.write_html(make_result(with_movie=False), tmp_path / "a" / "b" / "v.html")
    assert path.exists()


def test_html_carries_the_build_hash(tmp_path):
    from mtrack._viewer_assets import BUILD_HASH

    path, _ = viewer.write_html(make_result(with_movie=False), tmp_path / "v.html")
    assert BUILD_HASH in path.read_text(encoding="utf-8")


def test_data_derived_strings_cannot_close_the_script_element(tmp_path):
    """The same trap, arriving through the data rather than the code."""
    result = make_result(with_movie=False)
    result.source.filename = "a</script><script>alert(1)</script>.tif"
    result.summary["note"] = "]]> <!-- </SCRIPT >"
    path, _ = viewer.write_html(result, tmp_path / "d.html", title="plain title")
    html = path.read_text(encoding="utf-8")
    assert html.count("<script") == 2
    assert html.count("</script>") == 2

    start = html.index('id="mtrack-bundle">') + len('id="mtrack-bundle">')
    bundle = json.loads(html[start:html.index("</script>", start)])
    # Escaped for the HTML parser, unchanged for the consumer.
    assert bundle["result"]["source"]["filename"] == result.source.filename
    assert bundle["result"]["summary"]["note"] == "]]> <!-- </SCRIPT >"


def test_bundle_size_report_accounts_for_everything():
    bundle = viewer.build_bundle(make_result())
    report = viewer.bundle_size_report(bundle)
    assert report["sheet_binary_bytes"] == bundle["movie"]["bytes"]
    assert report["sheet_base64_bytes"] > report["sheet_binary_bytes"]
    assert report["total_json_bytes"] > report["sheet_base64_bytes"]
    assert report["result_bytes"] > 0


def test_encodings_all_produce_data_urls():
    for encoding, mime in (("jpeg", "image/jpeg"), ("png", "image/png"), ("webp", "image/webp")):
        movie = viewer.encode_movie(make_frames(3, 32), encoding=encoding)
        assert movie["encoding"] == encoding
        assert movie["sheets"][0].startswith(f"data:{mime};base64,")
    with pytest.raises(ValueError, match="encoding must be"):
        viewer.encode_movie(make_frames(2, 16), encoding="gif")


#: A DOM just large enough for the Stats tab, so `renderSummary` runs under
#: node and its table labels can be read back.
_SUMMARY_LABELS_SCRIPT = """
class FakeNode {
  constructor(tag) {
    this.tagName = tag; this.childNodes = []; this.attributes = {}; this.style = {};
    this.className = ''; this.ownText = '';
    this.classList = { add: (c) => { this.className += ' ' + c; }, remove() {}, toggle() {},
                       contains: () => false };
  }
  get firstChild() { return this.childNodes[0] || null; }
  appendChild(child) { this.childNodes.push(child); return child; }
  removeChild(child) { this.childNodes.splice(this.childNodes.indexOf(child), 1); return child; }
  append(...children) {
    for (const c of children) this.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return key in this.attributes ? this.attributes[key] : null; }
  addEventListener() {}
  set textContent(value) { this.childNodes = []; this.ownText = String(value); }
  get textContent() { return this.ownText + this.childNodes.map((c) => c.textContent).join(''); }
}
globalThis.document = {
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (text) => { const node = new FakeNode('#text'); node.ownText = String(text); return node; },
};
const { buildModel } = await import('./viewer/src/model.js');
const { renderSummary } = await import('./viewer/src/panels.js');
let text = '';
for await (const chunk of process.stdin) text += chunk;
const root = new FakeNode('div');
renderSummary(root, buildModel(JSON.parse(text)));
const labels = [];
(function walk(node) {
  // Row labels of the Stats tables; a column head's tooltip and a footnote
  // are reported with a marker so a test can ask for either kind.
  if (node.tagName === 'th') labels.push(node.textContent);
  if (node.tagName === 'th' && node.textContent === '/min') labels.push('title: ' + node.title);
  if (/(^| )st-foot( |$)/.test(node.className)) labels.push('foot: ' + node.textContent);
  for (const child of node.childNodes) walk(child);
})(root);
process.stdout.write(JSON.stringify(labels));
"""


def _summary_labels(result) -> list[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required to render the Stats tab")
    bundle = viewer.build_bundle(result, movie=False)
    completed = subprocess.run(
        [node, "--input-type=module", "--eval", _SUMMARY_LABELS_SCRIPT],
        cwd=Path(__file__).resolve().parents[2],
        input=json.dumps(bundle),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@pytest.mark.parametrize(
    ("strict", "convention", "label", "per"),
    [
        (True, "per minute of growth", "Catastrophe", "Per minute of growth."),
        (False, "per minute of growth or pause", "Shrink entry", "Per minute of growth or pause."),
        (False, "per minute of growth", "Shrink entry", "Per minute of growth."),
        # Written before either field existed: that build counted every entry
        # into shrinkage per minute of growth, so it is not read as strict.
        (None, None, "Shrink entry", "Per minute of growth."),
    ],
)
def test_the_catastrophe_row_names_what_the_result_counted(strict, convention, label, per):
    """The row said "Catastrophe per growth time" whatever the result
    recorded. A labelled-tip run under ``strict_transitions=False`` counts
    entries into shrinkage from growth or pause, over growth plus pause time,
    so it must carry neither that name nor that denominator. The names match
    the table export's (``transitionQuantityNames`` in ``exports.js``); the
    denominator is the tooltip of the Events table's "/min" column."""
    result = make_result(with_movie=False)
    result.flags = []
    result.add_flag("info", "labelled_tip_mode_asserted", "Labelled-tip mode was declared.")
    result.params["dynamics"] = {"comet_mode": False}
    rate = {"upper": 0.8, "lower": 0.8, "point": 0.8, "excluding_border_terminations": 0.8}
    if convention is not None:
        rate["convention"] = convention
    result.summary["catastrophe_freq_per_min"] = rate
    result.summary["rescue_freq_per_min"] = 0.5
    if strict is not None:
        result.summary["dynamics"] = {
            "strict_transitions": strict,
            "transition_convention": "the recorded convention sentence",
        }
    labels = _summary_labels(result)
    named = [text for text in labels if text in ("Catastrophe", "Shrink entry")]
    assert named == [label], json.dumps(labels)
    assert "title: " + per in labels, labels
    rescue = "Rescue" if strict is True else "Shrink exit"
    assert rescue in labels, labels
    assert ("Rescue" in labels) == (strict is True), labels
    # One number is shown for a labelled tip, so the two comet estimates must
    # not appear; a non-strict result shows its own convention.
    assert "Unexplained ends" not in labels and "Back-gap reappearances" not in labels, labels
    feet = [text for text in labels if text.startswith("foot: ")]
    assert ("foot: the recorded convention sentence" in feet) == (strict is False), feet


#: The Stats tab and the result block under node, with the FakeNode DOM
#: above: the growth column's cells by statistic, each column head with its
#: status chip, every header tooltip, and the block's text.
_TRUST_RENDER_SCRIPT = _SUMMARY_LABELS_SCRIPT.split("const { buildModel }")[0] + """
const { buildModel } = await import('./viewer/src/model.js');
const { renderSummary } = await import('./viewer/src/panels.js');
const { renderResultBlock, trustChip } = await import('./viewer/src/result.js');
let text = '';
for await (const chunk of process.stdin) text += chunk;
const model = buildModel(JSON.parse(text));
const summary = new FakeNode('div');
renderSummary(summary, model);
const block = new FakeNode('section');
renderResultBlock(block, model, null);
const growth = {};
const cols = [];
const titles = [];
(function walk(node, stat) {
  if (node.tagName === 'tr' && node.getAttribute('data-stat')) stat = node.getAttribute('data-stat');
  if (node.tagName === 'td' && stat && node.getAttribute('data-col') === 'growth_rate_um_min') growth[stat] = node.textContent;
  if (node.tagName === 'th' && node.title) titles.push(node.title);
  if (node.tagName === 'th' && node.childNodes[0] && /st-name/.test(node.childNodes[0].className)) {
    cols.push({ name: node.childNodes[0].textContent, chip: node.childNodes[1] ? node.childNodes[1].textContent : '' });
  }
  for (const child of node.childNodes) walk(child, stat);
})(summary, null);
const chip = trustChip(model);
process.stdout.write(JSON.stringify({
  growth, cols, titles, summary: summary.textContent, block: block.textContent, chip: chip ? chip.text : null,
}));
"""


def _render_with_trust(result) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required to render the Stats tab")
    bundle = viewer.build_bundle(result, movie=False)
    completed = subprocess.run(
        [node, "--input-type=module", "--eval", _TRUST_RENDER_SCRIPT],
        cwd=Path(__file__).resolve().parents[2],
        input=json.dumps(bundle),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _trust_block(status: str) -> dict:
    blocking = (
        [{"code": "linking_too_permissive", "source": "flag",
          "reason": "The detected spots are too close together for the tracker to tell them apart."}]
        if status == "withheld" else []
    )
    lines = {
        "usable": "Growth rate usable: median 12.30 µm/min (IQR 10.00–14.00), 3 segments from 3 tracks.",
        "withheld": "Growth rate withheld: the detected spots are too close together for the tracker to tell them apart.",
        "not_measured": "Growth rate not measured: the phase fit kept no segment from any track.",
    }
    return {
        "growth_rate": {"status": status, "blocking": blocking, "caveats": [], "line": lines[status]},
        "event_rates": {"status": status, "blocking": blocking, "caveats": [],
                        "line": lines[status].replace("Growth rate", "Event rates")},
        "routine_notes": [],
    }


def _result_with_growth(trust_status):
    result = make_result(with_movie=False)
    result.summary["growth_rate_um_min"] = {
        "median": 12.345, "iqr": [10.0, 14.0], "mean": 12.5, "sd": 2.0, "n": 3,
        "n_tracks_contributing": 3,
    }
    if trust_status is not None:
        result.qc["trust"] = _trust_block(trust_status)
    return result


@pytest.mark.parametrize("status", ["withheld", "not_measured"])
def test_a_withheld_growth_rate_is_printed_nowhere_on_the_summary_or_the_result(status):
    """The page read the growth rate from the summary and printed it in bold on
    a run whose rate the command line withheld. With
    ``qc.trust`` it prints the status word and Python's reason; the stored
    median stays in the file and appears in neither the Stats tab nor the
    result block: the growth column is a dash in every cell under its status."""
    out = _render_with_trust(_result_with_growth(status))
    word = status.replace("_", " ")
    assert len(out["growth"]) == 8 and set(out["growth"].values()) == {"—"}, out["growth"]
    assert out["cols"][0] == {"name": "Growth rate", "chip": word}, out["cols"]
    for printed in ("12.3", "12.35", "12.34"):
        assert printed not in out["summary"], out["summary"]
        assert printed not in out["block"], out["block"]
    assert word in out["block"]
    assert out["chip"] == "Growth rate " + word


def test_a_usable_growth_rate_shows_its_spread_and_counts_in_words():
    """Spread is not uncertainty: the table shows the stored
    statistics, the count unit is a word, and the SD row's tooltip says it is
    the spread of segments, not the error of the mean."""
    out = _render_with_trust(_result_with_growth("usable"))
    g = out["growth"]
    assert g["median"] == "12.3" and g["q25"] == "10.0" and g["q75"] == "14.0", g
    assert g["mean"] == "12.5" and g["sd"] == "2.00" and g["n"] == "3 segments", g
    assert out["cols"][0] == {"name": "Growth rate", "chip": ""}, out["cols"]
    assert "Spread of segments, not the error of the mean." in out["titles"], out["titles"]
    assert "12.3" in out["block"] and "3 segments in 3 tracks · IQR 10.0–14.0" in out["block"]
    assert out["chip"] == "Growth rate usable"


def test_a_file_without_trust_renders_as_before_and_says_so():
    """An older file has no ``qc.trust``. Its growth rate renders as it always
    did, the header keeps its flag count, and the result block says, in one
    sentence, that the page cannot tell whether the rate can be used."""
    out = _render_with_trust(_result_with_growth(None))
    assert out["growth"].get("median") == "12.3", out["growth"]
    assert out["chip"] is None
    assert "predates mtrack’s trust status" in out["block"]
    assert out["block"].count(".") == 1, out["block"]


def _break_trust(result, how: str) -> None:
    """Edit ``qc.trust`` into one of the shapes the pages cannot read."""
    trust = result.qc["trust"]
    if how == "withheld_without_reason":
        trust["growth_rate"]["blocking"] = []
    elif how == "unknown_event_status":
        trust["event_rates"]["status"] = "provisional"
    elif how == "no_routine_notes":
        del trust["routine_notes"]
    elif how == "not_an_object":
        result.qc["trust"] = "usable"
    elif how == "reason_on_usable":
        trust["growth_rate"]["status"] = "usable"
    else:
        raise AssertionError(how)


#: Shapes of ``qc.trust`` that the tracking page, the gallery and the region
#: page must all read as unreadable (``python/tests/test_gallery_trust.py``
#: and ``test_region_viewer.py`` use the same list).
BROKEN_TRUST = ("withheld_without_reason", "unknown_event_status", "no_routine_notes",
                "not_an_object", "reason_on_usable")


@pytest.mark.parametrize("how", BROKEN_TRUST)
def test_a_broken_trust_block_is_not_read_as_usable(how):
    """A ``qc.trust`` of the wrong shape is reported as unreadable, never
    turned into a status the file does not state, and no growth rate prints:
    not in the result block, not in the Stats tables (rd-pages B2)."""
    result = _result_with_growth("withheld")
    _break_trust(result, how)
    out = _render_with_trust(result)
    assert out["chip"] is None
    assert "cannot be read" in out["block"]
    assert "status unreadable" in out["block"]
    assert set(out["growth"].values()) == {"—"}, out["growth"]
    assert out["cols"][0] == {"name": "Growth rate", "chip": "status unreadable"}, out["cols"]
    # The median, its two-decimal form, the mean and the spread (the run's
    # mean duration is 14.0 s, so the spread is searched as a range).
    for printed in ("12.3", "12.35", "12.34", "12.5", "10.0 – 14.0", "10.0–14.0"):
        assert printed not in out["summary"], out["summary"]
        assert printed not in out["block"], out["block"]
    assert "predates" not in out["block"]


# ─────────────────────────────────────────────────────────────────────────────
# fitting a bundle to the connector's reply limit (MTRACK_VIEWER_MAX_BYTES)
# ─────────────────────────────────────────────────────────────────────────────
def test_bundle_at_or_under_the_reply_limit_is_byte_identical(monkeypatch, tmp_path):
    result = make_result(n_tracks=3, n_frames=24, size=96)
    plain = viewer._dump_json(viewer.build_bundle(result))
    size = viewer._page_bytes(plain)
    for limit in (None, size, size + 1):
        _bundle, text = viewer.build_bundle_within(result, max_bundle_bytes=limit)
        assert text == plain, limit
    monkeypatch.delenv(viewer.VIEWER_MAX_BYTES_ENV, raising=False)
    viewer.write_bundle(result, tmp_path / "unset.json")
    assert (tmp_path / "unset.json").read_text(encoding="utf-8") == plain
    monkeypatch.setenv(viewer.VIEWER_MAX_BYTES_ENV, str(size))
    viewer.write_bundle(result, tmp_path / "at.json")
    assert (tmp_path / "at.json").read_text(encoding="utf-8") == plain
    for junk in ("0", "-5", "12x", ""):
        monkeypatch.setenv(viewer.VIEWER_MAX_BYTES_ENV, junk)
        assert viewer._viewer_max_bytes_from_env() is None


def test_bundle_over_the_reply_limit_fits_and_keeps_every_number(monkeypatch, tmp_path):
    result = make_result(n_tracks=3, n_frames=24, size=320)
    plain_bundle = viewer.build_bundle(result)
    plain = viewer._dump_json(plain_bundle)
    sheets = sum(len(s) for s in plain_bundle["movie"]["sheets"])
    limit = viewer._page_bytes(plain) - sheets + int(sheets * 0.6)
    monkeypatch.setenv(viewer.VIEWER_MAX_BYTES_ENV, str(limit))
    path, _n_bytes = viewer.write_bundle(result, tmp_path / "fit.json")
    text = path.read_text(encoding="utf-8")
    assert viewer._page_bytes(text) <= limit
    fitted = json.loads(text)
    before, after = plain_bundle["result"], fitted["result"]
    assert after["params"]["viewer"]["fitted_to_bytes"] == limit
    assert after["params"]["viewer"]["frame_stride"] == 1
    assert fitted["movie"]["tile_w_px"] < plain_bundle["movie"]["tile_w_px"]
    # Every frame is kept and the overlay geometry is the source's, so each
    # point draws on its own frame at its own place; the numbers are the run's.
    assert fitted["movie"]["n_frames"] == plain_bundle["movie"]["n_frames"] == 24
    for key in ("source_w_px", "source_h_px"):
        assert fitted["movie"][key] == plain_bundle["movie"][key]
    for key in ("tracks", "summary", "qc", "result_id", "detections"):
        assert after.get(key) == before.get(key), key


def test_fitting_never_adds_a_frame_stride():
    # 96 px is under the encoder's tile floor, so a tight limit could only be met
    # by a stride, which moves points to the nearest kept frame: keep the
    # original movie, marked, and let the connector refuse it.
    result = make_result(n_tracks=3, n_frames=24, size=96)
    plain_bundle = viewer.build_bundle(result)
    plain = viewer._dump_json(plain_bundle)
    sheets = sum(len(s) for s in plain_bundle["movie"]["sheets"])
    limit = viewer._page_bytes(plain) - sheets + int(sheets * 0.15)
    bundle, text = viewer.build_bundle_within(result, max_bundle_bytes=limit)
    assert viewer._page_bytes(text) > limit
    assert bundle["movie"] == plain_bundle["movie"]
    assert bundle["result"]["params"]["viewer"]["frame_stride"] == 1
    assert bundle["result"]["tracks"] == plain_bundle["result"]["tracks"]
    assert json.loads(text)["result"]["params"]["viewer"]["fitted_to_bytes"] == limit


def test_bundle_size_counts_the_pages_script_escapes():
    # The connector writes <, > and & as six-character escapes in the page.
    assert viewer._page_bytes('{"a":"<>&x"}') == len('{"a":"<>&x"}') + 15


def test_bundle_whose_result_alone_is_over_the_limit_is_marked_not_refit():
    # Dense detections can make the result JSON alone exceed the limit; no movie
    # encoding fits then, and the mark stops the connector promising a retry.
    result = make_result(n_tracks=3, n_frames=24, size=96)
    plain_bundle = viewer.build_bundle(result)
    sheets = sum(len(s) for s in plain_bundle["movie"]["sheets"])
    limit = viewer._page_bytes(viewer._dump_json(plain_bundle)) - sheets - 10
    bundle, text = viewer.build_bundle_within(result, max_bundle_bytes=limit)
    assert viewer._page_bytes(text) > limit
    assert bundle["result"]["params"]["viewer"]["fitted_to_bytes"] == limit
    assert bundle["movie"] == plain_bundle["movie"]
    assert json.loads(text)["result"]["params"]["viewer"]["fitted_to_bytes"] == limit


# --------------------------------------------------------------------------- #
# A page built from a result stored under older trust rules
# --------------------------------------------------------------------------- #
#
# A page built from a stored result showed a retired sentence: the
# bundle copied qc.trust as written. qc.trust is identity-covered and a
# curation log binds to that identity, so the bundle keeps it and carries the
# current rules' block in params.viewer.trust, which the page prefers when the
# statuses agree (viewer/src/model.js, refreshedTrust).


def _stale_trust_result():
    from mtrack import trust as trustmod  # noqa: PLC0415

    result = make_result(with_movie=False)
    block = trustmod.assess_trust(result.qc, result.summary, result.flags)
    stale = json.loads(json.dumps(block))
    for quantity in trustmod.QUANTITIES:
        stale[quantity]["line"] = stale[quantity]["line"].rstrip(".") + " (old wording)."
    result.qc["trust"] = stale
    result.qc["trust_rules_revision"] = trustmod.TRUST_RULES_REVISION - 1
    return result, block


def test_a_stale_trust_block_reaches_the_page_in_current_words_without_a_new_identity():
    from mtrack import io as mio, viewer as mviewer  # noqa: PLC0415

    result, current = _stale_trust_result()
    stored_id = mio.result_identity(result)
    bundle = mviewer.build_bundle(result)
    doc = bundle["result"]
    # The identity-covered block is the stored one, so a curation log still binds.
    assert doc["result_id"] == stored_id
    assert doc["qc"]["trust"]["growth_rate"]["line"].endswith("(old wording).")
    refreshed = doc["params"]["viewer"]["trust"]
    for quantity in ("growth_rate", "event_rates"):
        assert refreshed[quantity]["line"] == current[quantity]["line"]
        assert refreshed[quantity]["status"] == doc["qc"]["trust"][quantity]["status"]
    # A document passed as a dict gets the same refresh.
    again = mviewer.build_bundle(mio.result_to_dict(result, include_detections=False))
    assert again["result"]["params"]["viewer"]["trust"]["growth_rate"]["line"] == (
        current["growth_rate"]["line"])


def test_a_current_trust_block_adds_nothing_to_the_transport_metadata():
    from mtrack import trust as trustmod, viewer as mviewer  # noqa: PLC0415

    result, current = _stale_trust_result()
    result.qc["trust"] = current
    result.qc["trust_rules_revision"] = trustmod.TRUST_RULES_REVISION
    assert "trust" not in mviewer.build_bundle(result)["result"]["params"]["viewer"]


def test_a_stale_block_whose_reasons_the_current_rules_would_change_is_left_alone():
    from mtrack import viewer as mviewer  # noqa: PLC0415

    result, _current = _stale_trust_result()
    # The stored block withheld the rate for a reason today's rules do not give.
    result.qc["trust"]["growth_rate"]["status"] = "withheld"
    result.qc["trust"]["growth_rate"]["blocking"] = [
        {"code": "retired_code", "source": "flag", "reason": "A retired reason; do something."}]
    assert "trust" not in mviewer.build_bundle(result)["result"]["params"]["viewer"]


@pytest.mark.parametrize("status,shown", [
    ("withheld", False), ("not_measured", False), ("usable_with_caveats", True)])
def test_the_events_layer_carries_no_disappearance_rate_the_result_does_not_report(status, shown):
    """The page's legend prints the layer's rate beside the count: a rate the
    result withholds or did not measure must not reach the layer."""
    from mtrack import dynamics

    rows, segs = [], []
    for tid in range(40):
        frames = np.arange(tid % 30, tid % 30 + 8)
        for f in frames:
            rows.append((tid, int(f), 50.0 + 2.0 * (f - frames[0]), 20.0 + 4.0 * tid, len(rows), False))
        segs.append((tid, 0, "growth", int(frames[0]), int(frames[-1]), 7.0, 1.4, 12.0, 1.0, False))
    pts = pd.DataFrame(rows, columns=["track_id", "frame", "y_px", "x_px", "det_id", "gap"])
    seg = pd.DataFrame(segs, columns=["track_id", "segment_index", "kind", "start_frame",
                                      "end_frame", "duration_s", "length_um", "speed_um_min",
                                      "r2", "backward"])
    calib = Calibration(pixel_size_um=0.1, frame_interval_s=1.0, source="metadata",
                        pixel_size_source="metadata", frame_interval_source="metadata")
    summary = dynamics.compute_summary(pts, pd.DataFrame(), seg, calib, comet_mode=True,
                                       n_frames=60, shape_yx=(200, 200),
                                       min_track_length_frames=5, max_gap_frames=2)
    result = Result(source=SourceMeta(n_frames=60, height_px=200, width_px=200), calib=calib,
                    points=pts, segments=seg, summary=summary,
                    params={"dynamics": {"comet_mode": True}})
    assert isinstance(summary["dynamics"]["catastrophe"]["freq_per_min"]["upper"], float)
    doc = {"summary": summary, "qc": {"trust": {"event_rates": {"status": status}}}}
    block = viewer._event_marks(result, doc)
    assert block["counts"]["ending"] == len(block["rows"]) > 0
    assert (block["rate_per_min"] is not None) is shown
    assert ("at_risk_yx" in block) is shown
    # The page's Area box withholds a rate below the minimum mtrack regions uses.
    from mtrack import events as _events

    assert block["min_endings"] == _events.MIN_ENDINGS

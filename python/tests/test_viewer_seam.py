"""The Python → viewer-JS geometry seam.

``python/tests/test_viewer.py`` proves the encoder *emits* per-axis source
geometry, and the viewer's own gates prove the JS transforms are self-consistent.
Neither can see the seam between them, and that is where this defect lived: the
bundle carried ``source_h_px``/``source_w_px`` and ``viewer/src/model.js`` parsed
only ``display_scale``, so ``view.js`` drew and inverted both axes with a scalar
that is exact on the longer axis alone.

On a square movie the two scales are equal, which is why every fixture in the
repository passed over it. So these tests build a deliberately rectangular movie
whose two rounded scales genuinely differ, hand the real bundle to the real
JS modules, and check the numbers that come back.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mtrack import viewer
from mtrack.types import Calibration, Movie, Result, SourceMeta

REPO = Path(__file__).resolve().parents[2]

PIXEL_SIZE_UM = 0.107
FRAME_INTERVAL_S = 2.0

# 2048 × 1000 into a 64 px tile is the failure the docstring in
# ``mtrack.viewer._tile_size`` describes, at half the width so the fixture
# encodes quickly: scale = 64/2048 = 0.03125 exactly, tile_w = 64, and
# tile_h = round(1000 × 0.03125) = round(31.25) = 31. The nominal scalar then
# puts the bottom edge of the tile at source row 992 of 1000.
SOURCE_H = 1000
SOURCE_W = 2048
MAX_SIDE = 64
N_FRAMES = 4
# The track stops one frame short of the movie, so the snap test has an empty
# frame to place a point into.
TRACK_FRAMES = N_FRAMES - 1
FREE_FRAME = N_FRAMES - 1


def _node() -> str:
    found = shutil.which("node")
    if found is None:
        pytest.skip("node is required to exercise the viewer's geometry seam")
    return found


def _run_node(script: str, payload: object) -> dict:
    """Run `script` as an ES module from the repository root, piping JSON in."""
    completed = subprocess.run(
        [_node(), "--input-type=module", "--eval", script],
        cwd=REPO,
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _wide_frames() -> np.ndarray:
    frames = np.full((N_FRAMES, SOURCE_H, SOURCE_W), 100.0, dtype=np.float32)
    # A bright corner in the region the nominal scalar cannot address.
    frames[:, -4:, -4:] = 900.0
    return frames


def _wide_bundle() -> dict:
    """A real bundle from a real rectangular movie, tracks in source pixels."""
    calib = Calibration(
        pixel_size_um=PIXEL_SIZE_UM, frame_interval_s=FRAME_INTERVAL_S, source="user"
    )
    # The worst addressable corner: the last source row and the last column.
    ys = [float(SOURCE_H - 1 - f) for f in range(TRACK_FRAMES)]
    xs = [float(SOURCE_W - 1 - f) for f in range(TRACK_FRAMES)]
    points = pd.DataFrame(
        {
            "track_id": [0] * TRACK_FRAMES,
            "frame": list(range(TRACK_FRAMES)),
            "y_px": ys,
            "x_px": xs,
            "det_id": list(range(TRACK_FRAMES)),
            "gap": [False] * TRACK_FRAMES,
        }
    )
    stats = pd.DataFrame(
        [
            {
                "track_id": 0,
                "start_frame": 0,
                "end_frame": TRACK_FRAMES - 1,
                "n_points": TRACK_FRAMES,
                "n_gaps": 0,
                "duration_s": (TRACK_FRAMES - 1) * FRAME_INTERVAL_S,
                "displacement_um": 0.3,
                "path_length_um": 0.3,
                "straightness": 1.0,
                "mean_speed_um_min": 4.5,
                "speed_sd_um_min": 0.2,
                "direction_rad": 0.78,
                "msd_alpha": 1.8,
            }
        ]
    )
    frames = _wide_frames()
    result = Result(
        source=SourceMeta(
            filename="wide.tif",
            n_frames=N_FRAMES,
            height_px=SOURCE_H,
            width_px=SOURCE_W,
            dtype="uint16",
        ),
        calib=calib,
        points=points,
        track_stats=stats,
        movie=Movie(frames=frames, calib=calib),
    )
    return viewer.build_bundle(result, max_side_px=MAX_SIDE, include_detections=False)


# ─────────────────────────────────────────────────────────────────────────────
# the seam
# ─────────────────────────────────────────────────────────────────────────────


_GEOMETRY_SCRIPT = """
import { buildModel } from './viewer/src/model.js';
import { createView } from './viewer/src/view.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const bundle = JSON.parse(text);
const model = buildModel(bundle);

// The identical call `createStage()` makes. The view derives its geometry from
// the model, so there is no wiring between the two for either side to get
// wrong, and this gate sees exactly what the stage would.
const view = createView(model);
view.cssW = 900;
view.cssH = 700;
view.fit();

const probe = (ySrc, xSrc) => ({
  ySrc,
  xSrc,
  // Where the mark lands in the sprite-sheet tile: the space the pixels were
  // actually packed into, and the only place a drawn position can be checked
  // against something outside the viewer's own arithmetic.
  imageY: (view.sy(ySrc) - view.ty) / view.scale,
  imageX: (view.sx(xSrc) - view.tx) / view.scale,
  // source → css → source. Consistency only: a wrong scale used in both
  // directions round-trips perfectly, so this can never be the criterion.
  roundTripY: view.uy(view.sy(ySrc)),
  roundTripX: view.ux(view.sx(xSrc)),
});

process.stdout.write(JSON.stringify({
  scaleX: view.scaleX,
  scaleY: view.scaleY,
  displayScale: model.movie.displayScale,
  tileW: model.movie.tileW,
  tileH: model.movie.tileH,
  sourceW: model.movie.sourceW,
  sourceH: model.movie.sourceH,
  modelWidth: model.width,
  modelHeight: model.height,
  // The source row/column under the bottom-right corner of the drawn image:
  // how far into the movie a reader can actually point.
  reachY: view.uy(view.ty + view.imageH * view.scale),
  reachX: view.ux(view.tx + view.imageW * view.scale),
  probes: [
    probe(0, 0),
    probe(SOURCE_H - 1, SOURCE_W - 1),
    probe((SOURCE_H - 1) / 2, (SOURCE_W - 1) / 2),
  ],
}));
""".replace("SOURCE_H", str(SOURCE_H)).replace("SOURCE_W", str(SOURCE_W))


def test_per_axis_geometry_survives_python_to_the_viewer_transform():
    bundle = _wide_bundle()
    movie = bundle["movie"]
    tile_h, tile_w = movie["tile_h_px"], movie["tile_w_px"]

    # ── fixture integrity, by arithmetic, before anything is trusted ──
    #
    # A rectangular fixture is not automatically an anisotropic one: pick
    # dimensions whose two rounded scales coincide and every assertion below
    # goes green over an unfixed bug. Check the numbers here, not the pass.
    scale_y = tile_h / SOURCE_H
    scale_x = tile_w / SOURCE_W
    assert scale_y != pytest.approx(scale_x, abs=1e-12), (
        "the fixture's rounded axes agree, so it cannot observe the defect: "
        f"tile {tile_w}×{tile_h} from source {SOURCE_W}×{SOURCE_H}"
    )
    unreachable = SOURCE_H - tile_h / movie["display_scale"]
    assert unreachable > 5.0, (
        "the nominal scalar must be visibly wrong on this fixture, otherwise a "
        f"pass proves nothing; it reaches source row {SOURCE_H - unreachable} "
        f"of {SOURCE_H}"
    )

    out = _run_node(_GEOMETRY_SCRIPT, bundle)

    # The criterion first, so a failure names the thing that is wrong for a
    # reader rather than an intermediate the reader never sees:
    # every source pixel is drawn where its pixels were packed.
    # `tile_h / source_h` is the ratio the resampler used, so this compares the
    # viewer's transform against the imagery rather than against itself.
    # Coordinates name pixel centres, so coordinate c is drawn half a source
    # pixel in from the edge of pixel c: (c + 0.5) × the scale.
    for probe in out["probes"]:
        assert probe["imageY"] == pytest.approx((probe["ySrc"] + 0.5) * tile_h / SOURCE_H, abs=1e-9)
        assert probe["imageX"] == pytest.approx((probe["xSrc"] + 0.5) * tile_w / SOURCE_W, abs=1e-9)
        # Nothing is drawn outside the tile that holds it. Under the scalar the
        # last source row lands at image row 31.22 of a 31-row tile.
        assert 0 <= probe["imageY"] <= tile_h
        assert 0 <= probe["imageX"] <= tile_w
        # And the inverse agrees with the forward map, so a click reads back the
        # pixel it was drawn from.
        assert probe["roundTripY"] == pytest.approx(probe["ySrc"], abs=1e-6)
        assert probe["roundTripX"] == pytest.approx(probe["xSrc"], abs=1e-6)

    # The drawn image spans the whole source, so the last rows can be pointed
    # at: its far edge is the outer edge of the last pixel, half a pixel past
    # that pixel's centre coordinate.
    assert out["reachY"] == pytest.approx(SOURCE_H - 0.5, abs=1e-6)
    assert out["reachX"] == pytest.approx(SOURCE_W - 0.5, abs=1e-6)

    # The transform was built from the published geometry, not from the scalar.
    assert out["sourceH"] == SOURCE_H and out["sourceW"] == SOURCE_W
    assert out["scaleY"] == pytest.approx(scale_y, rel=1e-12)
    assert out["scaleX"] == pytest.approx(scale_x, rel=1e-12)
    assert out["scaleY"] != pytest.approx(out["displayScale"], abs=1e-12)

    # And the field of view the viewer reports is the one that was encoded.
    assert out["modelHeight"] == SOURCE_H
    assert out["modelWidth"] == SOURCE_W


def test_the_field_of_view_is_reconstructed_from_the_encoded_geometry():
    """The reconstruction path, which only runs when the result states no
    dimensions of its own. Dividing the tile by the nominal scalar reads a
    1000-row movie as 992 rows — the status note, the tracks-only field-of-view
    box and the coordinate limits all inherit that."""
    import copy

    bundle = copy.deepcopy(_wide_bundle())
    del bundle["result"]["source"]["height_px"]
    del bundle["result"]["source"]["width_px"]

    scalar_height = round(bundle["movie"]["tile_h_px"] / bundle["movie"]["display_scale"])
    assert scalar_height != SOURCE_H, (
        "the fixture must be one where the scalar reconstruction is wrong, or "
        "this test cannot observe the defect"
    )

    out = _run_node(_GEOMETRY_SCRIPT, bundle)
    assert out["modelHeight"] == SOURCE_H
    assert out["modelWidth"] == SOURCE_W


_REFUSE_SCRIPT = """
import { buildModel } from './viewer/src/model.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const cases = JSON.parse(text);
const out = {};
for (const [name, bundle] of Object.entries(cases)) {
  try {
    buildModel(bundle);
    out[name] = null;
  } catch (err) {
    out[name] = String(err && err.message ? err.message : err);
  }
}
process.stdout.write(JSON.stringify(out));
"""


def test_movie_geometry_that_contradicts_the_result_is_refused():
    """Fail closed. A movie block from a different field of view is otherwise
    invisible: the sheets decode, the tracks draw, and every coordinate is
    quietly off by the ratio between the two geometries."""
    import copy

    good = _wide_bundle()

    taller = copy.deepcopy(good)
    taller["movie"]["source_h_px"] = SOURCE_H + 4
    wider = copy.deepcopy(good)
    wider["movie"]["source_w_px"] = SOURCE_W + 4
    half = copy.deepcopy(good)
    del half["movie"]["source_w_px"]
    # Tiles larger than the source they came from: this encoder never upscales,
    # so it is a malformed block. The result states no dimensions here, so no
    # other check can fire and claim the credit for this one.
    upscaled = copy.deepcopy(good)
    del upscaled["result"]["source"]["height_px"]
    del upscaled["result"]["source"]["width_px"]
    upscaled["movie"]["source_h_px"] = good["movie"]["tile_h_px"] - 1
    upscaled["movie"]["source_w_px"] = good["movie"]["tile_w_px"] - 1

    out = _run_node(
        _REFUSE_SCRIPT,
        {"good": good, "taller": taller, "wider": wider, "half": half,
         "upscaled": upscaled},
    )

    assert out["good"] is None, out["good"]
    assert out["taller"] and "source_h_px" in out["taller"]
    assert out["wider"] and "source_w_px" in out["wider"]
    assert out["half"] and "only one source dimension" in out["half"]
    assert out["upscaled"] and "larger than the source" in out["upscaled"]


_PATCH_SCRIPT = """
import { buildModel, frameTile } from './viewer/src/model.js';
import { createView } from './viewer/src/view.js';
import { patchGeometry } from './viewer/src/stage.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const model = buildModel(JSON.parse(text));
const view = createView(model);
const loc = frameTile(model.movie, 0);

// Near the middle of the frame, so the window cannot be rejected for running
// off an edge and the answer is the geometry rather than a refusal.
const Y = 500;
const X = 1000;
const g = patchGeometry(view, model.movie, loc, Y, X, 3);
process.stdout.write(JSON.stringify({
  ...g,
  ySrc: Y,
  xSrc: X,
  // The centre cell of the window, mapped back to source pixels. This is the
  // coordinate a snap onto the centre would be recorded at.
  centreY: g.originY + ((g.h - 1) / 2) * g.stepY,
  centreX: g.originX + ((g.w - 1) / 2) * g.stepX,
}));
"""


def test_the_snap_window_is_placed_and_measured_per_axis():
    """`readPatch`'s geometry, which no browser gate can see. It decides the
    source coordinate a curated ground-truth point is written at, so a shared
    scale here puts a snapped point several pixels off the comet it snapped to."""
    bundle = _wide_bundle()
    tile_h, tile_w = bundle["movie"]["tile_h_px"], bundle["movie"]["tile_w_px"]
    scale_y = tile_h / SOURCE_H
    scale_x = tile_w / SOURCE_W

    out = _run_node(_PATCH_SCRIPT, bundle)

    # One patch cell is worth one tile pixel, measured on its own axis.
    assert out["stepY"] == pytest.approx(1 / scale_y, rel=1e-12)
    assert out["stepX"] == pytest.approx(1 / scale_x, rel=1e-12)
    assert out["stepY"] != pytest.approx(out["stepX"], rel=1e-9)

    # The window is centred on the tile pixel the click's source position was
    # packed into, on each axis independently. Source coordinates name pixel
    # centres, so source pixel c covers [c - 0.5, c + 0.5) and lands in tile
    # pixel floor((c + 0.5) × scale).
    cy = math.floor((out["ySrc"] + 0.5) * scale_y)
    cx = math.floor((out["xSrc"] + 0.5) * scale_x)
    radius_y = (out["h"] - 1) // 2
    radius_x = (out["w"] - 1) // 2
    assert out["sy"] == cy - radius_y
    assert out["sx"] == cx - radius_x
    # A patch cell's coordinate is its tile pixel's centre in source
    # coordinates: (j + 0.5) / scale - 0.5.
    assert out["originY"] == pytest.approx((cy - radius_y + 0.5) / scale_y - 0.5, rel=1e-12)
    assert out["originX"] == pytest.approx((cx - radius_x + 0.5) / scale_x - 0.5, rel=1e-12)

    # And the centre cell reads back as the pixel that was clicked, to within
    # the tile quantisation — not several source pixels away from it.
    assert out["centreY"] == pytest.approx((cy + 0.5) / scale_y - 0.5, rel=1e-12)
    assert out["centreX"] == pytest.approx((cx + 0.5) / scale_x - 0.5, rel=1e-12)
    assert abs(out["centreY"] - out["ySrc"]) <= 0.5 / scale_y
    assert abs(out["centreX"] - out["xSrc"]) <= 0.5 / scale_x


_DETECTIONS_SCRIPT = """
import { buildModel } from './viewer/src/model.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const cases = JSON.parse(text);
const out = {};
for (const [name, bundle] of Object.entries(cases)) {
  try {
    const model = buildModel(bundle);
    out[name] = {
      present: model.detections !== null,
      count: model.detections ? model.detections.count : null,
      // The expression `panels.js` renders the "Detections" row from. Mirrored
      // rather than imported because rendering it needs a DOM; if that line
      // changes, this must change with it.
      panelValue: model.detections ? model.detections.count : 'NaN',
      // The expression `app.js` gates the "Detections" toggle on.
      toggleShown: !!(model.detections && model.detections.count),
    };
  } catch (err) {
    out[name] = { error: String(err && err.message ? err.message : err) };
  }
}
process.stdout.write(JSON.stringify(out));
"""


def test_a_detector_that_found_nothing_is_not_a_detector_that_never_ran():
    """`"detections": []` and `"detections": null` are two different claims.

    ``mtrack.result.v1`` states the difference deliberately — see
    ``Result.detections_present`` in ``types.py`` and ``io.py``'s writer — and
    the viewer collapsed both into null on arrival. The panel then printed "—"
    for a count that is honestly ``0``: "we did not look" reported in place of
    "we looked and found none".
    """
    import copy

    absent = _wide_bundle()  # built with include_detections=False
    assert absent["result"]["detections"] is None, (
        "the fixture must carry the absent case as null, or this test is not "
        "comparing the two states the contract distinguishes"
    )

    empty = copy.deepcopy(absent)
    empty["result"]["detections"] = []

    malformed = copy.deepcopy(absent)
    malformed["result"]["detections"] = {}

    out = _run_node(
        _DETECTIONS_SCRIPT,
        {"absent": absent, "empty": empty, "malformed": malformed},
    )

    # Not written: nothing to report, and no toggle.
    assert out["absent"]["present"] is False
    assert out["absent"]["panelValue"] == "NaN"
    assert out["absent"]["toggleShown"] is False

    # Written and empty: the detector ran. The count is zero, and zero is a
    # number the panel must print.
    assert out["empty"]["present"] is True
    assert out["empty"]["count"] == 0
    assert out["empty"]["panelValue"] == 0
    # Still no toggle — a control that can only ever reveal nothing.
    assert out["empty"]["toggleShown"] is False

    # Malformed is neither claim, and must not be read as the gentler one.
    assert "must be an array or null" in out["malformed"].get("error", "")


_SNAP_SCRIPT = """
import { buildModel } from './viewer/src/model.js';
import { createCuration } from './viewer/src/curate.js';

let text = '';
for await (const chunk of process.stdin) text += chunk;
const bundle = JSON.parse(text);
const model = buildModel(bundle);

// A stub intensity patch with deliberately different per-axis steps and a
// deliberately non-square grid: 5 wide, 3 tall, one bright cell at row 2,
// column 1. Both indices are non-zero and unequal, so neither axis's step can
// drop out of the arithmetic and go unchecked.
const W = 5;
const H = 3;
const STEP_X = 1;
const STEP_Y = 2;
const PEAK_R = 2;
const PEAK_C = 1;
const Y = 400;
const X = 800;
const ORIGIN_Y = Y - 3;
const ORIGIN_X = X - 3;
const values = new Float32Array(W * H).fill(10);
values[PEAK_R * W + PEAK_C] = 200;

const curation = createCuration(model, {
  now: () => '2026-01-01T00:00:00Z',
  readPatch: () => ({
    values,
    w: W,
    h: H,
    stepX: STEP_X,
    stepY: STEP_Y,
    originY: ORIGIN_Y,
    originX: ORIGIN_X,
  }),
});
const added = curation.addPoint(model.tracks[0].id, FREE_FRAME, Y, X);
const op = curation.doc('geometry-seam-test').operations.at(-1) || {};
process.stdout.write(JSON.stringify({
  ok: added.ok,
  snapped: added.snapped,
  reason: added.reason,
  y: op.y_px,
  x: op.x_px,
  rawY: op.raw_y_px,
  rawX: op.raw_x_px,
  // What each axis must be, from its own step.
  expectedY: ORIGIN_Y + PEAK_R * STEP_Y,
  expectedX: ORIGIN_X + PEAK_C * STEP_X,
  // What a single shared step would have produced instead. Asserted to differ
  // from the above, so the fixture cannot be satisfied by the bug.
  sharedStepY: ORIGIN_Y + PEAK_R * STEP_X,
  sharedStepX: ORIGIN_X + PEAK_C * STEP_Y,
}));
""".replace("FREE_FRAME", str(FREE_FRAME))


def test_the_snap_grid_maps_each_axis_with_its_own_step():
    """A snapped curation point is a measurement, so the pixel it names has to
    be the pixel the peak was found in — on both axes."""
    out = _run_node(_SNAP_SCRIPT, _wide_bundle())

    # Fixture integrity: the two readings must be distinguishable, or a pass
    # says nothing about which step was applied to which axis.
    assert out["expectedY"] != pytest.approx(out["sharedStepY"], abs=1e-9)
    assert out["expectedX"] != pytest.approx(out["sharedStepX"], abs=1e-9)

    assert out["ok"], out["reason"]
    assert out["snapped"], out["reason"]
    assert out["y"] == pytest.approx(out["expectedY"], abs=1e-9)
    assert out["x"] == pytest.approx(out["expectedX"], abs=1e-9)


_SPEED_SCRIPT = """
import { speedLabel, SPEEDS } from './viewer/src/player.js';
process.stdout.write(JSON.stringify({
  oneSecond: SPEEDS.map((s) => speedLabel(s, 1)),
  twoSeconds: speedLabel(1, 2),
  strided: speedLabel(1, 0.7 * 3),
  fast: speedLabel(0.25, 0.05),
  unknown: SPEEDS.map((s) => speedLabel(s, null)),
}));
"""


def test_playback_speed_is_labelled_as_a_real_time_multiple():
    """Playback labels express acquisition-relative speed when the frame interval is
    known, and frames per second otherwise.
    """
    out = _run_node(_SPEED_SCRIPT, {})
    assert out["oneSecond"] == [
        "3× real time", "6× real time", "12× real time",
        "24× real time", "48× real time", "96× real time",
    ]
    assert out["twoSeconds"] == "24× real time"
    assert out["strided"] == "25× real time"
    assert out["fast"] == "0.15× real time"
    assert out["unknown"] == ["3 fps", "6 fps", "12 fps", "24 fps", "48 fps", "96 fps"]

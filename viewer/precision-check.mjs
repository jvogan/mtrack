#!/usr/bin/env node
// The viewer's export boundary: what may leave, and whether it leaves intact.
//
// Two questions, one seam. Part A is precision — a coordinate that is exported
// must be the coordinate that arrived. Part B is permission — an export must
// happen only when the result identity was actually verified, and "verified" has
// to mean verified rather than "nobody said otherwise".
//
// ── Part A ─────────────────────────────────────────────────────────────
//
// A curation log and a `mtrack.groundtruth.v1` file are authoritative records of
// where a human said a comet was. Everything between the bundle and those files
// must therefore be exact: the viewer may re-render a coordinate, but it must
// not re-measure one.
//
// It did. `parseTrack` and `makeTrack` stored `ys`/`xs` in `Float32Array`, so a
// point that arrived at 4095.1234 px was exported at 4095.1233 px — a number the
// tracker never produced, in the file a benchmark is scored against.
//
// Why `integrity-check.mjs` could not see it, and why this file exists
// separately rather than as three more assertions over there:
//
//   * Its fixture's coordinates are 4, 5, 6 and 7, all exactly representable in
//     single precision, so every assertion passed straight over the conversion.
//   * Fixing only that would not have been enough. The exports round to four
//     decimals, and at that fixture's magnitude single-precision error is ~5e-7
//     px — two orders of magnitude under the rounding step. Measured over 4000
//     pseudo-random coordinates per decade, `round4` hides the demotion for
//     99.9% of values near 4 px and for 74% even at 4096 px. A fixture on a
//     32x32 frame cannot observe this defect no matter which values it picks.
//
// So the fixture here is deliberately a 4096 px frame with coordinates near its
// far edge, which is also the realistic case: a sCMOS camera is 2048 or 4096 px
// across, and that is exactly where the loss stops being theoretical.
//
// The `y_um`/`x_um` columns are checked too. They go out at six decimals rather
// than four, which makes them the *widest* exposure and not the narrowest: the
// demotion survives them at every magnitude, ~26% of values even at 0.5 px.
//
// ── Part B ─────────────────────────────────────────────────────────────
//
// `buildModel`'s `identityVerified` option is the only thing standing between an
// unverified result and a curated export. It was read as
// `options.identityVerified !== false`, which treats every value that is not the
// literal `false` as a yes.
//
// That is not a theoretical looseness. The connector bridge verifies its bundle
// with a function that returns `'verified' | 'unavailable'` — genuinely
// tri-state, because `crypto.subtle` is absent outside a secure context in some
// embeddings. Forwarding that return value here, which is the obvious way to
// start honouring it, would deliver the string `'unavailable'` to a test that
// asks only whether it is `false`. It is not, so it would have read as verified,
// and the exports would have opened on a bundle nothing checked.
//
// So the checks below pin the whole truth table, not just the two ends.

import { readFileSync } from 'node:fs';
import { buildModel } from './src/model.js';
import {
  createCuration,
  curationPointsCsv,
  curationTracksCsv,
  groundTruthDoc,
} from './src/curate.js';

const failures = [];
let checks = 0;

function check(condition, message) {
  checks++;
  if (!condition) failures.push(message);
}

/** Exact equality of two numbers, reported with enough digits to see why. */
function same(actual, expected, message) {
  checks++;
  if (actual !== expected) {
    failures.push(
      message + ' — expected ' + expected + ', got ' + actual +
      ' (off by ' + (actual - expected).toExponential(3) + ')',
    );
  }
}

const HEIGHT = 4096;
const WIDTH = 4096;
const PX_UM = 0.1;

// Every one of these was picked by search, not by eye: each must survive a
// float32 round trip *visibly* through both export roundings, and most
// four-decimal values at this magnitude do not. The first pair is the value from
// the original report.
const POINTS = [
  { frame: 0, y: 4095.1234, x: 2047.5678 },
  { frame: 1, y: 4093.6789, x: 2048.9012 },
  { frame: 2, y: 4092.9876, x: 2049.3456 },
  { frame: 3, y: 4091.8642, x: 2049.6789 },
];

// The point an `add_point` operation places, at frame 4.
const ADD_Y = 4090.5678;
const ADD_X = 2051.8642;

/** The fixture's own guard.
 *
 *  Every coordinate must be *observably* lossy in single precision, through the
 *  rounding each export applies. Picking values that merely are not exactly
 *  representable is not enough and was the trap the first time: 4.1234 is not
 *  representable either, and `round4` hides its error completely. If a later
 *  edit swaps in tidier numbers, this fails here rather than leaving eighty
 *  vacuous assertions passing downstream. */
function assertFixtureCanObserveLoss() {
  const one = new Float32Array(1);
  const round4 = (v) => Number(v.toFixed(4));
  const round6 = (v) => Number(v.toFixed(6));
  const all = POINTS
    .flatMap((p) => [['frame ' + p.frame + ' y', p.y], ['frame ' + p.frame + ' x', p.x]])
    .concat([['add_point y', ADD_Y], ['add_point x', ADD_X]]);
  for (const [where, v] of all) {
    one[0] = v;
    check(
      round4(one[0]) !== round4(v),
      'fixture ' + where + '=' + v + ' survives a float32 round trip through ' +
      'round4 — this fixture can no longer observe the defect it exists to catch',
    );
    check(
      round6(one[0] * PX_UM) !== round6(v * PX_UM),
      'fixture ' + where + '=' + v + ' survives a float32 round trip through ' +
      'the six-decimal µm columns — this fixture has gone blind',
    );
  }
}

function fixture() {
  return {
    schema: 'mtrack.viewer.v1',
    result: {
      schema: 'mtrack.result.v1',
      mtrack_version: '0.1.1',
      result_id: 'sha256:' + '1'.repeat(64),
      generated_at: '2026-07-27T12:00:00Z',
      source: {
        filename: 'precision.tif',
        sha256: '2'.repeat(64),
        n_frames: 8,
        height_px: HEIGHT,
        width_px: WIDTH,
        channel: 0,
        pixel_size_um: PX_UM,
        frame_interval_s: 2,
        calibration_source: 'user',
      },
      params: { viewer: { frame_stride: 1 } },
      tracks: [{
        id: 0,
        start_frame: POINTS[0].frame,
        end_frame: POINTS[POINTS.length - 1].frame,
        n_points: POINTS.length,
        n_gaps: 0,
        points: POINTS.map((p, i) => ({
          frame: p.frame, y_px: p.y, x_px: p.x, det_id: i, gap: false,
        })),
        segments: [],
      }],
      summary: {
        n_detections: 0,
        n_tracks: 1,
        n_tracks_analysed: 1,
        min_track_length_frames: 1,
      },
      qc: { flags: [] },
      detections: [],
    },
    movie: null,
  };
}

const now = () => '2026-07-27T12:01:00Z';

const MERGE_STATUS_PARITY = JSON.parse(readFileSync(
  new URL('./fixtures/curation-merge-status-parity.json', import.meta.url),
  'utf8',
)).cases;

function mergeFixture() {
  const raw = fixture();
  raw.result.tracks.push({
    id: 1,
    start_frame: 4,
    end_frame: 7,
    n_points: 4,
    n_gaps: 0,
    points: [4, 5, 6, 7].map((frame, i) => ({
      frame,
      y_px: 3000 + i,
      x_px: 1000 + i,
      det_id: 100 + i,
      gap: false,
    })),
    segments: [],
  });
  return raw;
}

function pointsCsvRows(model) {
  const lines = curationPointsCsv(model).trim().split('\n');
  const cols = lines[0].split(',');
  return lines.slice(1).map((line) => {
    const cells = line.split(',');
    const row = {};
    cols.forEach((c, i) => { row[c] = cells[i]; });
    return row;
  });
}

assertFixtureCanObserveLoss();

// 1. Load carries the coordinates it was given, unmodified.
{
  const model = buildModel(fixture());
  const t = model.tracks[0];
  for (let i = 0; i < POINTS.length; i++) {
    same(t.ys[i], POINTS[i].y, 'load changed y_px at frame ' + POINTS[i].frame);
    same(t.xs[i], POINTS[i].x, 'load changed x_px at frame ' + POINTS[i].frame);
  }
}

// 2. Verifying a track is an annotation. It must not move the track.
{
  const model = buildModel(fixture());
  const before = model.tracks[0].ys.slice();
  const beforeX = model.tracks[0].xs.slice();
  const curation = createCuration(model, { now });
  curation.toggleVerify(0);
  const after = model.trackById.get(0);
  for (let i = 0; i < POINTS.length; i++) {
    same(after.ys[i], before[i], 'marking the track verified moved y_px at index ' + i);
    same(after.xs[i], beforeX[i], 'marking the track verified moved x_px at index ' + i);
  }
  // `commit()` rebuilds *every* track through `makeTrack`, touched or not, so
  // that constructor is a second and independent place the precision can be
  // dropped. Name it here, because the check above reports only the symptom.
  check(after.ys instanceof Float64Array && after.xs instanceof Float64Array,
    'after a curation commit, ys/xs are ' + after.ys.constructor.name +
    ' — makeTrack is demoting the coordinates parseTrack kept');
}

// 3. `mtrack.groundtruth.v1` exports what arrived, to the four decimals it
//    promises. This is the file a benchmark scores a tracker against.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  curation.toggleVerify(0);
  const gt = groundTruthDoc(model, curation.doc('precision'));
  const pts = gt.tracks[0].points;
  check(pts.length === POINTS.length, 'ground truth exported the wrong number of points');
  for (let i = 0; i < POINTS.length; i++) {
    same(pts[i].y_px, Number(POINTS[i].y.toFixed(4)),
      'ground-truth export changed y_px at frame ' + POINTS[i].frame);
    same(pts[i].x_px, Number(POINTS[i].x.toFixed(4)),
      'ground-truth export changed x_px at frame ' + POINTS[i].frame);
  }
}

// 4. The curated points CSV, in both units. `y_um`/`x_um` go out at six
//    decimals, so they are the strictest column here, not the loosest.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  curation.toggleVerify(0);
  const rows = pointsCsvRows(model);
  check(rows.length === POINTS.length, 'points CSV wrote the wrong number of rows');
  for (let i = 0; i < POINTS.length; i++) {
    same(Number(rows[i].y_px), Number(POINTS[i].y.toFixed(4)),
      'points CSV changed y_px at frame ' + POINTS[i].frame);
    same(Number(rows[i].x_px), Number(POINTS[i].x.toFixed(4)),
      'points CSV changed x_px at frame ' + POINTS[i].frame);
    same(Number(rows[i].y_um), Number((POINTS[i].y * PX_UM).toFixed(6)),
      'points CSV changed y_um at frame ' + POINTS[i].frame);
    same(Number(rows[i].x_um), Number((POINTS[i].x * PX_UM).toFixed(6)),
      'points CSV changed x_um at frame ' + POINTS[i].frame);
  }
}

// 5. A `delete_point` operation records where the point was.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  const del = curation.deletePoint(0, 1);
  check(del.ok, 'delete_point was refused: ' + del.reason);
  same(del.op.y_px, Number(POINTS[1].y.toFixed(4)), 'delete_point logged the wrong y_px');
  same(del.op.x_px, Number(POINTS[1].x.toFixed(4)), 'delete_point logged the wrong x_px');
}

// 6. A `move_point` operation records where the point came *from*. `from_y_px`
//    is read straight off the stored array, so it is a second, independent way
//    for a demotion to reach a log file.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  const moved = curation.movePoint(0, 2, POINTS[2].y - 3, POINTS[2].x + 2);
  check(moved.ok, 'move_point was refused: ' + moved.reason);
  same(moved.op.from_y_px, Number(POINTS[2].y.toFixed(4)), 'move_point logged the wrong from_y_px');
  same(moved.op.from_x_px, Number(POINTS[2].x.toFixed(4)), 'move_point logged the wrong from_x_px');
}

// 7. Display-derived geometry remains exact and auditable, but cannot cross
//    the source-resolution ground-truth boundary.
//
//    An added point enters the log as a float64 from the pointer, replays into
//    a plain array, and is rebuilt through `makeTrack`. Demote there and the log
//    says one thing and the ground truth beside it says another — two files,
//    both authoritative, disagreeing in the fourth decimal with nothing on
//    either page to say which is right.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  const added = curation.addPoint(0, 4, ADD_Y, ADD_X);
  check(added.ok, 'add_point was refused: ' + added.reason);
  check(added.snapped === false, 'add_point snapped with no imagery to snap to');
  same(added.op.y_px, Number(ADD_Y.toFixed(4)), 'add_point logged the wrong y_px');
  same(added.op.x_px, Number(ADD_X.toFixed(4)), 'add_point logged the wrong x_px');
  check(added.op.point_source === 'manual_raw',
    'an unsnapped display point did not record manual_raw provenance');

  curation.toggleVerify(0);
  const doc = curation.doc('precision');
  try {
    groundTruthDoc(model, doc);
    failures.push('display-derived geometry was exported as source-resolution ground truth');
  } catch (error) {
    check(/display pixels|source-resolution/i.test(String(error && error.message)),
      'display-derived ground truth was refused for the wrong reason');
  }

  const csvRow = pointsCsvRows(model).find((r) => Number(r.frame) === 4);
  check(!!csvRow, 'the added point is missing from the points CSV');
  if (csvRow) {
    same(Number(csvRow.y_px), added.op.y_px,
      'the curation log and the points CSV disagree about the added point y_px');
    same(Number(csvRow.x_px), added.op.x_px,
      'the curation log and the points CSV disagree about the added point x_px');
  }
}

// 8. Splitting is a structural edit that rebuilds both halves through
//    `makeTrack` without touching a coordinate. Neither half may move.
{
  const model = buildModel(fixture());
  const curation = createCuration(model, { now });
  const split = curation.splitTrack(0, 2);
  check(split.ok, 'split was refused: ' + split.reason);
  const all = [];
  for (const t of model.tracks) {
    for (let i = 0; i < t.n; i++) all.push({ frame: t.frames[i], y: t.ys[i], x: t.xs[i] });
  }
  check(all.length === POINTS.length, 'the split lost or duplicated points');
  for (const p of POINTS) {
    const got = all.find((q) => q.frame === p.frame);
    check(!!got, 'frame ' + p.frame + ' vanished in the split');
    if (got) {
      same(got.y, p.y, 'the split moved y_px at frame ' + p.frame);
      same(got.x, p.x, 'the split moved x_px at frame ' + p.frame);
    }
  }
}

// Python and JavaScript read this same truth table. Rejection of either merge
// input survives because both inputs' points survive; verification never does.
for (const pair of MERGE_STATUS_PARITY) {
  const model = buildModel(mergeFixture());
  const curation = createCuration(model, { now });
  for (const [id, status] of [[0, pair.into], [1, pair.from]]) {
    if (status === 'verified') curation.setStatus(id, 'verified');
    else if (status === 'rejected') curation.setStatus(id, 'rejected');
  }
  const merged = curation.mergeTracks(0, 1);
  check(merged.ok, 'shared merge-status fixture was refused');
  check(
    curation.statusOf(0) === pair.merged,
    'merge status parity drifted for ' + pair.into + '+' + pair.from +
      ': expected ' + pair.merged + ', got ' + curation.statusOf(0),
  );
  check(!model.trackById.has(1), 'merge status fixture left the source track alive');
}

// 9. The type itself, stated once. Behaviour above is what actually guards this,
//    but a future edit that reaches for `Float32Array` again should be told why
//    it cannot, at the line it typed rather than four decimals downstream.
{
  const model = buildModel(fixture());
  const t = model.tracks[0];
  check(t.ys instanceof Float64Array && t.xs instanceof Float64Array,
    'track ys/xs are ' + t.ys.constructor.name + ', not Float64Array — the ' +
    'authoritative coordinates are being held at reduced precision');

  // And the separation that pays for it: the derived display quantities stay
  // single precision on purpose. If these ever become Float64Array the memory
  // argument in `makeTrack` has silently stopped being true.
  check(t.speed instanceof Float32Array && t.proj instanceof Float32Array,
    'speed/proj were widened to ' + t.speed.constructor.name + '; they feed a ' +
    'colour ramp and a chart, not an export, and single precision is the point');
}

/* ── Part B: permission ──────────────────────────────────────────────── */

// 10. The truth table for `identityVerified`. Only a real `true`, or no opinion
//     at all, may open the exports.
{
  const cases = [
    { label: 'no options at all', options: undefined, verified: true },
    { label: 'an empty options object', options: {}, verified: true },
    { label: 'an absent field', options: { identityVerified: undefined }, verified: true },
    { label: 'true', options: { identityVerified: true }, verified: true },
    { label: 'false', options: { identityVerified: false }, verified: false },
    // The one that matters. `verifyDigest` in `connector/app/bridge.ts` returns
    // exactly these two strings.
    { label: "the string 'verified'", options: { identityVerified: 'verified' }, verified: false },
    { label: "the string 'unavailable'", options: { identityVerified: 'unavailable' }, verified: false },
    { label: 'the empty string', options: { identityVerified: '' }, verified: false },
    { label: 'null', options: { identityVerified: null }, verified: false },
    { label: '0', options: { identityVerified: 0 }, verified: false },
    { label: '1', options: { identityVerified: 1 }, verified: false },
    { label: 'an object', options: { identityVerified: { ok: true } }, verified: false },
  ];
  for (const c of cases) {
    const model = buildModel(fixture(), c.options);
    check(
      model.identityVerified === c.verified,
      'identityVerified given ' + c.label + ': expected ' + c.verified +
      ', got ' + JSON.stringify(model.identityVerified),
    );
    // The gate that actually matters is downstream of the flag.
    check(
      model.exportsAvailable === c.verified,
      'exportsAvailable given ' + c.label + ': expected ' + c.verified +
      ', got ' + JSON.stringify(model.exportsAvailable),
    );
  }
}

/** Every way out of the viewer refuses, and says why. This is the view-only
 *  state the standalone viewer already reaches when `crypto.subtle` is missing:
 *  `identity.js` returns `{ verified: false }`, `app.js` forwards it, and
 *  `curate.js` blocks at the operation — not merely at the export, so an
 *  unverified page cannot even accumulate a log it would later be refused. */
function checkViewOnly(label, options) {
  const model = buildModel(fixture(), options);
  const curation = createCuration(model, { now });
  const attempts = [
    ['toggleVerify', () => curation.toggleVerify(0)],
    ['deletePoint', () => curation.deletePoint(0, 1)],
    ['curationPointsCsv', () => curationPointsCsv(model)],
    ['curationTracksCsv', () => curationTracksCsv(model)],
    ['groundTruthDoc', () => groundTruthDoc(model, null)],
  ];
  for (const [what, fn] of attempts) {
    checks++;
    try {
      fn();
      failures.push(label + ': ' + what + ' succeeded on an unverified result');
    } catch (error) {
      const message = String(error && error.message ? error.message : error);
      if (!/verif/i.test(message)) {
        failures.push(
          label + ': ' + what + ' refused for the wrong reason — ' + message,
        );
      }
    }
  }
}

// 11. The declared-unverified case.
checkViewOnly('identityVerified: false', { identityVerified: false });

// 12. The same, reached the way a tri-state verifier reaches it. This is the
//     check that would have caught the connector defect had the bridge
//     forwarded `verifyDigest`'s result instead of asserting `true`.
checkViewOnly("identityVerified: 'unavailable'", { identityVerified: 'unavailable' });

if (failures.length) {
  process.stderr.write('FAIL viewer export boundary — ' + failures.length + ' of ' + checks + ' checks failed\n');
  for (const failure of failures) process.stderr.write('  ' + failure + '\n');
  process.exit(1);
}
process.stdout.write('PASS viewer export boundary — ' + checks +
  ' checks: coordinates survive load, verify, split and every export path ' +
  'intact; only a real verification opens an export\n');
